"""KR 주식 일봉 조회: 일자별 원주가(pykrx/KRX)와 종목별 수정주가(네이버)."""

import ast
from dataclasses import dataclass
from datetime import date, datetime
import logging

import pandas as pd
from pykrx import stock
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception_type,
    retry_if_not_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from src.common.http_client import make_api_request
from src.providers.pykrx_fundamental_client import KrxClosedDayError
from src.providers.pykrx_ticker_client import EmptyPykrxResponseError, _to_yyyymmdd, ensure_krx_login

logger = logging.getLogger(__name__)

_NAVER_CHART_URL = "https://api.finance.naver.com/siseJson.naver"


class NaverChartError(Exception):
    """네이버 차트 응답이 HTTP 오류이거나 해석할 수 없는 형식 (빈 응답과 구분)."""


class NaverBlockedError(NaverChartError):
    """네이버가 요청을 거부(4xx, 429 제외). 같은 요청을 다시 보내도 소용없어 재시도하지 않는다."""


@dataclass(frozen=True)
class PykrxDailyCandleSnapshot:
    """pykrx 일자별 종목 OHLCV 스냅샷."""

    ticker: str
    open: float
    high: float
    low: float
    close: float
    volume: int
    trade_value: int | None


@dataclass(frozen=True)
class PykrxAdjustedCandle:
    """종목별 수정주가 일봉 (네이버 소스)."""

    date: date
    open: float
    high: float
    low: float
    close: float
    volume: int


class PykrxDailyCandleClient:
    """pykrx `stock.get_market_ohlcv(date, market='ALL')` 래퍼.

    - 일자 1회 호출로 전 종목(KOSPI+KOSDAQ+ETF) OHLCV 반환
    - 빈 응답: 외부 장애로 간주 → `EmptyPykrxResponseError` 재시도
    - 휴장일(전체 거래량=0): `KrxClosedDayError`, 재시도 안 함
    - KRX 로그인 실패: `KrxAuthError`, 재시도 안 함 (휴장일 skip과 구분해 알림 대상)
    - 거래대금 컬럼은 옛 pykrx 버전에 없을 수 있음 → 조건부 추출, NaN/없음은 None
    - ETF/ETN 필터링은 서비스 계층에서 (KR_STOCK ticker 매핑으로 자연 제외)
    """

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=10, min=10, max=60),
        retry=retry_if_exception_type(EmptyPykrxResponseError),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    def fetch_by_date(self, base_date: date) -> list[PykrxDailyCandleSnapshot]:
        """base_date의 전 종목 일봉 스냅샷."""
        ensure_krx_login()
        yyyymmdd = _to_yyyymmdd(base_date)
        try:
            df = stock.get_market_ohlcv(yyyymmdd, market="ALL")
        except KeyError as e:
            # KRX가 빈/비정상 표를 반환하면 pykrx가 내부에서 예상 OHLCV 컬럼을
            # 선택하다 KeyError를 낸다. 정상적인 빈 응답과 동일하게 재시도한다.
            raise EmptyPykrxResponseError(
                "pykrx OHLCV response is missing expected columns — possible KRX outage"
            ) from e
        if df is None or df.empty:
            raise EmptyPykrxResponseError(
                "pykrx get_market_ohlcv returned empty — possible KRX outage"
            )
        if df["거래량"].sum() == 0:
            # 휴장일에는 row가 내려와도 모든 거래량이 0.
            raise KrxClosedDayError(f"휴장일 추정 (전체 거래량=0), date={yyyymmdd}")

        has_trade_value = "거래대금" in df.columns
        return [
            PykrxDailyCandleSnapshot(
                ticker=str(idx),
                open=float(row["시가"]),
                high=float(row["고가"]),
                low=float(row["저가"]),
                close=float(row["종가"]),
                volume=int(row["거래량"]),
                trade_value=(
                    int(row["거래대금"])
                    if has_trade_value and not pd.isna(row["거래대금"])
                    else None
                ),
            )
            for idx, row in df.iterrows()
        ]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=10, min=10, max=60),
        retry=retry_if_exception_type((EmptyPykrxResponseError, NaverChartError))
        & retry_if_not_exception_type(NaverBlockedError),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    def fetch_adjusted_by_ticker(
        self, ticker: str, from_date: date, to_date: date
    ) -> list[PykrxAdjustedCandle]:
        """종목별 수정주가 일봉(네이버 소스). 거래정지(시가·거래량 0) row는 스킵.

        - pykrx `get_market_ohlcv_by_date(adjusted=True)`는 쓰지 않는다. 행 수(count)로 요청하는
          네이버 주소를 쓰는데 3,000행을 넘기면 403이고, pykrx는 이를 빈 DataFrame으로 숨긴다.
          여기서는 시작·종료일로 요청하는 주소라 전 기간을 한 번에 받는다.
        - 액면분할 준비 거래정지 기간에는 시/고/저/거래량=0, 종가만 carry-forward 되므로 스킵.
        - 빈 응답·5xx·429·해석 불가는 재시도, 그 외 4xx(차단)는 즉시 `NaverBlockedError`.
        """
        response = make_api_request(
            _NAVER_CHART_URL,
            params={
                "symbol": ticker,
                "requestType": "1",
                "startTime": _to_yyyymmdd(from_date),
                "endTime": _to_yyyymmdd(to_date),
                "timeframe": "day",
            },
            headers={"User-Agent": "Mozilla/5.0"},
        )
        status = response.status_code
        if status != 200:
            error = NaverBlockedError if 400 <= status < 500 and status != 429 else NaverChartError
            raise error(f"네이버 수정주가 HTTP {status} (본문 {len(response.content)}바이트) — ticker={ticker}")

        try:
            # 헤더가 작은따옴표이고 빈 칸 뒤에 쉼표가 남아 JSON이 아니라 파이썬 리터럴로 읽는다.
            header, *rows = ast.literal_eval(response.text.strip())
            date_i, open_i, high_i, low_i, close_i, volume_i = (
                header.index(name) for name in ("날짜", "시가", "고가", "저가", "종가", "거래량")
            )
            candles = [
                PykrxAdjustedCandle(
                    date=datetime.strptime(row[date_i], "%Y%m%d").date(),
                    open=float(row[open_i]),
                    high=float(row[high_i]),
                    low=float(row[low_i]),
                    close=float(row[close_i]),
                    volume=int(row[volume_i]),
                )
                for row in rows
            ]
        except (SyntaxError, ValueError, TypeError, IndexError, AttributeError) as e:
            raise NaverChartError(
                f"네이버 수정주가 응답 해석 실패 — ticker={ticker}, 본문={response.text.strip()[:100]!r}"
            ) from e
        if not candles:
            raise EmptyPykrxResponseError(f"네이버 수정주가 빈 응답 — ticker={ticker}")
        # 거래정지/액면분할 준비 기간: OHLV·거래량 0 → 의미 없는 row, 스킵
        return [c for c in candles if c.open != 0 or c.volume != 0]
