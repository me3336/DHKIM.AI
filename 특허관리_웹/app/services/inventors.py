"""발명자 문자열 파싱·동기화·병합·집계, 포상 원장 — 담당: 발명자/포상 WP(WP5).

원본 L열 예: '홍길동(실), 김철수', '이영희.박민수', '최가나·정다라/오마바(실)', '한빛 윤슬',
'정수현(실) 최미정(실) 이병우(실)', '김종현,이상식 외 2명', '박영수(퇴사)', 'John Smith, 김철수'
- 구분자 `,` `.` `·` `/` `;` 공백·줄바꿈 혼재 (전각 문자 포함)
- '(실)' 접미 = 실발명자 REAL, 나머지 NOMINAL
- '(실)' 이외의 괄호('(퇴사)' 등)는 이름에서 떼어 note 로 보관
- '외 2명', '등', 직함('책임', '부장' …)은 버린다
- 라틴 문자 이름('John Smith')은 공백으로 쪼개지 않는다 (연속된 라틴 단어 = 한 사람)

포상(reward)은 특허 단위(person_id NULL = 발명자 전체)가 기본이다.
개인별 포상 합계는 특허 단위 포상을 share_pct(없으면 발명자 수로 균등)로 나눠 배분한 값 +
개인 지정 포상의 합이다.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable, Literal

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.models import (
    REWARD_STATUSES, REWARD_TYPES, REWARD_UNIT, DataIssue, Patent, PatentInventor, Person, Reward, model_to_dict,
)
from app.services import audit

InventorRole = Literal["REAL", "NOMINAL"]
SEPARATORS = (",", ".", "·", "/", ";", " ")
REAL_SUFFIX = "(실)"

# 강한 구분자: 라틴 이름이 있어도 항상 나눈다
_STRONG_SEP = set(",;/·\n|")
# 약한 구분자: 한글 덩어리 안에서만 나눈다
_WEAK_SEP = set(". \t")
# 전각·유사 문자 정규화
_TRANSLATE = str.maketrans({
    "，": ",", "；": ";", "／": "/", "・": "·", "•": "·", "ㆍ": "·", "‧": "·", "∙": "·",
    "、": ",", "。": ".", "．": ".", "（": "(", "）": ")", "［": "(", "］": ")", "[": "(", "]": ")",
    "【": "(", "】": ")", " ": " ", "　": " ", "\r": "\n", "\t": " ",
})
_REAL_MARKS = {"실", "실발명", "실발명자", "실제", "real", "r"}
_TITLES = (
    "본부장", "연구소장", "연구원", "팀장", "실장", "부장", "차장", "과장", "대리", "주임", "사원", "책임", "선임",
    "수석", "이사", "상무", "전무", "사장", "대표", "박사", "교수", "님", "프로", "매니저", "센터장", "소장",
)
_DROP_TOKENS = {"등", "외", "및", "와", "과", "공동", "발명자", "-", "–", "—", "?", "x", "X"}
_OTHERS_RE = re.compile(r"외\s*\d+\s*(?:명|인)?|등\s*\d+\s*(?:명|인)")
_HANGUL_RE = re.compile(r"[가-힣]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_PAREN_RE = re.compile(r"\(([^()]*)\)")
_STRIP_CHARS = " \"'`*#~-–—_:+=<>"


@dataclass(frozen=True)
class InventorToken:
    """파싱된 발명자 1명."""
    name: str            # '(실)' 등 접미 제거 후 이름
    role: InventorRole   # 'REAL' | 'NOMINAL'
    raw: str             # 원문 토큰 (예: '홍길동(실)')
    note: str | None = field(default=None, compare=False)  # '(실)' 이외 괄호 내용 (예: '퇴사')


# ───────────────────────────── 파서 ─────────────────────────────
def _split_outside_parens(text: str, seps: set[str]) -> list[str]:
    """괄호 바깥의 구분자로만 나눈다."""
    out: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if depth == 0 and ch in seps:
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    out.append("".join(buf))
    return out


def _is_latin_word(tok: str) -> bool:
    core = _PAREN_RE.sub("", tok)
    return bool(_LATIN_RE.search(core)) and not _HANGUL_RE.search(core)


def _split_chunk(chunk: str) -> list[str]:
    """강한 구분자로 나눈 덩어리를 사람 단위로 나눈다.

    - 공백/'.'로 나누되, 괄호만 있는 토큰('(실)')은 앞 토큰에 붙인다.
    - 연속된 라틴 단어는 한 사람으로 합친다 ('John Smith', 'J. Smith').
    - 한 글자 한글 토큰(띄어 쓴 성)은 뒤 토큰과 합친다 ('홍 길동' → '홍길동').
    """
    if _LATIN_RE.search(chunk):
        parts = _split_outside_parens(chunk, {" "})
    else:
        parts = _split_outside_parens(chunk, _WEAK_SEP)
    parts = [p.strip() for p in parts if p.strip()]
    merged: list[str] = []
    for p in parts:
        if merged and (p.startswith("(") and _PAREN_RE.sub("", p).strip() == ""):
            merged[-1] = merged[-1] + p           # '홍길동 (실)'
        elif merged and _PAREN_RE.sub("", p).strip() in _TITLES and not merged[-1].endswith(")"):
            merged[-1] = merged[-1] + p           # '이영희 박사(실)' → '이영희박사(실)' (직함은 뒤에서 제거)
        elif merged and _is_latin_word(p) and _is_latin_word(merged[-1]):
            merged[-1] = merged[-1] + " " + p     # 'John Smith'
        else:
            merged.append(p)
    # 한 글자 한글 + 다음 토큰 (합쳐서 4자 이하)
    out: list[str] = []
    i = 0
    while i < len(merged):
        cur = merged[i]
        core = _PAREN_RE.sub("", cur).strip(_STRIP_CHARS)
        if (len(core) == 1 and _HANGUL_RE.fullmatch(core) and i + 1 < len(merged)
                and not cur.endswith(")")):
            nxt = merged[i + 1]
            ncore = _PAREN_RE.sub("", nxt).strip(_STRIP_CHARS)
            if _HANGUL_RE.match(ncore or "x") and len(core) + len(ncore) <= 4 and ncore not in _DROP_TOKENS:
                out.append(core + nxt)
                i += 2
                continue
        out.append(cur)
        i += 1
    return out


def _strip_title(name: str) -> str:
    """'홍길동책임' → '홍길동' (남는 이름이 2자 이상일 때만)."""
    if not _HANGUL_RE.search(name):
        return name
    for t in sorted(_TITLES, key=len, reverse=True):
        if name.endswith(t) and len(name) - len(t) >= 2:
            return name[: -len(t)]
    return name


def _parse_token(tok: str) -> InventorToken | None:
    raw = tok.strip()
    if not raw:
        return None
    role: InventorRole = "NOMINAL"
    notes: list[str] = []
    for m in _PAREN_RE.finditer(raw):
        inner = m.group(1).strip()
        bits = [b.strip() for b in re.split(r"[,·/;\s]+", inner) if b.strip()]
        rest = []
        for b in bits:
            if b.lower() in _REAL_MARKS:
                role = "REAL"
            else:
                rest.append(b)
        if rest:
            notes.append(" ".join(rest))
    name = _PAREN_RE.sub("", raw)
    name = name.replace("(", "").replace(")", "")
    # 괄호 없이 붙은 '실' 표기: '홍길동-실', '홍길동:실' 은 드묾 → 처리 안 함
    name = name.strip(_STRIP_CHARS).strip()
    if _HANGUL_RE.search(name) and not _LATIN_RE.search(name):
        name = re.sub(r"\s+", "", name)
        name = re.sub(r"[^가-힣A-Za-z0-9]", "", name)
    else:
        name = re.sub(r"\s+", " ", name).strip(" .")
    if not name or name in _DROP_TOKENS or name in _TITLES:
        return None
    if re.fullmatch(r"[\d\s.]+", name):      # 숫자만
        return None
    name = _strip_title(name)
    return InventorToken(name=name, role=role, raw=raw, note="; ".join(notes) or None)


def parse_inventors(raw: str | None) -> list[InventorToken]:
    """발명자 원문 → 토큰 목록 (순서 유지, 빈 토큰 제거, 같은 이름 중복 제거).

    같은 이름이 여러 번 나오면 첫 위치를 유지하고, 한 번이라도 '(실)'이면 REAL.
    """
    if raw is None:
        return []
    text = unicodedata.normalize("NFC", str(raw)).translate(_TRANSLATE)
    text = _OTHERS_RE.sub(",", text)
    if not text.strip():
        return []
    tokens: list[InventorToken] = []
    for chunk in _split_outside_parens(text, _STRONG_SEP):
        chunk = chunk.strip()
        if not chunk:
            continue
        for piece in _split_chunk(chunk):
            t = _parse_token(piece)
            if t is not None:
                tokens.append(t)
    # 직함만 있는 토큰이 앞 사람에 붙지 못하고 남는 경우는 _parse_token 에서 이미 제거됨
    seen: dict[str, int] = {}
    out: list[InventorToken] = []
    for t in tokens:
        if t.name in seen:
            i = seen[t.name]
            prev = out[i]
            if t.role == "REAL" and prev.role != "REAL":
                out[i] = InventorToken(prev.name, "REAL", prev.raw, prev.note or t.note)
            elif t.note and not prev.note:
                out[i] = InventorToken(prev.name, prev.role, prev.raw, t.note)
            continue
        seen[t.name] = len(out)
        out.append(t)
    return out


# ───────────────────────────── 동기화 ─────────────────────────────
def _link_dict(link: PatentInventor) -> dict[str, Any]:
    return {"role": link.role, "share_pct": link.share_pct, "ord": link.ord, "raw_token": link.raw_token}


def sync_patent_inventors(session: Session, patent: Patent, *, batch_id: Any = None) -> dict[str, Any]:
    """patent.inventors_raw 를 파싱해 person / patent_inventor 를 맞춘다.

    - 이름으로 person 조회(없으면 생성). 동명이인이 여럿이면 ① 이미 연결된 사람 ② 활성·가장 오래된 사람
      순으로 고르고 data_issue(INVENTOR_AMBIGUOUS, review) 를 남긴다.
    - 기존 연결의 share_pct 는 유지, role/ord/raw_token 은 원문 기준으로 갱신.
    - 원문에서 사라진 사람의 연결은 삭제. 모든 변경은 audit.
    - 커밋은 호출자. 반환: {'added': [...], 'removed': [...], 'updated': [...], 'created_persons': [...], 'ambiguous': [...]}
    """
    if patent.id is None:
        session.add(patent)
        session.flush()
    tokens = parse_inventors(patent.inventors_raw)
    links: list[PatentInventor] = list(
        session.scalars(select(PatentInventor).where(PatentInventor.patent_id == patent.id))
    )
    by_pid = {l.person_id: l for l in links}
    linked_by_name: dict[str, PatentInventor] = {}
    for l in links:
        if l.person is not None:
            linked_by_name.setdefault(l.person.name, l)

    result: dict[str, Any] = {"added": [], "removed": [], "updated": [], "created_persons": [], "ambiguous": []}
    keep_pids: set[int] = set()
    for ord_, tok in enumerate(tokens):
        person: Person | None = None
        link = linked_by_name.get(tok.name)
        if link is not None and link.person_id not in keep_pids:
            person = link.person
        else:
            cands = list(session.scalars(
                select(Person).where(Person.name == tok.name).order_by(Person.active.desc(), Person.id)
            ))
            cands = [c for c in cands if c.id not in keep_pids]
            if not cands:
                person = Person(name=tok.name, active=True)
                session.add(person)
                session.flush()
                audit.diff_and_log(session, "person", None, model_to_dict(person), batch_id=batch_id)
                result["created_persons"].append(person.id)
            else:
                person = cands[0]
                if len(cands) > 1:
                    result["ambiguous"].append({"name": tok.name, "candidates": [c.id for c in cands],
                                                "chosen": person.id})
                    session.add(DataIssue(
                        entity="patent", entity_id=patent.id, col="L", rule_code="INVENTOR_AMBIGUOUS",
                        severity="review", raw_value=tok.raw,
                        suggested=f"동명이인 {len(cands)}명(person {', '.join(str(c.id) for c in cands)}) 중 "
                                  f"{person.id} 연결 — 발명자 화면에서 확인",
                    ))
        keep_pids.add(person.id)
        link = by_pid.get(person.id)
        want = {"role": tok.role, "ord": ord_, "raw_token": tok.raw}
        if link is None:
            link = PatentInventor(patent_id=patent.id, person_id=person.id, **want)
            session.add(link)
            by_pid[person.id] = link
            audit.log(session, "patent_inventor", f"{patent.id}/{person.id}", "create",
                      new={"name": person.name, **want}, batch_id=batch_id)
            result["added"].append(person.id)
        else:
            before = _link_dict(link)
            for k, v in want.items():
                setattr(link, k, v)
            changed = audit.diff_and_log(session, "patent_inventor", before, _link_dict(link),
                                         entity_id=f"{patent.id}/{person.id}", batch_id=batch_id,
                                         ignore={"ord"})
            if changed:
                result["updated"].append(person.id)

    for pid, link in list(by_pid.items()):
        if pid not in keep_pids:
            audit.log(session, "patent_inventor", f"{patent.id}/{pid}", "delete",
                      old={"name": link.person.name if link.person else None, **_link_dict(link)},
                      batch_id=batch_id)
            session.delete(link)
            result["removed"].append(pid)
    session.flush()
    session.expire(patent, ["inventors"])
    return result


def sync_all(session: Session, *, batch_id: Any = None) -> dict[str, int]:
    """삭제되지 않은 모든 특허의 발명자 연결을 다시 맞춘다 (가져오기 후·관리자 재동기화)."""
    stats = Counter()
    for p in session.scalars(select(Patent).where(Patent.deleted_at.is_(None)).order_by(Patent.id)):
        r = sync_patent_inventors(session, p, batch_id=batch_id)
        stats["patents"] += 1
        for k in ("added", "removed", "updated", "created_persons", "ambiguous"):
            stats[k] += len(r[k])
    return dict(stats)


# ───────────────────────────── 병합 ─────────────────────────────
def merge_persons(session: Session, keep_id: int, merge_ids: Iterable[int]) -> dict[str, Any]:
    """merge_ids 의 사람들을 keep_id 로 합친다 (연결·포상 재지정, 병합된 사람은 삭제). 커밋은 호출자.

    같은 특허에 둘 다 연결돼 있으면 하나로 합친다: role 은 하나라도 REAL 이면 REAL,
    share_pct 는 keep 값 우선(없으면 병합 대상 값), ord 는 작은 값.
    """
    merge_ids = [int(m) for m in merge_ids if int(m) != int(keep_id)]
    keep = session.get(Person, keep_id)
    if keep is None:
        raise ValueError(f"남길 사람(id={keep_id})이 없습니다.")
    if not merge_ids:
        raise ValueError("병합할 사람을 선택하세요.")
    persons = [session.get(Person, m) for m in merge_ids]
    missing = [m for m, p in zip(merge_ids, persons) if p is None]
    if missing:
        raise ValueError(f"없는 사람 id: {missing}")

    session.flush()
    summary = {"keep_id": keep_id, "merged": [], "links_moved": 0, "links_combined": 0, "rewards_moved": 0}
    keep_before = model_to_dict(keep)
    for p in persons:
        assert p is not None
        p_before = model_to_dict(p)
        keep_links = {l.patent_id: l for l in session.scalars(
            select(PatentInventor).where(PatentInventor.person_id == keep.id))}
        for l in list(session.scalars(select(PatentInventor).where(PatentInventor.person_id == p.id))):
            kl = keep_links.get(l.patent_id)
            if kl is not None:
                before = _link_dict(kl)
                if l.role == "REAL":
                    kl.role = "REAL"
                if kl.share_pct is None and l.share_pct is not None:
                    kl.share_pct = l.share_pct
                kl.ord = min(kl.ord or 0, l.ord or 0)
                audit.diff_and_log(session, "patent_inventor", before, _link_dict(kl),
                                   entity_id=f"{l.patent_id}/{keep.id}", action="merge")
                audit.log(session, "patent_inventor", f"{l.patent_id}/{p.id}", "merge",
                          old=_link_dict(l), new=f"→ person {keep.id}")
                session.delete(l)
                summary["links_combined"] += 1
            else:
                vals = _link_dict(l)
                session.delete(l)
                session.flush()
                nl = PatentInventor(patent_id=l.patent_id, person_id=keep.id, **vals)
                session.add(nl)
                keep_links[l.patent_id] = nl
                audit.log(session, "patent_inventor", f"{l.patent_id}/{p.id}", "merge",
                          old=f"person {p.id}", new=f"person {keep.id}")
                summary["links_moved"] += 1
            session.flush()
        n = session.execute(update(Reward).where(Reward.person_id == p.id).values(person_id=keep.id)).rowcount
        if n:
            audit.log(session, "reward", None, "merge", field="person_id", old=p.id, new=keep.id)
            summary["rewards_moved"] += n or 0
        # 빈 속성 채우기
        if not keep.dept and p.dept:
            keep.dept = p.dept
        if p.note:
            keep.note = (keep.note + " / " if keep.note else "") + p.note
        session.flush()
        session.expire(p)
        session.execute(delete(Person).where(Person.id == p.id))
        audit.diff_and_log(session, "person", p_before, None, action="merge_delete")
        audit.log(session, "person", keep.id, "merge", old=p.id, new=keep.id)
        summary["merged"].append(p_before["id"])
    audit.diff_and_log(session, "person", keep_before, model_to_dict(keep))
    session.flush()
    session.expire_all()
    return summary


def merge_preview(session: Session, keep_id: int, merge_ids: Iterable[int]) -> dict[str, Any]:
    """병합 미리보기: 사람별 연결·포상 건수와 같은 특허 겹침."""
    ids = [int(keep_id)] + [int(m) for m in merge_ids if int(m) != int(keep_id)]
    persons = {p.id: p for p in session.scalars(select(Person).where(Person.id.in_(ids)))}
    links = defaultdict(set)
    for l in session.scalars(select(PatentInventor).where(PatentInventor.person_id.in_(ids))):
        links[l.person_id].add(l.patent_id)
    rewards = Counter(session.scalars(select(Reward.person_id).where(Reward.person_id.in_(ids))))
    keep_set = links.get(int(keep_id), set())
    rows = []
    for pid in ids:
        p = persons.get(pid)
        if p is None:
            continue
        rows.append({
            "id": pid, "name": p.name, "dept": p.dept, "note": p.note, "active": p.active,
            "keep": pid == int(keep_id), "patent_count": len(links.get(pid, ())),
            "overlap": len(links.get(pid, set()) & keep_set) if pid != int(keep_id) else 0,
            "reward_count": rewards.get(pid, 0),
        })
    union = set().union(*links.values()) if links else set()
    return {"rows": rows, "result_patent_count": len(union)}


# ───────────────────────────── 유사 이름 ─────────────────────────────
def _norm_name(name: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", name or "")).lower()


def _edit1(a: str, b: str) -> bool:
    """편집거리 정확히 ≤1 (치환·삽입·삭제 1회)."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        return sum(x != y for x, y in zip(a, b)) == 1
    if la > lb:
        a, b, la, lb = b, a, lb, la
    i = j = 0
    diff = 0
    while i < la and j < lb:
        if a[i] == b[j]:
            i += 1
            j += 1
        else:
            diff += 1
            if diff > 1:
                return False
            j += 1
    return True


def near_duplicates(session: Session, *, include_inactive: bool = False, limit: int = 200) -> list[dict[str, Any]]:
    """병합 후보 쌍: 같은 이름(동명이인 또는 중복 생성) / 공백·대소문자 차이 / 한 글자 차이.

    반환 [{a: {id,name,dept,patent_count}, b: {...}, reason: str, rank: int}] (rank 작을수록 유력)
    """
    q = select(Person)
    if not include_inactive:
        q = q.where(Person.active.is_(True))
    persons = list(session.scalars(q.order_by(Person.id)))
    counts = Counter(session.scalars(select(PatentInventor.person_id)))

    def info(p: Person) -> dict[str, Any]:
        return {"id": p.id, "name": p.name, "dept": p.dept, "patent_count": counts.get(p.id, 0)}

    by_len: dict[int, list[tuple[str, Person]]] = defaultdict(list)
    for p in persons:
        n = _norm_name(p.name)
        if n:
            by_len[len(n)].append((n, p))
    def pairs():
        for L in sorted(by_len):
            group = by_len[L]
            longer = by_len.get(L + 1, [])
            for i, a in enumerate(group):
                for b in group[i + 1:]:
                    yield a, b
                for b in longer:
                    yield a, b

    out: list[dict[str, Any]] = []
    for (na, pa), (nb, pb) in pairs():
        if not _edit1(na, nb):
            continue
        if pa.name == pb.name:
            reason, rank = "같은 이름", 0
        elif na == nb:
            reason, rank = "공백·대소문자 차이", 1
        elif len(na) <= 2 and len(nb) <= 2 and len(na) == len(nb):
            continue   # 두 글자 이름의 한 글자 차이는 너무 흔함 (예: 이준/이진)
        else:
            reason, rank = "한 글자 차이", 2
        a, b = (pa, pb) if pa.id < pb.id else (pb, pa)
        out.append({"a": info(a), "b": info(b), "reason": reason, "rank": rank})
    out.sort(key=lambda r: (r["rank"], r["a"]["name"], r["a"]["id"], r["b"]["id"]))
    return out[:limit]


# ───────────────────────────── 집계 ─────────────────────────────
def person_summary(session: Session, *, q: str | None = None, include_inactive: bool = True) -> list[dict[str, Any]]:
    """사람별 요약.

    {id, name, dept, note, active, real_count, nominal_count, patent_count, reg_count,
     statuses{상태:건수}, reward_count, reward_amount(배분 포함 원), reward_direct_amount, reward_group_amount}
    reward_* 금액 키는 mask_fields 로 viewer 응답에서 빠진다(*_amount).
    """
    stmt = select(Person)
    if not include_inactive:
        stmt = stmt.where(Person.active.is_(True))
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where((Person.name.like(like)) | (Person.dept.like(like)) | (Person.note.like(like)))
    persons = list(session.scalars(stmt.order_by(Person.name, Person.id)))
    pids = {p.id for p in persons}

    rows = session.execute(
        select(PatentInventor.person_id, PatentInventor.patent_id, PatentInventor.role, PatentInventor.share_pct,
               Patent.status)
        .join(Patent, Patent.id == PatentInventor.patent_id)
        .where(Patent.deleted_at.is_(None))
    ).all()
    # 특허별 발명자 수·share 합계 (특허 단위 포상 배분용)
    inv_by_patent: dict[int, list[tuple[int, float | None]]] = defaultdict(list)
    for pid, pat, role, share, status in rows:
        inv_by_patent[pat].append((pid, share))

    group_rewards: dict[int, list[Reward]] = defaultdict(list)
    direct_rewards: dict[int, list[Reward]] = defaultdict(list)
    for r in session.scalars(
        select(Reward).join(Patent, Patent.id == Reward.patent_id).where(Patent.deleted_at.is_(None))
    ):
        if r.person_id is None:
            group_rewards[r.patent_id].append(r)
        else:
            direct_rewards[r.person_id].append(r)

    acc: dict[int, dict[str, Any]] = {
        p.id: {"id": p.id, "name": p.name, "dept": p.dept, "note": p.note, "active": bool(p.active),
               "real_count": 0, "nominal_count": 0, "patent_count": 0, "reg_count": 0,
               "statuses": Counter(), "reward_count": 0, "reward_amount": 0,
               "reward_direct_amount": 0, "reward_group_amount": 0}
        for p in persons
    }
    for pid, pat, role, share, status in rows:
        a = acc.get(pid)
        if a is None:
            continue
        a["patent_count"] += 1
        a["real_count" if role == "REAL" else "nominal_count"] += 1
        if status == "등록":
            a["reg_count"] += 1
        a["statuses"][status or "미정"] += 1
        invs = inv_by_patent[pat]
        frac = (share / 100.0) if share is not None else (1.0 / len(invs) if invs else 0)
        for r in group_rewards.get(pat, ()):
            if r.status == "지급" or r.amount:
                a["reward_count"] += 1
            if r.amount:
                a["reward_group_amount"] += r.amount
                a["reward_amount"] += int(round(r.amount * frac))
    for pid, rs in direct_rewards.items():
        a = acc.get(pid)
        if a is None:
            continue
        for r in rs:
            if r.status == "지급" or r.amount:
                a["reward_count"] += 1
            if r.amount:
                a["reward_direct_amount"] += r.amount
                a["reward_amount"] += r.amount
    out = []
    for p in persons:
        a = acc[p.id]
        a["statuses"] = dict(a["statuses"])
        out.append(a)
    return out


def person_patents(session: Session, person_id: int) -> list[dict[str, Any]]:
    """개인 페이지: 연결된 특허 목록 (삭제 제외, 구분·NO 순)."""
    rows = session.execute(
        select(PatentInventor, Patent).join(Patent, Patent.id == PatentInventor.patent_id)
        .where(PatentInventor.person_id == person_id, Patent.deleted_at.is_(None))
        .order_by(Patent.kind, Patent.no, Patent.dup_seq)
    ).all()
    out = []
    for link, p in rows:
        out.append({
            "patent_id": p.id, "kind": p.kind, "no": p.no, "dup_seq": p.dup_seq, "title": p.title,
            "status": p.status, "country": p.country, "app_no": p.app_no, "reg_no": p.reg_no,
            "filed_date": p.filed_date, "reg_date": p.reg_date, "inventors_raw": p.inventors_raw,
            "role": link.role, "share_pct": link.share_pct, "ord": link.ord, "raw_token": link.raw_token,
            "inventor_count": len(p.inventors),
        })
    return out


# ───────────────────────────── 포상 ─────────────────────────────
REWARD_TYPE_LABELS = {"APP": "출원", "REG": "등록"}


def is_unpaid(r: Reward | dict[str, Any]) -> bool:
    """미지급: 상태 '미정' 이거나, 금액은 있는데 지급일이 없는 건."""
    g = (lambda k: r.get(k)) if isinstance(r, dict) else (lambda k: getattr(r, k))
    return g("status") == "미정" or (g("amount") is not None and g("paid_date") is None)


def reward_dict(r: Reward) -> dict[str, Any]:
    p = r.patent
    return {
        "id": r.id, "patent_id": r.patent_id, "type": r.type, "type_label": REWARD_TYPE_LABELS.get(r.type, r.type),
        "person_id": r.person_id, "recipient": r.person.name if r.person else "발명자 전체",
        "status": r.status, "amount": r.amount, "paid_date": r.paid_date, "paid_raw": r.paid_raw, "note": r.note,
        "kind": p.kind if p else None, "no": p.no if p else None, "title": p.title if p else None,
        "patent_status": p.status if p else None, "inventors_raw": p.inventors_raw if p else None,
        "unpaid": is_unpaid(r),
    }


def list_rewards(session: Session, *, unpaid: bool = False, year: int | None = None, type_: str | None = None,
                 status: str | None = None, q: str | None = None, person_id: int | None = None,
                 patent_ids: Iterable[int] | None = None) -> list[dict[str, Any]]:
    """포상 원장 행 (삭제 특허 제외). year 는 지급일 연도(지급일 없으면 제외)."""
    stmt = select(Reward).join(Patent, Patent.id == Reward.patent_id).where(Patent.deleted_at.is_(None))
    if type_ in REWARD_TYPES:
        stmt = stmt.where(Reward.type == type_)
    if status in REWARD_STATUSES:
        stmt = stmt.where(Reward.status == status)
    if person_id is not None or patent_ids is not None:
        cond = None
        if person_id is not None:
            cond = Reward.person_id == person_id
        if patent_ids is not None:
            c2 = Reward.patent_id.in_(list(patent_ids)) & Reward.person_id.is_(None)
            cond = c2 if cond is None else (cond | c2)
        stmt = stmt.where(cond)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(Patent.title.like(like) | Patent.inventors_raw.like(like) | Reward.paid_raw.like(like)
                          | Reward.note.like(like) | Patent.app_no.like(like))
    rows = [reward_dict(r) for r in session.scalars(
        stmt.order_by(Patent.kind, Patent.no, Patent.dup_seq, Reward.type, Reward.id))]
    if year:
        rows = [r for r in rows if r["paid_date"] and r["paid_date"].year == int(year)]
    if unpaid:
        rows = [r for r in rows if r["unpaid"]]
    return rows


def reward_cards(session: Session, *, today: date | None = None) -> dict[str, Any]:
    """요약 카드: 올해 지급액·건수, 미지급 건수·금액, 전체 지급액."""
    today = today or date.today()
    paid_year_amount = paid_year_count = unpaid_count = unpaid_amount = total_amount = 0
    for r in session.scalars(select(Reward).join(Patent, Patent.id == Reward.patent_id)
                             .where(Patent.deleted_at.is_(None))):
        if r.amount:
            total_amount += r.amount
        if r.paid_date and r.paid_date.year == today.year:
            paid_year_count += 1
            paid_year_amount += r.amount or 0
        if is_unpaid(r):
            unpaid_count += 1
            unpaid_amount += r.amount or 0
    return {"year": today.year, "paid_year_amount": paid_year_amount, "paid_year_count": paid_year_count,
            "unpaid_count": unpaid_count, "unpaid_amount": unpaid_amount, "total_amount": total_amount}


def reward_years(session: Session) -> list[int]:
    ys = {d.year for d in session.scalars(select(Reward.paid_date).where(Reward.paid_date.is_not(None))) if d}
    return sorted(ys, reverse=True)


def save_reward(session: Session, data: dict[str, Any], reward: Reward | None = None) -> Reward:
    """포상 추가/수정 (검증 + audit). 커밋은 호출자. 잘못된 값은 ValueError."""
    patent_id = int(data.get("patent_id") or (reward.patent_id if reward else 0) or 0)
    if not patent_id or session.get(Patent, patent_id) is None:
        raise ValueError("특허를 선택하세요.")
    type_ = (data.get("type") or "").strip()
    if type_ not in REWARD_TYPES:
        raise ValueError("구분(출원/등록)을 선택하세요.")
    status = (data.get("status") or "").strip()
    if status not in REWARD_STATUSES:
        raise ValueError("상태를 선택하세요 (무/지급/미정/거절).")
    amount = _parse_amount_won(data.get("amount"))
    paid_date = _parse_date(data.get("paid_date"))
    pid_raw = data.get("person_id")
    person_id = int(pid_raw) if pid_raw not in (None, "", "0", 0) else None
    if person_id is not None and session.get(Person, person_id) is None:
        raise ValueError("수령자를 찾을 수 없습니다.")
    vals = {
        "patent_id": patent_id, "type": type_, "status": status, "amount": amount, "paid_date": paid_date,
        "paid_raw": (data.get("paid_raw") or "").strip() or None, "note": (data.get("note") or "").strip() or None,
        "person_id": person_id,
    }
    if reward is None:
        reward = Reward(**vals)
        session.add(reward)
        session.flush()
        audit.diff_and_log(session, "reward", None, model_to_dict(reward))
    else:
        before = model_to_dict(reward)
        for k, v in vals.items():
            setattr(reward, k, v)
        session.flush()
        audit.diff_and_log(session, "reward", before, model_to_dict(reward))
    return reward


def delete_reward(session: Session, reward: Reward) -> None:
    audit.diff_and_log(session, "reward", model_to_dict(reward), None)
    session.delete(reward)
    session.flush()


def _parse_amount_won(v: Any) -> int | None:
    """입력 금액(원). '1,000,000', '100만', '100만원' 허용."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(round(v))
    s = str(v).strip().replace(",", "").replace(" ", "").replace("원", "").replace("₩", "")
    if not s:
        return None
    mult = 1
    if s.endswith("만"):
        s, mult = s[:-1], REWARD_UNIT
    try:
        n = float(s)
    except ValueError as e:
        raise ValueError(f"금액 형식이 잘못되었습니다: {v}") from e
    if n < 0:
        raise ValueError("금액은 0 이상이어야 합니다.")
    return int(round(n * mult))


def _parse_date(v: Any) -> date | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%Y.%m.%d", "%Y/%m/%d", "%Y%m%d", "%y.%m.%d"):
        try:
            return datetime.strptime(s.rstrip("."), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"날짜 형식이 잘못되었습니다: {v}")


def parse_reward_cell(value: Any, paid_value: Any = None, *, kind: str = "APP") -> dict[str, Any]:
    """엑셀 T/V(포상) + U/W(지급일) 셀 → reward 값 (가져오기 WP 재사용용).

    반환 {status, amount(원), paid_date, paid_raw, note, issue(None|rule_code)}; 값이 모두 비면 status=None.
    - '무' → 무 / '지급' → 지급(금액 NULL) / '거절' → 거절 / '미정','예정' → 미정
    - 숫자 → 지급, 금액 = 숫자 × 10,000원. 30000 이상의 정수는 날짜 시리얼 오입력 의심 → issue
    - 지급일: date/datetime → paid_date, 날짜 문자열 → paid_date, 그 외 텍스트 → paid_raw
    """
    out: dict[str, Any] = {"status": None, "amount": None, "paid_date": None, "paid_raw": None, "note": None,
                           "issue": None}
    if isinstance(value, str):
        value = value.strip()
    if value not in (None, ""):
        if isinstance(value, bool):
            value = None
        elif isinstance(value, (int, float)):
            if 30000 <= float(value) <= 80000 and float(value).is_integer():
                out["status"] = "미정"
                out["note"] = f"원본값 {int(value)} (날짜 오입력 의심)"
                out["issue"] = "REWARD_DATE_SERIAL"
            else:
                out["status"] = "지급"
                out["amount"] = int(round(float(value) * REWARD_UNIT))
        elif isinstance(value, (date, datetime)):
            out["status"] = "미정"
            out["note"] = f"원본값 {value} (날짜 오입력 의심)"
            out["issue"] = "REWARD_DATE_SERIAL"
        else:
            s = str(value).replace(",", "").replace(" ", "")
            num = re.fullmatch(r"(\d+(?:\.\d+)?)(만원|만)?", s)
            if s in ("무", "없음", "X", "x", "-"):
                out["status"] = "무"
            elif s.startswith("지급"):
                out["status"] = "지급"
            elif s.startswith("거절"):
                out["status"] = "거절"
            elif s in ("미정", "예정", "지급예정", "미지급"):
                out["status"] = "미정"
            elif num:
                out["status"] = "지급"
                out["amount"] = int(round(float(num.group(1)) * REWARD_UNIT))
            else:
                out["status"] = "미정"
                out["note"] = f"원본값 {value}"
                out["issue"] = "REWARD_TEXT"
    if isinstance(paid_value, str):
        paid_value = paid_value.strip()
    if paid_value not in (None, ""):
        if isinstance(paid_value, datetime):
            out["paid_date"] = paid_value.date()
        elif isinstance(paid_value, date):
            out["paid_date"] = paid_value
        else:
            try:
                out["paid_date"] = _parse_date(paid_value)
            except ValueError:
                out["paid_raw"] = str(paid_value)
        if out["status"] is None:
            out["status"] = "무" if out["paid_raw"] == "무" else "지급"
    return out
