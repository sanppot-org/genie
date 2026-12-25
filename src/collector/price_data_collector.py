from datetime import datetime, time
import logging
import math

from src.collector.data_fetcher import fetch_finance_data_reader, fetch_yfinance
from src.common.google_sheet.cell_update import CellUpdate
from src.common.google_sheet.client import GoogleSheetClient
from src.common.slack.client import SlackClient
from src.constants import TimeZone
from src.hantu import HantuDomesticAPI

logger = logging.getLogger(__name__)

# 금 현물 종목 코드 (한국투자증권)
GOLD_TICKER_CODE = "M04020000"

# KRX 금시장 정규장 09:00~15:30. 종가 확정 후 몇 분 여유를 둬 종가가 반드시 한 번 반영되게 한다.
GOLD_SESSION_START = time(9, 0)
GOLD_SESSION_END = time(15, 40)

# 구글 시트 금 가격 저장 위치 (행, 열)
USD_KRW_PRICE_ROW = 3
DOMESTIC_GOLD_PRICE_ROW = 4
INTERNATIONAL_GOLD_PRICE_ROW = 5

# 매분 실행이라 약 30분. 국제 금은 거의 매일 약 10분 NaN(야후 롤오버)이라 그보다 넉넉히 둔다.
FAILURE_ALERT_THRESHOLD = 30


class _FailureAlert:
    """한 항목의 연속 실패를 세어 기준에 닿을 때 한 번, 그 뒤 회복할 때 한 번 알린다. 상태는 메모리에만 둔다."""

    def __init__(self, slack_client: SlackClient, label: str) -> None:
        self._slack_client = slack_client
        self._label = label
        self._count = 0
        self._since: datetime | None = None

    def failed(self, now: datetime, error: Exception) -> None:
        if self._since is None:
            self._since = now
        self._count += 1
        if self._count == FAILURE_ALERT_THRESHOLD:
            self._slack_client.send_status(
                f"구글 시트 시세 갱신 실패: {self._label} — {self._since:%m-%d %H:%M}부터 연속 {self._count}회 실패 중. 최근 오류: {error}"
            )

    def succeeded(self, now: datetime) -> None:
        count, since = self._count, self._since
        self._count, self._since = 0, None
        if since is not None and count >= FAILURE_ALERT_THRESHOLD:
            self._slack_client.send_status(
                f"구글 시트 시세 갱신 회복: {self._label} — {since:%m-%d %H:%M}부터 {count}회 실패 후 {now:%m-%d %H:%M} 정상"
            )


class GoogleSheetDataCollector:
    def __init__(self, hantu_api: HantuDomesticAPI, google_sheet_client: GoogleSheetClient, slack_client: SlackClient) -> None:
        self.hantu_api = hantu_api
        self.google_sheet_client = google_sheet_client
        self._fx_alert = _FailureAlert(slack_client, "환율(실패 중에는 국제 금도 갱신 안 됨)")
        self._international_gold_alert = _FailureAlert(slack_client, "국제 금")
        self._domestic_gold_alert = _FailureAlert(slack_client, "국내 금")
        self._sheet_alert = _FailureAlert(slack_client, "시트 쓰기")

    def collect_price(self, now: datetime | None = None) -> None:
        """금/환율 시세를 구글 시트에 갱신. 소스별 best-effort 부분 업데이트.

        외부 소스(yfinance/KIS/FDR)가 장애·점검으로 실패해도 크래시하지 않고, 성공한 소스만
        갱신한다. 실패는 한 줄 warning으로 남기고 해당 셀은 스킵(옛 값·옛 시각 유지).
        국내 금(KIS)은 장중에만 조회한다 — 장외엔 값이 변하지 않아 마지막 장중 값(종가)을 유지.
        항목별로 연속 실패가 FAILURE_ALERT_THRESHOLD에 닿으면 한 번, 회복하면 한 번 알린다.

        Args:
            now: 장중 판정 기준 시각(테스트용). 미지정 시 현재 KST.
        """
        now = now or datetime.now(TimeZone.SEOUL.tz)
        updates: list[CellUpdate] = []

        # 블록 A: 환율(yfinance). 성공 시 국제 금(FDR × 환율)을 파생 — 국제 금은 환율에 의존.
        try:
            usd_krw = _finite(float(fetch_yfinance('KRW=X')['Close'].iloc[-1]))
            updates += [CellUpdate.data(row=USD_KRW_PRICE_ROW, value=usd_krw), CellUpdate.now(row=USD_KRW_PRICE_ROW)]
            self._fx_alert.succeeded(now)
            try:
                international_gold_price = _finite(float(fetch_finance_data_reader('GC=F')['Close'].iloc[-1] / 31.1 * usd_krw))
                updates += [CellUpdate.data(row=INTERNATIONAL_GOLD_PRICE_ROW, value=international_gold_price), CellUpdate.now(row=INTERNATIONAL_GOLD_PRICE_ROW)]
                self._international_gold_alert.succeeded(now)
            except Exception as e:  # noqa: BLE001 — best-effort 시트 갱신, 다른 소스는 계속돼야 함
                logger.warning("국제 금 시세 수집 실패, 건너뜀: %s", e)
                self._international_gold_alert.failed(now, e)
        except Exception as e:  # noqa: BLE001 — best-effort 시트 갱신, 다른 소스는 계속돼야 함
            logger.warning("환율(USD/KRW) 수집 실패, 국제 금까지 건너뜀: %s", e)
            self._fx_alert.failed(now, e)

        # 블록 B: 국내 금(KIS) — 독립, 장중만. 점검 시 HantuConnectionError/HTTP 오류 등.
        if _is_krx_gold_session(now):
            try:
                domestic_gold_price = _finite(float(self.hantu_api.get_stock_price(GOLD_TICKER_CODE).output.stck_prpr))
                updates += [CellUpdate.data(row=DOMESTIC_GOLD_PRICE_ROW, value=domestic_gold_price), CellUpdate.now(row=DOMESTIC_GOLD_PRICE_ROW)]
                self._domestic_gold_alert.succeeded(now)
            except Exception as e:  # noqa: BLE001 — best-effort 시트 갱신, 다른 소스는 계속돼야 함
                logger.warning("국내 금 시세(KIS) 수집 실패, 건너뜀: %s", e)
                self._domestic_gold_alert.failed(now, e)

        if updates:
            try:
                self.google_sheet_client.batch_update(updates)
            except Exception as e:
                self._sheet_alert.failed(now, e)
                raise
            self._sheet_alert.succeeded(now)


def _finite(value: float) -> float:
    """NaN/inf면 ValueError — 해당 소스를 실패로 처리해 그 셀만 스킵하게 한다.

    FDR은 야후 응답의 null을 NaN으로 그대로 넘긴다(yfinance는 NaN 행을 버림). 야후 GC=F 일봉이
    평일 05:00 UTC(14:00 KST) 롤오버 동안 null을 주면 NaN이 batch에 섞여 JSON 직렬화가 실패하고
    batch 전체(다른 소스 셀 포함)가 유실된다.
    """
    if not math.isfinite(value):
        raise ValueError(f"유효하지 않은 시세 값: {value}")
    return value


def _is_krx_gold_session(now: datetime) -> bool:
    """KRX 금시장 조회 구간(평일 09:00~15:40 KST) 여부. 공휴일은 판정하지 않는다."""
    kst = now.astimezone(TimeZone.SEOUL.tz)
    return kst.weekday() < 5 and GOLD_SESSION_START <= kst.time() <= GOLD_SESSION_END
