"""Durable SQLite memory: episodes, reflections, search and checkpoints."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import utc_now

SCHEMA_VERSION = 1
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_MAX_TEXT = 4000


@dataclass(frozen=True)
class MemoryHit:
    source: str
    text: str
    score: float
    mission_id: str | None
    tags: tuple[str, ...]
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "text": self.text,
            "score": round(self.score, 4),
            "mission_id": self.mission_id,
            "tags": list(self.tags),
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class Checkpoint:
    mission_id: str
    run_id: str
    updated_at: str
    state: dict[str, Any]


class MemoryStore:
    """SQLite-backed memory safe to share between a mission thread and the API."""

    def __init__(self, path: str | Path) -> None:
        raw = str(path)
        if raw != ":memory:":
            resolved = Path(raw).expanduser()
            resolved.parent.mkdir(parents=True, exist_ok=True)
            raw = str(resolved)
        self.path = raw
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            raw, timeout=10.0, check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        self._fts = False
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA busy_timeout = 10000")
            if raw != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL")
                self._conn.execute("PRAGMA synchronous = NORMAL")
            self._migrate()

    # ------------------------------------------------------------- lifecycle
    def _migrate(self) -> None:
        version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"memory database schema {version} is newer than supported {SCHEMA_VERSION}"
            )
        if version == 0:
            self._conn.executescript(
                """
                BEGIN;
                CREATE TABLE IF NOT EXISTS missions (
                    mission_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    scenario TEXT NOT NULL,
                    brain TEXT NOT NULL,
                    status TEXT NOT NULL,
                    goal TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    finished_at TEXT,
                    metrics_json TEXT,
                    summary TEXT
                );
                CREATE TABLE IF NOT EXISTS episodes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mission_id TEXT NOT NULL,
                    run_id TEXT,
                    kind TEXT NOT NULL,
                    tick INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    importance REAL NOT NULL,
                    tags_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_episodes_mission ON episodes(mission_id);
                CREATE TABLE IF NOT EXISTS reflections (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mission_id TEXT NOT NULL,
                    text TEXT NOT NULL,
                    tags_json TEXT NOT NULL,
                    source TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_reflections_mission ON reflections(mission_id);
                CREATE TABLE IF NOT EXISTS search_docs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    source_id INTEGER NOT NULL,
                    mission_id TEXT,
                    text TEXT NOT NULL,
                    tags TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS checkpoints (
                    mission_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    state_json TEXT NOT NULL
                );
                COMMIT;
                """
            )
            self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        try:
            self._conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS search_fts "
                "USING fts5(text, tags, content='search_docs', content_rowid='id')"
            )
            self._conn.executescript(
                """
                CREATE TRIGGER IF NOT EXISTS search_docs_ai AFTER INSERT ON search_docs BEGIN
                    INSERT INTO search_fts(rowid, text, tags)
                    VALUES (new.id, new.text, new.tags);
                END;
                CREATE TRIGGER IF NOT EXISTS search_docs_ad AFTER DELETE ON search_docs BEGIN
                    INSERT INTO search_fts(search_fts, rowid, text, tags)
                    VALUES ('delete', old.id, old.text, old.tags);
                END;
                """
            )
            self._fts = True
        except sqlite3.OperationalError:
            # SQLite builds without FTS5 still get deterministic LIKE search.
            self._fts = False

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> MemoryStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # --------------------------------------------------------------- missions
    def upsert_mission(
        self,
        *,
        mission_id: str,
        run_id: str,
        scenario: str,
        brain: str,
        goal: str,
        status: str = "running",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO missions
                    (mission_id, run_id, scenario, brain, status, goal, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mission_id) DO UPDATE SET
                    run_id=excluded.run_id, scenario=excluded.scenario,
                    brain=excluded.brain, status=excluded.status,
                    goal=excluded.goal
                """,
                (mission_id, run_id, scenario, brain, status, goal[:500], utc_now()),
            )

    def finish_mission(
        self,
        *,
        mission_id: str,
        status: str,
        metrics: dict[str, Any],
        summary: str,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE missions
                   SET status=?, metrics_json=?, summary=?, finished_at=?
                 WHERE mission_id=?
                """,
                (
                    status,
                    json.dumps(metrics, ensure_ascii=False, sort_keys=True),
                    summary[:1000],
                    utc_now(),
                    mission_id,
                ),
            )

    # ---------------------------------------------------------------- memory
    def add_episode(
        self,
        *,
        mission_id: str,
        kind: str,
        text: str,
        tick: int = 0,
        importance: float = 0.5,
        tags: list[str] | tuple[str, ...] = (),
        run_id: str | None = None,
    ) -> int:
        clean_text = " ".join(str(text).split())[:_MAX_TEXT]
        if not clean_text:
            raise ValueError("episode text must not be empty")
        clean_tags = [str(tag).strip()[:40] for tag in tags if str(tag).strip()][:12]
        bounded_importance = max(0.0, min(1.0, float(importance)))
        now = utc_now()
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                cursor = self._conn.execute(
                    """
                    INSERT INTO episodes
                        (mission_id, run_id, kind, tick, text, importance, tags_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        mission_id,
                        run_id,
                        kind[:32],
                        int(tick),
                        clean_text,
                        bounded_importance,
                        json.dumps(clean_tags, ensure_ascii=False),
                        now,
                    ),
                )
                episode_id = int(cursor.lastrowid or 0)
                self._add_search_doc("episode", episode_id, mission_id, clean_text, clean_tags)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        return episode_id

    def add_reflection(
        self,
        *,
        mission_id: str,
        text: str,
        tags: list[str] | tuple[str, ...] = (),
        source: str = "heuristic",
    ) -> int:
        clean_text = " ".join(str(text).split())[:_MAX_TEXT]
        if not clean_text:
            raise ValueError("reflection text must not be empty")
        clean_tags = [str(tag).strip()[:40] for tag in tags if str(tag).strip()][:12]
        now = utc_now()
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                cursor = self._conn.execute(
                    """
                    INSERT INTO reflections (mission_id, text, tags_json, source, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        mission_id,
                        clean_text,
                        json.dumps(clean_tags, ensure_ascii=False),
                        source[:32],
                        now,
                    ),
                )
                reflection_id = int(cursor.lastrowid or 0)
                self._add_search_doc(
                    "reflection", reflection_id, mission_id, clean_text, clean_tags
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        return reflection_id

    def _add_search_doc(
        self,
        source: str,
        source_id: int,
        mission_id: str | None,
        text: str,
        tags: list[str],
    ) -> None:
        self._conn.execute(
            "INSERT INTO search_docs (source, source_id, mission_id, text, tags) VALUES (?, ?, ?, ?, ?)",
            (source, source_id, mission_id, text, " ".join(tags)),
        )

    def search(
        self,
        query: str,
        *,
        limit: int = 5,
        mission_id: str | None = None,
    ) -> list[MemoryHit]:
        clean = " ".join(str(query).split())
        if not clean:
            return []
        bounded = max(1, min(20, int(limit)))
        tokens = _TOKEN_RE.findall(clean.lower())[:12]
        hits: list[MemoryHit] = []
        with self._lock:
            if self._fts and tokens:
                match = " OR ".join(f'"{token}"' for token in tokens)
                try:
                    mission_clause = " AND d.mission_id = ?" if mission_id is not None else ""
                    params: tuple[Any, ...] = (
                        (match, mission_id, bounded) if mission_id is not None else (match, bounded)
                    )
                    rows = self._conn.execute(
                        f"""
                        SELECT d.source, d.text, d.mission_id, d.tags, d.id,
                               bm25(search_fts) AS rank
                          FROM search_fts f
                          JOIN search_docs d ON d.id = f.rowid
                         WHERE search_fts MATCH ?
                               {mission_clause}
                         ORDER BY rank, d.id DESC
                         LIMIT ?
                        """,
                        params,
                    ).fetchall()
                    hits = [self._row_to_hit(row, -float(row["rank"])) for row in rows]
                except sqlite3.OperationalError:
                    hits = []
            if not hits:
                pattern = f"%{clean[:200]}%"
                like_clause = " AND mission_id = ?" if mission_id is not None else ""
                like_params: tuple[Any, ...] = (
                    (pattern, mission_id, bounded) if mission_id is not None else (pattern, bounded)
                )
                rows = self._conn.execute(
                    f"""
                    SELECT source, text, mission_id, tags, id
                      FROM search_docs
                     WHERE text LIKE ? COLLATE NOCASE
                           {like_clause}
                     ORDER BY id DESC LIMIT ?
                    """,
                    like_params,
                ).fetchall()
                hits = [self._row_to_hit(row, 1.0) for row in rows]
        return hits[:bounded]

    def _row_to_hit(self, row: sqlite3.Row, score: float) -> MemoryHit:
        try:
            tags = tuple(json.loads(row["tags"])) if row["tags"] else ()
        except json.JSONDecodeError:
            tags = tuple(str(row["tags"]).split())
        return MemoryHit(
            source=str(row["source"]),
            text=str(row["text"]),
            score=float(score),
            mission_id=row["mission_id"],
            tags=tags,
            created_at="",
        )

    def recent_reflections(self, limit: int = 5) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT text FROM reflections ORDER BY id DESC LIMIT ?",
                (max(1, min(50, int(limit))),),
            ).fetchall()
        return [str(row["text"]) for row in rows]

    def list_missions(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT mission_id, scenario, brain, status, created_at, finished_at,
                       metrics_json, summary
                  FROM missions
                 ORDER BY created_at DESC, rowid DESC
                 LIMIT ?
                """,
                (max(1, min(100, int(limit))),),
            ).fetchall()
        missions: list[dict[str, Any]] = []
        for row in rows:
            metrics: dict[str, Any] = {}
            if row["metrics_json"]:
                try:
                    parsed = json.loads(row["metrics_json"])
                    if isinstance(parsed, dict):
                        metrics = parsed
                except json.JSONDecodeError:
                    metrics = {}
            missions.append(
                {
                    "mission_id": row["mission_id"],
                    "scenario": row["scenario"],
                    "brain": row["brain"],
                    "status": row["status"],
                    "created_at": row["created_at"],
                    "finished_at": row["finished_at"],
                    "summary": row["summary"] or "",
                    "rescued": metrics.get("rescued"),
                    "expected_victims": metrics.get("expected_victims"),
                    "ticks": metrics.get("ticks"),
                    "priority_rescue_rate": metrics.get("priority_rescue_rate"),
                }
            )
        return missions

    # ------------------------------------------------------------ checkpoints
    def save_checkpoint(self, *, mission_id: str, run_id: str, state: dict[str, Any]) -> None:
        payload = json.dumps(state, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO checkpoints (mission_id, run_id, updated_at, version, state_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(mission_id) DO UPDATE SET
                    run_id=excluded.run_id, updated_at=excluded.updated_at,
                    version=excluded.version, state_json=excluded.state_json
                """,
                (mission_id, run_id, utc_now(), 1, payload),
            )

    def load_checkpoint(self, mission_id: str) -> Checkpoint | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM checkpoints WHERE mission_id=?", (mission_id,)
            ).fetchone()
        if row is None:
            return None
        try:
            state = json.loads(row["state_json"])
        except json.JSONDecodeError:
            return None
        if int(row["version"]) != 1 or not isinstance(state, dict):
            return None
        return Checkpoint(
            mission_id=str(row["mission_id"]),
            run_id=str(row["run_id"]),
            updated_at=str(row["updated_at"]),
            state=state,
        )

    def delete_checkpoint(self, mission_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM checkpoints WHERE mission_id=?", (mission_id,))

    def list_checkpoints(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT mission_id, run_id, updated_at, version, state_json
                  FROM checkpoints ORDER BY updated_at DESC LIMIT 50
                """
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            if int(row["version"]) != 1:
                continue
            try:
                state = json.loads(row["state_json"])
            except json.JSONDecodeError:
                continue
            result.append(
                {
                    "mission_id": row["mission_id"],
                    "run_id": row["run_id"],
                    "updated_at": row["updated_at"],
                    "scenario": state.get("scenario_name"),
                    "tick": state.get("world", {}).get("tick"),
                    "decisions": state.get("decisions", 0),
                }
            )
        return result

    # ------------------------------------------------------------------ stats
    def stats(self) -> dict[str, Any]:
        with self._lock:
            counts = {}
            for table in ("missions", "episodes", "reflections", "checkpoints"):
                counts[table] = int(
                    # Table names come from the fixed internal tuple above, never user input.
                    self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                )
        return {"path": self.path, "fts5": self._fts, **counts}
