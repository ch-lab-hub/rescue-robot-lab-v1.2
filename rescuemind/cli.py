"""Command-line entry point for the RescueMind agent runtime."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from . import __version__
from .benchmark import BenchmarkCase, render_markdown, run_benchmark
from .config import Settings
from .errors import ConfigError, LLMError, RescueMindError, ScenarioError, ToolError, TraceError
from .kernel import MissionRunner
from .memory import MemoryStore
from .models import BrainKind, Scenario
from .scenarios import (
    BUILTIN_NAMES,
    DEFAULT_SCENARIO,
    generate_scenario,
    load_scenario,
    scenario_summaries,
)
from .tracing import verify_trace


class ConsoleObserver:
    """Print new mission events as the runner publishes snapshots."""

    def __init__(self, *, quiet: bool = False, stream: TextIO | None = None) -> None:
        self.quiet = quiet
        self.stream = stream or sys.stdout
        self.last_seq = 0

    def __call__(self, snapshot: dict[str, Any]) -> None:
        if self.quiet:
            return
        for event in snapshot.get("events", []):
            seq = int(event.get("seq", 0))
            if seq <= self.last_seq:
                continue
            self.last_seq = seq
            line = self._format(event)
            if line:
                print(line, file=self.stream, flush=True)

    @staticmethod
    def _format(event: dict[str, Any]) -> str:
        event_type = event.get("type")
        data = event.get("data") or {}
        tick = int(event.get("tick", 0))
        if event_type == "mission_started":
            return (
                f"[mission] {data.get('scenario')} | brain={data.get('brain')} | "
                f"reported_survivors={data.get('expected_victims')} | {data.get('title', '')}"
            )
        if event_type == "mission_resumed":
            return f"[mission] resumed {data.get('scenario')} at tick {tick} | brain={data.get('brain')}"
        if event_type == "brain_decision":
            fallback = (
                f" fallback={data.get('fallback_reason')}" if data.get("fallback_reason") else ""
            )
            return (
                f"[t{tick:03d} | d{int(data.get('decision', 0)):02d} | {data.get('brain')}{fallback}] "
                f"{data.get('thought', '')}"
            )
        if event_type == "safety_decision":
            return f"  [safety] {data.get('code')}: {data.get('reason')}"
        if event_type == "tool_result":
            status = "ok" if data.get("ok") else "failed"
            return f"  [{status}] {data.get('name')}: {data.get('message')}"
        if event_type == "tool_rejected":
            return f"  [rejected] {data.get('name')}: {data.get('message')}"
        if event_type == "world_event":
            kind = data.get("kind")
            info = data.get("data") or {}
            if kind == "hazard_started":
                return (
                    f"  [hazard] {info.get('type')} at ({info.get('x')},{info.get('y')}) "
                    f"radius={info.get('radius')} intensity={info.get('intensity')}"
                )
            if kind == "hazard_expanded":
                return f"  [hazard] {info.get('id')} expanded to radius {info.get('radius')}"
            if kind == "hazard_exposure":
                return f"  [ALERT] hazard exposure at tick {tick}: risk {info.get('risk')}"
            if kind == "victim_detected":
                return f"  [survivor] {info.get('victim_id')} detected at ({info.get('x')},{info.get('y')}) triage {info.get('triage')}"
            if kind == "victim_rescued":
                return f"  [rescued] {info.get('victim_id')} at ({info.get('x')},{info.get('y')})"
            if kind in {"comms_lost", "comms_outage_started"}:
                return f"  [uplink] degraded until tick {info.get('until_tick')}"
            if kind == "comms_restored":
                return "  [uplink] restored"
            if kind == "recharged":
                return f"  [charge] battery={info.get('battery')} kits={info.get('kits')}"
            return f"  [{kind}] {json.dumps(info, ensure_ascii=False, separators=(',', ':'))[:160]}"
        if event_type == "reflection":
            return f"[reflection] {data.get('text')}"
        if event_type == "mission_finished":
            metrics = data.get("metrics") or {}
            return (
                f"[finished] status={data.get('status')} reason={data.get('reason')} "
                f"rescued={metrics.get('rescued')}/{metrics.get('expected_victims')} "
                f"ticks={metrics.get('ticks')} decisions={metrics.get('decisions')} "
                f"exposures={metrics.get('hazard_exposures')} safety_denials={metrics.get('safety_denials')}"
            )
        if event_type in {"brain_error", "memory_error"}:
            return f"[error] {event_type}: {data.get('message')}"
        return ""


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rescuemind",
        description="RescueMind — safety-governed autonomous rescue robot agent runtime (simulation).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run one mission")
    run.add_argument(
        "--scenario", default=DEFAULT_SCENARIO, help="built-in name or scenario JSON path"
    )
    run.add_argument(
        "--generate",
        choices=["training", "standard", "hard"],
        help="generate a deterministic scenario instead of --scenario",
    )
    run.add_argument("--seed", type=int, default=None, help="seed for --generate (default 1)")
    _add_runtime_args(run)
    run.set_defaults(func=_cmd_run)

    resume = sub.add_parser("resume", help="resume a mission from its latest checkpoint")
    resume.add_argument("checkpoint", help="mission_id shown by 'rescuemind memory checkpoints'")
    _add_runtime_args(resume, include_reflect=True)
    resume.set_defaults(func=_cmd_resume)

    verify = sub.add_parser("verify-trace", help="strictly verify a JSONL mission trace")
    verify.add_argument("trace", help="path to trace JSONL")
    verify.add_argument("--json", action="store_true", help="print the verification result as JSON")
    verify.set_defaults(func=_cmd_verify_trace)

    scenarios = sub.add_parser("scenarios", help="list built-in scenarios or show one")
    scenarios.add_argument("name", nargs="?", help="built-in scenario name to print")
    scenarios.add_argument("--json", action="store_true", help="print JSON")
    scenarios.set_defaults(func=_cmd_scenarios)

    bench = sub.add_parser("benchmark", help="run deterministic policy ablations in simulation")
    bench.add_argument("--seeds", nargs="+", type=int, default=[1, 2, 3, 4, 5, 6, 7, 8])
    bench.add_argument(
        "--builtins",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="include the four handcrafted scenarios",
    )
    bench.add_argument(
        "--generated",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="include generated scenarios for --seeds",
    )
    bench.add_argument("--difficulty", choices=["training", "standard", "hard"], default="standard")
    bench.add_argument(
        "--policies",
        nargs="+",
        choices=["heuristic", "greedy"],
        default=["heuristic", "greedy"],
    )
    bench.add_argument("--max-decisions", type=int, default=None)
    bench.add_argument("--json-out", help="write JSON report to this path")
    bench.add_argument("--markdown-out", help="write Markdown report to this path")
    bench.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    bench.set_defaults(func=_cmd_benchmark)

    memory = sub.add_parser("memory", help="inspect durable memory and checkpoints")
    memory_sub = memory.add_subparsers(dest="memory_action", required=True)
    mem_stats = memory_sub.add_parser("stats", help="show memory counts")
    _add_memory_arg(mem_stats)
    mem_search = memory_sub.add_parser("search", help="search episodes and reflections")
    mem_search.add_argument("query")
    mem_search.add_argument("--limit", type=int, default=5)
    _add_memory_arg(mem_search)
    mem_cp = memory_sub.add_parser("checkpoints", help="list resumable checkpoints")
    _add_memory_arg(mem_cp)
    memory.set_defaults(func=_cmd_memory)

    doctor = sub.add_parser("doctor", help="check runtime, scenarios, memory and LLM configuration")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(func=_cmd_doctor)

    serve = sub.add_parser("serve", help="run the local Mission Control web dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument(
        "--open", action="store_true", help="open the dashboard in the default browser"
    )
    serve.add_argument("--auto-start", choices=BUILTIN_NAMES, default=None)
    serve.add_argument("--auto-brain", choices=["auto", "heuristic", "llm"], default="auto")
    serve.add_argument("--step-delay", type=float, default=0.25)
    serve.add_argument("--memory", help="path to the SQLite memory database")
    serve.add_argument("--model", help="LLM model override")
    serve.add_argument("--base-url", help="OpenAI-compatible base URL override")
    serve.set_defaults(func=_cmd_serve)
    return parser


def _add_memory_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--memory", help="path to the SQLite memory database")
    parser.add_argument("--json", action="store_true", help="print JSON")


def _add_runtime_args(parser: argparse.ArgumentParser, *, include_reflect: bool = True) -> None:
    parser.add_argument("--brain", choices=["auto", "heuristic", "llm"], default=None)
    parser.add_argument("--model", help="LLM model override")
    parser.add_argument("--base-url", help="OpenAI-compatible base URL override")
    parser.add_argument("--memory", help="path to the SQLite memory database")
    parser.add_argument("--trace", help="write a JSONL mission trace to this path")
    parser.add_argument("--max-decisions", type=int, default=None)
    parser.add_argument("--stall-ticks", type=int, default=None)
    parser.add_argument(
        "--step-delay", type=float, default=0.0, help="pause between decisions (seconds)"
    )
    parser.add_argument("--json", action="store_true", help="print only final metrics as JSON")
    parser.add_argument("--quiet", action="store_true", help="suppress live mission events")
    if include_reflect:
        parser.add_argument(
            "--reflect-with-llm",
            action=argparse.BooleanOptionalAction,
            default=None,
            help="use the configured LLM for after-action reflection (default from env/off)",
        )


def _settings_from_args(args: argparse.Namespace) -> Settings:
    settings = Settings.from_env()
    changes: dict[str, Any] = {}
    if getattr(args, "brain", None):
        changes["brain"] = BrainKind(args.brain)
    if getattr(args, "model", None):
        changes["llm_model"] = args.model
    if getattr(args, "base_url", None):
        changes["llm_base_url"] = args.base_url.rstrip("/")
    if getattr(args, "memory", None):
        changes["memory_path"] = Path(args.memory).expanduser()
    if getattr(args, "max_decisions", None) is not None:
        if not 1 <= args.max_decisions <= 1000:
            raise ConfigError("--max-decisions must be between 1 and 1000")
        changes["max_decisions"] = args.max_decisions
    if getattr(args, "stall_ticks", None) is not None:
        if not 5 <= args.stall_ticks <= 500:
            raise ConfigError("--stall-ticks must be between 5 and 500")
        changes["stall_ticks"] = args.stall_ticks
    if getattr(args, "reflect_with_llm", None) is not None:
        changes["reflect_with_llm"] = bool(args.reflect_with_llm)
    if getattr(args, "step_delay", 0.0) < 0:
        raise ConfigError("--step-delay must be >= 0")
    return settings.with_overrides(**changes) if changes else settings


def _run_args(args: argparse.Namespace) -> int:
    settings = _settings_from_args(args)
    if args.generate:
        seed = 1 if args.seed is None else args.seed
        scenario = generate_scenario(seed, difficulty=args.generate)
    else:
        scenario = load_scenario(args.scenario)
    memory = MemoryStore(settings.memory_path)
    runner: MissionRunner | None = None
    try:
        runner = MissionRunner(
            scenario=scenario,
            settings=settings,
            memory=memory,
            trace_path=args.trace,
            observer=ConsoleObserver(quiet=args.quiet or args.json),
            step_delay_s=args.step_delay,
        )
        metrics = runner.run()
    finally:
        if runner is not None:
            runner.close()
        memory.close()
    if args.json:
        print(json.dumps(metrics.to_dict(), ensure_ascii=False, indent=2))
    else:
        _print_summary(metrics.to_dict(), trace=args.trace)
    return 0 if metrics.status == "completed" else 2


def _cmd_run(args: argparse.Namespace) -> int:
    return _run_args(args)


def _cmd_resume(args: argparse.Namespace) -> int:
    settings = _settings_from_args(args)
    memory = MemoryStore(settings.memory_path)
    runner: MissionRunner | None = None
    try:
        checkpoint = memory.load_checkpoint(args.checkpoint)
        if checkpoint is None:
            raise RescueMindError(
                f"no resumable checkpoint for {args.checkpoint!r}; run 'rescuemind memory checkpoints'"
            )
        raw_scenario = checkpoint.state.get("scenario")
        if not isinstance(raw_scenario, dict):
            raise RescueMindError("checkpoint does not contain a scenario definition")
        scenario = Scenario.from_dict(raw_scenario)
        runner = MissionRunner(
            scenario=scenario,
            settings=settings,
            memory=memory,
            trace_path=args.trace,
            checkpoint=checkpoint,
            observer=ConsoleObserver(quiet=args.quiet or args.json),
            step_delay_s=args.step_delay,
        )
        metrics = runner.run()
    finally:
        if runner is not None:
            runner.close()
        memory.close()
    if args.json:
        print(json.dumps(metrics.to_dict(), ensure_ascii=False, indent=2))
    else:
        _print_summary(metrics.to_dict(), trace=args.trace)
    return 0 if metrics.status == "completed" else 2


def _cmd_verify_trace(args: argparse.Namespace) -> int:
    summary = verify_trace(args.trace)
    if args.json:
        print(json.dumps(summary.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(
            f"TRACE OK events={summary.events} status={summary.status} "
            f"rescued={summary.rescued}/{summary.expected} tool_calls={summary.tool_calls} "
            f"denied={summary.denied_calls}"
        )
    return 0


def _cmd_scenarios(args: argparse.Namespace) -> int:
    payload: Any
    if args.name:
        scenario = load_scenario(args.name)
        payload = scenario.to_dict()
    else:
        payload = scenario_summaries()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.name:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for item in payload:
            print(
                f"{item['name']:20} {item['difficulty']:8} {item['grid_size'][0]}x{item['grid_size'][1]} "
                f"survivors={item['expected_victims']} hazards={item['has_hazards']} — {item['title']}"
            )
    return 0


def _cmd_benchmark(args: argparse.Namespace) -> int:
    cases: list[BenchmarkCase] = []
    if args.builtins:
        for name in ("training_ground", "warehouse_fire", "subway_aftershock", "night_blackout"):
            cases.append(BenchmarkCase(id=name, scenario=load_scenario(name), kind="builtin"))
    if args.generated:
        for seed in args.seeds:
            scenario = generate_scenario(seed, difficulty=args.difficulty)
            cases.append(BenchmarkCase(id=scenario.name, scenario=scenario, kind="generated"))
    if not cases:
        raise RescueMindError("benchmark has no cases; enable --builtins or --generated")
    settings = Settings.from_env()
    if args.max_decisions is not None:
        if not 1 <= args.max_decisions <= 1000:
            raise ConfigError("--max-decisions must be between 1 and 1000")
        settings = settings.with_overrides(max_decisions=args.max_decisions)
    report = run_benchmark(
        cases,
        settings,
        policies=tuple(args.policies),
        max_decisions=args.max_decisions,
    )
    markdown = render_markdown(report)
    if args.json_out:
        path = Path(args.json_out).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.markdown_out:
        path = Path(args.markdown_out).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(markdown + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else markdown)
    return 0


def _cmd_memory(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    path = Path(args.memory).expanduser() if getattr(args, "memory", None) else settings.memory_path
    memory = MemoryStore(path)
    try:
        if args.memory_action == "stats":
            stats_payload = memory.stats()
            if args.json:
                print(json.dumps(stats_payload, ensure_ascii=False, indent=2))
            else:
                for key, value in stats_payload.items():
                    print(f"{key}: {value}")
        elif args.memory_action == "search":
            hits = [hit.to_dict() for hit in memory.search(args.query, limit=args.limit)]
            if args.json:
                print(json.dumps(hits, ensure_ascii=False, indent=2))
            else:
                for hit in hits:
                    print(f"[{hit['source']}] {hit['text']}")
                if not hits:
                    print("no matches")
        elif args.memory_action == "checkpoints":
            checkpoint_payload = memory.list_checkpoints()
            if args.json:
                print(json.dumps(checkpoint_payload, ensure_ascii=False, indent=2))
            else:
                for item in checkpoint_payload:
                    print(
                        f"{item['mission_id']}  scenario={item['scenario']}  tick={item['tick']}  "
                        f"decisions={item['decisions']}  updated={item['updated_at']}"
                    )
                if not checkpoint_payload:
                    print("no checkpoints")
    finally:
        memory.close()
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str, *, critical: bool = True) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail, "critical": critical})

    add("python", sys.version_info >= (3, 11), f"{sys.version.split()[0]} (need >=3.11)")
    add("sqlite", True, f"sqlite {__import__('sqlite3').sqlite_version}")
    try:
        scenarios = [load_scenario(name) for name in BUILTIN_NAMES]
        add("scenarios", True, f"{len(scenarios)} built-in scenarios validate")
    except Exception as exc:
        add("scenarios", False, str(exc))
    memory: MemoryStore | None = None
    try:
        memory = MemoryStore(":memory:")
        stats = memory.stats()
        add(
            "memory",
            True,
            f"SQLite schema v1 ready; FTS5={'yes' if stats['fts5'] else 'no (LIKE fallback)'}",
        )
    except Exception as exc:
        add("memory", False, str(exc))
    finally:
        if memory is not None:
            memory.close()
    try:
        settings = Settings.from_env()
        resolved = settings.resolved_brain()
        add(
            "llm",
            True,
            f"brain={settings.brain.value} resolved={resolved.value} "
            f"configured={settings.llm_configured} model={settings.llm_model or 'unset'}",
            critical=False,
        )
        add("memory_path", True, str(settings.memory_path), critical=False)
    except Exception as exc:
        add("config", False, str(exc))
    for root in ("rescuemind/scenarios", "rescuemind/webui"):
        path = Path(__file__).resolve().parent / root.removeprefix("rescuemind/")
        add(f"assets:{root.split('/')[-1]}", path.exists(), str(path))
    ok = all(item["ok"] for item in checks if item["critical"])
    payload = {"ok": ok, "rescuemind_version": __version__, "checks": checks}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for item in checks:
            marker = "OK " if item["ok"] else ("FAIL" if item["critical"] else "WARN")
            print(f"[{marker}] {item['name']}: {item['detail']}")
        print("doctor: PASS" if ok else "doctor: FAIL")
    return 0 if ok else 1


def _cmd_serve(args: argparse.Namespace) -> int:
    from .server import serve

    settings = Settings.from_env()
    changes: dict[str, Any] = {}
    if args.memory:
        changes["memory_path"] = Path(args.memory).expanduser()
    if args.model:
        changes["llm_model"] = args.model
    if args.base_url:
        changes["llm_base_url"] = args.base_url.rstrip("/")
    if changes:
        settings = settings.with_overrides(**changes)
    serve(
        host=args.host,
        port=args.port,
        settings=settings,
        auto_start=args.auto_start,
        auto_brain=BrainKind(args.auto_brain),
        step_delay_s=args.step_delay,
        open_browser=args.open,
    )
    return 0


def _print_summary(metrics: dict[str, Any], *, trace: str | None) -> None:
    print("")
    print(
        f"Mission {metrics['mission_id']} {metrics['status']}: "
        f"{metrics['rescued']}/{metrics['expected_victims']} survivors rescued, "
        f"priority_rate={metrics['priority_rescue_rate']:.3f}, ticks={metrics['ticks']}, "
        f"decisions={metrics['decisions']}, recharges={metrics['recharges']}, "
        f"hazard_exposures={metrics['hazard_exposures']}, safety_denials={metrics['safety_denials']}."
    )
    print(f"Reason: {metrics['finish_reason']} | Elapsed: {metrics['elapsed_ms']} ms")
    if trace:
        print(f"Trace: {trace}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        return int(args.func(args))
    except (
        ConfigError,
        ScenarioError,
        TraceError,
        RescueMindError,
        LLMError,
        ToolError,
        ValueError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
