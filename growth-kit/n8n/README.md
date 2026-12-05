# n8n 템플릿 — 메일 → 노션 / 슬랙

n8n에 그대로 Import 해서 쓰는 워크플로 2종입니다. **자리표시자만 바꾸면** 바로 실행됩니다.

| 파일 | 하는 일 | 트리거 |
| --- | --- | --- |
| [`workflows/01-mail-to-notion-task.json`](workflows/01-mail-to-notion-task.json) | 요청·마감 성격의 새 메일을 노션 데이터베이스에 할 일로 쌓기 | 새 메일 |
| [`workflows/02-mail-digest-to-slack.json`](workflows/02-mail-digest-to-slack.json) | 평일 아침, 지난 24시간 미답변 메일을 요약해 슬랙으로 보내기 | 매일 09:00 (평일) |

---

## 1. 준비물

| 항목 | 어디서 |
| --- | --- |
| n8n 실행 환경 | 로컬: `npx n8n` (Node 18+) · 클라우드: n8n.io 무료 티어 |
| Gmail OAuth2 자격증명 | n8n Credentials → Gmail OAuth2 → Google Cloud에서 앱 만들고 동의 화면 설정 |
| Notion Integration Token | notion.so/my-integrations → 새 통합 → 토큰 복사 → 대상 DB에 통합 연결(Share) |
| Notion 데이터베이스 ID | DB를 브라우저로 열었을 때 주소의 32자리 ID |
| Slack Bot Token | api.slack.com/apps → OAuth 스코프 `chat:write` → 채널 ID 확인 |

## 2. Import

1. n8n 좌측 **Workflows → ⋯ → Import from File** → JSON 선택
2. 노드마다 빨간 자격증명 표시가 뜨면 **Credentials**에서 위에서 만든 것을 고른다.
3. 아래 자리표시자를 찾아 바꾼다 (`Ctrl+F`).

`01-mail-to-notion-task.json`

| 자리표시자 | 바꿀 값 |
| --- | --- |
| `<NOTION_DATABASE_ID>` | 할 일을 쌓을 노션 DB ID |
| `NOTION_API_KEY` (자격증명 이름) | HTTP Header Auth 자격증명 — Name: `Authorization`, Value: `Bearer <토큰>` |
| `요청\|마감\|회신` | 내가 반응해야 하는 메일을 고르는 정규식 |

`02-mail-digest-to-slack.json`

| 자리표시자 | 바꿀 값 |
| --- | --- |
| `<SLACK_CHANNEL_ID>` | 보낼 채널 ID (`C…`) |
| Slack 자격증명 | Bot Token |
| `09:00` | 원하는 시각 (cron `0 9 * * 1-5`, 시간대 Asia/Seoul) |

## 3. 검증 순서

1. 두 워크플로 모두 **Manual Execute** 한 번 — 읽기만 하고 아무것도 바꾸지 않는지 확인
2. 다이제스트는 **내 DM 채널**로 먼저 보내 형태 확인
3. 3일 돌려 보고 → 소음이 많으면 필터 정규식 조이기
4. 그 다음에 **Active** 켜기

## 4. 하지 말 것

- 메일 **발송·삭제·라벨 일괄 변경**을 자동화하지 않는다 (되돌릴 수 없음)
- 회사 메일 본문을 클라우드 n8n으로 보내지 않는다 — 셀프호스트만
- 첨부파일(계약서·견적서·신고서)은 다운로드·전송 자동화 대상에서 뺀다

## 5. 확장 아이디어

- 발주·입고 메일 → 스프레드시트 행 추가 → 주간 점검 표 자동 생성
- 특허 법인 메일 → 노션 '특허 일정' DB에 기한(OA 회신일·등록료 납부일) 등록
- 다이제스트 링크를 클릭하면 원문 스레드로 바로 이동하게 만들기
