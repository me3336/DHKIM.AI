# 특허관리 웹 (patent_web)

사내망에서 쓰는 **지식재산권(특허·실용신안·상표·디자인) 관리 웹**입니다.
기존 엑셀 `최신지식재산권현황.xlsm`(특허현황·결제현황 원장·대사·기한관리 시트)을 그대로 가져와
목록·상세·비용 원장·연차료 기한·대사·발명자 포상·통계를 브라우저에서 관리하고, 다시 엑셀로 내보낼 수 있습니다.

- 서버 PC 1대(Windows, Python 3.12) + 다른 PC 는 크롬/엣지로 `http://<서버IP>:8573` 접속
- 데이터: `data\patent.db`(SQLite) · 첨부 · 내보내기 · 자동 백업 — **`data\` 와 `instance\` 는 git 에 올리지 않습니다**
- 권한: 계정 없이 3단계(조회 / 재경 / 관리자)를 암호로 전환. 조회 권한 응답에는 비용·포상 금액·개인연락처가 들어가지 않습니다.

## 빠른 시작

```
install.bat                                              (가상환경·패키지·DB 생성)
.venv\Scripts\python.exe manage.py set-passcode admin    (관리자 암호)
.venv\Scripts\python.exe manage.py set-passcode finance  (재경 암호)
.venv\Scripts\python.exe manage.py import "D:\특허\...\최신지식재산권현황(26.11).xlsm"
run.bat                                                  (http://localhost:8573)
```

## exe 로 실행 (Python 설치 불필요)

`build_exe.bat` 을 실행하면 이 폴더에 **`특허관리.exe`**(단일 파일, 약 17MB)가 만들어집니다.

- `특허관리.exe` 더블클릭 → 서버 시작 + 브라우저가 `http://localhost:8573` 으로 자동 열림. **검은 창을 닫으면 서버 종료.**
- 데이터는 **exe 와 같은 폴더의 `data\`, `instance\`** 를 사용합니다. 다른 PC/서버로 옮길 때는 `특허관리.exe` + `data\` + `instance\` 를 함께 복사하세요.
- 관리 명령도 exe 로 실행 가능: `특허관리.exe set-passcode admin`, `특허관리.exe backup`, `특허관리.exe import "<xlsm 경로>"`
- 브라우저 자동 열기를 끄려면 `특허관리.exe --no-browser`
- 포트를 바꾸려면 `instance\config.toml` 에 `port = 번호` 를 적고 다시 실행 (기본 8573)

상시 운영(Windows 서비스 등록·방화벽)은 `scripts\install_service.bat` — 자세한 내용은 운영 안내 참고.

## 문서

| 문서 | 내용 |
|---|---|
| [README_운영.md](README_운영.md) | 설치·실행·서비스 등록·백업/복원·서버 이전·문제 해결 (운영 담당자용) |
| [docs/DESIGN.md](docs/DESIGN.md) | 원본 엑셀 구조, DB 스키마, 비용·기한·대사 업무 규칙, 권한, 화면 설계 (개발용) |

## 개발

- 파이썬은 반드시 `.venv\Scripts\python.exe` 사용
- 테스트: `.venv\Scripts\python.exe -m pytest tests -q`
  (`PATENT_XLSM` 환경변수에 실제 원본 경로를 넣으면 원본 대비 행 단위 비용·대사·건수표·기한 패리티 검사도 실행)
- 구조: `app/`(Flask 앱 — views·services·excel·auth·templates), `migrations/`(SQL), `scripts/`(배치), `tests/`
