"""감사 로그 (변경 이력).

모든 데이터 변경은 이 모듈을 거쳐 audit_log 에 남긴다. 역할·작성자·IP·호스트명은
요청 컨텍스트(flask.g / session / request)에서 자동으로 채운다. 스크립트에서 호출하면
role='admin', actor='system' 으로 기록된다.
"""
from __future__ import annotations

import json
import socket
import threading
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable

from flask import has_request_context
from sqlalchemy.orm import Session

from app.models import AuditLog

# diff 에서 무시하는 필드 (자동 갱신)
DEFAULT_IGNORE: frozenset[str] = frozenset({"updated_at", "created_at", "version", "raw_json"})

_host_cache: dict[str, str | None] = {}
_host_lock = threading.Lock()


def _to_text(v: Any) -> str | None:
    """감사로그 저장용 문자열 변환."""
    if v is None:
        return None
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, datetime):
        return v.isoformat(sep=" ", timespec="seconds")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (int, float, Decimal)):
        return str(v)
    try:
        return json.dumps(v, ensure_ascii=False, default=str)
    except Exception:
        return str(v)


def _hostname(ip: str | None) -> str | None:
    """IP → 호스트명 (캐시). 루프백은 서버 호스트명. 실패하면 None."""
    if not ip:
        return None
    with _host_lock:
        if ip in _host_cache:
            return _host_cache[ip]
    if ip in ("127.0.0.1", "::1"):
        name: str | None = socket.gethostname()
    else:
        try:
            name = socket.gethostbyaddr(ip)[0]
        except Exception:
            name = None
    with _host_lock:
        _host_cache[ip] = name
    return name


def request_context_info() -> dict[str, str | None]:
    """현재 요청의 role/actor/ip/hostname. 요청 밖이면 시스템 값."""
    if not has_request_context():
        return {"role": "admin", "actor_name": "system", "client_ip": None, "hostname": socket.gethostname()}
    from app.auth.roles import client_ip, current_actor, current_role

    ip = client_ip()
    return {"role": current_role(), "actor_name": current_actor(), "client_ip": ip, "hostname": _hostname(ip)}


def log(
    session: Session,
    entity: str,
    entity_id: Any,
    action: str,
    field: str | None = None,
    old: Any = None,
    new: Any = None,
    batch_id: Any = None,
) -> AuditLog:
    """감사로그 1건 추가 (커밋은 호출자).

    entity    : 'patent' | 'ledger_entry' | 'reward' | 'agent' | 'auth' | 'setting' | …
    entity_id : 대상 id (복합키는 'kind/scope' 같은 문자열)
    action    : 'create' | 'update' | 'delete' | 'restore' | 'import' | 'unlock' | 'login_fail' | 'lockout' | …
    """
    info = request_context_info()
    row = AuditLog(
        role=info["role"],
        actor_name=info["actor_name"],
        client_ip=info["client_ip"],
        hostname=info["hostname"],
        entity=entity,
        entity_id=_to_text(entity_id),
        action=action,
        field=field,
        old=_to_text(old),
        new=_to_text(new),
        batch_id=_to_text(batch_id),
    )
    session.add(row)
    return row


def _norm(v: Any) -> Any:
    """비교용 정규화: '' 와 None 동일 취급, date/datetime 은 문자열."""
    if v == "":
        return None
    if isinstance(v, (date, datetime)):
        return _to_text(v)
    return v


def changed_fields(before: dict[str, Any], after: dict[str, Any], ignore: Iterable[str] = DEFAULT_IGNORE) -> list[str]:
    """두 dict 사이에서 값이 달라진 키 목록 (after 의 키 순서)."""
    ign = set(ignore)
    keys = list(after.keys()) + [k for k in before.keys() if k not in after]
    return [k for k in keys if k not in ign and _norm(before.get(k)) != _norm(after.get(k))]


def diff_and_log(
    session: Session,
    entity: str,
    obj_before_dict: dict[str, Any] | None,
    obj_after_dict: dict[str, Any] | None,
    *,
    entity_id: Any = None,
    action: str | None = None,
    batch_id: Any = None,
    ignore: Iterable[str] = DEFAULT_IGNORE,
) -> list[str]:
    """변경 전/후 dict 를 비교해 필드별로 audit_log 를 남기고 바뀐 필드 목록을 반환한다.

    - before 가 None → action='create' 1건 (new = after 전체 JSON)
    - after 가 None  → action='delete' 1건 (old = before 전체 JSON)
    - 둘 다 있으면 → 바뀐 필드마다 action='update' 1건
    entity_id 생략 시 after['id'] 또는 before['id'] 사용.
    dict 는 ``app.models.model_to_dict(obj)`` 로 만들면 된다.
    """
    before = obj_before_dict
    after = obj_after_dict
    if entity_id is None:
        entity_id = (after or {}).get("id", (before or {}).get("id"))
    ign = set(ignore)

    if before is None and after is not None:
        log(session, entity, entity_id, action or "create",
            new={k: v for k, v in after.items() if k not in ign}, batch_id=batch_id)
        return list(after.keys())
    if after is None and before is not None:
        log(session, entity, entity_id, action or "delete",
            old={k: v for k, v in before.items() if k not in ign}, batch_id=batch_id)
        return list(before.keys())
    if before is None or after is None:
        return []

    fields = changed_fields(before, after, ign)
    for f in fields:
        log(session, entity, entity_id, action or "update", field=f,
            old=before.get(f), new=after.get(f), batch_id=batch_id)
    return fields
