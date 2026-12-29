"""Runtime settings loaded from explicit values and environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlparse

from .errors import ConfigError
from .models import BrainKind

DEFAULT_MEMORY_PATH = "~/.rescuemind/memory.sqlite3"
DEFAULT_LLM_BASE_URL = "https://api.openai.com/v1"

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ConfigError(f"{name} must be a boolean value, got {raw!r}")


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if not minimum <= value <= maximum:
        raise ConfigError(f"{name} must be between {minimum} and {maximum}, got {value}")
    return value


@dataclass(frozen=True)
class Settings:
    """Immutable settings snapshot shared by the CLI, server and agent kernel."""

    memory_path: Path = Path(DEFAULT_MEMORY_PATH)
    brain: BrainKind = BrainKind.AUTO
    llm_base_url: str = DEFAULT_LLM_BASE_URL
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_timeout_s: float = 60.0
    llm_max_retries: int = 2
    llm_temperature: float = 0.1
    max_decisions: int = 80
    stall_ticks: int = 50
    reflect_with_llm: bool = False
    trace_reasoning: bool = True
    log_observations: bool = False

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key and self.llm_model)

    def resolved_brain(self) -> BrainKind:
        """Resolve ``auto`` without pretending an LLM is available."""

        if self.brain is BrainKind.AUTO:
            return BrainKind.LLM if self.llm_configured else BrainKind.HEURISTIC
        if self.brain is BrainKind.LLM and not self.llm_configured:
            raise ConfigError(
                "LLM brain requested but RESCUEMIND_LLM_API_KEY and "
                "RESCUEMIND_LLM_MODEL are not both set. Use --brain heuristic "
                "for the offline policy, or configure an OpenAI-compatible provider."
            )
        return self.brain

    def public_dict(self) -> dict[str, object]:
        """Return a dashboard-safe view; the API key is never included."""

        return {
            "brain": self.brain.value,
            "resolved_brain": self.resolved_brain().value,
            "llm_configured": self.llm_configured,
            "llm_model": self.llm_model,
            "llm_base_url": self.llm_base_url,
            "memory_path": str(self.memory_path),
            "reflect_with_llm": self.reflect_with_llm,
        }

    def with_overrides(self, **changes: object) -> Settings:
        return replace(self, **changes)  # type: ignore[arg-type]

    @classmethod
    def from_env(cls) -> Settings:
        raw_brain = os.environ.get("RESCUEMIND_BRAIN", "auto").strip().lower()
        try:
            brain = BrainKind(raw_brain)
        except ValueError as exc:
            raise ConfigError(
                f"RESCUEMIND_BRAIN must be one of {[b.value for b in BrainKind]}, got {raw_brain!r}"
            ) from exc

        api_key = os.environ.get("RESCUEMIND_LLM_API_KEY") or None
        model = os.environ.get("RESCUEMIND_LLM_MODEL") or None
        base_url = os.environ.get("RESCUEMIND_LLM_BASE_URL", DEFAULT_LLM_BASE_URL).rstrip("/")
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ConfigError(
                f"RESCUEMIND_LLM_BASE_URL must be an http(s) URL with a host, got {base_url!r}"
            )

        try:
            timeout = float(os.environ.get("RESCUEMIND_LLM_TIMEOUT", "60"))
            temperature = float(os.environ.get("RESCUEMIND_LLM_TEMPERATURE", "0.1"))
        except ValueError as exc:
            raise ConfigError("LLM timeout and temperature must be numeric") from exc
        if not 1.0 <= timeout <= 600.0:
            raise ConfigError("RESCUEMIND_LLM_TIMEOUT must be between 1 and 600 seconds")
        if not 0.0 <= temperature <= 2.0:
            raise ConfigError("RESCUEMIND_LLM_TEMPERATURE must be between 0 and 2")

        memory_path = Path(os.environ.get("RESCUEMIND_MEMORY_DB", DEFAULT_MEMORY_PATH)).expanduser()
        return cls(
            memory_path=memory_path,
            brain=brain,
            llm_base_url=base_url,
            llm_api_key=api_key,
            llm_model=model,
            llm_timeout_s=timeout,
            llm_max_retries=_env_int("RESCUEMIND_LLM_MAX_RETRIES", 2, 0, 5),
            llm_temperature=temperature,
            max_decisions=_env_int("RESCUEMIND_MAX_DECISIONS", 80, 1, 1000),
            stall_ticks=_env_int("RESCUEMIND_STALL_TICKS", 50, 5, 500),
            reflect_with_llm=_env_bool("RESCUEMIND_REFLECT_WITH_LLM", False),
            trace_reasoning=_env_bool("RESCUEMIND_TRACE_REASONING", True),
            log_observations=_env_bool("RESCUEMIND_LOG_OBSERVATIONS", False),
        )
