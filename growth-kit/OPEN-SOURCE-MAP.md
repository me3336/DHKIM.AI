# 오픈소스 지도 — 무엇을 언제 붙일까

지금 단계에서 실제로 쓸 만한 것만 골랐습니다. 별점보다 **"내 문제를 없애는가"** 로 고르세요.

| 도구 | 무엇 | 언제 쓰나 | 첫 명령 / 시작 |
| --- | --- | --- | --- |
| [n8n](https://github.com/n8n-io/n8n) | 셀프호스트 가능한 워크플로 자동화. 1,500+ 연동, 코드 노드로 JS/Python | 메일·스프레드시트·메신저를 정해진 시간에 자동으로 움직이고 싶을 때 | `npx n8n` 또는 클라우드 무료 인스턴스 → `n8n/`의 JSON Import |
| [Graphify](https://github.com/Graphify-Labs/graphify) | 문서·코드를 지식 그래프로 엮어 검색·질의 | "이 규정이 어느 문서에 있었지"를 없애고 싶을 때 | `uv tool install graphifyy` → `graphify install` → 에이전트에서 `/graphify .` |
| [superpowers](https://github.com/obra/superpowers) | 코딩 에이전트용 스킬·방법론 모음 | 에이전트가 매번 다르게 일해서 결과가 흔들릴 때 | Claude Code: `/plugin install superpowers@claude-plugins-official` |
| [ECC](https://github.com/affaan-m/ECC) | 에이전트 하네스 운영체제 — 스킬·메모리·보안 규칙을 한 번에 세팅 | 여러 AI를 같은 규칙으로 굴리고 싶을 때 | `npx ecc-universal@2.2.3 install --guided` |
| [browser-use](https://github.com/browser-use/browser-use) | 웹 브라우저를 조작하는 AI 에이전트 라이브러리 | 로그인 필요한 사이트의 반복 조회·입력을 자동화하고 싶을 때 | `pip install browser-use` → 공식 문서의 첫 예제 |

---

## 고르는 순서 (추천)

1. **먼저 n8n 하나.** 알림·요약만 붙여도 하루 20~30분이 사라진다.
2. **문서가 3개 폴더를 넘으면 Graphify.** 그 전에는 폴더 이름과 README로 충분하다.
3. **에이전트 결과가 흔들리면 superpowers/ECC.** 규칙 문서(`AGENTS.md`)를 먼저 쓰고, 그 위에 스킬을 얹는다.
4. **browser-use는 마지막.** 로그인·캡차·약관이 얽히면 유지비가 급격히 올라간다. 사내 시스템은 특히.

## 주의

- 위 도구들은 모두 **빠르게 바뀝니다.** 설치 명령은 각 저장소 README의 최신 내용을 확인하고, 이 문서는 "무엇을 왜 쓰는지"의 기준으로만 쓰세요.
- 회사 업무에 쓸 때는 **데이터가 어디로 나가는지**를 먼저 확인합니다. 클라우드 실행은 사내 문서를 외부로 보낼 수 있습니다.
- 자동화는 **알림 → 초안 → 사람이 실행** 순서로만 확장합니다.
