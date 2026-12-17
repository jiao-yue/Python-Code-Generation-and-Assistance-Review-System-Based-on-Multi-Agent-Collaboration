"""本地 Ollama 接入的单元测试：不访问真实模型，只验证配置与调用分流。"""

from config import settings
from services.chat.chat_llm import ChatLLMService


def test_ollama_endpoint_does_not_require_api_key(monkeypatch) -> None:
    """Ollama 本机接口没有 Key 也应保持在线，而不是退回 Mock。"""
    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")
    monkeypatch.setattr(settings, "OLLAMA_API_KEY", "")
    monkeypatch.setattr(settings, "OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setattr(settings, "OLLAMA_MODEL", "qwen3.5:4b")

    api_key, base_url, model = settings.get_llm_endpoint()
    assert api_key == ""
    assert base_url == "http://127.0.0.1:11434"
    assert model == "qwen3.5:4b"

    service = ChatLLMService()
    assert service.local is True
    assert service.offline is False
    assert service._client is None  # 本地模型不创建 OpenAI 客户端


def test_local_chat_json_and_text_dispatch_to_ollama(monkeypatch) -> None:
    """JSON 与纯文本请求都应走本地分支，并复用同一套重试逻辑。"""
    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")
    monkeypatch.setattr(settings, "OLLAMA_API_KEY", "")
    monkeypatch.setattr(settings, "OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setattr(settings, "OLLAMA_MODEL", "qwen3.5:4b")

    service = ChatLLMService()
    calls: list[bool] = []

    def fake_ollama(system: str, user: str, json_mode: bool) -> str:
        calls.append(json_mode)
        return '{"ok": true}' if json_mode else 'print("hi")'

    monkeypatch.setattr(service, "_ollama_chat", fake_ollama)

    assert service._chat_json("system", "user") == {"ok": True}
    assert service._chat_text("system", "user") == 'print("hi")'
    assert calls == [True, False]


def test_missing_cloud_key_falls_back_to_local_ollama(monkeypatch) -> None:
    """未配置云端 Key 时自动改用本地 Ollama，而不是退回 Mock。"""
    monkeypatch.setattr(settings, "LLM_PROVIDER", "deepseek")
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "")
    monkeypatch.setattr(settings, "DOUBAO_API_KEY", "")
    monkeypatch.setattr(settings, "FORCE_MOCK", False)
    monkeypatch.setattr(settings, "OLLAMA_API_KEY", "")
    monkeypatch.setattr(settings, "OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setattr(settings, "OLLAMA_MODEL", "qwen3.5:4b")

    assert settings.resolve_llm_provider() == (
        "ollama",
        "",
        "http://127.0.0.1:11434",
        "qwen3.5:4b",
    )
    assert settings.get_llm_endpoint() == ("", "http://127.0.0.1:11434", "qwen3.5:4b")

    service = ChatLLMService()
    assert service.provider == "ollama"
    assert service.local is True
    assert service.offline is False
    assert service.auto_fallback is True
    assert service._client is None


def test_blank_key_or_broken_provider_falls_back_to_ollama(monkeypatch) -> None:
    """空白 Key、豆包缺 Key、未知 provider 都按“无可用云端配置”回退 Ollama。"""
    monkeypatch.setattr(settings, "FORCE_MOCK", False)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "   ")
    monkeypatch.setattr(settings, "OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setattr(settings, "OLLAMA_MODEL", "qwen3.5:4b")

    assert settings.resolve_llm_provider()[0] == "ollama"

    # 即使存在 DeepSeek Key，只要当前选择的是缺 Key 的豆包，也不能偷偷换用其它云端。
    monkeypatch.setattr(settings, "LLM_PROVIDER", "doubao")
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "sk-configured")
    monkeypatch.setattr(settings, "DOUBAO_API_KEY", "")
    assert settings.resolve_llm_provider()[0] == "ollama"

    monkeypatch.setattr(settings, "LLM_PROVIDER", "unknown-provider")
    monkeypatch.setattr(settings, "DOUBAO_API_KEY", "doubao-configured")
    assert settings.resolve_llm_provider()[0] == "ollama"


def test_explicit_mock_modes_stay_offline(monkeypatch) -> None:
    """显式 FORCE_MOCK 或 LLM_PROVIDER=mock 仍优先于 Ollama 回退。"""
    monkeypatch.setattr(settings, "LLM_PROVIDER", "deepseek")
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "sk-configured")
    monkeypatch.setattr(settings, "FORCE_MOCK", True)
    assert settings.resolve_llm_provider()[0] == "mock"
    assert ChatLLMService().offline is True

    monkeypatch.setattr(settings, "FORCE_MOCK", False)
    monkeypatch.setattr(settings, "LLM_PROVIDER", "mock")
    assert settings.resolve_llm_provider()[0] == "mock"
    assert ChatLLMService().offline is True


def test_health_reports_ollama_fallback_mode(monkeypatch) -> None:
    """/api/health 在云端 Key 缺失时应报告 provider=ollama、mode=local。"""
    from types import SimpleNamespace

    from api.routers import system as routes

    monkeypatch.setattr(settings, "LLM_PROVIDER", "deepseek")
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "")
    monkeypatch.setattr(settings, "FORCE_MOCK", False)
    monkeypatch.setattr(settings, "OLLAMA_MODEL", "qwen3.5:4b")
    monkeypatch.setattr(routes, "chat_memory", SimpleNamespace(available=True))
    monkeypatch.setattr(routes.rag_retriever, "ensure_index", lambda: True)
    monkeypatch.setattr(routes.rag_retriever, "stats", lambda: {"chunks": 1})

    payload = routes.health()
    assert payload["status"] == "ok"
    assert payload["provider"] == "ollama"
    assert payload["configured_provider"] == "deepseek"
    assert payload["fallback_to_ollama"] is True
    assert payload["model"] == "qwen3.5:4b"
    assert payload["mode"] == "local"