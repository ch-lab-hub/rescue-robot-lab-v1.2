"""Domain-specific exceptions with stable, actionable messages."""

from __future__ import annotations


class RescueMindError(Exception):
    """Base class for all expected RescueMind failures."""


class ConfigError(RescueMindError):
    """Invalid or incomplete runtime configuration."""


class ScenarioError(RescueMindError):
    """A scenario definition is malformed or unsatisfiable."""


class ToolError(RescueMindError):
    """A tool failed in a way that should be returned to the agent."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class SafetyViolation(RescueMindError):
    """The safety governor rejected an action."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


class LLMError(RescueMindError):
    """The language-model provider failed after retries."""


class TraceError(RescueMindError):
    """A trace file failed structural or semantic verification."""
