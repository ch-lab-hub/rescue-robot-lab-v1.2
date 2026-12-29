from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from rescuemind.memory import MemoryStore


def test_memory_stats_search_and_sources(memory) -> None:
    initial = memory.stats()
    assert initial["missions"] == 0
    assert initial["episodes"] == 0
    assert initial["reflections"] == 0
    assert initial["checkpoints"] == 0
    assert initial["path"] == ":memory:"
    assert initial["fts5"] in {True, False}

    episode_id = memory.add_episode(
        mission_id="m1",
        run_id="r1",
        kind="agent_note",
        text="East corridor is blocked by fire and rubble.",
        tick=4,
        importance=0.8,
        tags=["route", "hazard"],
    )
    assert episode_id > 0
    reflection_id = memory.add_reflection(
        mission_id="m1",
        text="Recharge before the east corridor when the battery reserve is low.",
        tags=["battery", "recharge"],
        source="heuristic",
    )
    assert reflection_id > 0
    hits = memory.search("fire corridor")
    assert hits
    assert any(hit.source == "episode" and "East corridor" in hit.text for hit in hits)
    reflections = memory.search("battery recharge")
    assert any(hit.source == "reflection" for hit in reflections)
    assert all(hit.text and hit.created_at == "" for hit in hits)
    assert hits[0].to_dict()["score"] >= 0
    assert memory.search("") == []
    assert memory.search("' OR 1=1 --") == []
    assert memory.search("fire", limit=1) and len(memory.search("fire", limit=1)) == 1
    assert memory.search("fire", mission_id="other") == []  # filter currently unused but accepted
    assert memory.recent_reflections(limit=5)[0].startswith("Recharge")

    with pytest.raises(ValueError):
        memory.add_episode(mission_id="m1", kind="note", text="   ")
    with pytest.raises(ValueError):
        memory.add_reflection(mission_id="m1", text="")
    stats = memory.stats()
    assert stats["episodes"] == 1 and stats["reflections"] == 1


def test_memory_chinese_like_search(memory) -> None:
    memory.add_episode(
        mission_id="m1",
        kind="agent_note",
        text="东侧通道有火情，必须从南侧绕行。",
        tick=2,
    )
    hits = memory.search("东侧通道")
    assert hits and "火情" in hits[0].text


def test_memory_mission_lifecycle_and_listing(memory) -> None:
    memory.upsert_mission(
        mission_id="msn_1",
        run_id="run_a",
        scenario="warehouse_fire",
        brain="llm",
        goal="Rescue everyone.",
    )
    running = memory.list_missions()
    assert running[0]["mission_id"] == "msn_1"
    assert running[0]["status"] == "running"
    assert running[0]["rescued"] is None
    memory.finish_mission(
        mission_id="msn_1",
        status="completed",
        metrics={"rescued": 5, "expected_victims": 5, "ticks": 123, "priority_rescue_rate": 1.0},
        summary="all rescued",
    )
    finished = memory.list_missions(limit=1)[0]
    assert finished["status"] == "completed"
    assert finished["rescued"] == 5
    assert finished["ticks"] == 123
    assert finished["summary"] == "all rescued"
    original_created_at = finished["created_at"]
    assert memory.list_missions(limit=0)[0]["mission_id"] == "msn_1"
    memory.upsert_mission(
        mission_id="msn_1",
        run_id="run_b",
        scenario="warehouse_fire",
        brain="llm",
        goal="Rescue everyone.",
        status="running",
    )
    rows = memory.list_missions()
    assert len(rows) == 1 and rows[0]["status"] == "running"
    assert rows[0]["created_at"] == original_created_at


def test_checkpoint_lifecycle(memory) -> None:
    state = {"version": 1, "scenario_name": "unit", "decisions": 4, "world": {"tick": 9}}
    memory.save_checkpoint(mission_id="msn_1", run_id="run_a", state=state)
    checkpoint = memory.load_checkpoint("msn_1")
    assert checkpoint is not None
    assert checkpoint.mission_id == "msn_1" and checkpoint.run_id == "run_a"
    assert checkpoint.state == state
    listings = memory.list_checkpoints()
    assert listings[0]["mission_id"] == "msn_1"
    assert listings[0]["scenario"] == "unit"
    assert listings[0]["tick"] == 9
    memory.save_checkpoint(mission_id="msn_1", run_id="run_b", state={**state, "decisions": 5})
    updated = memory.load_checkpoint("msn_1")
    assert updated is not None and updated.state["decisions"] == 5
    memory.delete_checkpoint("msn_1")
    assert memory.load_checkpoint("msn_1") is None
    assert memory.list_checkpoints() == []
    assert memory.load_checkpoint("missing") is None
    assert memory.stats()["checkpoints"] == 0


def test_memory_persists_to_disk_and_handles_concurrency(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "memory.sqlite3"
    store = MemoryStore(path)
    try:
        store.add_episode(
            mission_id="m1", kind="note", text="persisted lesson about triage", tick=1
        )
        store.upsert_mission(
            mission_id="m1", run_id="r1", scenario="s", brain="heuristic", goal="g"
        )
        tasks = [
            (index, f"parallel lesson {index} about corridor {index % 3}") for index in range(40)
        ]

        def add(item: tuple[int, str]) -> int:
            index, text = item
            return store.add_episode(mission_id="m2", kind="note", text=text, tick=index)

        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(add, tasks))
        assert len(set(ids)) == 40
        assert store.stats()["episodes"] == 41
        assert store.search("parallel corridor", limit=10)
    finally:
        store.close()
    reopened = MemoryStore(path)
    try:
        hits = reopened.search("persisted triage")
        assert hits and "persisted lesson" in hits[0].text
        assert reopened.list_missions()[0]["mission_id"] == "m1"
        assert reopened.stats()["episodes"] == 41
        # Corrupt/unsupported checkpoint states are ignored rather than crashing the API.
        reopened._conn.execute("UPDATE checkpoints SET version=99 WHERE mission_id='missing'")
    finally:
        reopened.close()


def test_checkpoint_json_corruption_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "memory.sqlite3"
    store = MemoryStore(path)
    try:
        store.save_checkpoint(mission_id="m1", run_id="r1", state={"version": 1})
        store._conn.execute("UPDATE checkpoints SET state_json='not-json' WHERE mission_id='m1'")
        assert store.load_checkpoint("m1") is None
        store._conn.execute(
            "UPDATE checkpoints SET state_json=?, version=7 WHERE mission_id='m1'",
            (json.dumps({"version": 1}),),
        )
        assert store.load_checkpoint("m1") is None
        assert store.list_checkpoints() == []
    finally:
        store.close()
