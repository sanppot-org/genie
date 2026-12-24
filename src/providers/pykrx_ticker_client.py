"""pykrx를 통한 한국 주식/ETF 종목 목록 조회 래퍼."""

from dataclasses import dataclass
from datetime import date
import logging

from dotenv import load_dotenv
import pandas as pd
from pykrx import stock
from pykrx.website.comm import get_auth_session
from pykrx.website.krx.etx.core import ETF_전종목기본종목
from pykrx.website.krx.market.wrap import get_market_ticker_and_name
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception_type,
    retry_if_not_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from src.common.data_adapter import DataSource
from src.config import DEFAULT_ENV_FILE_PATH
from src.constants import AssetType
from src.database.models import Ticker

logger = logging.getLogger(__name__)

# pykrx는 종목 목록 조회 시 KRX 인증이 필요하고, KRX_ID/KRX_PW를 OS 환경 변수에서
# 직접 읽는다. Pydantic Settings는 .env를 읽어도 os.environ으로 export하지 않으므로,
# 본 모듈을 로드하는 시점에 .env 값을 OS env로 push한다 (이미 설정된 값은 보존).
load_dotenv(DEFAULT_ENV_FILE_PATH)

_STOCK_MARKETS: tuple[str, ...] = ("KOSPI", "KOSDAQ")


class EmptyPykrxResponseError(RuntimeError):
    """pykrx 응답이 비어있을 때 발생. base_date=None이면 pykrx가 인접 영업일로 폴백하므로,
    빈 응답은 휴장일이 아닌 외부 장애(KRX 서버/인증/네트워크)로 간주한다.
    """


class HolidayMarketCapError(EmptyPykrxResponseError):
    """휴장일의 전부 0인 시가총액 응답. 재시도해도 같으므로 재시도하지 않고 호출자가 하루 소급한다."""


class KrxAuthError(RuntimeError):
    """KRX 로그인 실패 (비밀번호 만료·자격 증명 오류/미설정).

    pykrx는 로그인 실패를 예외 없이 print로만 알리고, 이후 데이터 요청은 비정상 응답 →
    빈 결과로 이어져 장애/휴장일(`EmptyPykrxResponseError`)로 위장된다. 재시도로 회복되지
    않으므로 retry 대상이 아니며, 호출자는 skip하지 말고 알림을 보내야 한다.
    """


def ensure_krx_login() -> None:
    """KRX 데이터 조회 전 로그인 세션을 확인한다 (만료 시 pykrx가 재로그인).

    로그인 응답 파싱 실패(ValueError)는 KRX 장애로 보고 `EmptyPykrxResponseError`로 정규화한다 —
    pykrx 데이터 함수가 같은 예외를 삼켜 빈 응답으로 만들던 기존 재시도 경로를 유지하기 위함.
    """
    try:
        session = get_auth_session()
    except ValueError as e:
        raise EmptyPykrxResponseError("KRX login response is not JSON — possible KRX outage") from e
    if session is None:
        raise KrxAuthError(
            "KRX 로그인 실패 — krx.co.kr 비밀번호 만료(변경 필요) 또는 KRX_ID/KRX_PW 오류. 상세 사유는 서버 로그의 pykrx 출력 확인"
        )


@dataclass(frozen=True)
class PykrxTickerInfo:
    """pykrx에서 가져온 종목 메타데이터. 이름을 얻지 못하면 `name`은 빈 문자열이다."""

    ticker: str
    name: str
    asset_type: AssetType

    def to_entity(self) -> Ticker:
        """SQLAlchemy Ticker 엔티티로 변환. data_source는 PYKRX 고정. 이름이 없으면 종목코드로 대신한다.

        `active`는 명시적으로 설정하지 않는다 — 모델 기본값(True)에 맡긴다.
        sync 로직(후속)이 기존 엔티티의 active를 보존할지 판단한다.
        """
        return Ticker(
            ticker=self.ticker,
            name=self.name or self.ticker,
            asset_type=self.asset_type,
            data_source=DataSource.PYKRX.value,
        )


@dataclass(frozen=True)
class MarketCapRow:
    """pykrx 시가총액 조회 1행 (원 단위)."""

    ticker: str
    close: float
    market_cap: float
    listed_shares: int


class PykrxTickerClient:
    """pykrx를 통한 한국 주식/ETF 종목 목록 조회 래퍼.

    - 주식: KOSPI + KOSDAQ 통합 (KONEX 제외)
    - ETF: 전체
    - DB 저장/동기화 로직은 호출자(서비스 계층) 책임
    """

    @staticmethod
    def fetch_stock_tickers(base_date: date | None = None) -> list[PykrxTickerInfo]:
        """KOSPI + KOSDAQ 종목 정보 조회."""
        yyyymmdd = _to_yyyymmdd(base_date)
        results: list[PykrxTickerInfo] = []
        seen: set[str] = set()
        for market in _STOCK_MARKETS:
            tickers: list[str] = stock.get_market_ticker_list(yyyymmdd, market=market)
            names = {ticker: _coerce_name(stock.get_market_ticker_name(ticker)) for ticker in tickers if ticker not in seen}
            seen.update(names)
            if not all(names.values()):
                # pykrx의 종목명 캐시는 프로세스 수명 동안 갱신되지 않아 앱 시작 후 상장된 종목을 모른다.
                # 매번 새로 조회하는 시세 목록 응답의 이름으로 보완한다 (실패 시 빈 DataFrame → 빈 이름 유지).
                listing = get_market_ticker_and_name(yyyymmdd or stock.get_nearest_business_day_in_a_week(), market)
                names = {ticker: name or _coerce_name(listing.get(ticker)) for ticker, name in names.items()}
            results.extend(PykrxTickerInfo(ticker=ticker, name=name, asset_type=AssetType.KR_STOCK) for ticker, name in names.items())
        return results

    @staticmethod
    def fetch_etf_tickers(base_date: date | None = None) -> list[PykrxTickerInfo]:
        """ETF 종목 정보 조회. 목록을 얻지 못하면 빈 목록 대신 `EmptyPykrxResponseError`.

        `stock.get_etf_ticker_list`는 프로세스 수명 동안 갱신되지 않는 캐시(`EtxTicker`)를 읽어
        앱 시작 후의 상장·상폐를 모르므로, 같은 KRX 목록을 매번 직접 조회한다.
        """
        yyyymmdd = _to_yyyymmdd(base_date) or stock.get_nearest_business_day_in_a_week()
        try:
            df = ETF_전종목기본종목().fetch()[["ISU_SRT_CD", "ISU_ABBRV", "LIST_DD"]].replace("/", "", regex=True)
            df = df[df["LIST_DD"] <= yyyymmdd].drop_duplicates("ISU_SRT_CD")
        except (KeyError, TypeError, ValueError) as e:  # 빈 output·예상 밖 형식·JSON 아님
            raise EmptyPykrxResponseError("KRX ETF listing is empty or malformed — possible KRX outage") from e
        if df.empty:
            raise EmptyPykrxResponseError("KRX ETF listing is empty — possible KRX outage")
        return [
            PykrxTickerInfo(ticker=ticker, name=_coerce_name(name), asset_type=AssetType.KR_ETF)
            for ticker, name in zip(df["ISU_SRT_CD"], df["ISU_ABBRV"], strict=True)
        ]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=10, min=10, max=60),
        retry=retry_if_exception_type(EmptyPykrxResponseError),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    def fetch_all(self, base_date: date | None = None) -> list[PykrxTickerInfo]:
        """주식 + ETF 통합 결과.

        base_date=None이면 pykrx가 인접 영업일로 폴백하므로, 응답이 비어있다면
        장애로 간주하고 텀을 두고 재시도한다. 최종 실패 시 `EmptyPykrxResponseError` 전파.
        로그인 실패는 재시도 없이 `KrxAuthError` 전파.
        """
        ensure_krx_login()
        try:
            results = self.fetch_stock_tickers(base_date) + self.fetch_etf_tickers(base_date)
        except IndexError as e:
            # date=None일 때 pykrx는 최근 영업일을 조회한 뒤 df.index[-1]을
            # 사용한다. KRX가 빈 DataFrame을 반환하면 pykrx 내부에서 IndexError가
            # 발생하므로, 빈 응답과 동일하게 정규화해 이 메서드의 재시도 정책을 탄다.
            raise EmptyPykrxResponseError(
                "pykrx failed to resolve the nearest business day from an empty KRX response"
            ) from e
        if not results:
            raise EmptyPykrxResponseError("pykrx returned empty ticker list — possible KRX outage")
        return results

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=10, min=10, max=60),
        retry=retry_if_exception_type(EmptyPykrxResponseError) & retry_if_not_exception_type(HolidayMarketCapError),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    def fetch_market_cap(self, base_date: date) -> list[MarketCapRow]:
        """base_date 기준 전 종목 시가총액 조회. 빈 응답(휴장일·장애)은 재시도 후 `EmptyPykrxResponseError`, 로그인 실패는 `KrxAuthError`."""
        ensure_krx_login()
        try:
            df = stock.get_market_cap(_to_yyyymmdd(base_date), market="ALL")
        except IndexError as e:
            raise EmptyPykrxResponseError("pykrx market cap response is empty") from e
        if df is None or df.empty:
            raise EmptyPykrxResponseError(f"pykrx returned empty market cap for {base_date}")
        if float(df["시가총액"].sum()) == 0:  # 주말·휴장일은 비어 있지 않고 전부 0인 프레임을 돌려준다
            raise HolidayMarketCapError(f"pykrx returned all-zero market cap for {base_date} (holiday)")
        return [
            MarketCapRow(str(ticker), float(row["종가"]), float(row["시가총액"]), int(row["상장주식수"]))
            for ticker, row in df.iterrows()
        ]


def _coerce_name(name: object) -> str:
    """pykrx 종목명을 단일 문자열로 정규화한다.

    KRX 응답에 같은 단축코드(ticker)를 가진 행이 여러 개 존재하면
    `df.loc[ticker, "종목명"]`이 스칼라가 아닌 `pandas.Series`를 반환한다.
    이 경우 첫 값을 취해 DB adapt 실패(`can't adapt type 'Series'`)를 방지한다.

    그 외 문자열이 아닌 값(NaN/None, pykrx가 내부 예외를 삼키고 돌려주는 빈 DataFrame)은
    빈 문자열로 정규화한다. `str()` 결과가 이름으로 DB에 저장되는 silent corruption을 막기 위함이다.
    """
    if isinstance(name, pd.Series):
        name = name.iloc[0] if not name.empty else None
    return name.strip() if isinstance(name, str) else ""


def _to_yyyymmdd(base_date: date | None) -> str | None:
    """pykrx 호출용 날짜 포맷. None이면 None을 그대로 pass-through.

    pykrx의 `get_market_ticker_list(date=None, ...)` 등은 date 미지정 시
    내부적으로 적절한 영업일을 알아서 사용한다 (실측 확인). 따라서 base_date가
    None이면 우리도 None을 그대로 전달해 pykrx의 기본 동작에 맡긴다.
    """
    return base_date.strftime("%Y%m%d") if base_date is not None else None
