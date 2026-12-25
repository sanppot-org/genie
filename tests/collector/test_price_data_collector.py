"""GoogleSheetDataCollector.collect_price 부분 업데이트 테스트.

KIS 점검 등 외부 소스 장애 시에도 크래시하지 않고 성공한 소스만 시트에 갱신하는지 검증.
"""
from datetime import datetime, timedelta
import math
from unittest.mock import Mock

import pandas as pd
import pytest

from src.collector.price_data_collector import (
    DOMESTIC_GOLD_PRICE_ROW,
    INTERNATIONAL_GOLD_PRICE_ROW,
    USD_KRW_PRICE_ROW,
    GoogleSheetDataCollector,
)
from src.constants import TimeZone
from src.hantu.exceptions import HantuConnectionError

# 2026-06-19(금) KST 기준 장중 / 장외 시각
MARKET_OPEN = datetime(2026, 6, 19, 10, 0, tzinfo=TimeZone.SEOUL.tz)
AFTER_CLOSE = datetime(2026, 6, 19, 20, 0, tzinfo=TimeZone.SEOUL.tz)


def _close_df(value: float) -> pd.DataFrame:
    return pd.DataFrame({"Close": [value]})


class TestCollectPrice:
    def _make(self):
        hantu = Mock()
        sheet = Mock()
        return GoogleSheetDataCollector(hantu, sheet, Mock()), hantu, sheet

    def test_kis_failure_still_updates_fx_and_international(self, mocker):
        """국내 금(KIS) 실패 → 환율·국제 금 셀은 갱신되고 국내 금만 스킵, 예외 전파 없음."""
        collector, hantu, sheet = self._make()
        mocker.patch("src.collector.price_data_collector.fetch_yfinance", return_value=_close_df(1300.0))
        mocker.patch("src.collector.price_data_collector.fetch_finance_data_reader", return_value=_close_df(2400.0))
        hantu.get_stock_price.side_effect = HantuConnectionError("KIS 점검")

        collector.collect_price(now=MARKET_OPEN)

        sheet.batch_update.assert_called_once()
        rows = {u.row for u in sheet.batch_update.call_args[0][0]}
        assert USD_KRW_PRICE_ROW in rows
        assert INTERNATIONAL_GOLD_PRICE_ROW in rows
        assert DOMESTIC_GOLD_PRICE_ROW not in rows

    def test_fx_failure_skips_international_without_unbound_error(self, mocker):
        """환율(yfinance) 실패 → 국제 금도 스킵되고 UnboundLocalError 없음. 국내 금만 갱신."""
        collector, hantu, sheet = self._make()
        mocker.patch("src.collector.price_data_collector.fetch_yfinance", side_effect=Exception("yfinance 장애"))
        fdr = mocker.patch("src.collector.price_data_collector.fetch_finance_data_reader")
        hantu.get_stock_price.return_value.output.stck_prpr = "500000"

        collector.collect_price(now=MARKET_OPEN)

        rows = {u.row for u in sheet.batch_update.call_args[0][0]}
        assert rows == {DOMESTIC_GOLD_PRICE_ROW}
        fdr.assert_not_called()  # 환율 실패 시 국제 금 계산을 시도하지 않음

    def test_all_sources_fail_skips_batch_update(self, mocker):
        """성공한 소스가 하나도 없으면 batch_update를 호출하지 않는다."""
        collector, hantu, sheet = self._make()
        mocker.patch("src.collector.price_data_collector.fetch_yfinance", side_effect=Exception("장애"))
        hantu.get_stock_price.side_effect = HantuConnectionError("KIS 점검")

        collector.collect_price(now=MARKET_OPEN)

        sheet.batch_update.assert_not_called()

    def test_after_close_skips_kis_but_updates_fx(self, mocker):
        """장외 시간에는 국내 금(KIS)을 조회하지 않고 환율·국제 금만 갱신한다."""
        collector, hantu, sheet = self._make()
        mocker.patch("src.collector.price_data_collector.fetch_yfinance", return_value=_close_df(1300.0))
        mocker.patch("src.collector.price_data_collector.fetch_finance_data_reader", return_value=_close_df(2400.0))

        collector.collect_price(now=AFTER_CLOSE)

        hantu.get_stock_price.assert_not_called()
        rows = {u.row for u in sheet.batch_update.call_args[0][0]}
        assert rows == {USD_KRW_PRICE_ROW, INTERNATIONAL_GOLD_PRICE_ROW}

    def test_nan_close_skips_only_that_cell(self, mocker):
        """FDR(GC=F)이 마지막 Close를 NaN으로 주면(야후 일봉 롤오버, 평일 14:00 KST) 국제 금만 스킵.

        NaN이 시트로 넘어가면 JSON 직렬화가 실패해 batch 전체(환율·국내 금 포함)가 날아간다.
        """
        collector, hantu, sheet = self._make()
        mocker.patch("src.collector.price_data_collector.fetch_yfinance", return_value=_close_df(1300.0))
        mocker.patch("src.collector.price_data_collector.fetch_finance_data_reader", return_value=_close_df(float("nan")))
        hantu.get_stock_price.return_value.output.stck_prpr = "500000"

        collector.collect_price(now=MARKET_OPEN)

        updates = sheet.batch_update.call_args[0][0]
        assert {u.row for u in updates} == {USD_KRW_PRICE_ROW, DOMESTIC_GOLD_PRICE_ROW}
        assert all(not (isinstance(u.value, float) and math.isnan(u.value)) for u in updates)


class TestFailureAlert:
    """소스별 연속 30회 실패 시 1번, 회복 시 1번만 알린다."""

    @pytest.fixture
    def env(self, mocker):
        """모든 소스가 정상인 상태. run(n)은 1분 간격으로 n회 실행하고 그동안 나간 알림을 돌려준다."""
        hantu, sheet, slack = Mock(), Mock(), Mock()
        hantu.get_stock_price.return_value.output.stck_prpr = "500000"
        fx = mocker.patch("src.collector.price_data_collector.fetch_yfinance", return_value=_close_df(1300.0))
        intl = mocker.patch("src.collector.price_data_collector.fetch_finance_data_reader", return_value=_close_df(2400.0))
        collector = GoogleSheetDataCollector(hantu, sheet, slack)
        clock = [MARKET_OPEN]

        def run(times: int) -> list[str]:
            slack.reset_mock()
            for _ in range(times):
                try:
                    collector.collect_price(now=clock[0])
                except ConnectionError:  # 시트 쓰기 실패는 기존처럼 스케줄러로 전파된다
                    pass
                clock[0] += timedelta(minutes=1)
            return [c.args[0] for c in slack.send_status.call_args_list]

        return Mock(run=run, clock=clock, fx=fx, intl=intl, gold=hantu.get_stock_price, sheet=sheet.batch_update)

    @pytest.mark.parametrize(("source", "label"), [("fx", "환율"), ("intl", "국제 금"), ("gold", "국내 금"), ("sheet", "시트 쓰기")])
    def test_alerts_once_at_30_consecutive_failures_and_once_on_recovery(self, env, source, label):
        getattr(env, source).side_effect = ConnectionError("boom")
        assert env.run(29) == []
        [alert] = env.run(1)
        assert label in alert and "06-19 10:00" in alert and "30회" in alert and "boom" in alert
        assert env.run(40) == []

        getattr(env, source).side_effect = None
        [recovered] = env.run(5)
        assert label in recovered and "회복" in recovered and "06-19 10:00" in recovered

    def test_short_daily_nan_is_silent_and_count_resets_on_success(self, env):
        """국제 금은 거의 매일 약 10분 NaN — 여러 번 반복돼도 알리지 않는다."""
        for _ in range(4):
            env.intl.return_value = _close_df(float("nan"))
            assert env.run(10) == []
            env.intl.return_value = _close_df(2400.0)
            assert env.run(1) == []

    def test_closed_session_neither_counts_nor_resets_domestic_gold(self, env):
        """장외엔 국내 금을 조회하지 않으므로 실패도 회복도 아니다 — 다음 장에서 이어 센다."""
        env.gold.side_effect = HantuConnectionError("KIS 점검")
        assert env.run(29) == []
        env.clock[0] = AFTER_CLOSE
        assert env.run(60) == []
        env.clock[0] = MARKET_OPEN + timedelta(days=3)  # 다음 월요일
        assert len(env.run(1)) == 1
