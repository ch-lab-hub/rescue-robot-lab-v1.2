"""Local Mission Control dashboard and JSON API (standard library only)."""

from __future__ import annotations

import contextlib
import copy
import json
import re
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import __version__
from .config import Settings
from .control import ControlChannel
from .errors import ConfigError, RescueMindError, ScenarioError
from .kernel import MissionRunner
from .memory import MemoryStore
from .models import BrainKind, utc_now
from .scenarios import (
    BUILTIN_NAMES,
    generate_scenario,
    load_scenario,
    scenario_summaries,
)

_WEBUI_DIR = Path(__file__).resolve().parent / "webui"
_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml; charset=utf-8"),
}
_GENERATED_RE = re.compile(r"^generated_(training|standard|hard)_([0-9]{1,9})$")
_MAX_BODY = 65_536


class ServiceError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class MissionService:
    """Owns the single active mission thread and its shared memory store."""

    def __init__(self, settings: Settings, *, step_delay_s: float = 0.25) -> None:
        self.settings = settings
        self.memory = MemoryStore(settings.memory_path)
        self.step_delay_s = max(0.0, min(5.0, float(step_delay_s)))
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._runner: MissionRunner | None = None
        self._control: ControlChannel | None = None
        self._snapshot: dict[str, Any] | None = None
        self._last_error: str | None = None
        self._closed = False
        self._scenario_summaries = scenario_summaries()

    # ---------------------------------------------------------------- queries
    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "service": {
                    "running": self._thread is not None and self._thread.is_alive(),
                    "last_error": self._last_error,
                    "version": __version__,
                    "step_delay_s": self.step_delay_s,
                },
                "snapshot": copy.deepcopy(self._snapshot),
            }

    def config_payload(self) -> dict[str, Any]:
        with self._lock:
            try:
                config = self.settings.public_dict()
                config_error = None
            except ConfigError as exc:
                config = {
                    "brain": self.settings.brain.value,
                    "resolved_brain": "heuristic",
                    "llm_configured": self.settings.llm_configured,
                    "llm_model": self.settings.llm_model,
                    "llm_base_url": self.settings.llm_base_url,
                    "memory_path": str(self.settings.memory_path),
                    "reflect_with_llm": self.settings.reflect_with_llm,
                }
                config_error = str(exc)
            return {
                "scenarios": copy.deepcopy(self._scenario_summaries),
                "config": config,
                "config_error": config_error,
                "step_delay_s": self.step_delay_s,
                "max_decisions": self.settings.max_decisions,
            }

    def list_missions(self, limit: int = 20) -> dict[str, Any]:
        return {"missions": self.memory.list_missions(limit=limit)}

    # ---------------------------------------------------------------- actions
    def start_mission(self, payload: dict[str, Any]) -> dict[str, Any]:
        scenario_name = payload.get("scenario", "training_ground")
        brain_value = payload.get("brain", "auto")
        if not isinstance(scenario_name, str) or not scenario_name:
            raise ServiceError(400, "invalid_scenario", "scenario must be a non-empty string")
        if not isinstance(brain_value, str):
            raise ServiceError(400, "invalid_brain", "brain must be auto, heuristic or llm")
        try:
            brain = BrainKind(brain_value)
        except ValueError as exc:
            raise ServiceError(
                400, "invalid_brain", "brain must be auto, heuristic or llm"
            ) from exc
        max_decisions = payload.get("max_decisions")
        if max_decisions is not None and (
            isinstance(max_decisions, bool)
            or not isinstance(max_decisions, int)
            or not 1 <= max_decisions <= 1000
        ):
            raise ServiceError(
                400, "invalid_max_decisions", "max_decisions must be between 1 and 1000"
            )
        try:
            scenario = self._load_scenario(scenario_name)
        except ScenarioError as exc:
            raise ServiceError(400, "scenario_error", str(exc)) from exc
        try:
            settings = self.settings.with_overrides(
                brain=brain,
                max_decisions=max_decisions or self.settings.max_decisions,
            )
            settings.resolved_brain()
        except ConfigError as exc:
            raise ServiceError(400, "llm_not_configured", str(exc)) from exc
        with self._lock:
            if self._closed:
                raise ServiceError(503, "service_closed", "service is shutting down")
            if self._thread is not None and self._thread.is_alive():
                raise ServiceError(
                    409, "mission_running", "a mission is already running; wait or stop it first"
                )
            control = ControlChannel()
            self._last_error = None
            try:
                runner = MissionRunner(
                    scenario=scenario,
                    settings=settings,
                    memory=self.memory,
                    control=control,
                    observer=self._on_snapshot,
                    step_delay_s=self.step_delay_s,
                )
            except (RescueMindError, ValueError) as exc:
                raise ServiceError(400, "start_failed", str(exc)) from exc
            thread = threading.Thread(
                target=self._run_job,
                args=(runner,),
                name=f"mission-{runner.mission_id}",
                daemon=True,
            )
            self._runner = runner
            self._control = control
            self._thread = thread
            self._snapshot = runner.snapshot()
            thread.start()
            return {
                "service": {
                    "running": True,
                    "last_error": None,
                    "version": __version__,
                    "step_delay_s": self.step_delay_s,
                },
                "snapshot": copy.deepcopy(self._snapshot),
            }

    def control(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = payload.get("action")
        if action not in {"pause", "resume", "estop"}:
            raise ServiceError(400, "invalid_action", "action must be pause, resume or estop")
        with self._lock:
            if self._thread is None or self._control is None or not self._thread.is_alive():
                raise ServiceError(
                    409, "no_active_mission", "there is no running mission to control"
                )
            if action == "pause":
                accepted = self._control.pause("dashboard_operator")
                if not accepted:
                    raise ServiceError(
                        409,
                        "control_latched",
                        "cannot pause after an emergency stop or stop request",
                    )
            elif action == "resume":
                accepted = self._control.resume()
                if not accepted:
                    raise ServiceError(
                        409,
                        "control_latched",
                        "cannot resume after an emergency stop or stop request",
                    )
            else:
                self._control.emergency_stop("operator_estop")
            control_state = self._control.snapshot()
            if self._snapshot is not None:
                self._snapshot = {**self._snapshot, "control": control_state}
            return {"accepted": True, "action": action, "control": control_state}

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            thread = self._thread
            control = self._control
        if control is not None:
            control.request_stop("server_shutdown")
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)
        self.memory.close()

    # -------------------------------------------------------------- internals
    def _load_scenario(self, name: str) -> Any:
        if name in BUILTIN_NAMES:
            return load_scenario(name)
        match = _GENERATED_RE.fullmatch(name)
        if match:
            return generate_scenario(int(match.group(2)), difficulty=match.group(1))
        raise ScenarioError(
            f"unknown scenario {name!r}; use a built-in name or generated_<difficulty>_<seed>"
        )

    def _on_snapshot(self, snapshot: dict[str, Any]) -> None:
        with self._lock:
            self._snapshot = snapshot

    def _run_job(self, runner: MissionRunner) -> None:
        try:
            runner.run()
        except (
            BaseException
        ) as exc:  # keep the HTTP service alive; state is finalized by the runner
            with self._lock:
                self._last_error = f"{type(exc).__name__}: {exc}"
        finally:
            with contextlib.suppress(Exception):
                runner.close()


class MissionHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    service: MissionService
    allowed_hosts: set[str] | None


class MissionHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "RescueMind"
    sys_version = ""
    server: MissionHTTPServer

    def log_message(self, fmt: str, *args: Any) -> None:
        path = getattr(self, "path", "")
        if path.startswith("/api/health"):
            return
        sys.stderr.write(f"[dashboard] {self.address_string()} {fmt % args}\n")

    # ------------------------------------------------------------------ verbs
    def do_GET(self) -> None:
        try:
            path = urlsplit(self.path).path
            if path in _ASSETS:
                self._serve_asset(path)
                return
            if path == "/api/health":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "service": "rescuemind",
                        "version": __version__,
                        "time": utc_now(),
                    },
                )
                return
            if path == "/api/config":
                self._send_json(200, self.server.service.config_payload())
                return
            if path == "/api/state":
                self._send_json(200, self.server.service.get_state())
                return
            if path == "/api/missions":
                self._send_json(200, self.server.service.list_missions(limit=self._query_limit()))
                return
            if path.startswith("/api/"):
                self._send_error_json(404, "not_found", "API endpoint not found")
                return
            self._send_error_json(404, "not_found", "resource not found")
        except ServiceError as exc:
            self._send_error_json(exc.status, exc.code, exc.message)
        except Exception:
            traceback.print_exc(file=sys.stderr)
            self._send_error_json(500, "internal_error", "internal server error")

    def do_POST(self) -> None:
        try:
            path = urlsplit(self.path).path
            if path not in {"/api/missions/start", "/api/control"}:
                self._send_error_json(404, "not_found", "API endpoint not found")
                return
            content_type = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if content_type != "application/json":
                self._send_error_json(
                    415, "unsupported_media_type", "Content-Type must be application/json"
                )
                return
            payload = self._read_json_body()
            if path == "/api/missions/start":
                result = self.server.service.start_mission(payload)
                self._send_json(202, result)
            else:
                result = self.server.service.control(payload)
                self._send_json(202, result)
        except ServiceError as exc:
            self._send_error_json(exc.status, exc.code, exc.message)
        except Exception:
            traceback.print_exc(file=sys.stderr)
            self._send_error_json(500, "internal_error", "internal server error")

    def do_PUT(self) -> None:
        self._method_not_allowed()

    def do_DELETE(self) -> None:
        self._method_not_allowed()

    def do_PATCH(self) -> None:
        self._method_not_allowed()

    def _method_not_allowed(self) -> None:
        self.send_response(405)
        self.send_header("Allow", "GET, POST")
        self._security_headers()
        body = json.dumps(
            {"error": {"code": "method_not_allowed", "message": "method not allowed"}}
        ).encode("utf-8")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---------------------------------------------------------------- helpers
    def _host_is_allowed(self) -> bool:
        allowed = self.server.allowed_hosts
        if allowed is None:
            return True
        raw_host = self.headers.get("Host", "").strip().lower()
        if raw_host.startswith("["):
            host = raw_host.split("]", 1)[0] + "]"
        else:
            host = raw_host.split(":", 1)[0]
        return host in allowed

    def _query_limit(self) -> int:
        try:
            from urllib.parse import parse_qs

            values = parse_qs(urlsplit(self.path).query).get("limit", ["20"])
            limit = int(values[0])
            return max(1, min(100, limit))
        except (TypeError, ValueError):
            return 20

    def _serve_asset(self, path: str) -> None:
        filename, content_type = _ASSETS[path]
        file_path = _WEBUI_DIR / filename
        try:
            body = file_path.read_bytes()
        except FileNotFoundError:
            self._send_error_json(404, "asset_missing", "dashboard asset is missing")
            return
        self._send_bytes(200, body, content_type, cache_control="no-cache")

    def _read_json_body(self) -> dict[str, Any]:
        header = self.headers.get("Content-Length")
        if header is None:
            raise ServiceError(411, "length_required", "Content-Length is required")
        try:
            length = int(header)
        except ValueError as exc:
            raise ServiceError(
                400, "invalid_content_length", "Content-Length must be an integer"
            ) from exc
        if length < 0 or length > _MAX_BODY:
            raise ServiceError(
                413, "payload_too_large", f"request body must be at most {_MAX_BODY} bytes"
            )
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ServiceError(
                400, "invalid_json", "request body must be valid UTF-8 JSON"
            ) from exc
        if not isinstance(payload, dict):
            raise ServiceError(400, "invalid_json", "request body must be a JSON object")
        return payload

    def _security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
            "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        )
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        cache_control: str = "no-store",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        self._send_bytes(
            status,
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            "application/json; charset=utf-8",
            cache_control="no-store",
        )

    def _send_error_json(self, status: int, code: str, message: str) -> None:
        self._send_json(status, {"error": {"code": code, "message": message}})

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        if not self._host_is_allowed():
            self._send_error_json(
                403, "host_not_allowed", "Host header is not allowed for this dashboard"
            )
            self.close_connection = True
            return False
        return True


def create_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8080,
    settings: Settings,
    step_delay_s: float = 0.25,
    service: MissionService | None = None,
) -> tuple[MissionHTTPServer, MissionService]:
    """Create (but do not start) a dashboard server; useful for tests."""

    service = service or MissionService(settings, step_delay_s=step_delay_s)
    server = MissionHTTPServer((host, port), MissionHandler)
    server.service = service
    if host in {"127.0.0.1", "localhost", "::1"}:
        server.allowed_hosts = {"127.0.0.1", "localhost", "[::1]"}
    else:
        server.allowed_hosts = None
    return server, service


def serve(
    *,
    host: str = "127.0.0.1",
    port: int = 8080,
    settings: Settings,
    auto_start: str | None = None,
    auto_brain: BrainKind = BrainKind.AUTO,
    step_delay_s: float = 0.25,
    open_browser: bool = False,
) -> None:
    if not 0 <= port <= 65535:
        raise ConfigError("port must be between 0 and 65535")
    server, service = create_server(
        host=host, port=port, settings=settings, step_delay_s=step_delay_s
    )
    actual_port = int(server.server_address[1])
    display_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host  # noqa: S104 - explicit opt-in
    url = f"http://{display_host}:{actual_port}/"
    print(f"RescueMind Mission Control: {url}", flush=True)
    print(f"API health: {url}api/health", flush=True)
    if host not in {"127.0.0.1", "localhost", "::1"}:
        print(
            "WARNING: dashboard is bound beyond loopback. It has no authentication; "
            "put it behind an authenticated reverse proxy before exposing it.",
            file=sys.stderr,
            flush=True,
        )
    if auto_start:
        try:
            service.start_mission({"scenario": auto_start, "brain": auto_brain.value})
        except ServiceError as exc:
            print(f"auto-start failed: {exc.message}", file=sys.stderr, flush=True)
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("\nStopping RescueMind dashboard...", file=sys.stderr, flush=True)
    finally:
        service.shutdown()
        server.server_close()
