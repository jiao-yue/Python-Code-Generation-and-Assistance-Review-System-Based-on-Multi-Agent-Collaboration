"""
ChatLLMService：新链路专用的大模型服务。

围绕“需求确认 → 代码生成 → 代码审核 → 定向修复”四个环节，每个环节都调用
prompts/chat_prompts.py 里的 few-shot 示例提示词，让模型照着示例精准产出 JSON，
再由 Pydantic 校验，保证结果可以直接驱动后续节点。

阅读顺序：__init__ → _chat_json → confirm_requirement →
        generate_solution（单函数）/ generate_project（多文件项目）→
        review_code / review_project → fix_code / fix_project → 工具方法。

先看“生成”再看“审核/修复”：每个环节都只依赖 Pydantic 模型和提示词，
不直接操作磁盘；真正写文件、跑 pytest/编译检查的是 ChatWorkspace。
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any

from config import settings
from models.chat_schemas import (
    CodeReviewItem,
    CodeReviewReport,
    ConfirmedRequirement,
    ProjectFile,
    RagHit,
)
from models.common import LANGUAGE_LABELS, Severity
from prompts import chat_prompts
from services.chat.intent_classifier import classify_intent_rules
from services.chat.language_detect import (
    detect_file_hints,
    detect_project_type,
    normalize_language,
    safe_project_name,
)


class ChatLLMService:
    """大模型服务：在线时调用真实 API，失败抛出由上层统一处理。"""

    def __init__(self) -> None:
        """读取当前生效的模型配置并创建对应客户端。

        - 云端模型（DeepSeek / 火山方舟）使用 OpenAI 兼容客户端；
        - 未配置可用云端模型时，settings.resolve_llm_provider 自动回退本地 Ollama；
        - 本地 Ollama 使用原生 /api/chat，因此不需要创建 OpenAI 客户端；
        - FORCE_MOCK 或显式 LLM_PROVIDER=mock 时标记为离线，节点改用确定性兜底逻辑。
        """
        provider, api_key, base_url, model = settings.resolve_llm_provider()
        self.configured_provider = settings.LLM_PROVIDER
        self.provider = provider
        self.local = self.provider == "ollama"
        self.auto_fallback = bool(
            self.local and (settings.LLM_PROVIDER or "").strip().lower() != "ollama"
        )
        self.api_key = api_key
        self.base_url = base_url
        self.model = model
        # 本地模型不需要 Key；只有显式 Mock / FORCE_MOCK 才判定为离线。
        self.offline = bool(
            settings.FORCE_MOCK
            or self.provider == "mock"
            or (not api_key and not self.local)
        )
        # 本地模型生成慢、上下文更大，使用独立的上限与超时，避免云端参数拖垮本地调用。
        self.max_tokens = settings.OLLAMA_MAX_TOKENS if self.local else settings.LLM_MAX_TOKENS
        self.timeout = settings.OLLAMA_TIMEOUT if self.local else settings.LLM_TIMEOUT
        self._client = None
        if not self.offline and not self.local:
            try:
                from openai import OpenAI

                self._client = OpenAI(
                    api_key=api_key, base_url=base_url, timeout=self.timeout
                )
            except Exception as exc:  # 云端客户端初始化失败时自动改用本地 Ollama
                print(f"[ChatLLM] 云端客户端初始化失败，改用本地 Ollama：{exc}")
                self._switch_to_ollama()

    def _switch_to_ollama(self) -> None:
        """切换到本地 Ollama 配置（云端客户端初始化失败时兜底）。"""
        _provider, api_key, base_url, model = settings.get_ollama_endpoint()
        self.provider = "ollama"
        self.local = True
        self.auto_fallback = True
        self.api_key = api_key
        self.base_url = base_url
        self.model = model
        self.offline = False
        self.max_tokens = settings.OLLAMA_MAX_TOKENS
        self.timeout = settings.OLLAMA_TIMEOUT
        self._client = None

    # ------------------------------------------------------------------
    # 最底层：调用一次模型并返回 JSON dict（带重试）
    # ------------------------------------------------------------------
    def _chat_json(self, system: str, user: str) -> dict[str, Any]:
        """调用模型并解析 JSON，失败时把错误回灌给模型自动重试。

        :raises RuntimeError: 重试次数耗尽仍无法得到合法 JSON
        """
        last_error = ""
        for _attempt in range(1, settings.LLM_MAX_RETRIES + 1):
            current_user = user
            if last_error:
                current_user += f"\n\n上一次输出不合法（{last_error}），请只输出修正后的 JSON。"
            try:
                content = self._complete(system, current_user, json_mode=True)
                return self._parse_json(content)
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
        raise RuntimeError(f"ChatLLM 重试耗尽：{last_error}")

    def _complete(self, system: str, user: str, json_mode: bool) -> str:
        """按提供商选择调用方式：本地走 Ollama 原生接口，云端走 OpenAI 兼容接口。"""
        if self.local:
            return self._ollama_chat(system, user, json_mode)
        return self._openai_chat(system, user, json_mode)

    def _openai_chat(self, system: str, user: str, json_mode: bool) -> str:
        """调用云端 OpenAI 兼容接口，返回模型正文。"""
        kwargs: dict[str, Any] = {}
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}  # 强制输出 JSON
        response = self._client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=settings.LLM_TEMPERATURE,
            max_tokens=self.max_tokens,
            **kwargs,
        )
        return response.choices[0].message.content or ""

    def _ollama_chat(self, system: str, user: str, json_mode: bool) -> str:
        """调用本机 Ollama 原生接口，返回模型正文。

        小白理解：Ollama 的 /v1 兼容层会忽略 `think` 参数，qwen3.5 会先长篇“思考”
        再给答案；改用原生 /api/chat 并传 `think=false`，简单请求可从 30 秒降到 1 秒。
        """
        base_url = self.base_url.rstrip("/")
        if base_url.endswith("/v1"):  # 兼容用户误填 OpenAI 兼容地址
            base_url = base_url[:-3]
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "think": settings.OLLAMA_THINK,
            "keep_alive": settings.OLLAMA_KEEP_ALIVE,
            "options": {
                "temperature": settings.LLM_TEMPERATURE,
                "num_predict": self.max_tokens,
                "num_ctx": settings.OLLAMA_NUM_CTX,
            },
        }
        if json_mode:
            payload["format"] = "json"  # 让 Ollama 约束输出为合法 JSON
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(
            f"{base_url}/api/chat",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"Ollama HTTP {exc.code}：{detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Ollama 连接失败：{exc.reason}") from exc
        except json.JSONDecodeError as exc:
            raise RuntimeError("Ollama 返回的不是合法 JSON 响应") from exc

        content = (body.get("message") or {}).get("content") or ""
        if not content.strip():
            raise ValueError("Ollama 返回空内容，请检查模型名、显存或 OLLAMA_MAX_TOKENS")
        return content

    # ==================================================================
    # 环节 0：智能对话（意图识别 + 普通聊天）
    # ==================================================================
    def classify_intent(self, text: str) -> str:
        """用大模型把用户输入分为 chat / generate / review。

        模型调用失败或返回非法值时，自动回退到规则分类器，保证“智能对话”
        入口始终可以分流，不会因为一次分类失败而卡住。
        """
        try:
            system, user = chat_prompts.classify_intent_prompt(text)
            data = self._chat_json(system, user)
            intent = str(data.get("intent", "")).strip().lower()
            if intent in ("chat", "generate", "review"):
                return intent
            print(f"[ChatLLM] 意图识别返回非法值：{intent!r}，改用规则分类")
        except Exception as exc:
            print(f"[ChatLLM] 意图识别失败，改用规则分类：{type(exc).__name__}: {exc}")
        return classify_intent_rules(text)

    def chat_reply(self, text: str, history: list[dict[str, str]] | None = None) -> str:
        """普通聊天：按日常 AI 助手口吻直接回复纯文本（不要求 JSON）。"""
        system, user = chat_prompts.chat_reply_prompt(text, history)
        return self._chat_plain(system, user)

    def _chat_plain(
        self, system: str, user: str, retry_hint: str = "请重新输出完整回答"
    ) -> str:
        """调用模型返回纯文本，空内容或异常时带上错误提示自动重试。"""
        last_error = ""
        for _attempt in range(1, settings.LLM_MAX_RETRIES + 1):
            current_user = user
            if last_error:
                current_user += f"\n\n上一次输出不可用（{last_error}），{retry_hint}。"
            try:
                content = self._complete(system, current_user, json_mode=False)
                if not content or not content.strip():
                    raise ValueError("模型返回空内容")
                return content
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
        raise RuntimeError(f"纯文本生成重试耗尽：{last_error}")

    # ==================================================================
    # 环节 1：需求确认
    # ==================================================================
    def confirm_requirement(self, raw_text: str) -> ConfirmedRequirement:
        """把用户的口语化需求整理成结构化需求。"""
        system, user = chat_prompts.confirm_requirement_prompt(raw_text)
        data = self._chat_json(system, user)
        return self._finalize_requirement(ConfirmedRequirement.model_validate(data), raw_text)

    def refine_requirement(
        self, raw_text: str, confirmed: ConfirmedRequirement, answers: list[dict[str, str]]
    ) -> ConfirmedRequirement:
        """把用户对澄清问题的回答合并进需求契约。"""
        system, user = chat_prompts.refine_requirement_prompt(raw_text, confirmed, answers)
        data = self._chat_json(system, user)
        return self._finalize_requirement(ConfirmedRequirement.model_validate(data), raw_text)

    @staticmethod
    def _finalize_requirement(
        confirmed: ConfirmedRequirement, raw_text: str
    ) -> ConfirmedRequirement:
        """用确定性规则补齐语言与项目形态，避免模型漏字段导致链路退回单文件。"""
        language = normalize_language(confirmed.language, raw_text)
        hints = confirmed.file_hints or detect_file_hints(raw_text)
        project_type = confirmed.project_type
        if detect_project_type(raw_text, language, hints) == "project":
            project_type = "project"
        project_name = confirmed.project_name.strip()
        if project_type == "project" and not project_name:
            project_name = safe_project_name(confirmed.title, language)
        return confirmed.model_copy(
            update={
                "language": language,
                "project_type": project_type,
                "project_name": project_name,
                "file_hints": hints,
            }
        )

    # ==================================================================
    # 环节 2：代码生成
    # ==================================================================
    def generate_solution(
        self, confirmed: ConfirmedRequirement, knowledge_hits: list[RagHit] | None = None
    ) -> dict[str, str]:
        """同时生成实现代码与 pytest 测试代码（可注入知识库命中的规范）。

        模型偶尔会返回合法 JSON 但缺少字段，或函数名与需求契约不一致；这里做一次
        字段级校验并带错误提示重试，避免空代码进入审核/测试节点。
        """
        system, user = chat_prompts.generate_solution_prompt(confirmed, knowledge_hits)
        last_error = ""
        for _attempt in range(2):
            current_user = user
            if last_error:
                current_user += (
                    f"\n\n上一次输出不可用（{last_error}），"
                    "请只输出包含非空 solution_code 与 test_code 的 JSON。"
                )
            data = self._chat_json(system, current_user)
            solution = self._extract_code(data.get("solution_code", ""))
            test = self._extract_code(data.get("test_code", ""))
            if not solution:
                last_error = "solution_code 为空"
                continue
            if not test:
                last_error = "test_code 为空"
                continue
            if f"def {confirmed.function_name}" not in solution:
                last_error = f"实现中缺少函数 {confirmed.function_name}"
                continue
            return {"solution_code": solution, "test_code": test}
        raise RuntimeError(f"代码生成结果不完整：{last_error}")

    def generate_project(
        self, confirmed: ConfirmedRequirement, knowledge_hits: list[RagHit] | None = None
    ) -> dict[str, Any]:
        """生成多文件小型项目。

        优先一次返回完整 JSON；若模型长输出被截断或 JSON 不合法，自动退回
        “先规划文件、再逐文件输出纯文本”的分步生成，避免整包失败。
        """
        system, user = chat_prompts.generate_project_prompt(confirmed, knowledge_hits)
        try:
            # 首选方案：一次拿整个项目的 JSON。文件少、模型稳定时最省调用。
            data = self._chat_json(system, user)
            return self._normalize_project(data, confirmed)
        except (RuntimeError, ValueError) as first_error:
            # 长项目很容易在 8192 token 处被截断，或者代码里的引号破坏 JSON。
            # 这时不要直接失败，改成“先列文件清单，再逐个文件生成纯文本”。
            try:
                return self._generate_project_incremental(confirmed, knowledge_hits)
            except Exception as second_error:
                raise RuntimeError(
                    f"项目生成失败：单次输出错误（{first_error}）；"
                    f"分步生成错误（{second_error}）"
                ) from second_error

    def _generate_project_incremental(
        self, confirmed: ConfirmedRequirement, knowledge_hits: list[RagHit] | None
    ) -> dict[str, Any]:
        """先出文件计划，再逐文件生成纯文本内容。"""
        system, user = chat_prompts.plan_project_prompt(confirmed, knowledge_hits)
        plan = self._chat_json(system, user)
        raw_files = plan.get("files")
        if not isinstance(raw_files, list) or not raw_files:
            raise ValueError("项目计划中的 files 为空")

        specs: list[dict[str, str]] = []
        seen: set[str] = set()
        # 最多接受 12 个文件：再多会显著增加调用次数和失败概率，
        # 也与系统对用户承诺的 2~12 个文件上限一致。
        for raw in raw_files[:12]:
            if not isinstance(raw, dict):
                continue
            path = str(raw.get("path", "")).replace("\\", "/").strip()
            if path.startswith("./"):
                path = path[2:]
            # 计划阶段就过滤非法路径，避免所有文件生成完才在写盘时失败。
            if (
                not path
                or path.startswith("/")
                or re.match(r"^[A-Za-z]:/", path)
                or ".." in path.split("/")
                or path in seen
            ):
                continue
            # 只接受系统能检查的文本文件类型，防止模型返回图片/压缩包等二进制内容。
            if path.rsplit(".", 1)[-1].lower() not in {
                "py", "java", "c", "h", "html", "htm", "css", "js", "json", "md", "txt"
            }:
                continue
            seen.add(path)
            specs.append(
                {
                    "path": path,
                    "role": str(raw.get("role") or self._role_for_path(path)),
                    "purpose": str(raw.get("purpose") or ""),
                }
            )
        if not specs:
            raise ValueError("项目计划没有合法文件路径")
        # README 是“怎么运行”的说明书，计划里没有就强制补一个。
        if not any(spec["path"].lower().startswith("readme") for spec in specs):
            specs.append({"path": "README.md", "role": "document", "purpose": "运行说明"})

        generated: list[ProjectFile] = []
        for spec in specs:
            content = ""
            last_error = ""
            # Python 包里的 __init__.py 允许是空文件；模型输出空内容时
            # 不再重试，直接按合法空文件处理。
            is_package_init = spec["path"].rsplit("/", 1)[-1] == "__init__.py"
            # 每个文件最多试 2 次；一次失败通常是因为输出被截断或为空。
            for _attempt in range(2):
                sys_file, user_file = chat_prompts.generate_project_file_prompt(
                    confirmed,
                    {
                        "project_name": plan.get("project_name") or confirmed.project_name,
                        "language": plan.get("language") or confirmed.language,
                        "entry_file": plan.get("entry_file", ""),
                        "run_command": plan.get("run_command", ""),
                        "files": specs,
                    },
                    spec,
                    generated,
                )
                try:
                    if last_error:
                        # 把上一次的错误回灌给模型，让它知道要“补完整”。
                        user_file += (
                            f"\n\n上一次输出为空或不完整（{last_error}），"
                            "请重新输出完整文件。"
                        )
                    content = self._clean_file_content(self._chat_text(sys_file, user_file))
                except Exception as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                    if is_package_init:
                        # __init__.py 没有内容也能正常导入，不必因为空文件中断整个项目。
                        break
                    continue
                if content.strip() or is_package_init:
                    break
                last_error = "文件内容为空"
            if not content.strip() and not is_package_init:
                raise RuntimeError(f"文件 {spec['path']} 生成失败：{last_error}")
            generated.append(
                ProjectFile(
                    path=spec["path"],
                    content=content,
                    language=self._language_for_path(spec["path"]),
                    role=spec["role"],
                )
            )

        # 逐文件生成时拿不到可靠的 entry_file/run_command，交给 _normalize_project
        # 按语言约定补入口，并统一做路径与 README 校验。
        return self._normalize_project(
            {
                "project_name": plan.get("project_name") or confirmed.project_name,
                "language": plan.get("language") or confirmed.language,
                "entry_file": plan.get("entry_file", ""),
                "run_command": plan.get("run_command", ""),
                "files": [
                    {"path": item.path, "content": item.content, "role": item.role}
                    for item in generated
                ],
            },
            confirmed,
        )

    def _chat_text(self, system: str, user: str) -> str:
        """调用模型返回纯文本（用于单文件代码生成，避免 JSON 转义与截断）。"""
        return self._chat_plain(system, user, retry_hint="请重新输出完整文件")

    @staticmethod
    def _clean_file_content(text: str) -> str:
        """只剥离包裹整个文件的外层围栏，保留 README 内部的代码块。

        小白理解：模型有时会把整个文件写成
        ```python
        print("hi")
        ```
        这时最外层的三个反引号只是“包装盒”，要拆掉；但 README 里的
        ```bash
        python main.py
        ```
        是正文的一部分，必须保留，不能把整篇 README 换成这一行命令。
        """
        content = (text or "").strip()
        # 只有“开头就是围栏、结尾也是围栏”才认为是整体包装。
        # README 中间出现的围栏不满足这个条件，所以不会被误删。
        if content.startswith("```") and content.endswith("```"):
            first_newline = content.find("\n")
            if first_newline != -1:
                # 去掉第一行（```python 这类语言标记）和最后三个反引号。
                content = content[first_newline + 1 : -3].strip()
        return content

    def _normalize_project(
        self, data: dict[str, Any], confirmed: ConfirmedRequirement
    ) -> dict[str, Any]:
        """校验并规范化模型返回的项目文件。"""
        raw_files = data.get("files")
        if not isinstance(raw_files, list) or not raw_files:
            raise ValueError("files 为空")
        files: list[ProjectFile] = []
        seen: set[str] = set()
        for raw in raw_files:
            if not isinstance(raw, dict):
                continue
            # 路径统一成 /，并去掉开头的 ./，后续去重、入口匹配都靠这个标准形式。
            path = str(raw.get("path", "")).replace("\\", "/").strip()
            if path.startswith("./"):
                path = path[2:]
            raw_content = raw.get("content")
            # content 必须是字符串；None 不能变成字符串 "None" 混进项目文件。
            content = self._clean_file_content(raw_content if isinstance(raw_content, str) else "")
            # 非 Markdown 文件如果模型在代码块外多写了“下面是代码”之类说明，
            # 再退回 _extract_code() 抓第一段代码；README 是正文，绝不能这样截取。
            suffix = path.rsplit(".", 1)[-1].lower() if "." in path else ""
            if suffix not in {"md", "markdown"} and "```" in content:
                content = self._extract_code(content)
            # Python 包里的 __init__.py 允许是空文件（这是合法工程结构）；
            # 其它文件为空则视为模型没生成完整内容，交给上层重试。
            allow_empty = path.rsplit("/", 1)[-1] == "__init__.py"
            if not path or (not content and not allow_empty):
                raise ValueError(f"文件内容为空：{path or '(未命名)'}")
            # 三重防护：/ 开头是 Unix 绝对路径，C:/ 是 Windows 盘符路径，
            # .. 是目录穿越。真正写盘前 ChatWorkspace 还会再校验一次。
            if (
                path.startswith("/")
                or re.match(r"^[A-Za-z]:/", path)
                or ".." in path.split("/")
            ):
                raise ValueError(f"非法文件路径：{path}")
            if path in seen:
                # 同一路径出现两次时保留第一份，避免后一份悄悄覆盖前面内容。
                continue
            seen.add(path)
            files.append(
                ProjectFile(
                    path=path,
                    content=content,
                    # 模型没给文件语言时，按扩展名推断（.md→markdown、.css→css 等）。
                    language=str(raw.get("language") or self._language_for_path(path)),
                    role=str(raw.get("role") or self._role_for_path(path)),
                )
            )
        if not files:
            raise ValueError("没有有效文件")

        # 以“模型给的语言 + 用户原始需求”为准重新归一化，避免模型返回 C++/前端
        # 这类系统内部不认识的语言名。
        language = normalize_language(
            str(data.get("language") or confirmed.language), confirmed.restated_requirement
        )
        entry = str(data.get("entry_file") or "").replace("\\", "/").strip()
        if entry.startswith("./"):
            entry = entry[2:]
        # 入口必须是真实存在的文件；模型给错时按语言约定猜一个（index.html/main.py 等）。
        if entry not in seen:
            entry = self._guess_entry(files, language)
        if not entry:
            raise ValueError("缺少入口文件")

        # README 是交付合同的一部分；模型漏掉时补一份最小可用的运行说明。
        # 注意：这里用普通的字符串拼接，不改动模型已生成的 README；
        # 已有 README 时上一段的 _clean_file_content 会完整保留它的标题、说明和代码块。
        if not any(item.path.lower().startswith("readme") for item in files):
            run_command = str(data.get("run_command") or "").strip()
            files.append(
                ProjectFile(
                    path="README.md",
                    content=(
                        f"# {data.get('project_name') or confirmed.project_name or confirmed.title}"
                        "\n\n"
                        f"## 运行方式\n\n```bash\n{run_command or '见项目入口文件'}\n```\n\n"
                        "本工程由多智能体代码生成系统生成。\n"
                    ),
                    language="markdown",
                    role="document",
                )
            )

        return {
            "project_name": safe_project_name(
                str(data.get("project_name") or confirmed.project_name or confirmed.title),
                language,
            ),
            "language": language,
            "entry_file": entry,
            "run_command": str(data.get("run_command") or "").strip(),
            "notes": str(data.get("notes") or "").strip(),
            "files": files,
        }

    @staticmethod
    def _language_for_path(path: str) -> str:
        """按扩展名推断文件语言。"""
        # 取最后一个点后面的内容：src/main.py -> py；没有扩展名时返回空。
        suffix = path.rsplit(".", 1)[-1].lower() if "." in path else ""
        return {
            "py": "python",
            "java": "java",
            "c": "c",
            "h": "c",
            "html": "html",
            "htm": "html",
            "css": "css",
            "js": "javascript",
            "json": "json",
            "md": "markdown",
        }.get(suffix, "")

    @staticmethod
    def _role_for_path(path: str) -> str:
        """按路径推断文件角色。"""
        # 角色只影响前端标签和提示词分类，不影响实际编译/运行。
        suffix = path.rsplit(".", 1)[-1].lower() if "." in path else ""
        if suffix == "md":
            return "document"
        if suffix == "css":
            return "style"
        if suffix == "js":
            return "script"
        if suffix == "json":
            return "config"
        return "source"

    @staticmethod
    def _guess_entry(files: list[ProjectFile], language: str) -> str:
        """模型未给出合法入口时，按语言约定挑选入口文件。"""
        # 每种语言的“最常用入口文件名”候选；顺序代表优先级。
        candidates: dict[str, tuple[str, ...]] = {
            "html": ("index.html", "index.htm", "main.html"),
            "java": ("main.java",),
            "c": ("main.c",),
            "python": ("main.py", "app.py", "solution.py"),
        }
        # 先建立“小写路径 -> 原始大小写路径”的索引，匹配时不受大小写影响，
        # 返回给前端时仍保留模型写的真实大小写。
        lowered = {item.path.lower(): item.path for item in files}
        for name in candidates.get(language, ()):
            if name in lowered:
                return lowered[name]
        if language == "java":
            # Java 文件名通常和 public class 名一致，不一定叫 Main.java；
            # 找不到约定入口时，退回第一个包含 class 的 .java 文件。
            for item in files:
                if item.path.endswith(".java") and "class " in item.content:
                    return item.path
        # 最后的兜底：至少返回第一个文件，保证 entry 不为空。
        return files[0].path if files else ""

    # ==================================================================
    # 环节 3：代码审核
    # ==================================================================
    def review_code(
        self,
        solution_code: str,
        requirement: str,
        test_code: str = "",
        knowledge_hits: list[RagHit] | None = None,
        acceptance_criteria: list[str] | None = None,
    ) -> CodeReviewReport:
        """以独立上下文从规范、安全、逻辑三视角审核代码（可注入知识库命中的规范）。"""
        system, user = chat_prompts.review_code_prompt(
            solution_code, requirement, test_code, knowledge_hits, acceptance_criteria
        )
        data = self._chat_json(system, user)

        items = [
            CodeReviewItem(
                view=str(raw.get("view", "logic")),
                severity=self.to_severity(raw.get("severity")),
                line_no=raw.get("line_no"),
                file_path=str(raw.get("file_path") or "solution.py"),
                issue_type=str(raw.get("issue_type", "代码问题")),
                description=str(raw.get("description", "")),
                suggestion=str(raw.get("suggestion", "")),
                source="llm",
                confidence=self._to_confidence(raw.get("confidence")),
            )
            for raw in (data.get("items") or [])
        ]
        return self.build_report(items, str(data.get("summary", "")))

    def review_code_view(
        self,
        view: str,
        solution_code: str,
        requirement: str,
        test_code: str = "",
        knowledge_hits: list[RagHit] | None = None,
        acceptance_criteria: list[str] | None = None,
    ) -> list[CodeReviewItem]:
        """单视角审核，返回该视角的问题列表。

        spec/security/logic 由图层的线程池并行调用；每个调用只拿到一个视角的
        指令，避免一次提示词同时要求四件事导致漏检或输出过长被截断。
        """
        system, user = chat_prompts.review_code_view_prompt(
            view, solution_code, requirement, test_code, knowledge_hits, acceptance_criteria
        )
        data = self._chat_json(system, user)
        return [
            CodeReviewItem(
                # 模型偶尔会把视角写错；以本次请求的视角为准，保证合并口径稳定。
                view=view,
                severity=self.to_severity(raw.get("severity")),
                line_no=raw.get("line_no"),
                file_path=str(raw.get("file_path") or "solution.py"),
                issue_type=str(raw.get("issue_type", "代码问题")),
                description=str(raw.get("description", "")),
                suggestion=str(raw.get("suggestion", "")),
                source="llm",
                confidence=self._to_confidence(raw.get("confidence")),
            )
            for raw in (data.get("items") or [])
        ]

    def arbitrate_review(
        self,
        items: list[CodeReviewItem],
        solution_code: str,
        requirement: str,
        max_groups: int = 6,
    ) -> tuple[list[CodeReviewItem], bool]:
        """对三视角结果做冲突仲裁；没有冲突时零额外调用。

        返回 (问题列表, 是否实际调用了仲裁模型)，便于评测记录成本。
        """
        if self.offline or not items:
            return items, False
        # 延迟导入，避免 services.chat.chat_llm ↔ services.review.review_arbiter 循环依赖。
        from services.review.review_arbiter import apply_arbitration, find_conflict_groups

        groups = find_conflict_groups(items, max_groups=max_groups)
        if not groups:
            return items, False
        system, user = chat_prompts.arbitration_prompt(solution_code, requirement, groups)
        try:
            data = self._chat_json(system, user)
        except Exception as exc:  # 仲裁失败不能阻断主链路，保留三视角原结果
            print(f"[arbiter] 仲裁失败，保留原结果：{exc}")
            return items, False
        decisions = data.get("decisions") or []
        merged = apply_arbitration(items, groups, decisions)
        print(f"[arbiter] 裁决 {len(groups)} 组冲突：{len(items)} → {len(merged)} 条")
        return merged, True

    def review_project(
        self,
        files: list[ProjectFile],
        requirement: str,
        language: str,
        knowledge_hits: list[RagHit] | None = None,
        acceptance_criteria: list[str] | None = None,
    ) -> CodeReviewReport:
        """一次审核完整多文件项目（串行回退路径）。"""
        system, user = chat_prompts.review_project_prompt(
            files, requirement, LANGUAGE_LABELS.get(language, language), knowledge_hits,
            acceptance_criteria,
        )
        data = self._chat_json(system, user)
        return self.build_report(self._items_from(data, ""), str(data.get("summary", "")))

    def review_project_view(
        self,
        view: str,
        files: list[ProjectFile],
        requirement: str,
        language: str,
        knowledge_hits: list[RagHit] | None = None,
        acceptance_criteria: list[str] | None = None,
    ) -> list[CodeReviewItem]:
        """单视角审核多文件项目，供三路并行调用。"""
        system, user = chat_prompts.review_project_view_prompt(
            view, files, requirement, LANGUAGE_LABELS.get(language, language),
            knowledge_hits, acceptance_criteria,
        )
        data = self._chat_json(system, user)
        return self._items_from(data, view)

    def _items_from(self, data: dict[str, Any], default_view: str) -> list[CodeReviewItem]:
        """把模型返回的 items 转成 CodeReviewItem，并补齐 file_path。"""
        items: list[CodeReviewItem] = []
        for raw in data.get("items") or []:
            if not isinstance(raw, dict):
                continue
            # 并行审查时以“本次请求的视角”为准，避免模型把 spec 写成 logic；
            # 串行审查或无法识别视角时，才退回模型自己给的值。
            view = (
                default_view
                if default_view in {"spec", "security", "logic"}
                else str(raw.get("view", "logic"))
            )
            items.append(
                CodeReviewItem(
                    view=view,
                    severity=self.to_severity(raw.get("severity")),
                    line_no=raw.get("line_no"),
                    file_path=str(raw.get("file_path") or "solution.py"),
                    issue_type=str(raw.get("issue_type", "代码问题")),
                    description=str(raw.get("description", "")),
                    suggestion=str(raw.get("suggestion", "")),
                    source="llm",
                    confidence=self._to_confidence(raw.get("confidence")),
                )
            )
        return items

    def fix_code(
        self,
        solution_code: str,
        test_code: str,
        items: list[CodeReviewItem],
        confirmed: ConfirmedRequirement,
    ) -> dict[str, str]:
        """按审核问题做最小化修复。"""
        issue_lines = [self._format_issue(it) for it in items]
        system, user = chat_prompts.fix_code_prompt(
            solution_code, test_code, issue_lines, confirmed
        )
        data = self._chat_json(system, user)
        return {
            "solution_code": self._extract_code(data.get("solution_code", solution_code)),
            "test_code": self._extract_code(data.get("test_code", test_code)),
        }

    def fix_project(
        self,
        files: list[ProjectFile],
        items: list[CodeReviewItem],
        confirmed: ConfirmedRequirement,
    ) -> dict[str, Any]:
        """按审核问题修复多文件项目，返回与生成阶段一致的项目结构。"""
        issue_lines = [self._format_issue(it) for it in items]
        system, user = chat_prompts.fix_project_prompt(files, issue_lines, confirmed)
        data = self._chat_json(system, user)
        # 模型可能省略部分字段，沿用当前项目的元信息补齐
        data.setdefault("project_name", confirmed.project_name)
        data.setdefault("language", confirmed.language)
        data.setdefault("entry_file", "")
        data.setdefault("run_command", "")
        return self._normalize_project(data, confirmed)

    # ==================================================================
    # 工具方法
    # ==================================================================
    @staticmethod
    def _format_issue(item: CodeReviewItem) -> str:
        """把一条审核问题格式化成修复提示词中的单行描述。"""
        location = f"行{item.line_no}" if item.line_no else "定位见代码"
        return (
            f"{item.file_path}:{location} [{item.view}/{item.severity.value}] "
            f"{item.issue_type}：{item.description} 建议：{item.suggestion}"
        )

    @staticmethod
    def _parse_json(raw: str) -> dict[str, Any]:
        """容错解析模型输出，并保证顶层一定是 JSON 对象。

        依次尝试：直接解析 → raw_decode 取首个 JSON → 截取最外层花括号。
        ``[]``、``"text"`` 等虽然是合法 JSON，但调用方需要 ``.get()`` 字段，
        因此必须在这里明确拒绝，再把错误交给上层重试，而不是晚点抛出属性错误。
        """

        def require_object(value: Any, source: str) -> dict[str, Any]:
            if not isinstance(value, dict):
                raise json.JSONDecodeError("模型输出的 JSON 顶层必须是对象", source, 0)
            return value

        text = raw.strip()
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            pass
        else:
            return require_object(value, text)
        # 模型有时在前面加一句“好的，结果如下：”，导致整段不是合法 JSON。
        # raw_decode 从第一个 { 开始尝试解析，后面的解释文字就不影响结果。
        try:
            value, _end = json.JSONDecoder().raw_decode(text)
        except json.JSONDecodeError:
            pass
        else:
            return require_object(value, text)
        # 最后再退一步：只截取最外层 { ... }，兼容模型在 JSON 后面继续写说明。
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            return require_object(json.loads(text[start : end + 1]), text)
        raise json.JSONDecodeError("未找到可解析的 JSON 对象", text, 0)

    @staticmethod
    def _extract_code(text: Any) -> str:
        """去掉代码围栏，返回第一段纯代码。

        注意：这个函数适合“单个代码文件/单函数”，它只抓第一段反引号代码块。
        多文件项目里的 README 不能用它，否则 README 中的示例命令会被当成整篇文档；
        项目文件统一使用 _clean_file_content()。
        """
        if not isinstance(text, str):
            return str(text)
        # 非贪婪匹配第一段围栏。
        fence = re.search(r"```[a-zA-Z0-9_+#-]*\s*(.*?)```", text, re.DOTALL)
        return fence.group(1).strip() if fence else text.strip()

    @staticmethod
    def _to_confidence(value: Any) -> float:
        """把置信度归一化到 0~1，兼容 0.85 与 85 两种写法，无法解析默认 0.8。"""
        if value is None:
            return 0.8
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.8
        if number > 1.0:  # 大于 1 视为百分数
            number /= 100.0
        return max(0.0, min(1.0, number))

    @staticmethod
    def to_severity(value: Any) -> Severity:
        """把英文/中文严重等级映射为统一的三级枚举。"""
        if not value:
            return Severity.MAJOR
        text = str(value).lower()
        if "critical" in text or "block" in text or "阻断" in text:
            return Severity.BLOCKER
        if "medium" in text or "low" in text or "minor" in text or "次要" in text:
            return Severity.MINOR
        return Severity.MAJOR

    @staticmethod
    def build_report(items: list[CodeReviewItem], summary: str) -> CodeReviewReport:
        """统计各等级数量并判定是否通过（无阻断、无主要问题才算通过）。"""
        counts = {"阻断": 0, "主要": 0, "次要": 0}
        for item in items:
            counts[item.severity.value] += 1
        passed = counts["阻断"] == 0 and counts["主要"] == 0
        if not summary:
            summary = (
                "审核通过，无阻断/主要问题。"
                if passed
                else f"发现 {counts['阻断']} 个阻断、{counts['主要']} 个主要问题，需修复。"
            )
        return CodeReviewReport(passed=passed, items=items, summary=summary, counts=counts)
