# 에이전트 스킬 · 프롬프트 규칙 템플릿

AI에게 일을 맡길 때 결과가 매번 달라지는 이유는 대부분 **규칙이 없어서**입니다. 이 폴더는 프로젝트에 복사해 쓰는 최소 규칙 세트입니다. (ECC · superpowers 스타일을 참고해 이 프로젝트에 맞게 줄인 것)

| 파일 | 쓰는 곳 | 역할 |
| --- | --- | --- |
| [`AGENTS.md`](AGENTS.md) | 프로젝트 루트 | 에이전트가 항상 먼저 읽는 작업 규칙 |
| [`rules/conventions.md`](rules/conventions.md) | 문서·코드 규칙 | 변수명·커밋·파일명 규칙 |
| [`skills/example-skill/SKILL.md`](skills/example-skill/SKILL.md) | 반복 작업 | 절차를 "스킬"로 고정하는 형식 |
| [`prompts/code-review.md`](prompts/code-review.md) | 리뷰 | 리뷰 결과를 형식에 맞춰 받기 |
| [`prompts/daily-brief.md`](prompts/daily-brief.md) | 아침 브리핑 | 매일 같은 형식의 요약 |

---

## 30분 적용 순서

1. `AGENTS.md`를 프로젝트 루트에 복사하고 **3줄만** 고친다 (무엇을 만드는 프로젝트인지 · 절대 하면 안 되는 것 · 검증 명령).
2. `rules/conventions.md`를 내 습관에 맞게 고친다.
3. 자주 시키는 작업 3개를 `skills/`에 하나씩 스킬로 옮긴다.
4. 리뷰·브리핑처럼 매일 반복하는 요청은 `prompts/`에서 복사해 쓴다.

## 원칙

- **짧게.** AGENTS.md는 한 화면(60줄)을 넘기지 않는다. 길면 아무도(에이전트도) 안 읽는다.
- **검증 가능하게.** "잘 만들어라" 대신 `pytest -q`, `npm test` 같은 실제 명령을 적는다.
- **금지 목록을 명시.** 발송·결재·삭제·결제·개인정보 업로드는 "하지 않는다"고 쓴다.
- **한 번에 하나.** 스킬은 작게 만들고 성공 기준을 붙인다.

## 참고 오픈소스

- [obra/superpowers](https://github.com/obra/superpowers) — 스킬·방법론 묶음. Claude Code: `/plugin install superpowers@claude-plugins-official`
- [affaan-m/ECC](https://github.com/affaan-m/ECC) — 에이전트 하네스 운영체제(스킬·메모리·보안). `npx ecc-universal@2.2.3 install --guided`

설치는 각 저장소 README를 따르고, **한 하네스에 한 방법으로만** 설치합니다(중복 설치 시 스킬·훅이 겹칩니다).
