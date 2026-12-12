# 주주환원 우량주 스크리너

KOSPI·KOSDAQ 상장사 전체의 최근 N년(기본 10년) 재무로 주주환원 지표를 계산해 **통과 / 탈락 / 데이터 부족**으로 분류하고, 종목별 탈락 사유를 `results.xlsx`로 출력한다. 매수 추천이 아니라 장기투자 후보를 좁히는 1차 필터다.

- 설계 문서: [docs/superpowers/specs/2026-12-12-shareholder-return-screener-design.md](./superpowers/specs/2026-12-12-shareholder-return-screener-design.md)
- 결정 기록: `SOT/decisions.md`의 "2026-12-12: 주주환원 스크리너"
- 데이터 흐름: DART 원본(JSONB) 캐시 `dart_raw_reports` → 정규화 `stock_annual_financials` → 스크리너(읽기 전용) → 엑셀

## 1. 설치

```bash
uv sync    # openpyxl, pyyaml 포함
```

### DART 인증키

1. https://opendart.fss.or.kr 에서 인증키 신청.
2. `config/genie/.env`에 추가 (코드·문서에 키를 적지 않는다).

```bash
DART_API_KEY=<발급받은 키>
```

`OpenDartConfig`가 환경 변수 `DART_API_KEY`를 읽는다.

### KRX 계정 (시가총액용)

시가총액은 pykrx로 조회하며 KRX 로그인이 필요하다. OS 환경 변수로 설정한다.

```bash
export KRX_ID=<KRX 아이디>
export KRX_PW=<KRX 비밀번호>
```

KRX 조회가 실패해도 스크리닝은 계속되지만, 해당 종목의 시장 지표(시가총액·PER·PBR·주주환원수익률)는 결측이 되고 플래그 `시세 없음`이 붙는다. 비밀번호가 만료되면 전 종목이 이렇게 되므로 먼저 확인한다.

## 2. 실행

수집(DB 쓰기)과 스크리닝(DB 읽기 전용)은 별도 스크립트다. `screen.py`는 수집하지 않는다.

> **DB 쓰기 전 확인**: 수집·마이그레이션은 prod DB를 가리킬 수 있다. 먼저 대상 호스트를 확인하고 승인을 받은 뒤 실행한다.
> `uv run python -c "from src.config import DatabaseConfig; print(DatabaseConfig().database_url)"`

### 권장 순서: 샘플 → 전체

```bash
# 1) 샘플 소수 종목 수집 (호출 약 40회/종목)
uv run python scripts/collect_dart_financials.py --tickers 005930,105560,033780,035720

# 2) 샘플 스크리닝 + 종목별 원자료 표 출력 → 사업보고서와 직접 대조
uv run python scripts/screen.py --tickers 005930,105560,033780,035720

# 3) 매핑 규칙을 고쳤다면 DART 재호출 없이 재정규화
uv run python scripts/collect_dart_financials.py --tickers 005930,105560,033780,035720 --normalize-only

# 4) 전체 백필 (일 예산 안에서 며칠에 걸쳐 반복 실행, 캐시된 건은 건너뜀)
uv run python scripts/collect_dart_financials.py

# 5) 전체 스크리닝
uv run python scripts/screen.py --charts
```

### `collect_dart_financials.py`

| 옵션 | 기본값 | 설명 |
|---|---|---|
| `--years` | 10 | `as_of_year` 포함 직전 N년 (N+1개 연도) |
| `--as-of-year` | 오늘 기준 `default_as_of_year` | 최신 사업연도. 4월 1일 이후면 올해−1, 이전이면 올해−2 |
| `--tickers` | 전체 | 쉼표 구분 종목코드. 지정 시 이 코드만(순서 유지) |
| `--budget` | 15000 | 일일 DART 호출 예산 |
| `--refresh` | 끔 | 캐시를 무시하고 재조회 |
| `--normalize-only` | 끔 | 수집 없이 저장된 원본만 정규화 |

전체 대상은 활성 KR_STOCK 보통주(우선주·스팩 제외)이며 시가총액 내림차순 회사 단위로 처리한다.

### `screen.py`

| 옵션 | 기본값 | 설명 |
|---|---|---|
| `--market` | `kr` | `kr`만 구현. `us`는 "미국 시장은 아직 구현되지 않았습니다"로 종료 |
| `--years` | 10 | 지표 기간 N (양의 정수) |
| `--config` | 내장 기본 설정 | 설정 YAML 경로 |
| `--tickers` | 전체 | 쉼표 구분 종목코드. 지정 시 종목별 원자료 표를 콘솔에 출력 |
| `--as-of-year` | `default_as_of_year` | 기준 사업연도 |
| `--output` | `results.xlsx` | 출력 파일 (`results*.xlsx`는 `.gitignore`) |
| `--charts` | 끔 | 통과 종목 EPS·DPS·주식수 추이 PNG를 `<output 폴더>/charts/`에 저장 |

`--tickers`로 지정한 코드가 결과에 없으면 stderr로 `경고: 결과에 없는 종목: ...`을 출력한다.

### 출력

`results.xlsx` 시트 4개: **통과**(종합점수 내림차순), **전체**(기준별 판정·분류·탈락 사유), **데이터 부족·플래그**, **연도별 원자료**(원값·보정값·연결/별도·매칭 계정·접수번호 `rcept_no`; 통과 종목, `--tickers` 실행 시 지정 종목 전부).
콘솔에는 전체 종목 수, 분류별 수, 기준별 탈락 수, 최종 통과 수를 출력한다. `--tickers` 실행 시 원자료 표는 쉼표 포함 전체 값(원 단위)으로 출력한다.

### 주간 증분 job

`collect_dart_financials_weekly`: **매주 토요일 06:00**, 일 예산 **3,000회**, **최신 사업연도만** 미수집분을 수집·정규화한다(스케줄러 활성 환경에서만). 유니버스 조회는 짧은 별도 DB 세션으로 하며, DART 호출 중에는 트랜잭션을 열어 두지 않는다.

## 3. 지표 정의

Y = 회사별 최신 사업연도, N = `--years`(기본 10). 주당값·주식수는 액면분할·무상증자 보정값(연도별 자기 사업보고서의 당기값 기준).

| # | 지표 | 정의 |
|---|---|---|
| 1 | DPS 감소 횟수 | Y−N+1..Y 각 연도에서 DPS가 전년보다 감소한 해의 수 |
| 2 | DPS CAGR | (DPS_Y / DPS_{Y−N})^(1/N) − 1 |
| 3 | 지배주주순이익 CAGR, EPS CAGR, EPS 감소 횟수 | 같은 방식. EPS CAGR − 순이익 CAGR이 3%p(`eps_vs_income_gap_flag`)를 넘으면 플래그 `자사주 효과 위주 성장` |
| 4 | 주식수 변화율(5년) | 발행주식총수_Y / 발행주식총수_{Y−5} − 1. 유통주식수 기준도 참고 표시 |
| 5 | ROE 5년 평균 | 각 연도 지배주주순이익 ÷ 평균 지배주주지분((t + t−1)/2)의 산술평균 |
| 6 | 배당성향 | 최근: 배당총액_Y / 지배주주순이익_Y. 5년: Σ배당총액 / Σ지배주주순이익 |
| 7 | FCF | 영업현금흐름 − CAPEX |
| 8 | 환원/FCF(5년) | Σ(배당총액 + 자사주 매입액) / ΣFCF. ΣFCF ≤ 0이면 계산 불가 |
| 9 | 순차입금 변화(5년) | 순차입금_Y − 순차입금_{Y−5} 및 지배주주지분 대비 비율 (표시 전용) |
| 10 | 주주환원율 | (배당총액 + 순자사주매입) / 지배주주순이익. 순자사주매입 = 매입 − 처분. 5년 합계 비율도 표시 |
| 11 | 주주환원수익률 | (배당총액 + 순자사주매입) / 현재 시가총액(보통주+우선주) |
| 12 | PER, PBR, PER 비교 | PER = 현재 보통주 종가 / (EPS_Y × 보정계수). PBR = 현재 시가총액 / 지배주주지분_Y. 5년 평균 PER 대비 현재 PER 비율 |
| 13 | (미국) 주식보상비용 ÷ 자사주 매입액 | 한국은 칸만, 값 없음 |

### 구현 중 확정한 규칙 (스펙에 없던 것)

- **감소 판정 허용오차**: DPS·EPS 감소는 `cur < prev − |prev|×0.5%`일 때만 센다(분할 보정 반올림 노이즈 흡수).
- **윈도우 끝점·결측**: 윈도우 양 끝(Y−N 또는 Y)이 결측이거나 유효 비교가 0개면 감소 횟수와 5년 ROE는 **데이터 부족**. 내부 결측은 `max_missing_years`까지만 허용한다.
- **최신 연도 Y**: as_of 이하에서 **재무제표가 있는** 마지막 해. 배당·주식수만 있는 행은 건너뛴다. Y ≠ as_of이면 플래그 `최신연도 결측(as_of)`.
- **연결/별도**: 윈도우 안에서 fs_div가 바뀌면 플래그 `연결/별도 전환(YYYY)`.
- **주식수(stockTotqySttus)**: 보고서 `000`에서 `tesstk_co`가 `-`이면 자기주식수 0, `istc_totqy`가 `-`이면 결측 + 플래그.
- **자기주식 현금흐름 계정**: 계정명은 "의" 유무와 무관하게 매칭(`자기주식의?취득` / `자기주식의?처분`).
- **보정계수**: 결산일 이전 10일 이내 마지막 거래일의 adj_close/close. 시가총액은 보통주+매핑된 우선주 주식수를 가장 최근 영업일(최대 7일 소급)로 계산한다.
- **무배당**: 배당 보고서가 있고 DPS가 `-`이면 0, 보고서 자체가 없으면 결측 + 플래그 `배당사항 없음`.

## 4. 설정 (`src/service/shareholder_screener/default_config.yaml`)

`--config`로 다른 YAML을 지정할 수 있다. 각 기준은 `enabled`로 on/off.

| 항목 | 기본값 | 설명 |
|---|---|---|
| `years` | 10 | 지표 기간 |
| `dart.daily_budget` | 15000 | 일 DART 호출 예산 |
| `dart.min_interval_sec` | 0.2 | 호출 간 최소 간격 |
| `criteria.dps_decline_years_max` | 1 | DPS 감소 횟수 상한 |
| `criteria.earnings_cagr_min` | 0.05 | 지배주주순이익·EPS CAGR 둘 다 |
| `criteria.share_count_change_5y_max` | 0.0 | 5년 주식수 변화율 상한 |
| `criteria.roe_avg_5y_min` | 0.10 | 5년 평균 ROE 하한 |
| `criteria.payout_ratio_range` | [0.20, 0.60] | 최근 연도 배당성향 범위 |
| `criteria.return_to_fcf_5y_max` | 1.0 | 환원/FCF 상한 (금융업 미적용) |
| `criteria.min_market_cap` | 꺼짐 | 최소 시가총액(원) |
| `uncomputable_policy` | `fail` | CAGR·비율 계산 불가 시 `fail` 또는 `skip` |
| `max_missing_years` | 1 | 윈도우 내부 결측 허용 연수 |
| `eps_vs_income_gap_flag` | 0.03 | `자사주 효과 위주 성장` 플래그 임계 |
| `split_detection_band` | [0.67, 1.5] | 분할·병합 판정 밴드 |
| `net_debt.include_lease` | false | 순차입금에 리스부채 포함 |
| `financial_sector.*` | 키워드·접두 `64/65/66`, 제외 `64992` | 금융업 판별 |
| `scoring.weights` | dps_cagr 0.2, eps_cagr 0.2, roe_avg_5y 0.2, shareholder_yield 0.2, share_count_change_5y 0.1, per_vs_5y_avg 0.1 | 통과 종목 백분위 × 가중치 |

### 판정

- 기준별: 통과 / 탈락 / 미적용(꺼짐·금융업 예외) / 데이터 부족.
- 분류: 데이터 부족 기준이 하나라도 있으면 **데이터 부족**, 아니면 탈락이 하나라도 있으면 **탈락**, 아니면 **통과**.
- 탈락 사유는 `; `로 연결 (예: `DPS 감소 3회; ROE 7.8%; 주식수 +4.2%`).
- 점수는 통과 종목끼리 지표별 백분위(방향 반영) × 가중치. 값 없는 지표는 빼고 나머지 가중치를 재정규화해 0~100점.
- 금융업: 업종명 키워드 또는 산업코드 접두로 판별, **KSIC 64992(지주회사)는 제외**. FCF·환원/FCF 기준 미적용 + 플래그 `금융업`. 리츠는 포함하되 플래그 `리츠`, 스팩·우선주는 대상에서 제외.

## 5. 알려진 한계 / 확인 필요

- **DART 데이터는 2015년 이후만** 제공된다. 수정주가는 2014년~이므로 그 이전 결산일은 보정 불가(`분할 보정 불가`, g=1).
- **계정명 편차**: 회사마다 계정 ID·이름이 달라 일부 필드가 미매칭일 수 있다. 미매칭은 NULL + 플래그 `계정 미매칭: <필드>`이며 매칭된 계정과 접수번호는 원자료 시트에 남는다. 원본은 DB에 보존되므로 매핑을 고치면 `--normalize-only`로 재정규화한다.
- **DART 일 한도 미확인**. 기본 예산 15,000회/일, 간격 0.2초는 보수적 가정이다. `020`(한도 초과)·`800`(점검)은 즉시 중단하고 다음 실행이 이어받는다. 보통주 약 2,500개사 × 약 35회 ≈ 8.5만 회로 **전체 백필은 약 6일**.
- **비12월 결산**: 연도 키는 DART `bsns_year`를 그대로 쓴다. 플래그 `비12월결산(M월)`. 결산월 변경 단기 사업연도의 `bsns_year`는 샘플로 확인이 필요하다.
- **금융업·리츠**: 금융업은 FCF 기준을 적용하지 않고 전용 기준은 자리만(`financial_criteria: {}`). 리츠는 배당성향 구조가 달라 대부분 탈락한다.
- **미국 미구현**: `--market us`는 종료한다. DataProvider 자리와 지표 13번 칸만 있다.
- **확인 필요 (prod 샘플 실행에서 확정)**:
  - `tickers.industry_code` 형식과 금융업 키워드(`default_config.yaml`의 값은 가정).
  - `alotMatter` 배당 행 라벨 변형.
  - EPS 동률 시 우선주 행이 선택되는지.
  - DART 일 호출 한도.
  - 결산월 변경 단기 사업연도의 `bsns_year`.
  - 감소 허용오차 0.5%가 실제 보정 노이즈를 충분히 덮는지.
  - 수정주가의 유상증자 권리락 반영 여부(주식수 비율 교차확인으로 우회하지만 샘플 검증 필요).
