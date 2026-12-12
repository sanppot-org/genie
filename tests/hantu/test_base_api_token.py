"""HantuBaseAPI 토큰 캐시 테스트.

국내/해외 인스턴스가 같은 토큰 경로를 공유할 때 동시 갱신이 KIS 발급 1회로 수렴하고,
이후에는 파일을 읽지 않고 메모리 캐시를 쓰는지 검증.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
from pathlib import Path
import threading
import time

from src.config import HantuConfig
from src.hantu.domestic_api import HantuDomesticAPI
from src.hantu.overseas_api import HantuOverseasAPI


def _token_json(token: str) -> dict:
    expired = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    return {"access_token": token, "token_type": "Bearer", "expires_in": 86400, "access_token_token_expired": expired}


def _config(tmp_path: Path) -> HantuConfig:
    return HantuConfig().model_copy(update={"token_path": str(tmp_path / "token.json")})


def test_concurrent_refresh_issues_once_then_uses_memory_cache(tmp_path, mocker):
    config = _config(tmp_path)
    apis = [HantuDomesticAPI(config), HantuOverseasAPI(config)]  # 같은 토큰 경로 공유
    response = mocker.Mock(status_code=200)
    response.json.return_value = _token_json("new-token")

    def slow_post(*args: object, **kwargs: object):
        time.sleep(0.05)  # 발급 지연 동안 다른 스레드가 만료 상태를 보도록
        return response

    post = mocker.patch("requests.Session.post", side_effect=slow_post)
    barrier = threading.Barrier(8)

    def call(i: int) -> str:
        barrier.wait()
        return apis[i % 2]._get_token()

    with ThreadPoolExecutor(8) as pool:
        tokens = list(pool.map(call, range(8)))

    assert tokens == ["new-token"] * 8
    assert post.call_count == 1
    assert "new-token" in (tmp_path / "token.json").read_text()

    read_text = mocker.patch.object(Path, "read_text")
    assert apis[0]._get_token() == "new-token"
    read_text.assert_not_called()


def test_uses_valid_token_file_without_issuing(tmp_path, mocker):
    """다른 프로세스가 갱신해 둔 유효 토큰 파일은 재발급 없이 사용한다."""
    (tmp_path / "token.json").write_text(json.dumps(_token_json("file-token")))
    post = mocker.patch("requests.Session.post")

    assert HantuDomesticAPI(_config(tmp_path))._get_token() == "file-token"
    post.assert_not_called()
