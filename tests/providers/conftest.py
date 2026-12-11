"""providers 테스트 공통 fixture."""

from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def krx_login() -> Iterator[MagicMock]:
    """`ensure_krx_login`이 실제 KRX 로그인을 하지 않도록 로그인 성공 세션으로 고정한다.

    로그인 실패를 검증하는 테스트는 이 fixture를 받아 `return_value`/`side_effect`를 바꾼다.
    """
    with patch("src.providers.pykrx_ticker_client.get_auth_session", return_value=MagicMock()) as mocked:
        yield mocked
