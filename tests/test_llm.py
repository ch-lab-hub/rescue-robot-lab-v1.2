from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from conftest import make_scenario, victim

from rescuemind.belief import BeliefMap
from rescuemind.brains import BrainRouter, HeuristicBrain, LLMBrain
from rescuemind.config import Settings
from rescuemind.context import BrainContext
from rescuemind.errors import ConfigError, LLMError
from rescuemind.llm import LLMClient, LLMResponse, chat_completions_url
from rescuemind.models import (
    BrainKind,
    BrainResponse,
    TokenUsage,
    ToolCall,
)
from rescuemind.sim.world import GridWorld
from rescuemind.tools import ToolRegistry


def make_response(
    *,
    content: str | None = "",
    tool_calls: list[dict[str, Any]] | None = None,
    prompt: int = 10,
    completion: int = 5,
    total: int = 15,
) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return {
        "choices": [
            {
                "message": message,
                "finish_reason": "tool_calls" if tool_calls else "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": total,
        },
    }


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        body = json.loads(raw.decode("utf-8"))
        self.server.requests.append(
            {"path": self.path, "headers": dict(self.headers), "body": body}
        )
        if not self.server.queue:
            item = {"status": 500, "json": {"error": {"message": "no queued response"}}}
        else:
            item = self.server.queue.pop(0)
        status = int(item.get("status", 200))
        if "raw" in item:
            data = item["raw"].encode("utf-8")
        else:
            data = json.dumps(item.get("json", {})).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if "retry_after" in item:
            self.send_header("Retry-After", str(item["retry_after"]))
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def log_message(self, fmt: str, *args: Any) -> None:
        return


@pytest.fixture
def mock_llm():
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    server.queue = []  # type: ignore[attr-defined]
    server.requests = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def client_for(mock_llm, **overrides: Any) -> LLMClient:
    settings = Settings(
        memory_path=Path(":memory:"),
        brain=BrainKind.LLM,
        llm_base_url=f"http://127.0.0.1:{mock_llm.server_address[1]}/v1",
        llm_api_key="test-key-secret",
        llm_model="mock-model",
        llm_timeout_s=5.0,
        llm_max_retries=2,
    ).with_overrides(**overrides)
    return LLMClient(settings, sleep_fn=lambda _: None)


def test_chat_url_normalization() -> None:
    assert (
        chat_completions_url("https://api.openai.com/v1")
        == "https://api.openai.com/v1/chat/completions"
    )
    assert (
        chat_completions_url("https://api.deepseek.com")
        == "https://api.deepseek.com/v1/chat/completions"
    )
    assert (
        chat_completions_url("http://localhost:11434/v1/")
        == "http://localhost:11434/v1/chat/completions"
    )
    assert (
        chat_completions_url("https://example.test/chat/completions")
        == "https://example.test/chat/completions"
    )


def test_llm_client_sends_tools_and_parses_response(mock_llm) -> None:
    mock_llm.queue.append(
        {
            "json": make_response(
                content="I will scan the corridor.",
                tool_calls=[
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "navigate_to",
                            "arguments": '{"x": 2, "y": 0, "max_steps": 3}',
                        },
                    }
                ],
            )
        }
    )
    client = client_for(mock_llm)
    response = client.complete([{"role": "user", "content": "hello"}], ToolRegistry.specs())
    assert response.content == "I will scan the corridor."
    assert response.tool_calls == (
        {"id": "call_1", "name": "navigate_to", "arguments": {"x": 2, "y": 0, "max_steps": 3}},
    )
    assert response.usage.prompt_tokens == 10
    assert response.usage.total_tokens == 15
    assert response.usage.requests == 1 and response.usage.retries == 0
    request = mock_llm.requests[0]
    assert request["path"] == "/v1/chat/completions"
    assert request["headers"]["Authorization"] == "Bearer test-key-secret"
    assert request["body"]["model"] == "mock-model"
    assert request["body"]["tool_choice"] == "auto"
    assert request["body"]["tools"] == ToolRegistry.specs()
    assert request["body"]["messages"] == [{"role": "user", "content": "hello"}]


def test_llm_client_no_tools_path_for_reflection(mock_llm) -> None:
    mock_llm.queue.append({"json": make_response(content="lesson text", tool_calls=None)})
    response = client_for(mock_llm).complete([{"role": "user", "content": "review"}])
    assert response.content == "lesson text"
    assert response.tool_calls == ()
    body = mock_llm.requests[0]["body"]
    assert "tools" not in body and "tool_choice" not in body


def test_llm_client_retries_retryable_http_error(mock_llm) -> None:
    mock_llm.queue.append({"status": 503, "json": {"error": {"message": "overloaded"}}})
    mock_llm.queue.append({"json": make_response(content="recovered", tool_calls=[])})
    client = client_for(mock_llm, llm_max_retries=2)
    response = client.complete([{"role": "user", "content": "ping"}], [])
    assert response.content == "recovered"
    assert response.usage.retries == 1
    assert len(mock_llm.requests) == 2


def test_llm_client_does_not_retry_auth_error_and_redacts_key(mock_llm) -> None:
    mock_llm.queue.append(
        {
            "status": 401,
            "json": {"error": {"message": "invalid key test-key-secret supplied"}},
        }
    )
    with pytest.raises(LLMError) as error:
        client_for(mock_llm).complete([{"role": "user", "content": "ping"}], [])
    assert len(mock_llm.requests) == 1
    assert "test-key-secret" not in str(error.value)
    assert "[redacted]" in str(error.value)
    assert "HTTP 401" in str(error.value)


def test_llm_client_failures_are_explicit_errors(mock_llm) -> None:
    mock_llm.queue.append({"raw": "this is not json"})
    with pytest.raises(LLMError, match="invalid JSON"):
        client_for(mock_llm).complete([{"role": "user", "content": "ping"}], [])

    mock_llm.queue.append({"json": {"unexpected": True}})
    with pytest.raises(LLMError, match="no choices"):
        client_for(mock_llm).complete([{"role": "user", "content": "ping"}], [])

    mock_llm.queue.append(
        {
            "json": make_response(
                tool_calls=[
                    {
                        "id": "bad",
                        "type": "function",
                        "function": {"name": "move", "arguments": "{bad json"},
                    }
                ]
            )
        }
    )
    with pytest.raises(LLMError, match="invalid JSON arguments"):
        client_for(mock_llm).complete([{"role": "user", "content": "ping"}], [])


def test_llm_client_validates_configuration(mock_llm) -> None:
    with pytest.raises(ConfigError):
        LLMClient(Settings(llm_model="m"))
    with pytest.raises(ConfigError):
        LLMClient(Settings(llm_api_key="k", llm_model="m", llm_base_url="file:///etc/passwd"))
    mock_llm.queue.append({"json": make_response(tool_calls=None)})
    client = client_for(mock_llm)
    settings = client.settings
    assert settings.llm_base_url.endswith("/v1")
    assert "test-key-secret" not in str(settings.public_dict())


def test_llm_client_retry_budget_exhausted(mock_llm) -> None:
    for _ in range(2):
        mock_llm.queue.append({"status": 500, "json": {"error": {"message": "down"}}})
    with pytest.raises(LLMError, match="HTTP 500"):
        client_for(mock_llm, llm_max_retries=1).complete([{"role": "user", "content": "ping"}], [])
    assert len(mock_llm.requests) == 2


class FakeClient:
    def __init__(self, responses: list[LLMResponse | Exception]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[list[dict[str, Any]], Any]] = []

    def complete(self, messages: list[dict[str, Any]], tools: Any = None) -> LLMResponse:
        self.calls.append((messages, tools))
        if not self.responses:
            raise LLMError("script exhausted")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def fake_response(
    content: str = "",
    calls: list[tuple[str, dict[str, Any]]] | None = None,
    *,
    prompt: int = 12,
    completion: int = 4,
) -> LLMResponse:
    usage = TokenUsage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=prompt + completion,
        requests=1,
    )
    raw_calls = tuple(
        {"id": f"call_{index}", "name": name, "arguments": args}
        for index, (name, args) in enumerate(calls or [])
    )
    return LLMResponse(content=content, tool_calls=raw_calls, usage=usage, finish_reason="stop")


def context_for(scenario: Any | None = None, *, comms_up: bool = True) -> BrainContext:
    scenario = scenario or make_scenario(victims=(victim("V1", 2, 0),), sensor_radius=3)
    world = GridWorld(scenario)
    observation = world.observe()
    belief = BeliefMap(
        width=scenario.width,
        height=scenario.height,
        base=scenario.base,
        expected_victims=scenario.expected_victims,
        sensor_radius=scenario.sensor_radius,
        risk_limit=scenario.risk_limit,
    )
    belief.update(observation)
    return BrainContext(
        scenario=scenario,
        belief=belief,
        tick=world.tick,
        steps_left=world.steps_left,
        battery=world.battery,
        kits=world.kits,
        position=world.pos,
        current_risk=0,
        command_complete=False,
        comms_up=comms_up,
    )


def test_llm_brain_returns_typed_calls_and_usage() -> None:
    client = FakeClient(
        [
            fake_response(
                "Move toward V1.",
                [("navigate_to", {"x": 2, "y": 0, "max_steps": 2})],
            )
        ]
    )
    brain = LLMBrain(client)  # type: ignore[arg-type]
    response = brain.decide(context_for())
    assert response.text == "Move toward V1."
    assert len(response.calls) == 1
    assert response.calls[0].name == "navigate_to"
    assert response.calls[0].arguments == {"x": 2, "y": 0, "max_steps": 2}
    assert response.usage["requests"] == 1 and response.usage["total_tokens"] == 16
    messages, tools = client.calls[0]
    assert tools == ToolRegistry.specs()
    assert messages[0]["role"] == "system"
    assert "Current mission state" in messages[1]["content"]


def test_llm_brain_prompt_does_not_leak_hidden_state() -> None:
    scenario = make_scenario(
        width=12,
        height=12,
        sensor_radius=2,
        obstacles=((5, 5), (6, 5)),
        victims=(victim("V_HIDDEN", 10, 10, triage=5),),
    )
    client = FakeClient([fake_response("ok", [("update_plan", {"steps": ["search"]})])])
    LLMBrain(client).decide(context_for(scenario))  # type: ignore[arg-type]
    payload = client.calls[0][0][1]["content"]
    assert "V_HIDDEN" not in payload
    assert '"obstacles"' not in payload
    assert '"victims"' not in payload
    assert '"hazard_started"' not in payload
    assert "unknown" in payload


def test_llm_brain_parses_json_content_fallback() -> None:
    client = FakeClient(
        [
            fake_response(
                '```json\n{"tool": "update_plan", "arguments": {"steps": ["Look", "Rescue"]}}\n```'
            )
        ]
    )
    response = LLMBrain(client).decide(context_for())  # type: ignore[arg-type]
    assert response.calls[0].name == "update_plan"
    assert response.calls[0].arguments == {"steps": ["Look", "Rescue"]}
    assert len(client.calls) == 1


def test_llm_brain_nudges_once_for_tool_call() -> None:
    client = FakeClient(
        [
            fake_response("I am only thinking."),
            fake_response("Doing it.", [("update_plan", {"steps": ["Proceed"]})]),
        ]
    )
    response = LLMBrain(client).decide(context_for())  # type: ignore[arg-type]
    assert len(client.calls) == 2
    assert client.calls[1][0][-1]["role"] == "user"
    assert "did not call any tool" in client.calls[1][0][-1]["content"]
    assert response.usage["requests"] == 2
    assert response.calls[0].name == "update_plan"


def test_llm_brain_fails_when_no_actions_after_retry() -> None:
    client = FakeClient([fake_response("no action"), fake_response("still nothing")])
    with pytest.raises(LLMError, match="no usable tool calls"):
        LLMBrain(client).decide(context_for())  # type: ignore[arg-type]
    assert len(client.calls) == 2


def test_llm_brain_caps_parallel_calls() -> None:
    client = FakeClient(
        [
            fake_response(
                "",
                [("update_plan", {"steps": ["A"]})] * 5,
            )
        ]
    )
    response = LLMBrain(client, max_calls=2).decide(context_for())  # type: ignore[arg-type]
    assert len(response.calls) == 2


def test_router_requires_llm_configuration() -> None:
    scenario = make_scenario()
    with pytest.raises(ConfigError):
        BrainRouter(scenario, Settings(brain=BrainKind.LLM))


def test_router_falls_back_on_downlink_and_llm_error() -> None:
    scenario = make_scenario(victims=(victim("V1", 2, 0),), sensor_radius=3)
    settings = Settings(
        brain=BrainKind.LLM, llm_api_key="k", llm_model="m", llm_base_url="http://127.0.0.1:1/v1"
    )
    client = FakeClient([fake_response("should not be called")])
    router = BrainRouter(scenario, settings, client=client)
    routed = router.decide(context_for(scenario, comms_up=False))
    assert routed.brain_used == "heuristic"
    assert routed.fallback_reason == "uplink_down"
    assert client.calls == []
    assert routed.response.calls

    client2 = FakeClient([LLMError("provider exploded")])
    router2 = BrainRouter(scenario, settings, client=client2)
    routed2 = router2.decide(context_for(scenario))
    assert routed2.brain_used == "heuristic"
    assert routed2.fallback_reason is not None
    assert "provider exploded" in routed2.fallback_reason
    assert routed2.response.calls


def test_router_heuristic_has_no_llm_dependency() -> None:
    scenario = make_scenario(victims=(victim("V1", 2, 0),), sensor_radius=3)
    router = BrainRouter(scenario, Settings(brain=BrainKind.HEURISTIC), client=FakeClient([]))
    assert router.primary_name == "heuristic"
    assert isinstance(router._primary, HeuristicBrain)
    routed = router.decide(context_for(scenario))
    assert routed.brain_used == "heuristic"
    assert routed.fallback_reason is None
    assert routed.response.calls[0].name == "navigate_to"


def test_brain_response_type() -> None:
    call = ToolCall(call_id="", name="wait", arguments={})
    response = BrainResponse(text="t", calls=(call,), plan=("p",))
    assert response.calls[0].name == "wait"
