# 특허관리 웹 — 운영 안내

사내망 PC 한 대를 서버로 두고, 다른 PC 는 브라우저(크롬·엣지)로 접속해 쓰는 구조입니다.
데이터는 모두 `patent_web\data\` 폴더(SQLite DB·첨부·내보내기·백업)에 있습니다.

> 명령은 모두 `patent_web` 폴더에서 실행합니다. 파이썬은 반드시 `.venv\Scripts\python.exe` 를 씁니다.

---

## 1. 설치

1. Python 3.12 설치 (python.org, "Add to PATH" 선택은 필요 없음 — `py` 런처만 있으면 됨).
2. `patent_web` 폴더를 서버 PC 의 고정 위치(예: `D:\patent_web`)에 둡니다.
3. `install.bat` 더블클릭 → 가상환경 생성, 패키지 설치, DB 생성.
4. (선택) `config.example.toml` 을 `instance\config.toml` 로 복사해 포트·백업 경로 등을 바꿉니다.
5. 원본 엑셀 최초 가져오기:
   ```
   .venv\Scripts\python.exe manage.py import "D:\특허\...\최신지식재산권현황.xlsm"
   ```
   이후에는 웹의 **엑셀 가져오기/내보내기** 화면을 씁니다.

## 2. 실행

| 방법 | 설명 |
|---|---|
| `run.bat` | 창이 열려 있는 동안만 동작. 시험·임시 운영용 |
| `scripts\install_service.bat` (관리자 권한) | NSSM 으로 Windows 서비스 `PatentWeb` 등록 → 부팅 시 자동 시작, 비정상 종료 시 재시작, 방화벽 TCP 8573(도메인/개인 프로필) 허용 |

서비스 관리: `nssm stop PatentWeb` / `nssm start PatentWeb` / `nssm restart PatentWeb`, 로그는 `data\service.log`.
NSSM 이 없으면 스크립트가 받는 방법과 수동 명령을 안내합니다.

## 3. 접속 주소 공유

- **관리자 설정 → 시스템 정보** 에 `http://<서버 LAN IP>:8573` 이 표시됩니다(복사 버튼). 사내 메신저로 공유하세요.
- 서버 PC 이름으로도 접속 가능: `http://<PC이름>:8573`.
- 서버 IP 가 바뀌지 않도록 공유기/전산팀에 **고정 IP(DHCP 예약)** 를 요청하는 것이 좋습니다.
- 접속이 안 되면: ① 서버가 실행 중인지 ② 방화벽에서 TCP 8573 허용(`install_service.bat` 이 규칙 추가) ③ 같은 네트워크인지 확인.

## 4. 권한 비밀번호 설정

계정은 없고, 역할 3단계(조회 / 재경 / 관리자)를 암호로 전환합니다.

- 최초 설정(서버에서):
  ```
  .venv\Scripts\python.exe manage.py set-passcode admin
  .venv\Scripts\python.exe manage.py set-passcode finance
  ```
- 이후 변경: 웹 **관리자 설정 → 권한 비밀번호** (변경 기록은 이력에 남고 암호 자체는 저장되지 않습니다).
- 같은 PC 에서 5회 틀리면 10분간 잠깁니다. 30분 동안 사용하지 않으면 조회 권한으로 자동 복귀합니다.
- 관리자 암호를 잊으면 서버에서 `set-passcode admin` 을 다시 실행하면 됩니다.

## 5. 백업

### 자동 백업 내용
- 매일 **12:30, 18:30** (관리자 설정에서 변경) + 서버 기동 시 마지막 백업이 24시간을 넘었으면 즉시 1회
  + 엑셀 가져오기·복원 직전.
- 한 번의 백업 = `data\backups\YYYYMMDD_HHMMSS\` 폴더:
  - `patent_YYYYMMDD_HHMMSS.db` — DB 스냅샷(무결성 검사 통과본)
  - `patent_YYYYMMDD_HHMMSS.xlsx` — 전체 엑셀(내보내기 기능이 준비된 경우)
  - `manifest.json` — 테이블별 건수, DB sha256, 버전, 백업 사유
- 첨부 파일은 `data\backups\attachments\` 에 바뀐 파일만 추가 복사(증분).
- 보존: 최근 **30일**(날짜 기준)의 백업 전부 + 최근 **12개월** 각 달의 마지막 백업. 나머지는 자동 삭제.
- 실패하면 홈 화면 배너와 알림 종에 표시되고 **관리자 설정 → 백업** 기록에 남습니다.

### 백업 경로 설정 (공유폴더 권장)
서버 PC 디스크 고장에 대비해 **다른 장비(NAS·파일서버)** 에도 저장하세요.

1. **관리자 설정 → 백업 → 추가 백업 경로** 에 `\\파일서버\공유\특허백업` 처럼 UNC 경로 입력
2. **쓰기 테스트** 버튼으로 확인 → **설정 저장**
3. **지금 백업** 으로 양쪽에 저장되는지 확인

> ⚠️ **공유폴더 권한(ACL) 주의** — 백업에는 **비용 원장·포상 금액·대리인 담당자 개인연락처**가 그대로 들어 있습니다.
> 공유폴더는 관리자·재경 담당자 계정만 읽기/쓰기, 나머지는 접근 불가로 설정하세요. "Everyone" 권한 금지.
> 서비스(`PatentWeb`)를 LocalSystem 으로 돌리면 공유폴더 쓰기가 거부될 수 있습니다 →
> `services.msc` 에서 서비스 로그온 계정을 공유폴더 쓰기 권한이 있는 도메인 계정으로 바꾸세요.

### 서비스를 쓰지 않을 때
`scripts\backup_task.bat install` → Windows 작업 스케줄러에 12:30/18:30 백업 등록(서버 내장 스케줄러와 중복 사용 금지).
수동 백업: `.venv\Scripts\python.exe manage.py backup`.

## 6. 복원 (3가지 방법)

복원하면 DB 가 선택한 시점으로 통째로 바뀝니다. 복원 직전 DB 는 `data\backups\pre_restore_날짜.db` 로 자동 보관되므로 되돌릴 수 있습니다.
복원 전 다른 사용자에게 알리세요.

1. **웹 화면** — 관리자 설정 → 백업 → 복원: 목록에서 백업 선택, 확인란에 `복원` 입력 → 실행.
2. **스크립트** — 서버에서
   ```
   scripts\restore.bat data\backups\20261203_123000\patent_20261203_123000.db
   ```
   (서비스가 있으면 자동으로 멈췄다가 다시 시작. 공유폴더의 백업 .db 경로도 그대로 쓸 수 있습니다.)
3. **엑셀로 재구축** — DB 백업이 모두 손상된 경우: 새 폴더에 설치 → `manage.py init-db` →
   백업 폴더의 `patent_….xlsx`(또는 원본 엑셀)를 `manage.py import` 로 가져오기.
   첨부는 `backups\attachments\` 를 `data\attachments\` 로 복사합니다.
   (변경 이력·데이터 점검 기록은 엑셀에 없으므로 복구되지 않습니다.)

## 7. 서버 이전 (다른 PC 로 옮기기)

1. 기존 서버에서 서비스 중지(`nssm stop PatentWeb`) 또는 `run.bat` 창 닫기.
2. `patent_web` **폴더 통째로** 새 PC 에 복사 — 특히 `data\`(DB·첨부·백업)와 `instance\`(설정·세션키) 포함.
   `.venv` 는 PC 마다 다시 만드는 것이 안전하므로 지우고 `install.bat` 을 다시 실행합니다.
3. 새 PC 에서 `scripts\install_service.bat`(관리자 권한) 실행.
4. 관리자 설정 → 시스템 정보의 새 접속 주소를 공유하고, 백업 경로 쓰기 테스트를 다시 합니다.
5. 기존 PC 의 서비스 제거: `nssm remove PatentWeb confirm`.

## 8. Linux (systemd) 예시

```ini
# /etc/systemd/system/patent-web.service
[Unit]
Description=Patent management web
After=network-online.target

[Service]
User=patent
WorkingDirectory=/opt/patent_web
ExecStart=/opt/patent_web/.venv/bin/python serve.py
Restart=on-failure

[Install]
WantedBy=multi-user.target
```
```
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python manage.py init-db
sudo systemctl daemon-reload && sudo systemctl enable --now patent-web
sudo ufw allow from 192.168.0.0/16 to any port 8573 proto tcp
```
복원: `sudo systemctl stop patent-web && .venv/bin/python manage.py restore <파일> --yes && sudo systemctl start patent-web`.
추가 백업 경로는 NAS 를 마운트한 경로(예: `/mnt/nas/patent_backup`)를 지정합니다.

## 9. 문제 해결

| 증상 | 확인 |
|---|---|
| 다른 PC 에서 접속 안 됨 | 서버 실행 여부, 방화벽 TCP 8573, 주소(IP) 변경 여부 |
| 포트 사용 중 오류 | 다른 프로그램이 8573 사용 → `instance\config.toml` 에서 `port` 변경 후 재시작, 방화벽 규칙도 변경 |
| "백업 실패" 배너 | 관리자 설정 → 백업 기록의 메시지 확인. 공유폴더라면 쓰기 테스트, 서비스 로그온 계정 권한 확인 |
| 백업 상태 "일부 실패" | 로컬 백업은 성공, 추가 경로 또는 엑셀 생성이 실패한 경우. 메시지 참고 |
| 암호 잠김 | 10분 후 다시 시도, 또는 서버에서 `set-passcode` 로 재설정 |
| "보안 토큰이 없거나 만료되었습니다" | 페이지를 새로고침(F5)한 뒤 다시 저장. 서버 재설치로 `instance\secret.key` 가 바뀌면 열려 있던 화면은 모두 새로고침해야 함 |
| 화면이 이상하거나 오류 페이지 | `data\service.log`(서비스) 또는 `run.bat` 창 메시지 확인 |
| DB 손상 의심 | 즉시 서비스 중지 → 최근 백업으로 복원(6장). 복원 전 DB 는 pre_restore 로 보관됨 |
| 디스크 부족 | `data\backups` 보존 개수 줄이기(관리자 설정 → 백업), 오래된 `pre_restore_*.db` 수동 삭제 |
