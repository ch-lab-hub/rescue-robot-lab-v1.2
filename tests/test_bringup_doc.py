from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "BRINGUP.md"


def _parse_items(text: str) -> list[tuple[str, str]]:
    matches = list(re.finditer(r"^### (B-\d{2}) .+$", text, flags=re.MULTILINE))
    items: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else text.index("## 3.")
        items.append((match.group(1), text[match.start() : end]))
    return items


def _assert_code_anchor_resolves(anchor: str) -> None:
    if "::" in anchor:
        rel_path, symbol = anchor.split("::", 1)
    else:
        rel_path, symbol = anchor, None
    target = ROOT / rel_path
    assert target.is_file(), f"referenced file missing: {rel_path}"
    if symbol is None:
        return
    # Accept dotted attribute/method paths by checking the leaf definition or constant.
    leaf = symbol.split(".")[-1]
    if rel_path.endswith(".py"):
        tree = ast.parse(target.read_text(encoding="utf-8"))
        names = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.ClassDef))
        }
        assigned = {
            t.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            for t in node.targets
            if isinstance(t, ast.Name)
        }
        assert leaf in names or leaf in assigned, f"symbol {leaf!r} not found in {rel_path}"


def test_bringup_checklist_covers_required_topics_and_valid_mappings() -> None:
    text = DOC.read_text(encoding="utf-8")
    items = _parse_items(text)
    assert [item_id for item_id, _ in items] == [f"B-{i:02d}" for i in range(1, 9)]
    whole = text
    for keyword in (
        "硬件急停独立于主程序",
        "失电抱闸",
        "定位丢失",
        "BMS 过期",
        "通信中断",
        "主进程挂起后看门狗响应时间",
        "如何验证",
        "失败时的安全行为",
        "硬件日才能验证",
    ):
        assert keyword in whole, f"missing required topic/field: {keyword}"

    mandatory_physical_ids = {"B-01", "B-02", "B-03", "B-04", "B-05", "B-06"}
    for item_id, body in items:
        for field in ("如何验证：", "失败时的安全行为：", "对应代码接口或测试：", "验证归属："):
            assert field in body, f"{item_id} missing field {field}"
        if item_id in mandatory_physical_ids:
            assert "硬件日才能验证" in body, f"{item_id} must be marked 硬件日才能验证"

        anchor_line = next(line for line in body.splitlines() if "对应代码接口或测试：" in line)
        anchors = re.findall(r"`([^`]+)`", anchor_line)
        assert anchors, f"{item_id} has no backticked code/test anchor"
        for anchor in anchors:
            _assert_code_anchor_resolves(anchor)


def test_bringup_doc_has_no_forbidden_claims() -> None:
    lowered = DOC.read_text(encoding="utf-8").lower()
    for phrase in ("supports real robots", "production-ready", "certified"):
        assert phrase not in lowered
