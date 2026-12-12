import os
from pathlib import Path
import subprocess
import sys

from pydantic import ValidationError
import pytest

from src.service.shareholder_screener.config import DEFAULT_CONFIG_PATH, load_config


def test_default_config_loads_spec_values():
    c = load_config(None)
    assert c.criteria["dps_decline_years_max"].value == 1 and c.criteria["earnings_cagr_min"].value == 0.05
    assert c.criteria["payout_ratio_range"].value == [0.20, 0.60] and c.criteria["min_market_cap"].enabled is False
    assert c.split_detection_band == (0.67, 1.5) and c.uncomputable_policy == "fail"
    assert c.scoring.weights["per_vs_5y_avg"] == 0.1 and c.financial_sector.exclude_industry_codes == ["64992"]


def test_unknown_criterion_key_rejected(tmp_path):
    text = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    bad = tmp_path / "bad.yaml"
    bad.write_text(text.replace("criteria:", "criteria:\n  bogus_rule: {enabled: true, value: 1}", 1), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(bad)


def test_unknown_weight_key_rejected(tmp_path):
    text = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    bad = tmp_path / "bad.yaml"
    bad.write_text(text.replace("  weights:", "  weights:\n    bogus_metric: 0.1", 1), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(bad)


def test_default_config_found_from_other_cwd(tmp_path):
    root = Path(__file__).resolve().parents[3]
    code = "from src.service.shareholder_screener.config import load_config; print(load_config().years)"
    out = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(root)}, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "10"
