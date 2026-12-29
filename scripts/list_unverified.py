#!/usr/bin/env python3
"""Cross-check inline unverified placeholder markers against docs/UNVERIFIED.md.

Bidirectional check:
- Every Python ``#`` comment marker tagged ``[unverified]`` must sit at the end of a
  single-line named constant assignment (``NAME = value  # [unverified]``) and be
  registered in the ``docs/UNVERIFIED.md`` table with a matching value.
- Every constant row registered in ``docs/UNVERIFIED.md`` must exist as such a
  marker in code (no stale/orphan doc rows).
Markers inside string literals (e.g. test fixtures) are ignored via ``tokenize``.

Exits 0 when consistent, 1 on any mismatch. Used in CI and via ``make lint``.
"""

from __future__ import annotations

import argparse
import ast
import io
import re
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAG = "[unverified]"
DOC_REL_PATH = "docs/UNVERIFIED.md"

_ASSIGN_RE = re.compile(r"^\s*([A-Z][A-Z0-9_]*)\s*=\s*(.+?)\s*$")
_NAME_CELL_RE = re.compile(r"`([A-Z][A-Z0-9_]*)`")
_VALUE_CELL_RE = re.compile(r"`([^`]+)`")
_SKIP_DIRS = {".git", ".venv", "venv", ".tox", "build", "dist", "__pycache__"}


@dataclass(frozen=True)
class UnverifiedItem:
    name: str
    value: str
    location: str  # repo-relative posix path or path string
    line: int


def _value_key(raw_value: str) -> str:
    text = raw_value.strip()
    try:
        return repr(ast.literal_eval(text))
    except (ValueError, SyntaxError):
        return text


def _iter_python_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in root.rglob("*.py"):
        if any(part in _SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        files.append(path)
    return sorted(files)


def scan_code(root: Path) -> tuple[dict[str, UnverifiedItem], list[str]]:
    items: dict[str, UnverifiedItem] = {}
    errors: list[str] = []
    for path in _iter_python_files(root):
        rel = path.relative_to(root).as_posix()
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        try:
            tokens = tokenize.generate_tokens(io.StringIO(source).readline)
            for tok in tokens:
                if tok.type != tokenize.COMMENT or TAG not in tok.string:
                    continue
                line_no = tok.start[0]
                line_text = lines[line_no - 1]
                code_part = line_text[: tok.start[1]].rstrip()
                match = _ASSIGN_RE.match(code_part)
                if code_part.endswith("=") or not match or line_text.count(TAG) != 1:
                    errors.append(
                        f"{rel}:{line_no}: marker must end a single-line named constant assignment"
                        f" ('NAME = value  # {TAG}'), got: {line_text.strip()!r}"
                    )
                    continue
                name, value = match.group(1), match.group(2).strip()
                if name in items:
                    errors.append(
                        f"duplicate constant name {name!r} tagged {TAG} in {rel}:{line_no} "
                        f"(first at {items[name].location}:{items[name].line})"
                    )
                    continue
                items[name] = UnverifiedItem(name=name, value=value, location=rel, line=line_no)
        except tokenize.TokenError as exc:
            errors.append(f"{rel}: tokenization failed: {exc}")
    return items, errors


def parse_doc(doc_path: Path) -> tuple[dict[str, UnverifiedItem], list[str]]:
    items: dict[str, UnverifiedItem] = {}
    errors: list[str] = []
    if not doc_path.is_file():
        return {}, [f"missing unverified registry document: {doc_path}"]
    for line_no, line in enumerate(doc_path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if not cells:
            continue
        name_match = _NAME_CELL_RE.fullmatch(cells[0])
        if not name_match:
            continue  # header or non-constant table row
        name = name_match.group(1)
        value_match = _VALUE_CELL_RE.fullmatch(cells[1]) if len(cells) > 1 else None
        if value_match is None:
            errors.append(
                f"{doc_path.name}:{line_no}: row for {name!r} must put its value in backticks "
                "in the second column"
            )
            continue
        if name in items:
            errors.append(f"{doc_path.name}:{line_no}: duplicate table row for constant {name!r}")
            continue
        items[name] = UnverifiedItem(
            name=name,
            value=value_match.group(1),
            location=doc_path.name,
            line=line_no,
        )
    return items, errors


def find_mismatches(root: Path, doc_path: Path | None = None) -> list[str]:
    root = root.resolve()
    target_doc = (doc_path or (root / DOC_REL_PATH)).resolve()
    code_items, code_errors = scan_code(root)
    doc_items, doc_errors = parse_doc(target_doc)
    errors = list(code_errors) + list(doc_errors)

    for name in sorted(set(code_items) - set(doc_items)):
        item = code_items[name]
        errors.append(
            f"code has {TAG} constant {name!r} ({item.value}) at {item.location}:{item.line}, "
            f"but it is not registered in {DOC_REL_PATH}"
        )
    for name in sorted(set(doc_items) - set(code_items)):
        item = doc_items[name]
        errors.append(
            f"{DOC_REL_PATH}:{item.line} registers {name!r} ({item.value}), "
            f"but no code constant is tagged {TAG} with that name"
        )
    for name in sorted(set(code_items) & set(doc_items)):
        c_item, d_item = code_items[name], doc_items[name]
        if _value_key(c_item.value) != _value_key(d_item.value):
            errors.append(
                f"value mismatch for {name!r}: code {c_item.value!r} "
                f"({c_item.location}:{c_item.line}) != doc {d_item.value!r} ({DOC_REL_PATH}:{d_item.line})"
            )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root directory")
    parser.add_argument("--doc", type=Path, default=None, help="Override registry markdown path")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    doc_path = args.doc.resolve() if args.doc else root / DOC_REL_PATH
    code_items, _ = scan_code(root)
    errors = find_mismatches(root, doc_path)
    if errors:
        print("UNVERIFIED registry mismatch:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print(f"UNVERIFIED OK: {len(code_items)} tagged constants match {doc_path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
