from __future__ import annotations

from pathlib import Path

import pytest

from rescuemind.config import Settings
from rescuemind.errors import ConfigError
from rescuemind.models import BrainKind

_ENV_KEYS = (
    "RESCUEMIND_BRAIN",
    "RESCUEMIND_LLM_API_KEY",
    "RESCUEMIND_LLM_MODEL",
    "RESCUEMIND_LLM_BASE_URL",
    "RESCUEMIND_LLM_TIMEOUT",
    "RESCUEMIND_LLM_TEMPERATURE",
    "RESCUEMIND_LLM_MAX_RETRIES",
    "RESCUEMIND_MAX_DECISIONS",
    "RESCUEMIND_STALL_TICKS",
    "RESCUEMIND_REFLECT_WITH_LLM",
    "RESCUEMIND_TRACE_REASONING",
    "RESCUEMIND_LOG_OBSERVATIONS",
    "RESCUEMIND_MEMORY_DB",
)


@pytest.fixture(autouse=True)
def clear_env(monkeypatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_defaults_and_resolution() -> None:
    settings = Settings.from_env()
    assert settings.brain is BrainKind.AUTO
    assert settings.resolved_brain() is BrainKind.HEURISTIC
    assert settings.llm_configured is False
    assert settings.llm_base_url == "https://api.openai.com/v1"
    assert settings.llm_timeout_s == 60.0
    assert settings.max_decisions == 80
    assert settings.memory_path == Path("~/.rescuemind/memory.sqlite3").expanduser()
    public = settings.public_dict()
    assert public["llm_configured"] is False
    assert "llm_api_key" not in public
    assert public["resolved_brain"] == "heuristic"


def test_env_overrides(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("RESCUEMIND_BRAIN", "llm")
    monkeypatch.setenv("RESCUEMIND_LLM_API_KEY", "sk-secret-value")
    monkeypatch.setenv("RESCUEMIND_LLM_MODEL", "model-x")
    monkeypatch.setenv("RESCUEMIND_LLM_BASE_URL", "http://127.0.0.1:9999/v1/")
    monkeypatch.setenv("RESCUEMIND_LLM_TIMEOUT", "12.5")
    monkeypatch.setenv("RESCUEMIND_LLM_TEMPERATURE", "0.4")
    monkeypatch.setenv("RESCUEMIND_LLM_MAX_RETRIES", "4")
    monkeypatch.setenv("RESCUEMIND_MAX_DECISIONS", "33")
    monkeypatch.setenv("RESCUEMIND_STALL_TICKS", "17")
    monkeypatch.setenv("RESCUEMIND_REFLECT_WITH_LLM", "yes")
    monkeypatch.setenv("RESCUEMIND_TRACE_REASONING", "off")
    monkeypatch.setenv("RESCUEMIND_MEMORY_DB", str(tmp_path / "memory.sqlite3"))
    settings = Settings.from_env()
    assert settings.brain is BrainKind.LLM
    assert settings.resolved_brain() is BrainKind.LLM
    assert settings.llm_configured is True
    assert settings.llm_base_url == "http://127.0.0.1:9999/v1"
    assert settings.llm_timeout_s == 12.5 and settings.llm_temperature == 0.4
    assert settings.llm_max_retries == 4
    assert settings.max_decisions == 33 and settings.stall_ticks == 17
    assert settings.reflect_with_llm is True and settings.trace_reasoning is False
    assert settings.memory_path == tmp_path / "memory.sqlite3"
    public = settings.public_dict()
    assert "sk-secret-value" not in str(public)
    assert public["llm_model"] == "model-x"
    assert public["resolved_brain"] == "llm"
    assert settings.with_overrides(max_decisions=9).max_decisions == 9
    assert settings.max_decisions == 33


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("RESCUEMIND_BRAIN", "banana"),
        ("RESCUEMIND_LLM_BASE_URL", "ftp://example.com/v1"),
        ("RESCUEMIND_LLM_BASE_URL", "not-a-url"),
        ("RESCUEMIND_LLM_TIMEOUT", "0"),
        ("RESCUEMIND_LLM_TIMEOUT", "601"),
        ("RESCUEMIND_LLM_TIMEOUT", "abc"),
        ("RESCUEMIND_LLM_TEMPERATURE", "3"),
        ("RESCUEMIND_LLM_MAX_RETRIES", "9"),
        ("RESCUEMIND_MAX_DECISIONS", "0"),
        ("RESCUEMIND_STALL_TICKS", "2"),
        ("RESCUEMIND_REFLECT_WITH_LLM", "maybe"),
    ],
)
def test_invalid_env_values(monkeypatch, name: str, value: str) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError):
        Settings.from_env()


def test_llm_brain_requires_key_and_model() -> None:
    with pytest.raises(ConfigError) as error:
        Settings(brain=BrainKind.LLM).resolved_brain()
    assert "RESCUEMIND_LLM_API_KEY" in str(error.value)
    with pytest.raises(ConfigError):
        Settings(brain=BrainKind.LLM, llm_api_key="k").resolved_brain()
    with pytest.raises(ConfigError):
        Settings(brain=BrainKind.LLM, llm_model="m").resolved_brain()
    assert (
        Settings(brain=BrainKind.LLM, llm_api_key="k", llm_model="m").resolved_brain()
        is BrainKind.LLM
    )
    auto = Settings(llm_api_key="k", llm_model="m")
    assert auto.resolved_brain() is BrainKind.LLM
    assert auto.public_dict()["llm_configured"] is True
