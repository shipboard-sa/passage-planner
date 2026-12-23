#!/usr/bin/env python3
"""Nightly model-accuracy logger (the owner 2026-12-23 gate, option B).

Purpose: Pull NDBC wind and the matching GFS/ECMWF previous-day forecasts for the stations in
    config/model_verify.toml into var/model_verify/verify.db, then write the bias table.
Version: v1 (2026-12-23)
Scope: PRODUCTION - standalone tool, run once a night (Windows Task Scheduler) or by hand.
Architecture: thin CLI over src/passage_planner/model_verify.py. Advisory data only.
Invocation:
    python tools/model_verify.py run      # update the log, then rewrite the report
    python tools/model_verify.py report   # rewrite var/model_verify/report.html only
First run backfills ~90 days of forecasts (observations only reach back 45 days: NDBC).
Open the report at var/model_verify/report.html.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from passage_planner import model_verify as mv  # noqa: E402

DB_PATH = ROOT / "var" / "model_verify" / "verify.db"
REPORT_PATH = ROOT / "var" / "model_verify" / "report.html"
CONFIG_PATH = ROOT / "config" / "model_verify.toml"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("command", choices=["run", "report"])
    args = ap.parse_args()
    cfg = mv.load_config(CONFIG_PATH)
    db = mv.open_db(DB_PATH)
    bad = 0
    if args.command == "run":
        for sid, n_obs, n_fc, err in mv.run_update(db, cfg):
            print(f"{sid}: obs {n_obs} fc {n_fc}" + (f"  ERROR {err}" if err else ""))
            bad += bool(err)
    print(mv.write_report(db, cfg, REPORT_PATH))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
