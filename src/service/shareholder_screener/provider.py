"""스크리너 데이터 제공자 (spec §6) — DB·pykrx에서 순수 입력(CompanyData, MarketSnapshot)을 만든다."""

from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from enum import Enum
import logging
from typing import Protocol

from sqlalchemy import select

from src.constants import AssetType
from src.database.database import Database
from src.database.models import StockAnnualFinancial, StockDailyCandle, Ticker
from src.database.stock_annual_financial_repository import StockAnnualFinancialRepository
from src.database.stock_daily_candle_repository import StockDailyCandleRepository
from src.providers.pykrx_ticker_client import EmptyPykrxResponseError, MarketCapRow, PykrxTickerClient
from src.service.dart_financial_collector import screening_universe
from src.service.preferred_stock import common_code_of
from src.service.shareholder_screener.config import ScreenerConfig
from src.service.shareholder_screener.models import AnnualRecord, CompanyData, MarketSnapshot

logger = logging.getLogger(__name__)

_SNAPSHOT_MAX_STEPS_BACK = 7
_PRICE_LOOKBACK_DAYS = 10
_REIT_KEYWORD = "리츠"


class Market(str, Enum):
    KR = "kr"
    US = "us"


class DataProvider(Protocol):
    market: Market

    def load(self, universe: list[str] | None, as_of_year: int, years: int) -> list[CompanyData]: ...

    def market_snapshot(self, codes: list[str]) -> dict[str, MarketSnapshot]: ...


def _num(value: Decimal | float | int | None) -> float | None:
    return None if value is None else float(value)


def _price_date(r: StockAnnualFinancial) -> date:
    return r.stlm_dt or date(r.fiscal_year, 12, 31)


class KrDataProvider:
    market = Market.KR

    def __init__(self, database: Database, pykrx_client: PykrxTickerClient, cfg: ScreenerConfig, clock: Callable[[], date] = date.today) -> None:
        self._database = database
        self._pykrx = pykrx_client
        self._cfg = cfg
        self._clock = clock

    def load(self, universe: list[str] | None, as_of_year: int, years: int) -> list[CompanyData]:  # noqa: ARG002
        """`years`는 쓰지 않는다: 최신연도 폴백이 창을 뒤로 옮기므로 as_of_year 이하 전 행을 읽는다."""
        with self._database.session_scope() as session:
            tickers = list(session.scalars(select(Ticker).where(Ticker.asset_type == AssetType.KR_STOCK)))
            eligible = set(screening_universe(tickers))
            if universe is not None:
                missing = sorted(set(universe) - eligible)
                if missing:
                    logger.warning("스크리닝 대상이 아니거나 없는 종목코드를 건너뜀: %s", ", ".join(missing))
                eligible &= set(universe)
            selected = sorted((t for t in tickers if t.ticker in eligible), key=lambda t: t.ticker)
            ids = [t.id for t in selected]

            annual = StockAnnualFinancialRepository(session).find_by_tickers(ids)
            rows = {tid: [r for r in recs if r.fiscal_year <= as_of_year] for tid, recs in annual.items()}
            price_dates = sorted({_price_date(r) for recs in rows.values() for r in recs})
            candles = StockDailyCandleRepository(session).find_last_on_or_before(ids, price_dates, _PRICE_LOOKBACK_DAYS)

            return [self._build(t, rows.get(t.id, []), candles) for t in selected]

    def market_snapshot(self, codes: list[str]) -> dict[str, MarketSnapshot]:
        """최근 영업일 시총·종가. 실패는 WARNING 후 빈 dict(호출부는 '시세 없음'으로 처리). DB 세션을 쓰지 않는다."""
        base = self._clock()
        try:
            for step in range(_SNAPSHOT_MAX_STEPS_BACK + 1):
                day = base - timedelta(days=step)
                try:
                    rows = self._pykrx.fetch_market_cap(day)
                except EmptyPykrxResponseError:
                    continue
                return self._snapshots(codes, rows, day)
        except Exception as e:  # noqa: BLE001 - KrxAuthError 등 어떤 실패도 스크리닝 전체를 막지 않는다
            logger.warning("시가총액 조회 실패(%s): %s", type(e).__name__, e)
            return {}
        logger.warning("시가총액 조회 실패: 최근 %d일 모두 빈 응답", _SNAPSHOT_MAX_STEPS_BACK + 1)
        return {}

    @staticmethod
    def _snapshots(codes: list[str], rows: list[MarketCapRow], day: date) -> dict[str, MarketSnapshot]:
        by_code = {r.ticker: r for r in rows}
        preferred_cap: dict[str, float] = {}
        for r in rows:
            common = common_code_of(r.ticker, AssetType.KR_STOCK)
            if common is not None:
                preferred_cap[common] = preferred_cap.get(common, 0.0) + r.market_cap
        return {
            c: MarketSnapshot(close=by_code[c].close, market_cap=by_code[c].market_cap + preferred_cap.get(c, 0.0), as_of=day)
            for c in codes
            if c in by_code
        }

    def _is_financial(self, t: Ticker) -> bool:
        fs = self._cfg.financial_sector
        code = t.industry_code or ""
        if any(code.startswith(p) for p in fs.exclude_industry_codes):
            return False
        names = (t.sector_large_name, t.sector_mid_name, t.industry_name)
        return any(code.startswith(p) for p in fs.industry_code_prefixes) or any(k in n for n in names if n for k in fs.sector_name_keywords)

    def _build(self, t: Ticker, recs: list[StockAnnualFinancial], candles: dict[tuple[int, date], StockDailyCandle]) -> CompanyData:
        records: list[AnnualRecord] = []
        factors: dict[int, float | None] = {}
        for r in recs:
            candle = candles.get((t.id, _price_date(r)))
            adj_close = candle.adj_close if candle is not None else None
            factors[r.fiscal_year] = adj_close / candle.close if candle is not None and adj_close is not None and candle.close > 0 else None
            records.append(
                AnnualRecord(
                    fiscal_year=r.fiscal_year, stlm_dt=r.stlm_dt, fs_div=r.fs_div,
                    controlling_net_income=_num(r.controlling_net_income), controlling_equity=_num(r.controlling_equity),
                    eps=_num(r.eps), dps=_num(r.dps), total_cash_dividends=_num(r.total_cash_dividends),
                    issued_shares=_num(r.issued_shares), treasury_shares=_num(r.treasury_shares),
                    operating_cf=_num(r.operating_cf), capex=_num(r.capex),
                    buyback_amount=_num(r.buyback_amount), treasury_disposal_amount=_num(r.treasury_disposal_amount),
                    net_debt=_num(r.net_debt), reported_payout_ratio=_num(r.reported_payout_ratio),
                    stock_comp_expense=_num(r.stock_comp_expense), fy_close=candle.close if candle is not None else None,
                    flags=tuple(r.flags), source_accounts=dict(r.source_accounts),
                )
            )
        return CompanyData(
            code=t.ticker, name=t.name, sector=t.industry_name or t.sector_mid_name or t.sector_large_name,
            is_financial=self._is_financial(t), is_reit=_REIT_KEYWORD in t.name, records=tuple(records), price_factors=factors,
        )
