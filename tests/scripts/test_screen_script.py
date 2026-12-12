"""scripts/screen.py — 파일 SQLite + pykrx mock으로 main()을 그대로 실행."""

from datetime import UTC, date, datetime
import importlib.util
from pathlib import Path
import sys
from types import ModuleType
from unittest.mock import MagicMock

import pandas as pd
import pytest

from app import container
from src.database.database import Database
from src.database.models import StockAnnualFinancial, Ticker
from src.providers.pykrx_ticker_client import MarketCapRow

from .test_backfill_scripts import file_db  # noqa: F401

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "screen.py"
_SNAPSHOT_WARNING = "경고: 시세 데이터를 가져오지 못했습니다 — PER·PBR·주주환원수익률 등 시장 지표가 결측입니다"


def _load_screen() -> ModuleType:
    spec = importlib.util.spec_from_file_location("screen_script", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_samsung(db: Database) -> None:
    with db.session_scope() as s:
        tid = s.query(Ticker).filter_by(ticker="005930").one().id
        for k, year in enumerate(range(2015, 2026)):
            ni = 1e10 * 1.08**k
            s.add(
                StockAnnualFinancial(
                    ticker_id=tid, fiscal_year=year, stlm_dt=date(year, 12, 31), fs_div="CFS", controlling_net_income=ni, controlling_equity=ni / 0.2, eps=ni / 1e6,
                    dps=ni / 1e6 * 0.4, total_cash_dividends=ni * 0.4, issued_shares=1_000_000, treasury_shares=0, operating_cf=3e10, capex=5e9, buyback_amount=0,
                    treasury_disposal_amount=0, net_debt=0, source_accounts={"net_income": "ifrs", "rcept_no": f"{year}0001"}, flags=[], normalized_at=datetime.now(UTC),
                )
            )


def test_screen_script_writes_output_and_prints_raw_table(
    file_db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],  # noqa: F811
) -> None:
    _seed_samsung(file_db)
    pykrx = MagicMock()
    pykrx.fetch_market_cap.return_value = [MarketCapRow("005930", 70000.0, 4e14, 1)]
    container.pykrx_ticker_client.override(pykrx)
    out = tmp_path / "sub" / "r.xlsx"
    module = _load_screen()
    monkeypatch.setattr(module, "ApplicationContainer", lambda: container)
    monkeypatch.setattr(sys, "argv", ["screen", "--market", "kr", "--years", "10", "--as-of-year", "2025", "--tickers", "005930,999999", "--output", str(out), "--charts"])
    try:
        module.main()
    finally:
        container.pykrx_ticker_client.reset_override()

    captured = capsys.readouterr()
    stdout, stderr = captured.out, captured.err
    assert "최종 통과: 1" in stdout and str(out) in stdout and "005930 삼성전자" in stdout and "접수번호" in stdout
    assert "21,589,249,973" in stdout and "e+" not in stdout and "21,589.25" in stdout  # 2025 순이익·EPS: 과학표기 없이 쉼표 원값
    book = pd.read_excel(out, sheet_name=None, dtype={"종목코드": str})
    assert list(book["통과"]["종목코드"]) == ["005930"] and set(book["연도별 원자료"]["종목코드"]) == {"005930"}
    assert (out.parent / "charts" / "005930.png").exists()
    assert "경고: 결과에 없는 종목: 999999" in stderr and "005930" not in stderr and _SNAPSHOT_WARNING not in stderr


def test_screen_script_warns_on_stderr_when_every_market_snapshot_is_missing(
    file_db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],  # noqa: F811
) -> None:
    _seed_samsung(file_db)
    pykrx = MagicMock()
    pykrx.fetch_market_cap.side_effect = RuntimeError("KRX down")
    container.pykrx_ticker_client.override(pykrx)
    module = _load_screen()
    monkeypatch.setattr(module, "ApplicationContainer", lambda: container)
    monkeypatch.setattr(sys, "argv", ["screen", "--as-of-year", "2025", "--output", str(tmp_path / "r.xlsx")])
    try:
        module.main()
    finally:
        container.pykrx_ticker_client.reset_override()

    captured = capsys.readouterr()
    assert _SNAPSHOT_WARNING in captured.err and _SNAPSHOT_WARNING not in captured.out
    assert "전체 종목: 1" in captured.out  # 요약 형식은 그대로


def test_screen_script_us_market_exits_before_touching_db(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_screen()
    monkeypatch.setattr(module, "ApplicationContainer", lambda: pytest.fail("DB/pykrx에 접근하면 안 됨"))
    monkeypatch.setattr(sys, "argv", ["screen", "--market", "us"])
    with pytest.raises(SystemExit, match="미국 시장은 아직 구현되지 않았습니다"):
        module.main()


def test_screen_script_rejects_nonpositive_years(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_screen()
    monkeypatch.setattr(sys, "argv", ["screen", "--years", "0"])
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == 2
