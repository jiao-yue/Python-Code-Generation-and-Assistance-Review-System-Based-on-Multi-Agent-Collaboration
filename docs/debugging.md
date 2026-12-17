# 本地调试指南

面向日常开发的快捷调试方式。所有启动参数仍集中在根目录 `main.py`，原来的
`python main.py` 与 `uvicorn main:app` 用法保持不变。

## 1. 三条常用启动命令

```powershell
# 正常启动（默认 0.0.0.0:8000）
.venv\Scripts\python.exe main.py

# 推荐日常调试：修改后端 .py 自动重启 + debug 日志
.venv\Scripts\python.exe main.py --reload --debug

# 只做环境自检，不启动服务
.venv\Scripts\python.exe main.py --doctor
```

启动后会直接打印首页、Swagger 接口文档、健康检查地址与当前生效模型，不需要再翻文档找链接。

`--reload` 监听 `api/`、`config/`、`graph/`、`models/`、`prompts/`、`services/` 与根目录 `main.py` 等后端 `.py` 文件，
并排除 `.venv/`、`storage/`、`_work/`、`tests/`、`evaluation/`、`web/` 等目录，避免扫描运行期大文件；
修改静态前端文件（`web/`）不会触发后端重启，刷新浏览器即可。

## 2. 一键环境自检（`--doctor`）

```powershell
.venv\Scripts\python.exe main.py --doctor
```

自检只读执行，不消耗大模型调用额度，逐项给出“通过 / 提醒 / 失败”和处理提示：

| 检查项 | 检查内容 |
| --- | --- |
| Python 版本 | 是否为 Python 3.13+、是否使用项目 `.venv` |
| 配置文件 | 根目录 `.env`、`.env.example` 是否存在 |
| 大模型 | 实际生效的提供方与模型；云端 Key 与端点连通性，或本地 Ollama 服务与模型列表 |
| MySQL | 能否连接、数据库是否已创建、`users` 等数据表是否就绪 |
| 服务端口 | `127.0.0.1:8000` 空闲，或已有本项目服务健康运行，或被其他程序占用 |
| 前端文件 | `web/` 下的 `index.html`、`app.js`、`api.js`、`styles.css` 是否齐全 |
| 运行目录 | `storage/` 及其子目录是否存在 |
| 审核知识库 | `knowledge/` 下的 Markdown 语料是否齐全 |
| 调试工具 | `pytest`、`ruff` 是否可导入 |

退出码：存在“失败”项时返回 1，其余返回 0，便于脚本或 CI 复用。

## 3. IDE 一键调试

### PyCharm（本机已配置共享运行配置）

`Run → Edit Configurations` 或右上角运行下拉框中可直接选择：

- **FastAPI 调试：断点调试（main.py）**：`--host 127.0.0.1 --port 8000 --debug`，正常打断点调试；
- **FastAPI 开发：热重载（改代码自动重启）**：额外带 `--reload`，改代码自动重启；
- **环境自检：模型 / MySQL / 端口 / 前端**：执行 `--doctor`。

断点建议打在 `api/routers/*.py`、`services/**`、`graph/**` 等业务代码上；调试 SSE 流式输出时，
断点暂停会导致前端等待，调试完记得取消断点再测流式。

### VS Code（本机已配置 `.vscode/`）

- 按 `F5` 选择 **FastAPI：断点调试（main.py）**；
- 选择 **pytest：调试当前测试文件** 调试单个测试；
- `Terminal → Run Task` 可一键执行“热重载启动”“环境自检”“全部 pytest”“ruff 检查”。

> `.idea/` 与 `.vscode/` 已写入 `.gitignore`，属于本地 IDE 配置，不会提交到 GitHub；
> 换电脑或重装 IDE 后，对应配置不会自动恢复，但命令行方式始终可用。

## 4. 常见故障速查

| 现象 | 优先排查 | 处理方式 |
| --- | --- | --- |
| 启动提示端口被占用 | `python main.py --doctor` 的“服务端口”项 | 关闭旧进程，或 `python main.py --port 8001` |
| 修改代码后页面没变化 | 终端是否开启 `--reload`、是否出现重载日志 | 用 `--reload` 启动；前端静态文件按 `Ctrl+F5` 强刷 |
| 修改 `.env` 不生效 | `.env` 只在进程启动时读取 | 手动停止并重启服务（`--reload` 不会监听 `.env`） |
| 模型报错 / 超时 / Key 无效 | `main.py --doctor` 的“大模型”项与终端堆栈 | 检查 Key、网络或 Ollama 模型；想快速离线调试设 `FORCE_MOCK=1` |
| 登录失败 / 会话保存异常 | doctor 的“MySQL”项、`/api/health` 的 `memory` 字段 | 确认 MySQL 已启动且 `.env` 口令正确，再重启服务自动建表 |
| 想直接试接口 | `http://127.0.0.1:8000/docs` | 先在 `/api/auth/login` 获取 Token，再点右上角 Authorize 填入 |
| 前端资源 404 / 页面空白 | doctor 的“前端文件”项 | 确认 `web/` 完整；强刷浏览器缓存 |
| 自检提示 Ollama 不可达或缺少模型 | doctor 的“大模型”项 | 启动 Ollama 桌面端或 `ollama serve`，执行 `ollama pull <模型名>` |

## 5. 相关命令

```powershell
# 全量测试
.venv\Scripts\python.exe -m pytest -q

# 静态检查
.venv\Scripts\ruff.exe check .

# 前端语法检查（需要本机安装 Node.js）
node --check web\api.js
node --check web\app.js
```