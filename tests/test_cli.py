from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from rescuemind.cli import main
from rescuemind.memory import MemoryStore
from rescuemind.tracing import verify_trace

_ENV_KEYS = (
    "RESCUEMIND_BRAIN",
    "RESCUEMIND_LLM_API_KEY",
    "RESCUEMIND_LLM_MODEL",
    "RESCUEMIND_LLM_BASE_URL",
    "RESCUEMIND_MEMORY_DB",
    "RESCUEMIND_MAX_DECISIONS",
    "RESCUEMIND_STALL_TICKS",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def run_and_parse(capsys, args: list[str]) -> tuple[int, Any, Any]:
    code = main(args)
    captured = capsys.readouterr()
    stripped = captured.out.strip()
    payload = json.loads(stripped) if stripped.startswith(("{", "[")) else {}
    return code, payload, captured


def test_run_cli_json_and_trace_verification(tmp_path: Path, capsys) -> None:
    memory = tmp_path / "memory.sqlite3"
    trace = tmp_path / "trace.jsonl"
    code, payload, captured = run_and_parse(
        capsys,
        [
            "run",
            "--scenario",
            "training_ground",
            "--brain",
            "heuristic",
            "--memory",
            str(memory),
            "--trace",
            str(trace),
            "--quiet",
            "--json",
        ],
    )
    assert code == 0
    assert payload["status"] == "completed"
    assert payload["rescued"] == 3 and payload["expected_victims"] == 3
    assert payload["brain_resolved"] == "heuristic"
    assert captured.err == ""
    assert verify_trace(trace).status == "completed"
    assert memory.exists()

    code, verification, _ = run_and_parse(capsys, ["verify-trace", str(trace), "--json"])
    assert code == 0
    assert verification["valid"] is True
    assert verification["status"] == "completed"
    assert verification["rescued"] == 3

    trace.write_text("{broken trace\n", encoding="utf-8")
    code = main(["verify-trace", str(trace)])
    captured = capsys.readouterr()
    assert code == 2
    assert "error:" in captured.err


def test_run_cli_human_summary_and_generated_scenario(tmp_path: Path, capsys) -> None:
    code = main(
        [
            "run",
            "--generate",
            "standard",
            "--seed",
            "1",
            "--brain",
            "heuristic",
            "--memory",
            str(tmp_path / "memory.sqlite3"),
            "--quiet",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "Mission " in captured.out and "completed" in captured.out
    assert "4/4 survivors rescued" in captured.out
    assert "Reason: all_survivors_rescued" in captured.out


def test_run_cli_without_llm_key_fails_helpfully(tmp_path: Path, capsys) -> None:
    code = main(
        [
            "run",
            "--brain",
            "llm",
            "--scenario",
            "training_ground",
            "--memory",
            str(tmp_path / "memory.sqlite3"),
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "RESCUEMIND_LLM_API_KEY" in captured.err
    assert "Traceback" not in captured.err


def test_scenarios_and_doctor_cli(tmp_path: Path, capsys) -> None:
    code, payload, _ = run_and_parse(capsys, ["scenarios", "--json"])
    assert code == 0 and isinstance(payload, list) and len(payload) == 4
    assert {item["name"] for item in payload} >= {"warehouse_fire", "night_blackout"}

    code, one, _ = run_and_parse(capsys, ["scenarios", "warehouse_fire", "--json"])
    assert code == 0 and one["name"] == "warehouse_fire" and len(one["victims"]) == 5

    code, doctor, _ = run_and_parse(capsys, ["doctor", "--json"])
    assert code == 0
    assert doctor["ok"] is True
    assert all(item["ok"] for item in doctor["checks"] if item["critical"])
    assert any(item["name"] == "llm" for item in doctor["checks"])

    code = main(["scenarios", "does_not_exist"])
    captured = capsys.readouterr()
    assert code == 2 and "unknown scenario" in captured.err


def test_benchmark_cli_small(tmp_path: Path, capsys) -> None:
    json_out = tmp_path / "report.json"
    markdown_out = tmp_path / "report.md"
    code, payload, _ = run_and_parse(
        capsys,
        [
            "benchmark",
            "--no-builtins",
            "--generated",
            "--seeds",
            "1",
            "--difficulty",
            "standard",
            "--policies",
            "heuristic",
            "greedy",
            "--json",
            "--json-out",
            str(json_out),
            "--markdown-out",
            str(markdown_out),
        ],
    )
    assert code == 0
    assert payload["method"]["case_count"] == 1
    assert set(payload["aggregates"]) == {"heuristic", "greedy"}
    assert payload["aggregates"]["heuristic"]["missions"] == 1
    assert payload["comparison"]["heuristic_minus_greedy"]["mean_rescue_rate"] == 0.0
    assert json.loads(json_out.read_text(encoding="utf-8"))["schema_version"] == 1
    markdown = markdown_out.read_text(encoding="utf-8")
    assert "# RescueMind benchmark report" in markdown
    assert "| heuristic |" in markdown and "| greedy |" in markdown


def test_cli_aborted_run_checkpoint_and_resume(tmp_path: Path, capsys) -> None:
    memory = tmp_path / "memory.sqlite3"
    first_trace = tmp_path / "part1.jsonl"
    second_trace = tmp_path / "part2.jsonl"
    code, first, _ = run_and_parse(
        capsys,
        [
            "run",
            "--scenario",
            "training_ground",
            "--brain",
            "heuristic",
            "--max-decisions",
            "2",
            "--memory",
            str(memory),
            "--trace",
            str(first_trace),
            "--json",
        ],
    )
    assert code == 2
    assert first["status"] == "aborted"
    assert first["finish_reason"] == "decision_budget_exhausted"
    mission_id = first["mission_id"]

    code, checkpoints, _ = run_and_parse(
        capsys, ["memory", "checkpoints", "--memory", str(memory), "--json"]
    )
    assert code == 0
    assert len(checkpoints) == 1 and checkpoints[0]["mission_id"] == mission_id

    code, resumed, _ = run_and_parse(
        capsys,
        [
            "resume",
            mission_id,
            "--memory",
            str(memory),
            "--trace",
            str(second_trace),
            "--json",
        ],
    )
    assert code == 0
    assert resumed["status"] == "completed"
    assert resumed["mission_id"] == mission_id
    assert resumed["rescued"] == 3
    assert resumed["decisions"] > 2
    assert verify_trace(second_trace).status == "completed"
    from rescuemind.tracing import read_trace

    assert read_trace(second_trace)[0]["type"] == "mission_resumed"

    code, checkpoints, _ = run_and_parse(
        capsys, ["memory", "checkpoints", "--memory", str(memory), "--json"]
    )
    assert code == 0 and checkpoints == []

    code = main(["resume", "missing-checkpoint", "--memory", str(memory)])
    captured = capsys.readouterr()
    assert code == 2 and "no resumable checkpoint" in captured.err


def test_cli_memory_stats_and_search(tmp_path: Path, capsys) -> None:
    memory_path = tmp_path / "memory.sqlite3"
    store = MemoryStore(memory_path)
    try:
        store.add_episode(
            mission_id="m1",
            kind="agent_note",
            text="The east corridor is blocked by fire.",
            tick=3,
        )
    finally:
        store.close()
    code, stats, _ = run_and_parse(
        capsys, ["memory", "stats", "--memory", str(memory_path), "--json"]
    )
    assert code == 0 and stats["episodes"] == 1
    code, hits, _ = run_and_parse(
        capsys,
        ["memory", "search", "corridor", "--limit", "3", "--memory", str(memory_path), "--json"],
    )
    assert code == 0 and hits and "east corridor" in hits[0]["text"]


def test_cli_resume_rejects_corrupt_checkpoint(tmp_path: Path, capsys) -> None:
    memory = tmp_path / "memory.sqlite3"
    store = MemoryStore(memory)
    try:
        store.save_checkpoint(
            mission_id="msn_bad",
            run_id="run_bad",
            state={"version": 1, "scenario_name": "unit_test"},
        )
    finally:
        store.close()
    code = main(["resume", "msn_bad", "--memory", str(memory)])
    captured = capsys.readouterr()
    assert code == 2
    assert "checkpoint" in captured.err
