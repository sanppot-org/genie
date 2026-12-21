# 인프라 정보

## 주의사항

- 서버 접속 시 조회만 하고 수정,삭제 등 쓰기 작업은 임의로 금지. 항상 사용자의 허락을 구한다.
- 서버 전체 구성(방화벽, 백업, 다른 서비스)은 비공개 저장소 `sandropark/infra`의 `infra/INFRA.md`가 기준이다.

## 서버

- OCI `arm` (Tailscale 이름 `oci`, Tailscale IP `100.69.81.108`). genie 앱과 DB(TimescaleDB)가 같은 서버에 있다.
- 접속 방법: Tailscale 연결 후 `ssh -i ~/.ssh/oci-arm.key ubuntu@100.69.81.108` — 인터넷에 열린 포트는 없다(공인 SSH 불가).
- 앱 경로: `/home/ubuntu/genie-app` (`/home/ubuntu/genie`는 TimescaleDB docker compose용 폴더로 따로 있다)

## 배포 구조

- 태그 `v*.*.*` push → **arm의 `genie-autodeploy.timer`가 1분마다 새 태그를 확인**해서 배포한다 (GitHub Actions는 쓰지 않음):
  1. `git fetch --tags` → 태그 체크아웃 → `config` 서브모듈 업데이트
  2. 서버에서 `web/` 빌드 (`NEXT_PUBLIC_API_BASE_URL=""` + `pnpm build` → `web/out/`) → `/var/www/genie/`로 복사
  3. 백엔드 `deploy.sh` 실행 (uv sync + alembic + `genie.service` 설치 + restart, 실패 시 롤백)
- 앱의 #genie-status 실패·오류 알림(`SlackClient.send_status`)은 선택 환경변수 `ORCA_ALERT_WEBHOOK_URL`이 있으면 그 주소로도 `{"source":"genie","text":..,"at":<KST ISO>}`를 POST한다(5초 타임아웃, 실패 시 WARNING 로그만). 비밀값이라 저장소·`config/`에 넣지 말고 arm의 `/home/ubuntu/.config/genie/secrets.env`(`genie.service`의 `EnvironmentFile`, 권한 600)에만 둔다.
- 슬랙(`SLACK_WEBHOOK_URL_GENIE_STATUS`)으로 배포 시작·성공·실패를 알린다. 태그 하나는 한 번만 시도한다(실패하면 고쳐서 새 태그).
- 안전장치: 태그의 `genie.service`가 `/home/ubuntu/genie-app`을 가리키지 않으면 배포하지 않는다.
- 로그: `journalctl -u genie-autodeploy` / 스크립트·유닛은 `sandropark/infra`의 `infra/servers/arm/genie-autodeploy/`
- 백엔드: `genie.service` (systemd, uvicorn `0.0.0.0:8000` — 공인 쪽은 방화벽이 막고 Tailscale로만 닿음)
- 프론트: nginx가 `127.0.0.1:8300`에서 `/var/www/genie` 정적 서빙 + `/api/*`, `/health`를 백엔드로 reverse proxy
- 접근: **`https://oci.tail887aec.ts.net:8443`** (Tailscale Serve → nginx :8300, Tailscale 연결된 기기에서만)

## 서버 1회 수동 셋업 (genie 프론트)

```bash
# 1. 정적 파일 디렉토리 생성 + 소유권
sudo mkdir -p /var/www/genie
sudo chown -R ubuntu:ubuntu /var/www/genie

# 2. nginx config 적용 (repo의 infra/nginx/genie.conf 참조)
sudo cp /home/ubuntu/genie-app/infra/nginx/genie.conf /etc/nginx/sites-available/genie
sudo ln -sf /etc/nginx/sites-available/genie /etc/nginx/sites-enabled/genie
sudo rm -f /etc/nginx/sites-enabled/default

# 3. 문법 검사 + reload, tailnet 공개
sudo nginx -t && sudo systemctl reload nginx
sudo tailscale serve --bg --https=8443 http://127.0.0.1:8300
```

## 사용 포트

- 8000: uvicorn (Tailscale·localhost에서만 닿음)
- 127.0.0.1:8300: nginx (genie 프론트) → Tailscale Serve `:8443`
- 5432: TimescaleDB (`127.0.0.1`, `100.69.81.108`에만 바인딩)
