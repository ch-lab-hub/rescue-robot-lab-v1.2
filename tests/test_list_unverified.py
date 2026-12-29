from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.list_unverified import find_mismatches, main  # noqa: E402


def _write_registry(root: Path, rows: list[tuple[str, str]]) -> Path:
    lines = [
        "# test registry",
        "",
        "| 常量名 | 当前值 | 代码位置 | 来源假设 | 替换所需的实测/测量 |",
        "|---|---|---|---|---|",
    ]
    for name, value in rows:
        lines.append(f"| `{name}` | `{value}` | `x.py` | assumption | measurement |")
    doc = root / "docs" / "UNVERIFIED.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return doc


def test_repository_registry_is_consistent_and_cli_exits_zero(capsys: object) -> None:
    assert find_mismatches(ROOT) == []
    assert main([]) == 0


def test_code_marker_missing_from_doc_fails(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text("FOO_RATE = 0.25  # [unverified]\n", encoding="utf-8")
    _write_registry(tmp_path, [])
    errors = find_mismatches(tmp_path)
    assert any("FOO_RATE" in e and "not registered" in e for e in errors)


def test_doc_entry_missing_from_code_fails(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text("FOO_RATE = 0.25  # [unverified]\n", encoding="utf-8")
    _write_registry(tmp_path, [("FOO_RATE", "0.25"), ("ORPHAN_X", "3")])
    errors = find_mismatches(tmp_path)
    assert any("ORPHAN_X" in e and "no code constant" in e for e in errors)


def test_value_mismatch_fails_and_equivalent_literal_passes(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text("FOO_RATE = 0.30  # [unverified]\n", encoding="utf-8")
    _write_registry(tmp_path, [("FOO_RATE", "0.5")])
    assert any("value mismatch for 'FOO_RATE'" in e for e in find_mismatches(tmp_path))

    _write_registry(tmp_path, [("FOO_RATE", "0.3")])
    assert find_mismatches(tmp_path) == []


def test_string_literal_marker_ignored_and_bare_comment_rejected(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text(
        'FIXTURE = "# [unverified]"\n# [unverified]\nBAR = 2  # [unverified]\n',
        encoding="utf-8",
    )
    _write_registry(tmp_path, [("BAR", "2")])
    errors = find_mismatches(tmp_path)
    assert len(errors) == 1
    assert "named constant assignment" in errors[0]


def test_duplicate_doc_row_fails(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text("FOO = 1  # [unverified]\n", encoding="utf-8")
    _write_registry(tmp_path, [("FOO", "1"), ("FOO", "1")])
    assert any("duplicate table row for constant 'FOO'" in e for e in find_mismatches(tmp_path))
