"""스케줄러 작업 함수들

스케줄러에서 실행되는 모든 작업 함수들을 관리합니다.
"""

from datetime import date, datetime, timedelta
import logging
from time import sleep

from dependency_injector.wiring import Provide, inject

from src.bithumb.bithumb_api import BithumbApi
from src.collector.price_data_collector import GoogleSheetDataCollector
from src.common.google_sheet.cell_update import CellUpdate
from src.common.google_sheet.client import GoogleSheetClient
from src.common.slack.client import SlackClient
from src.constants import KST, MIN_ALLOCATED_BALANCE, RESERVED_BALANCE, AssetType
from src.container import ApplicationContainer
from src.database.database import Database
from src.database.ticker_repository import TickerRepository
from src.providers.krx_calendar import KrxCalendar
from src.providers.pykrx_fundamental_client import KrxClosedDayError
from src.providers.pykrx_ticker_client import EmptyPykrxResponseError
from src.report.reporter import Reporter
from src.scheduled_tasks.context import ScheduledTasksContext
from src.scheduled_tasks.scope import db_scoped, mark_rollback_only
from src.service.adjusted_candle_sync_service import AdjustedCandleSyncService
from src.service.buyback_sync_service import BuybackSyncService
from src.service.cancellation_sync_service import CancellationSyncService
from src.service.daily_candle_sync_service import DailyCandleSyncService
from src.service.dart_financial_collector import DartFinancialCollector, default_as_of_year, screening_universe
from src.service.dart_financial_normalizer import DartFinancialNormalizer
from src.service.dividend_sync_service import DividendSyncService
from src.service.financial_ratio_sync_service import FinancialRatioSyncService
from src.service.fundamental_sync_service import FundamentalSyncService
from src.service.income_statement_sync_service import IncomeStatementSyncService
from src.service.shareholder_screener.cached import CachedShareholderScreener
from src.service.ticker_sync_service import TickerSyncService
from src.service.treasury_stock_sync_service import TreasuryStockSyncService
from src.service.us_stock_daily_candle_service import UsDailyCandleSyncResult, UsStockDailyCandleService
from src.strategy.config import BaseStrategyConfig
from src.upbit.upbit_api import UpbitAPI

logger = logging.getLogger(__name__)


def _alert_if_all_failed(slack_client: SlackClient, label: str, attempted: int, failed: int, aborted: bool = False) -> None:
    """예외 없이 끝났어도 시도한 호출이 전부 실패했거나 연속 실패로 중단했으면 알린다.

    종목별 실패를 삼키는 sync는 외부 API가 통째로 막혀도 '완료'로 끝나 알림이 없다(2026-12-14 KIS 재무 API 전수 실패).
    """
    if aborted:
        slack_client.send_status(f"{label} 동기화: 연속 실패로 중단(호출 {attempted}건 중 {failed}건 실패) — 외부 API 장애 의심, 서버 로그 확인")
    elif attempted > 0 and failed == attempted:
        slack_client.send_status(f"{label} 동기화: 호출 {attempted}건 전부 실패 — 외부 API 장애 의심, 서버 로그 확인")


def _handle_abnormal_krx_response(
        slack_client: SlackClient, calendar: KrxCalendar, label: str, target_date: date, error: KrxClosedDayError | EmptyPykrxResponseError,
) -> None:
    """KRX의 빈 응답·전부 0 응답을 휴장일(info 로그)과 영업일 장애(알림)로 구분한다.

    영업일 여부를 확인하지 못하면 휴장일에 오지 않는 것으로 알려진 빈 응답만 알린다(휴장일은 전부 0인 row가 온다).
    """
    is_open: bool | None
    try:
        is_open = calendar.is_open(target_date)
    except Exception:
        logger.exception("KRX 영업일 확인 실패 date=%s", target_date)
        is_open = None

    if is_open or (is_open is None and isinstance(error, EmptyPykrxResponseError)):
        reason = "영업일인데 KRX 데이터 없음" if is_open else "KRX 데이터 없음, 영업일 여부 확인 불가"
        logger.error("%s 동기화 실패 date=%s reason=%s error=%s", label, target_date, reason, error)
        slack_client.send_status(f"{label} 동기화 실패 ({target_date}): {reason} — {error}")
    else:
        logger.info("%s 동기화 skip date=%s reason=%s", label, target_date, error)


@db_scoped
@inject
def run_strategies(
        context: ScheduledTasksContext = Provide[ApplicationContainer.tasks_context],
) -> None:
    """1분마다 실행될 전략 실행 함수 - 의존성 자동 주입"""
    try:
        balance = context.allocation_manager.get_allocated_amount()
        allocated_balance = (balance - RESERVED_BALANCE) / len(context.tickers)

        if allocated_balance < MIN_ALLOCATED_BALANCE:
            context.logger.info(f"잔고 부족으로 전략 실행 스킵. balance: {balance}, allocated: {allocated_balance}")
            context.healthcheck_client.ping()
            return

        for ticker in context.tickers:
            try:
                strategy_config = BaseStrategyConfig(
                    ticker=ticker,
                    total_balance=context.total_balance,
                    allocated_balance=allocated_balance,
                )

                volatility_strategy = context.create_volatility_strategy(config=strategy_config)

                try:
                    volatility_strategy.execute()
                except Exception as e:
                    context.logger.exception(f"에러 발생: {e}")
                    context.slack_client.send_status(
                        f"{ticker} 변동성 돌파 전략 에러 발생. log: {e}"
                    )

                sleep(0.5)
            except Exception as e:
                context.logger.error(f"{ticker} 전략 실행 실패: {e}", exc_info=True)
                context.slack_client.send_status(f"{ticker} 전략 실행 실패: {e}")

        # 헬스체크 ping 전송 (성공 시)
        context.healthcheck_client.ping()
    except Exception as e:
        context.logger.error(f"전략 실행 중 예외 발생: {e}", exc_info=True)
        context.slack_client.send_status(f"전략 실행 중 예외 발생: {e}")


@db_scoped
@inject
def check_upbit_status(
        upbit_api: UpbitAPI = Provide[ApplicationContainer.upbit_api],
        slack_client: SlackClient = Provide[ApplicationContainer.slack_client],
) -> None:
    """Upbit 상태 체크 - 의존성 자동 주입"""
    if not upbit_api.get_available_amount():
        slack_client.send_status("전략에 할당된 금액이 없거나, upbit에 접근할 수 없습니다.")
        raise SystemError


@db_scoped
@inject
def update_upbit_krw(
        upbit_api: UpbitAPI = Provide[ApplicationContainer.upbit_api],
        google_sheet_client: GoogleSheetClient = Provide[ApplicationContainer.data_google_sheet_client],
) -> None:
    """Upbit KRW 잔고를 Google Sheet에 기록 - 의존성 자동 주입

    Google Sheet의 (1, 2) 셀에 업데이트합니다.
    """
    amount = upbit_api.get_available_amount()
    row = 2
    google_sheet_client.batch_update(updates=[
        CellUpdate.data(row, amount),
        CellUpdate.now(row)
    ])


@db_scoped
@inject
def update_bithumb_krw(
        bithumb_api: BithumbApi = Provide[ApplicationContainer.bithumb_api],
        google_sheet_client: GoogleSheetClient = Provide[ApplicationContainer.data_google_sheet_client],
) -> None:
    """Bithumb KRW 잔고를 Google Sheet에 기록 - 의존성 자동 주입"""
    amount = bithumb_api.get_available_amount("KRW")
    row = 6
    google_sheet_client.batch_update(updates=[
        CellUpdate.data(row, amount),
        CellUpdate.now(row)
    ])


@db_scoped
@inject
def report(reporter: Reporter = Provide[ApplicationContainer.reporter]) -> None:
    """리포트 생성 - 의존성 자동 주입"""
    reporter.report()


@db_scoped
@inject
def update_data(
        price_data_collector: GoogleSheetDataCollector = Provide[ApplicationContainer.price_data_collector]) -> None:
    """구글 시트 데이터 업데이트 - 의존성 자동 주입"""
    price_data_collector.collect_price()


@db_scoped
@inject
def sync_kr_stock_tickers(
        service: TickerSyncService = Provide[ApplicationContainer.ticker_sync_service],
        slack_client: SlackClient = Provide[ApplicationContainer.slack_client],
) -> None:
    """한국 주식/ETF 종목 정보를 pykrx에서 가져와 DB와 동기화.

    pykrx 빈 응답은 client가 재시도 후 예외를 raise하므로, 여기서는 예외 발생 시
    Slack 알림만 처리한다.
    """
    try:
        result = service.sync_pykrx()
        logger.info(
            "한국 주식 종목 동기화 완료: inserted=%d, deactivated=%d, renamed=%d, reactivated=%d, unchanged=%d",
            result.inserted, result.deactivated, result.renamed, result.reactivated, result.unchanged,
        )
    except Exception as e:
        mark_rollback_only()
        logger.exception("한국 주식 종목 동기화 실패")
        slack_client.send_status(f"한국 주식 종목 동기화 실패: {e}")


@db_scoped
@inject
def sync_kr_stock_fundamentals(
        service: FundamentalSyncService = Provide[ApplicationContainer.fundamental_sync_service],
        slack_client: SlackClient = Provide[ApplicationContainer.slack_client],
        calendar: KrxCalendar = Provide[ApplicationContainer.krx_calendar],
) -> None:
    """일자별 KR 주식 펀더멘털 동기화 (장 마감 후, 평일).

    KRX의 빈 응답·전부 0 응답은 휴장일이면 info 로그만, 영업일이면 Slack 알림. 그 외 예외도 Slack 알림.
    """
    target_date = datetime.now(KST).date()
    try:
        result = service.sync(target_date)
        logger.info(
            "펀더멘털 동기화 완료 date=%s received=%d upserted=%d skipped_unmapped=%d",
            target_date, result.received, result.upserted, result.skipped_unmapped,
        )
    except (KrxClosedDayError, EmptyPykrxResponseError) as e:
        _handle_abnormal_krx_response(slack_client, calendar, "펀더멘털", target_date, e)
    except Exception as e:
        mark_rollback_only()
        logger.exception("펀더멘털 동기화 실패")
        slack_client.send_status(f"펀더멘털 동기화 실패 ({target_date}): {e}")


@db_scoped
@inject
def sync_kr_stock_dividends(
        service: DividendSyncService = Provide[ApplicationContainer.dividend_sync_service],
        slack_client: SlackClient = Provide[ApplicationContainer.slack_client],
) -> None:
    """KR 주식 배당 이력 동기화 (일 1회).

    최근 30일 ~ 향후 60일 범위로 호출 → 배당락일이 사전 공지된 분도 미리 수집.
    매일 멱등 UPSERT라 중복 호출에도 데이터 무결성 유지.

    단, from_date는 직전 12월까지 확장한다: 배당절차 개선 종목의 봄(1~6월) 결산배당을
    직전 회계연도로 귀속하려면 `(N-1)-12-31` 폐지 placeholder가 같은 응답 배치에 있어야 한다.
    배당은 저빈도·멱등 UPSERT라 광역 재조회 비용은 무시 가능.
    """
    today = datetime.now(KST).date()
    from_date = min(today - timedelta(days=30), date(today.year - 1, 12, 1))
    to_date = today + timedelta(days=60)
    try:
        result = service.sync(from_date, to_date)
        logger.info(
            "배당 동기화 완료 from=%s to=%s received=%d upserted=%d skipped_unmapped=%d skipped_invalid=%d",
            from_date, to_date, result.received, result.upserted,
            result.skipped_unmapped, result.skipped_invalid,
        )
    except Exception as e:
        mark_rollback_only()
        logger.exception("배당 동기화 실패")
        slack_client.send_status(f"배당 동기화 실패 ({from_date}~{to_date}): {e}")


@db_scoped
@inject
def sync_kr_stock_buybacks(
        service: BuybackSyncService = Provide[ApplicationContainer.buyback_sync_service],
        slack_client: SlackClient = Provide[ApplicationContainer.slack_client],
) -> None:
    """KR 주식 자기주식 취득·처분 공시 동기화 (주 1회, 매주 월요일 18:30 KST).

    DART 공시는 수시 발생 → 분기 폴링은 너무 느림. 주 1회 충분.
    최근 90일을 안전 buffer로 매번 호출 (수정·정정 공시 반영).
    """
    today = datetime.now(KST).date()
    from_date = today - timedelta(days=90)
    try:
        result = service.sync(from_date, today)
        logger.info(
            "자사주 공시 동기화 완료 from=%s to=%s tickers=%d received=%d upserted=%d skipped_failure=%d",
            from_date, today, result.tickers, result.received,
            result.upserted, result.skipped_failure,
        )
        _alert_if_all_failed(slack_client, "자사주 공시", result.tickers, result.skipped_failure)
    except Exception as e:
        mark_rollback_only()
        logger.exception("자사주 공시 동기화 실패")
        slack_client.send_status(f"자사주 공시 동기화 실패 ({from_date}~{today}): {e}")


@db_scoped
@inject
def sync_kr_stock_cancellations(
        service: CancellationSyncService = Provide[ApplicationContainer.cancellation_sync_service],
        slack_client: SlackClient = Provide[ApplicationContainer.slack_client],
) -> None:
    """KR 주식 주식소각결정 공시(자사주 소각) 동기화 (주 1회, 매주 월요일 19:30 KST).

    DART 공시는 수시 발생 → 분기 폴링은 너무 느림. 주 1회 충분.
    최근 90일을 안전 buffer로 매번 호출 (수정·정정 공시 반영). 멱등 UPSERT라 중복 호출 안전.
    초기 전종목 백필은 scripts/backfill_cancellations.py 사용.
    """
    today = datetime.now(KST).date()
    from_date = today - timedelta(days=90)
    try:
        result = service.sync(from_date, today)
        logger.info(
            "주식소각결정 동기화 완료 from=%s to=%s tickers=%d api_fail=%d rows_upserted=%d chunks_fail=%d",
            from_date, today, result.ticker_count, result.api_calls_failed,
            result.rows_upserted, result.chunks_failed,
        )
        _alert_if_all_failed(slack_client, "주식소각결정", result.api_calls_attempted, result.api_calls_failed)
    except Exception as e:
        mark_rollback_only()
        logger.exception("주식소각결정 동기화 실패")
        slack_client.send_status(f"주식소각결정 동기화 실패 ({from_date}~{today}): {e}")


@db_scoped
@inject
def sync_kr_stock_income_statements(
        service: IncomeStatementSyncService = Provide[ApplicationContainer.income_statement_sync_service],
        slack_client: SlackClient = Provide[ApplicationContainer.slack_client],
) -> None:
    """KR 주식 손익계산서 동기화 — DART 정기보고서 재무제표 (주 1회, 매주 월요일 19:00 KST).

    작년·올해 기간이 끝난 분기·반기·사업보고서를 최신순으로 수집(캐시된 키는 생략, 예산 3,000콜)한 뒤 정규화.
    예산이 모자라면 다음 주에 이어서 채운다. 과거 이력 백필은 scripts/backfill_income_statements.py.
    Slack 알림: 예외, 한도초과·점검·연속 실패 중단, 수집·정규화 실패 건수 > 0 (예산 소진은 정상 — 알림 없음).
    """
    try:
        result = service.sync()
        if result.broken:
            slack_client.send_status(f"손익계산서 동기화(DART) 경고: {result}")
    except Exception as e:
        mark_rollback_only()
        logger.exception("손익계산서 동기화 실패")
        slack_client.send_status(f"손익계산서 동기화 실패: {e}")


@db_scoped
@inject
def sync_kr_stock_financial_ratios(
        service: FinancialRatioSyncService = Provide[ApplicationContainer.financial_ratio_sync_service],
        slack_client: SlackClient = Provide[ApplicationContainer.slack_client],
) -> None:
    """KR 주식 재무비율(ROE·성장률·부채비율 등) 동기화 (주 1회, 매주 월요일 19:45 KST).

    재무는 분기/연간 갱신이라 주 1회로 충분. 증분 가드(skip_current)로 이미 최신 사업보고서를
    커버한 종목은 호출 생략. 청크 커밋이라 부분 진행도 보존되며 멱등 재실행 안전.
    초기 전종목 백필은 scripts/backfill_financial_ratios.py 사용.
    """
    try:
        result = service.sync(skip_current=True)
        logger.log(
            logging.ERROR if result.broken else logging.INFO,
            "재무비율 동기화 %s tickers=%d skipped_current=%d api_fail=%d rows_upserted=%d chunks_fail=%d",
            "중단" if result.aborted else "완료", result.ticker_count, result.skipped_current, result.api_calls_failed,
            result.rows_upserted, result.chunks_failed,
        )
        _alert_if_all_failed(slack_client, "재무비율", result.api_calls_attempted, result.api_calls_failed, result.aborted)
    except Exception as e:
        mark_rollback_only()
        logger.exception("재무비율 동기화 실패")
        slack_client.send_status(f"재무비율 동기화 실패: {e}")


@db_scoped
@inject
def sync_kr_stock_treasury_stocks(
        service: TreasuryStockSyncService = Provide[ApplicationContainer.treasury_stock_sync_service],
        slack_client: SlackClient = Provide[ApplicationContainer.slack_client],
) -> None:
    """KR 주식 자사주 보유 비율 동기화 (월 2회, 매월 1일/16일 18:00 KST).

    DART 정기보고서(사업/반기/Q1/Q3) 기반이라 갱신은 분기 1회뿐.
    월 2회 폴링으로 보고서 제출 지연 시 누락 방지.
    """
    target_date = datetime.now(KST).date()
    try:
        result = service.sync(target_date)
        logger.info(
            "자사주 동기화 완료 bsns_year=%d reprt_code=%s tickers=%d upserted=%d skipped_no_data=%d skipped_failure=%d",
            result.bsns_year, result.reprt_code, result.tickers,
            result.upserted, result.skipped_no_data, result.skipped_failure,
        )
        _alert_if_all_failed(slack_client, "자사주", result.tickers, result.skipped_failure)
    except Exception as e:
        mark_rollback_only()
        logger.exception("자사주 동기화 실패")
        slack_client.send_status(f"자사주 동기화 실패: {e}")


@db_scoped
@inject
def sync_kr_stock_daily_candles(
        service: DailyCandleSyncService = Provide[ApplicationContainer.daily_candle_sync_service],
        slack_client: SlackClient = Provide[ApplicationContainer.slack_client],
        calendar: KrxCalendar = Provide[ApplicationContainer.krx_calendar],
) -> None:
    """일자별 KR 주식 일봉 동기화 (장 마감 후, 평일).

    KRX의 빈 응답·전부 0 응답은 휴장일이면 info 로그만, 영업일이면 Slack 알림. 그 외 예외도 Slack 알림.
    """
    target_date = datetime.now(KST).date()
    try:
        result = service.sync(target_date)
        logger.info(
            "일봉 동기화 완료 date=%s received=%d upserted=%d skipped_unmapped=%d skipped_no_trade=%d",
            target_date, result.received, result.upserted,
            result.skipped_unmapped, result.skipped_no_trade,
        )
    except (KrxClosedDayError, EmptyPykrxResponseError) as e:
        _handle_abnormal_krx_response(slack_client, calendar, "일봉", target_date, e)
    except Exception as e:
        mark_rollback_only()
        logger.exception("일봉 동기화 실패")
        slack_client.send_status(f"일봉 동기화 실패 ({target_date}): {e}")


@db_scoped
@inject
def readjust_kr_stock_splits(
        service: AdjustedCandleSyncService = Provide[ApplicationContainer.adjusted_candle_sync_service],
        slack_client: SlackClient = Provide[ApplicationContainer.slack_client],
) -> None:
    """분할·병합 감지 후 해당 종목 수정주가 재보정 (일봉 동기화 직후, 평일).

    네이버 수정주가는 최신 기준 back-adjusted라 신규 분할 시 과거 adj_*가 소급 변경됨.
    최근 구간 raw 종가 급변 종목만 골라 전체 adj를 재백필한다. 후보가 없으면 no-op.
    """
    try:
        result = service.readjust_recent_splits()
        if result.api_attempted > 0:
            logger.info(
                "분할 감지 재보정 완료 candidates=%d updated=%d failed=%d rows=%d",
                result.api_attempted, result.tickers_updated, result.api_failed, result.rows_updated,
            )
            if result.failed_tickers:
                slack_client.send_status(
                    f"수정주가 재보정 일부 실패: {','.join(result.failed_tickers)}"
                )
    except Exception as e:
        mark_rollback_only()
        logger.exception("분할 감지 재보정 실패")
        slack_client.send_status(f"분할 감지 재보정 실패: {e}")


@db_scoped
@inject
def resync_all_adjusted_candles(
        service: AdjustedCandleSyncService = Provide[ApplicationContainer.adjusted_candle_sync_service],
        slack_client: SlackClient = Provide[ApplicationContainer.slack_client],
) -> None:
    """전종목 수정주가 재백필 안전망 (분기 1회, 새벽).

    일일 분할 감지가 놓친 케이스(임계 안쪽 소규모 이벤트·네이버 소스 사후 정정·
    미실행 구간)를 전수 재백필로 흡수. only_stale=False로 전 종목 overwrite(멱등).
    종목당 독립 커밋이라 커넥션을 churn하며, 장시간이라도 풀을 점유하지 않는다.
    """
    try:
        result = service.sync(only_stale=False)
        logger.info(
            "전종목 수정주가 안전망 완료 attempted=%d updated=%d failed=%d rows=%d partial=%d",
            result.api_attempted, result.tickers_updated, result.api_failed,
            result.rows_updated, result.partial_tickers,
        )
        if result.failed_tickers:
            slack_client.send_status(
                f"수정주가 안전망 일부 실패({len(result.failed_tickers)}종목): "
                f"{','.join(result.failed_tickers[:20])}"
            )
    except Exception as e:
        mark_rollback_only()
        logger.exception("전종목 수정주가 안전망 실패")
        slack_client.send_status(f"수정주가 안전망 실패: {e}")


# 이미 알린 데이터 끊긴 미국 종목 — 매일 반복 알림 방지. 프로세스 메모리라 재시작하면 다시 알린다.
_alerted_stale_us_tickers: set[str] = set()


def _alert_missing_us_candles(slack_client: SlackClient, result: UsDailyCandleSyncResult) -> None:
    """전 종목이 비면 외부 장애로, 일부 종목만 오래 끊겼으면 상장폐지 의심으로 알린다."""
    if result.empty_tickers and result.tickers_upserted == 0:
        slack_client.send_status(f"미국 일봉 동기화: {result.attempted}종목 전부 데이터 없음 — 외부 API 장애 의심, 서버 로그 확인")
        return
    new = {symbol: last for symbol, last in result.stale_tickers.items() if symbol not in _alerted_stale_us_tickers}
    _alerted_stale_us_tickers.intersection_update(result.stale_tickers)  # 회복한 종목은 다시 끊기면 알린다
    if new:
        names = ", ".join(f"{symbol}({f'마지막 {last}' if last else '일봉 없음'})" for symbol, last in list(new.items())[:20])
        slack_client.send_status(f"미국 일봉 7일 이상 데이터 없음({len(new)}종목): {names} — 상장폐지 여부를 확인하고 비활성화하세요")
        _alerted_stale_us_tickers.update(new)


@db_scoped
@inject
def sync_us_stock_daily_candles(
        service: UsStockDailyCandleService = Provide[ApplicationContainer.us_stock_daily_candle_service],
        slack_client: SlackClient = Provide[ApplicationContainer.slack_client],
) -> None:
    """미국 주식 일봉 EOD 증분 동기화 (미국장 마감 후, 화~토 07:30 KST).

    최근 5거래일을 멱등 UPSERT(휴장·실행 누락 방어). 종목별 독립 커밋이라
    일부 종목 실패는 배치를 막지 않고 failed로 집계 → Slack 알림.
    예외 없이 데이터가 없는 경우는 `_alert_missing_us_candles`가 알린다.
    """
    try:
        result = service.sync_recent()
        logger.info(
            "미국 일봉 동기화 완료 targets=%d attempted=%d failed=%d tickers_upserted=%d rows_upserted=%d",
            result.ticker_count, result.attempted, result.failed,
            result.tickers_upserted, result.rows_upserted,
        )
        if result.failed_tickers:
            slack_client.send_status(
                f"미국 일봉 동기화 일부 실패({result.failed}종목): {','.join(result.failed_tickers[:20])}"
            )
        _alert_missing_us_candles(slack_client, result)
    except Exception as e:
        mark_rollback_only()
        logger.exception("미국 일봉 동기화 실패")
        slack_client.send_status(f"미국 일봉 동기화 실패: {e}")


_DART_WEEKLY_BUDGET = 3000


@db_scoped
@inject
def collect_dart_financials_weekly(
        collector: DartFinancialCollector = Provide[ApplicationContainer.dart_financial_collector],
        normalizer: DartFinancialNormalizer = Provide[ApplicationContainer.dart_financial_normalizer],
        database: Database = Provide[ApplicationContainer.database],
        slack_client: SlackClient = Provide[ApplicationContainer.slack_client],
) -> None:
    """DART 재무 증분 수집 + 정규화 (주 1회). 최신 사업연도만, 일일 예산 3,000콜.

    수집 대상 = 활성 보통주(스팩 제외). 캐시된 키는 건너뛰므로 예산이 모자라도 다음 주에 이어서 채운다.
    정규화는 이번에 수집 대상이었던 종목만. Slack 알림: 인증 오류 등 예외, 한도초과·점검·연속 실패(errors) 중단,
    수집·정규화 실패 건수 > 0 (예산 소진은 정상 — 알림 없음).
    """
    year = default_as_of_year(datetime.now(KST).date())
    try:
        # 종목 조회는 짧은 독립 세션에서 끝낸다 — DART 호출(수 분) 동안 트랜잭션을 열어 두지 않는다(요청 세션 미사용).
        with database.session_scope() as session:
            stock_codes = screening_universe(TickerRepository(session).find_by_asset_type(AssetType.KR_STOCK))
        collected = collector.collect(stock_codes, [year], daily_budget=_DART_WEEKLY_BUDGET)
        normalized = normalizer.normalize(stock_codes)
        logger.info("DART 재무 수집 완료 year=%d %s | 정규화 %s", year, collected, normalized)
        if collected.stopped_reason in ("quota", "maintenance", "errors"):
            slack_client.send_status(f"DART 재무 수집 중단({collected.stopped_reason}): 다음 실행에서 재개 — {collected}")
        if collected.failed > 0 or normalized.failed > 0:
            slack_client.send_status(f"DART 재무 수집 경고: 수집 실패 {collected.failed}건, 정규화 실패 {normalized.failed}건 (다음 실행에서 재시도)")
    except Exception as e:
        mark_rollback_only()
        logger.exception("DART 재무 수집 실패")
        slack_client.send_status(f"DART 재무 수집 실패: {e}")


@inject
def warm_shareholder_screener(
        screener: CachedShareholderScreener = Provide[ApplicationContainer.shareholder_screener],
) -> None:
    """주주환원 스크리너 캐시 예열 — 첫 사용자 요청이 수십 초 계산(nginx 60s 타임아웃)을 겪지 않도록. 실패해도 raise하지 않는다."""
    try:
        result, _ = screener.get()
        logger.info("주주환원 스크리너 예열 완료 rows=%d snapshot_date=%s", len(result.rows), result.snapshot_date)
    except Exception:
        logger.exception("주주환원 스크리너 예열 실패")
