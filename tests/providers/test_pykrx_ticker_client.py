"""PykrxTickerClient 단위 테스트."""

from collections.abc import Callable
from datetime import date
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest
from tenacity import wait_none

from src.constants import AssetType
from src.providers.pykrx_daily_candle_client import PykrxDailyCandleClient
from src.providers.pykrx_fundamental_client import PykrxFundamentalClient
from src.providers.pykrx_ticker_client import EmptyPykrxResponseError, KrxAuthError, MarketCapRow, PykrxTickerClient, PykrxTickerInfo

_ETF_FETCH = "src.providers.pykrx_ticker_client.ETF_전종목기본종목.fetch"


def _etf_listing(*rows: tuple[str, object, str]) -> pd.DataFrame:
    """KRX ETF 전종목 기본정보 응답 (단축코드, 종목명, 상장일)."""
    return pd.DataFrame(rows, columns=["ISU_SRT_CD", "ISU_ABBRV", "LIST_DD"])


class TestPykrxTickerClient:
    """pykrx 호출 래퍼 단위 테스트 (pykrx.stock 함수 mock)."""

    def test_fetch_stock_tickers_returns_kospi_and_kosdaq_merged(self) -> None:
        """KOSPI/KOSDAQ 종목을 합쳐서 KR_STOCK으로 반환한다."""
        def fake_ticker_list(_: str, market: str) -> list[str]:
            return {"KOSPI": ["005930", "000660"], "KOSDAQ": ["035720"]}[market]

        def fake_ticker_name(code: str) -> str:
            return {"005930": "삼성전자", "000660": "SK하이닉스", "035720": "카카오"}[code]

        with (
            patch("src.providers.pykrx_ticker_client.stock.get_market_ticker_list", side_effect=fake_ticker_list),
            patch("src.providers.pykrx_ticker_client.stock.get_market_ticker_name", side_effect=fake_ticker_name),
        ):
            result = PykrxTickerClient().fetch_stock_tickers(base_date=date(2026, 5, 15))

        assert result == [
            PykrxTickerInfo(ticker="005930", name="삼성전자", asset_type=AssetType.KR_STOCK),
            PykrxTickerInfo(ticker="000660", name="SK하이닉스", asset_type=AssetType.KR_STOCK),
            PykrxTickerInfo(ticker="035720", name="카카오", asset_type=AssetType.KR_STOCK),
        ]

    def test_ETF_상장과_상폐가_재시작_없이_다음_조회에_반영된다(self) -> None:
        """pykrx `EtxTicker`는 프로세스 수명 동안 캐시된다 — KRX 응답만 가짜로 두고 실제 pykrx 경로로 확인한다."""
        def row(code: str, name: str, listed: str = "2020/01/02") -> dict[str, str]:
            return {"ISU_CD": f"KR7{code}", "ISU_SRT_CD": code, "ISU_ABBRV": name, "LIST_DD": listed}

        responses = [
            {"output": [row("069500", "KODEX 200"), row("111111", "상폐예정")]},
            {"output": [row("069500", "KODEX 200"), row("0193L0", "신규"), row("0200A0", "상장전", "2026/12/28")]},
        ]
        with patch("pykrx.website.krx.krxio.KrxWebIo.read", side_effect=responses):
            before = PykrxTickerClient().fetch_etf_tickers(base_date=date(2026, 12, 24))
            after = PykrxTickerClient().fetch_etf_tickers(base_date=date(2026, 12, 24))

        assert [i.ticker for i in before] == ["069500", "111111"]
        assert after == [
            PykrxTickerInfo(ticker="069500", name="KODEX 200", asset_type=AssetType.KR_ETF),
            PykrxTickerInfo(ticker="0193L0", name="신규", asset_type=AssetType.KR_ETF),
        ]

    @pytest.mark.parametrize("response", [{"output": []}, {}, ValueError("not JSON")], ids=["빈_목록", "output_없음", "JSON_아님"])
    def test_ETF_목록_조회_실패는_빈_목록이_아니라_예외다(self, response: object) -> None:
        """주식 목록은 정상인데 ETF만 빈 목록으로 넘어가면 기존 ETF가 전부 비활성화된다."""
        with patch("pykrx.website.krx.krxio.KrxWebIo.read", side_effect=[response]), pytest.raises(EmptyPykrxResponseError):
            PykrxTickerClient().fetch_etf_tickers(base_date=date(2026, 12, 24))

    def test_fetch_all_concatenates_stocks_and_etfs(self) -> None:
        """fetch_all은 주식 다음 ETF 순서로 합쳐서 반환한다."""
        with (
            patch(
                "src.providers.pykrx_ticker_client.stock.get_market_ticker_list",
                side_effect=lambda _, market: {"KOSPI": ["005930"], "KOSDAQ": ["000660"]}[market],
            ),
            patch(
                "src.providers.pykrx_ticker_client.stock.get_market_ticker_name",
                side_effect=lambda code: {"005930": "삼성전자", "000660": "SK하이닉스"}[code],
            ),
            patch(_ETF_FETCH, return_value=_etf_listing(("069500", "KODEX 200", "2002/10/14"))),
        ):
            result = PykrxTickerClient().fetch_all(base_date=date(2026, 5, 15))

        # 주식(KOSPI+KOSDAQ) 2개 + ETF 1개.
        assert len(result) == 3
        assert result[0].asset_type == AssetType.KR_STOCK
        assert result[-1] == PykrxTickerInfo(ticker="069500", name="KODEX 200", asset_type=AssetType.KR_ETF)

    def test_fetch_etf_tickers_dedupes_and_normalizes_missing_name(self) -> None:
        """KRX가 같은 단축코드 행을 중복 반환해도 ticker는 1번만 반환하고, 결측 종목명은 빈 문자열로 정규화한다."""
        listing = _etf_listing(("0193L0", "PLUS 인버스2X", "2026/05/11"), ("0193L0", "PLUS 인버스2X", "2026/05/11"), ("069500", float("nan"), "2002/10/14"))
        with patch(_ETF_FETCH, return_value=listing):
            result = PykrxTickerClient().fetch_etf_tickers(base_date=date(2026, 5, 15))

        assert [(i.ticker, i.name) for i in result] == [("0193L0", "PLUS 인버스2X"), ("069500", "")]

    @pytest.mark.parametrize(
        ("listing", "expected"),
        [(pd.Series({"0159M0": "신규상장"}), "신규상장"), (pd.DataFrame(), "")],
        ids=["목록_응답으로_보완", "보완도_실패"],
    )
    def test_앱_시작_후_상장된_종목명은_목록_응답으로_보완한다(self, listing: pd.Series | pd.DataFrame, expected: str) -> None:
        """pykrx `StockTicker`는 프로세스 수명 동안 캐시돼 신규 상장 종목을 모르고, 이름 대신 빈 DataFrame을 돌려준다.

        실제 pykrx 이름 조회 경로를 타서 "Empty DataFrame..." 문자열이 이름이 되지 않는지 확인한다.
        """
        with (
            patch("pykrx.website.krx.market.ticker.StockTicker") as cached,
            patch("src.providers.pykrx_ticker_client.stock.get_market_ticker_list", side_effect=lambda _, market: ["0159M0"] if market == "KOSDAQ" else []),
            patch("src.providers.pykrx_ticker_client.get_market_ticker_and_name", return_value=listing) as mocked,
        ):
            cached.return_value.get.return_value = None
            result = PykrxTickerClient().fetch_stock_tickers(base_date=date(2026, 12, 24))

        assert result == [PykrxTickerInfo(ticker="0159M0", name=expected, asset_type=AssetType.KR_STOCK)]
        mocked.assert_called_once_with("20261224", "KOSDAQ")

    def test_to_entity_maps_stock_info(self) -> None:
        """KR_STOCK PykrxTickerInfo가 Ticker 엔티티로 매핑된다."""
        info = PykrxTickerInfo(ticker="005930", name="삼성전자", asset_type=AssetType.KR_STOCK)

        entity = info.to_entity()

        assert entity.ticker == "005930"
        assert entity.name == "삼성전자"
        assert entity.asset_type == AssetType.KR_STOCK
        assert entity.data_source == "pykrx"

    def test_to_entity_maps_etf_info(self) -> None:
        """KR_ETF PykrxTickerInfo도 동일하게 매핑되며 asset_type만 달라진다."""
        info = PykrxTickerInfo(ticker="069500", name="KODEX 200", asset_type=AssetType.KR_ETF)

        entity = info.to_entity()

        assert entity.ticker == "069500"
        assert entity.name == "KODEX 200"
        assert entity.asset_type == AssetType.KR_ETF
        assert entity.data_source == "pykrx"

    def test_fetch_all_retries_and_raises_on_persistent_empty_response(self) -> None:
        """주식·ETF 모두 빈 응답이 지속되면 3회 재시도 후 EmptyPykrxResponseError raise."""
        original_wait = PykrxTickerClient.fetch_all.retry.wait  # type: ignore[attr-defined]
        PykrxTickerClient.fetch_all.retry.wait = wait_none()  # type: ignore[attr-defined]
        try:
            with (
                patch(
                    "src.providers.pykrx_ticker_client.stock.get_market_ticker_list",
                    return_value=[],
                ) as mock_market,
                patch(_ETF_FETCH, return_value=pd.DataFrame()) as mock_etf,
            ):
                with pytest.raises(EmptyPykrxResponseError):
                    PykrxTickerClient().fetch_all()

            # 3회 재시도 × (KOSPI + KOSDAQ) = 6번 호출
            assert mock_market.call_count == 6
            # ETF도 3회 재시도 × 1번 = 3번
            assert mock_etf.call_count == 3
        finally:
            PykrxTickerClient.fetch_all.retry.wait = original_wait  # type: ignore[attr-defined]

    def test_fetch_all_retries_pykrx_index_error_from_empty_business_day_response(self) -> None:
        """최근 영업일 조회 중 발생한 pykrx IndexError도 빈 응답으로 정규화해 재시도한다."""
        original_wait = PykrxTickerClient.fetch_all.retry.wait  # type: ignore[attr-defined]
        PykrxTickerClient.fetch_all.retry.wait = wait_none()  # type: ignore[attr-defined]
        try:
            with patch(
                "src.providers.pykrx_ticker_client.stock.get_market_ticker_list",
                side_effect=IndexError("index -1 is out of bounds for axis 0 with size 0"),
            ) as mock_market:
                with pytest.raises(EmptyPykrxResponseError) as exc_info:
                    PykrxTickerClient().fetch_all()

            assert mock_market.call_count == 3
            assert isinstance(exc_info.value.__cause__, IndexError)
        finally:
            PykrxTickerClient.fetch_all.retry.wait = original_wait  # type: ignore[attr-defined]

    def test_base_date_none_passes_through_to_pykrx(self) -> None:
        """base_date 미지정 시 None을 그대로 pykrx에 전달한다 (pykrx 자동 처리)."""
        with (
            patch("src.providers.pykrx_ticker_client.stock.get_market_ticker_list", return_value=[]) as mock_list,
            patch("src.providers.pykrx_ticker_client.stock.get_market_ticker_name"),
        ):
            PykrxTickerClient().fetch_stock_tickers()

        # KOSPI, KOSDAQ 두 시장 호출. 첫 인자가 None인지 확인.
        for call_args in mock_list.call_args_list:
            assert call_args.args[0] is None


class TestKrxLogin:
    """KRX 로그인 실패는 재시도로 회복되지 않으며, 빈 응답(장애·휴장일)으로 위장되면 안 된다."""

    @pytest.mark.parametrize(
        ("fetch", "data_api"),
        [
            (lambda: PykrxTickerClient().fetch_all(), "src.providers.pykrx_ticker_client.stock.get_market_ticker_list"),
            (lambda: PykrxFundamentalClient().fetch_by_date(date(2026, 12, 10)), "src.providers.pykrx_fundamental_client.stock.get_market_fundamental"),
            (lambda: PykrxDailyCandleClient().fetch_by_date(date(2026, 12, 10)), "src.providers.pykrx_daily_candle_client.stock.get_market_ohlcv"),
        ],
        ids=["ticker", "fundamental", "daily_candle"],
    )
    def test_로그인_실패시_데이터_조회_없이_즉시_KrxAuthError(
        self, krx_login: MagicMock, fetch: Callable[[], object], data_api: str,
    ) -> None:
        # pykrx는 비밀번호 만료(CD010) 등 로그인 실패를 예외 없이 세션 None으로만 알린다
        krx_login.return_value = None

        with patch(data_api) as mocked_api, pytest.raises(KrxAuthError):
            fetch()

        mocked_api.assert_not_called()
        krx_login.assert_called_once()  # 재시도 없음

    def test_로그인_응답_파싱_실패는_KRX_장애로_보고_재시도한다(self, krx_login: MagicMock) -> None:
        """KRX 장애로 로그인 응답이 JSON이 아니면 기존 빈 응답과 같은 재시도 정책을 탄다."""
        krx_login.side_effect = ValueError("Expecting value: line 1 column 1 (char 0)")
        original_wait = PykrxTickerClient.fetch_all.retry.wait  # type: ignore[attr-defined]
        PykrxTickerClient.fetch_all.retry.wait = wait_none()  # type: ignore[attr-defined]
        try:
            with pytest.raises(EmptyPykrxResponseError):
                PykrxTickerClient().fetch_all()
        finally:
            PykrxTickerClient.fetch_all.retry.wait = original_wait  # type: ignore[attr-defined]

        assert krx_login.call_count == 3


def _df_samsung() -> pd.DataFrame:
    return pd.DataFrame(
        {"종가": [51900], "시가총액": [309831714345000], "상장주식수": [5969782550]},
        index=pd.Index(["005930"], name="티커"),
    )


class TestFetchMarketCap:
    def test_컬럼을_MarketCapRow로_파싱한다(self, krx_login: MagicMock) -> None:
        with patch("src.providers.pykrx_ticker_client.stock.get_market_cap", return_value=_df_samsung()) as mocked:
            rows = PykrxTickerClient().fetch_market_cap(date(2026, 12, 11))

        assert rows[0] == MarketCapRow("005930", 51900.0, 309831714345000.0, 5969782550)
        mocked.assert_called_once_with("20261211", market="ALL")
        krx_login.assert_called()

    def test_전부_0인_휴장일_응답은_EmptyPykrxResponseError(self) -> None:
        zeros = pd.DataFrame({"종가": [0], "시가총액": [0], "상장주식수": [5969782550]}, index=pd.Index(["005930"], name="티커"))
        with patch("src.providers.pykrx_ticker_client.stock.get_market_cap", return_value=zeros) as mocked:
            with pytest.raises(EmptyPykrxResponseError):
                PykrxTickerClient().fetch_market_cap(date(2026, 12, 12))
        assert mocked.call_count == 1  # 휴장일 응답은 재시도하지 않는다

    def test_빈_응답은_재시도_후_EmptyPykrxResponseError(self) -> None:
        original_wait = PykrxTickerClient.fetch_market_cap.retry.wait  # type: ignore[attr-defined]
        PykrxTickerClient.fetch_market_cap.retry.wait = wait_none()  # type: ignore[attr-defined]
        try:
            with patch("src.providers.pykrx_ticker_client.stock.get_market_cap", return_value=pd.DataFrame()) as mocked:
                with pytest.raises(EmptyPykrxResponseError):
                    PykrxTickerClient().fetch_market_cap(date(2026, 12, 12))
            assert mocked.call_count == 3
        finally:
            PykrxTickerClient.fetch_market_cap.retry.wait = original_wait  # type: ignore[attr-defined]
