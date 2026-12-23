"""Tests for ChartsConfig parsing in config.py.

Purpose: verify the [infra.charts] section parses and ChartsConfig is wired.
Version: v1 (2026-11-11).
Scope: TEST - passage-planner.
"""

from __future__ import annotations

from pathlib import Path

from passage_planner.config import load


def test_charts_config_parses(tmp_path: Path) -> None:
    """The shipped vessel.toml includes [infra.charts] and it parses."""
    cfg = load(Path("config"))
    assert cfg.vessel.infra.charts is not None
    assert cfg.vessel.infra.charts.charts_root == "E:\\charts"
    assert cfg.vessel.infra.charts.enc_subdir == "noaa_enc"
    assert cfg.vessel.infra.charts.enabled is True


def test_charts_config_enc_root(tmp_path: Path) -> None:
    """ChartsConfig.enc_root computes the right path."""
    from passage_planner.config import ChartsConfig
    root = str(tmp_path / "charts")
    c = ChartsConfig(charts_root=root, enc_subdir="noaa_enc",
                     chart_data_config="config/chart_data.toml", enabled=True)
    assert c.enc_root == tmp_path / "charts" / "noaa_enc" / "ENC_ROOT"
    assert c.root == tmp_path / "charts"
