from __future__ import annotations

import http.client
import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from rescuemind.config import Settings
from rescuemind.models import BrainKind
from rescuemind.server import (
    MissionHTTPServer,
    MissionService,
    ServiceError,
    create_server,
)


@dataclass
class Dashboard:
    server: MissionHTTPServer
    service: MissionService
    base_url: str
    port: int


@pytest.fixture
def dashboard(tmp_path: Path):
    settings = Settings(
        memory_path=tmp_path / "dashboard-memory.sqlite3",
        brain=BrainKind.AUTO,
        max_decisions=100,
        llm_api_key=None,
        llm_model=None,
    )
    server, service = create_server(host="127.0.0.1", port=0, settings=settings, step_delay_s=0.0)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )
    thread.start()
    port = int(server.server_address[1])
    handle = Dashboard(server, service, f"http://127.0.0.1:{port}", port)
    try:
        yield handle
    finally:
        handle.service.shutdown()
        handle.server.shutdown()
        handle.server.server_close()
        thread.join(timeout=3)


def request(
    dash: Dashboard,
    path: str,
    *,
    method: str = "GET",
    payload: Any | None = None,
    headers: dict[str, str] | None = None,
    content_type: str | None = "application/json",
) -> tuple[int, Any, Any]:
    body: bytes | None = None
    request_headers = dict(headers or {})
    if payload is not None:
        if isinstance(payload, bytes):
            body = payload
        elif isinstance(payload, str):
            body = payload.encode("utf-8")
        else:
            body = json.dumps(payload).encode("utf-8")
        if content_type is not None:
            request_headers.setdefault("Content-Type", content_type)
    req = urllib.request.Request(  # noqa: S310 - test server is local
        dash.base_url + path, data=body, headers=request_headers, method=method
    )
    try:
        response = urllib.request.urlopen(req, timeout=5)  # noqa: S310 - test server is local
        raw = response.read()
        status = response.status
        resp_headers = response.headers
        response.close()
    except urllib.error.HTTPError as exc:
        status = exc.code
        resp_headers = exc.headers
        raw = exc.read()
        exc.close()
    text = raw.decode("utf-8", "replace")
    if "application/json" in (resp_headers.get("Content-Type") or ""):
        return status, json.loads(text), resp_headers
    return status, text, resp_headers


def poll(
    dash: Dashboard,
    predicate: Callable[[dict[str, Any]], bool],
    *,
    timeout: float = 15.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        status, payload, _ = request(dash, "/api/state")
        assert status == 200
        last = payload
        if predicate(payload):
            return payload
        time.sleep(0.03)
    raise AssertionError(f"condition was not reached; last state={json.dumps(last)[:500]}")


def test_health_assets_config_and_security_headers(dashboard: Dashboard) -> None:
    status, payload, headers = request(dashboard, "/api/health")
    assert status == 200 and payload["ok"] is True and payload["version"] == "1.2.0"
    assert "default-src 'self'" in headers.get("Content-Security-Policy")
    assert headers.get("X-Content-Type-Options") == "nosniff"
    assert headers.get("X-Frame-Options") == "DENY"
    assert headers.get("Referrer-Policy") == "no-referrer"
    assert headers.get("Cache-Control") == "no-store"
    assert headers.get("Access-Control-Allow-Origin") is None
    assert "RescueMind" in (headers.get("Server") or "")
    assert headers.get("Permissions-Policy") == "camera=(), microphone=(), geolocation=()"

    for path, marker, content_type in [
        ("/", "RescueMind", "text/html"),
        ("/app.js", "function", "text/javascript"),
        ("/styles.css", "--signal", "text/css"),
        ("/favicon.svg", "<svg", "image/svg+xml"),
    ]:
        status, body, headers = request(dashboard, path)
        assert status == 200
        assert marker in body
        assert content_type in headers.get("Content-Type", "")
        assert "default-src 'self'" in headers.get("Content-Security-Policy")
    status, body, _ = request(dashboard, "/")
    assert 'id="start-btn"' in body and 'src="/app.js"' in body
    assert "<script>" not in body and "onclick=" not in body

    status, config, _ = request(dashboard, "/api/config")
    assert status == 200
    assert len(config["scenarios"]) == 4
    assert config["config"]["llm_configured"] is False
    assert "llm_api_key" not in config["config"]
    assert config["config_error"] is None
    status, state, _ = request(dashboard, "/api/state")
    assert status == 200
    assert state["service"]["running"] is False and state["snapshot"] is None


def test_static_path_traversal_and_host_header_are_blocked(dashboard: Dashboard) -> None:
    connection = http.client.HTTPConnection("127.0.0.1", dashboard.port, timeout=5)
    try:
        connection.request("GET", "/../server.py")
        response = connection.getresponse()
        body = response.read().decode("utf-8", "replace")
        assert response.status == 404
        assert "class MissionService" not in body
        connection.close()

        connection = http.client.HTTPConnection("127.0.0.1", dashboard.port, timeout=5)
        connection.request("GET", "/api/health", headers={"Host": "evil.example"})
        response = connection.getresponse()
        body = json.loads(response.read().decode("utf-8"))
        assert response.status == 403
        assert body["error"]["code"] == "host_not_allowed"
        connection.close()

        connection = http.client.HTTPConnection("127.0.0.1", dashboard.port, timeout=5)
        connection.request("PUT", "/api/state")
        response = connection.getresponse()
        response.read()
        assert response.status == 405
        assert response.getheader("Allow") == "GET, POST"
        connection.close()
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("payload", "content_type", "expected_status", "expected_code"),
    [
        ("{}", "text/plain", 415, "unsupported_media_type"),
        ("{broken json", "application/json", 400, "invalid_json"),
        ("[]", "application/json", 400, "invalid_json"),
        ({"scenario": "unknown_scenario"}, "application/json", 400, "scenario_error"),
        (
            {"scenario": "training_ground", "brain": "banana"},
            "application/json",
            400,
            "invalid_brain",
        ),
        (
            {"scenario": "training_ground", "brain": "heuristic", "max_decisions": 0},
            "application/json",
            400,
            "invalid_max_decisions",
        ),
        (
            {"scenario": "training_ground", "brain": "llm"},
            "application/json",
            400,
            "llm_not_configured",
        ),
    ],
)
def test_start_validation_errors(
    dashboard: Dashboard,
    payload: Any,
    content_type: str,
    expected_status: int,
    expected_code: str,
) -> None:
    body = payload
    status, response, _ = request(
        dashboard,
        "/api/missions/start",
        method="POST",
        payload=body,
        content_type=content_type,
    )
    assert status == expected_status
    assert response["error"]["code"] == expected_code
    assert dashboard.service.is_running() is False


def test_unknown_api_endpoint_and_post_body_limit(dashboard: Dashboard) -> None:
    status, payload, _ = request(dashboard, "/api/nope")
    assert status == 404 and payload["error"]["code"] == "not_found"
    status, payload, _ = request(
        dashboard, "/api/missions/start", method="POST", payload={"x": "y" * 70_000}
    )
    assert status == 413 and payload["error"]["code"] == "payload_too_large"


def test_start_mission_history_and_double_start_conflict(dashboard: Dashboard) -> None:
    dashboard.service.step_delay_s = 0.03
    status, started, _ = request(
        dashboard,
        "/api/missions/start",
        method="POST",
        payload={"scenario": "training_ground", "brain": "heuristic"},
    )
    assert status == 202
    assert started["service"]["running"] is True
    snapshot = started["snapshot"]
    mission_id = snapshot["mission_id"]
    assert snapshot["scenario"]["name"] == "training_ground"
    assert snapshot["brain"]["resolved"] == "heuristic"
    assert snapshot["belief"]["terrain"] and len(snapshot["belief"]["terrain"]) == 12
    assert "world" in snapshot and "events" in snapshot

    status, conflict, _ = request(
        dashboard,
        "/api/missions/start",
        method="POST",
        payload={"scenario": "training_ground", "brain": "heuristic"},
    )
    assert status == 409 and conflict["error"]["code"] == "mission_running"

    final = poll(
        dashboard,
        lambda state: (
            state["snapshot"] is not None
            and state["snapshot"]["status"] == "completed"
            and state["service"]["running"] is False
        ),
    )
    result = final["snapshot"]
    assert final["service"]["last_error"] is None
    assert result["status"] == "completed"
    assert result["world"]["rescued"] == 3 and result["world"]["expected_victims"] == 3
    assert result["metrics"]["finish_reason"] == "all_survivors_rescued"
    assert result["reflection"].startswith("Completed")
    assert result["events"][-1]["type"] == "mission_finished"
    assert result["brain"]["last_used"] == "heuristic"

    status, history, _ = request(dashboard, "/api/missions?limit=5")
    assert status == 200
    missions = history["missions"]
    assert missions[0]["mission_id"] == mission_id
    assert missions[0]["status"] == "completed" and missions[0]["rescued"] == 3
    assert missions[0]["expected_victims"] == 3
    status, history, _ = request(dashboard, "/api/missions?limit=not-a-number")
    assert status == 200 and history["missions"]


def test_pause_resume_estop_and_lifecycle_via_api(dashboard: Dashboard) -> None:
    dashboard.service.step_delay_s = 0.025
    status, _started, _ = request(
        dashboard,
        "/api/missions/start",
        method="POST",
        payload={"scenario": "night_blackout", "brain": "heuristic"},
    )
    assert status == 202
    moving = poll(
        dashboard,
        lambda state: state["snapshot"] is not None and state["snapshot"]["tick"] > 0,
    )
    assert moving["service"]["running"] is True

    status, accepted, _ = request(
        dashboard, "/api/control", method="POST", payload={"action": "pause"}
    )
    assert status == 202 and accepted["accepted"] is True
    assert accepted["control"]["paused"] is True
    paused = poll(
        dashboard,
        lambda state: (
            state["snapshot"] is not None and state["snapshot"]["control"]["paused"] is True
        ),
    )
    tick_a = paused["snapshot"]["tick"]
    time.sleep(0.25)
    still = poll(dashboard, lambda _state: True)
    assert still["snapshot"]["tick"] == tick_a
    assert still["snapshot"]["status"] == "running"

    status, accepted, _ = request(
        dashboard, "/api/control", method="POST", payload={"action": "pause"}
    )
    assert status == 202  # pausing again is idempotent at the channel level
    status, accepted, _ = request(
        dashboard, "/api/control", method="POST", payload={"action": "resume"}
    )
    assert status == 202 and accepted["control"]["paused"] is False
    resumed = poll(
        dashboard,
        lambda state: (
            state["snapshot"] is not None
            and state["snapshot"]["control"]["paused"] is False
            and state["snapshot"]["tick"] > tick_a
        ),
    )
    assert resumed["snapshot"]["status"] == "running"

    status, accepted, _ = request(
        dashboard, "/api/control", method="POST", payload={"action": "estop"}
    )
    assert status == 202 and accepted["control"]["estop_latched"] is True
    final = poll(
        dashboard,
        lambda state: (
            state["service"]["running"] is False and state["snapshot"]["status"] == "aborted"
        ),
    )
    assert final["snapshot"]["world"]["finish_reason"] == "operator_estop"
    assert final["snapshot"]["control"]["estop_latched"] is True

    status, rejected, _ = request(
        dashboard, "/api/control", method="POST", payload={"action": "resume"}
    )
    assert status == 409 and rejected["error"]["code"] == "no_active_mission"
    status, rejected, _ = request(
        dashboard, "/api/control", method="POST", payload={"action": "self_destruct"}
    )
    assert status == 400 and rejected["error"]["code"] == "invalid_action"
    status, started_again, _ = request(
        dashboard,
        "/api/missions/start",
        method="POST",
        payload={"scenario": "training_ground", "brain": "heuristic", "max_decisions": 1},
    )
    assert status == 202
    poll(
        dashboard,
        lambda state: (
            state["snapshot"] is not None
            and state["snapshot"]["mission_id"] == started_again["snapshot"]["mission_id"]
            and state["snapshot"]["status"] == "aborted"
            and state["service"]["running"] is False
        ),
    )


def test_service_reports_missing_llm_configuration(tmp_path: Path) -> None:
    settings = Settings(
        memory_path=tmp_path / "missing-llm.sqlite3", brain=BrainKind.LLM, max_decisions=10
    )
    service = MissionService(settings, step_delay_s=0.0)
    try:
        config = service.config_payload()
        assert config["config_error"]
        assert config["config"]["llm_configured"] is False
        with pytest.raises(ServiceError) as error:
            service.start_mission({"scenario": "training_ground", "brain": "llm"})
        assert error.value.status == 400 and error.value.code == "llm_not_configured"
        with pytest.raises(ServiceError) as error:
            service.start_mission({"scenario": "not-a-scenario", "brain": "heuristic"})
        assert error.value.status == 400 and error.value.code == "scenario_error"
    finally:
        service.shutdown()


def test_generated_scenario_name_is_supported(dashboard: Dashboard) -> None:
    dashboard.service.step_delay_s = 0.0
    status, payload, _ = request(
        dashboard,
        "/api/missions/start",
        method="POST",
        payload={"scenario": "generated_standard_1", "brain": "heuristic"},
    )
    assert status == 202
    assert payload["snapshot"]["scenario"]["name"] == "generated_standard_1"
    final = poll(
        dashboard,
        lambda state: (
            state["snapshot"] is not None
            and state["snapshot"]["mission_id"] == payload["snapshot"]["mission_id"]
            and state["service"]["running"] is False
        ),
    )
    assert final["snapshot"]["status"] == "completed"
