from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.adversarial_sweep import main  # noqa: E402


def test_sweep_script_small_run_writes_v01_files_and_is_deterministic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix = tmp_path / "adversarial-v0.1"
    argv = [
        str(ROOT / "scripts" / "adversarial_sweep.py"),
        "--training-seeds",
        "1",
        "--standard-seeds",
        "1",
        "--hard-seeds",
        "0",
        "--out-prefix",
        str(prefix),
    ]
    monkeypatch.setattr(sys, "argv", argv)
    assert main() == 0
    json_path = tmp_path / "adversarial-v0.1.json"
    md_path = tmp_path / "adversarial-v0.1.md"
    assert json_path.is_file() and md_path.is_file()
    assert not (tmp_path / "adversarial-v0.json").exists()

    first = json.loads(json_path.read_text(encoding="utf-8"))
    assert first["summary"]["fault_runs_overall"]["runs"] == 10
    assert first["summary"]["baseline"]["runs"] == 2
    assert first["method"]["fault_configs"] == [
        "obs_delay_2",
        "packet_loss_30",
        "loc_drift_pm1",
        "risk_stale_bms_spike",
        "motion_stuck_bms_combo",
    ]
    md = md_path.read_text(encoding="utf-8")
    for mode in first["summary"]["fault_modes"]:
        assert mode in md
    assert "自信地犯错" in md

    assert main() == 0
    second = json.loads(json_path.read_text(encoding="utf-8"))
    assert first["summary"] == second["summary"]
