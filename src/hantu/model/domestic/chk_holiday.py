"""국내휴장일조회(chk-holiday) 모델.

TR_ID: CTCA0903R — KIS 원장서비스와 연관돼 있어 1일 1회 호출을 권장한다(공식 샘플 `chk_holiday.py`).
"""

from pydantic import BaseModel, Field


class RequestHeader(BaseModel):
    """요청 헤더."""

    content_type: str = Field(default="application/json; charset=utf-8", alias="Content-Type")
    authorization: str
    appkey: str
    appsecret: str
    tr_id: str = "CTCA0903R"
    custtype: str = "P"  # 개인


class RequestQueryParam(BaseModel):
    """요청 쿼리 파라미터."""

    BASS_DT: str  # 기준일자 YYYYMMDD
    CTX_AREA_FK: str = ""
    CTX_AREA_NK: str = ""


class HolidayOutput(BaseModel):
    """일자별 개장 여부. 응답은 기준일자부터 여러 날짜를 담는다. 쓰지 않는 필드는 무시."""

    bass_dt: str = Field(description="기준일자 YYYYMMDD")
    opnd_yn: str = Field(description="개장일여부 (Y/N)")


class ResponseBody(BaseModel):
    """API 응답 바디."""

    output: list[HolidayOutput]
