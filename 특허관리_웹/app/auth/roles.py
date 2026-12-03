"""권한(역할) — 계정 없이 passcode 로 역할을 올린다 (DESIGN §4).

역할 순서: viewer < finance < admin

- ``current_role()``      : 세션의 현재 역할 (유휴 시간 초과 시 viewer 로 자동 복귀)
- ``require_role('finance')`` : 뷰 데코레이터. 부족하면 HTML 403 페이지 / /api 는 JSON 403
- ``mask_fields(role, data)`` : viewer 응답에서 비용·포상금액·개인연락처 키를 제거
- ``check_passcode / set_passcode`` : werkzeug scrypt 해시를 setting 테이블에 저장
- 잠금: 같은 IP 5회 실패 → 10분 잠금 (메모리 + audit)
"""
from __future__ import annotations

import threading
import time
from functools import wraps
from typing import Any, Callable, Iterable

from flask import abort, current_app, g, has_request_context, jsonify, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash

# ─────────────────────────── 역할 상수 ───────────────────────────
ROLE_VIEWER = "viewer"
ROLE_FINANCE = "finance"
ROLE_ADMIN = "admin"
ROLES: tuple[str, ...] = (ROLE_VIEWER, ROLE_FINANCE, ROLE_ADMIN)
ROLE_LEVEL: dict[str, int] = {ROLE_VIEWER: 0, ROLE_FINANCE: 1, ROLE_ADMIN: 2}
ROLE_LABELS: dict[str, str] = {ROLE_VIEWER: "조회", ROLE_FINANCE: "재경", ROLE_ADMIN: "관리자"}
# passcode 로 올릴 수 있는 역할
ELEVATED_ROLES: tuple[str, ...] = (ROLE_FINANCE, ROLE_ADMIN)

# 세션 키
SESSION_ROLE = "role"
SESSION_ACTOR = "actor_name"
SESSION_LAST_SEEN = "last_seen"

# ─────────────────────────── 마스킹 대상 키 ───────────────────────────
# viewer 응답(JSON·템플릿 컨텍스트)에서 제거되는 키. '*_cost', '*_amount' 로 끝나는 키도 제거.
COST_FIELDS: frozenset[str] = frozenset({
    # 비용
    "app_cost", "reg_cost", "reg_cost_override", "override_note",
    # 원장 금액
    "fee", "vat", "official_fee", "remit_fee", "total",
    # 포상 금액
    "amount",
    # 대리인 담당자 개인연락처
    "direct_phone", "mobile", "email",
})
MASK_SUFFIXES: tuple[str, ...] = ("_cost", "_amount")

# ─────────────────────────── 잠금 정책 ───────────────────────────
MAX_FAILS = 5
LOCK_SECONDS = 10 * 60
_fail_lock = threading.Lock()
_fails: dict[str, list[float]] = {}     # ip -> 실패 시각들 (잠금 창 안)
_locked_until: dict[str, float] = {}    # ip -> 잠금 해제 시각


# ─────────────────────────── 역할 조회 ───────────────────────────
def role_level(role: str | None) -> int:
    return ROLE_LEVEL.get(role or ROLE_VIEWER, 0)


def has_role(min_role: str, role: str | None = None) -> bool:
    """role(생략 시 현재 역할)이 min_role 이상인가."""
    return role_level(role if role is not None else current_role()) >= role_level(min_role)


def current_role() -> str:
    """현재 요청의 역할. 요청 컨텍스트 밖(스크립트)에서는 admin 으로 간주한다."""
    if not has_request_context():
        return ROLE_ADMIN
    if "role" in g:
        return g.role
    role = session.get(SESSION_ROLE, ROLE_VIEWER)
    return role if role in ROLE_LEVEL else ROLE_VIEWER


def current_actor() -> str | None:
    """감사로그용 사용자 이름(선택 입력)."""
    if not has_request_context():
        return None
    return session.get(SESSION_ACTOR) or None


def client_ip() -> str | None:
    if not has_request_context():
        return None
    return request.remote_addr


def enforce_idle_timeout() -> None:
    """before_request 훅: 상승 권한이 유휴 시간을 넘기면 viewer 로 복귀시키고 g.role 확정."""
    role = session.get(SESSION_ROLE, ROLE_VIEWER)
    if role not in ROLE_LEVEL:
        role = ROLE_VIEWER
    now = time.time()
    if role != ROLE_VIEWER:
        idle = int(current_app.config.get("session_idle_minutes", 30)) * 60
        last = float(session.get(SESSION_LAST_SEEN, 0) or 0)
        if last and now - last > idle:
            session[SESSION_ROLE] = ROLE_VIEWER
            role = ROLE_VIEWER
            g.role_expired = True
        else:
            # 알림 폴링(/api/alerts)은 사용자 활동이 아니므로 유휴시간을 연장하지 않는다
            if request.endpoint != "api.alerts":
                session[SESSION_LAST_SEEN] = now
    g.role = role


def set_session_role(role: str, actor_name: str | None = None) -> None:
    """세션 역할 설정 (unlock 성공 시)."""
    if role not in ROLE_LEVEL:
        raise ValueError(f"알 수 없는 역할: {role}")
    session[SESSION_ROLE] = role
    session[SESSION_LAST_SEEN] = time.time()
    if actor_name is not None:
        session[SESSION_ACTOR] = actor_name.strip()[:40] or None
    session.permanent = True
    g.role = role


# ─────────────────────────── 데코레이터 ───────────────────────────
def _wants_json() -> bool:
    if request.path.startswith("/api"):
        return True
    if request.is_json:
        return True
    best = request.accept_mimetypes.best_match(["application/json", "text/html"])
    return best == "application/json" and request.accept_mimetypes[best] > request.accept_mimetypes["text/html"]


def forbidden_response(min_role: str):
    """권한 부족 응답 (HTML 또는 JSON)."""
    msg = f"{ROLE_LABELS.get(min_role, min_role)} 이상 권한이 필요합니다."
    if _wants_json():
        resp = jsonify(error="forbidden", required_role=min_role, role=current_role(), message=msg)
        resp.status_code = 403
        return resp
    return render_template("errors/403.html", required_role=min_role, message=msg), 403


def require_role(min_role: str) -> Callable:
    """뷰 데코레이터: ``@require_role('finance')``.

    블루프린트 전체에 걸 때는 ``bp.before_request(blueprint_guard('finance'))`` 사용.
    """
    if min_role not in ROLE_LEVEL:
        raise ValueError(f"알 수 없는 역할: {min_role}")

    def deco(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any):
            if not has_role(min_role):
                return forbidden_response(min_role)
            return fn(*args, **kwargs)

        wrapper.required_role = min_role  # type: ignore[attr-defined]
        return wrapper

    return deco


def blueprint_guard(min_role: str) -> Callable:
    """블루프린트 before_request 용 가드."""
    def guard():
        if not has_role(min_role):
            return forbidden_response(min_role)
        return None
    return guard


# ─────────────────────────── 마스킹 ───────────────────────────
def is_masked_key(key: str) -> bool:
    return key in COST_FIELDS or key.endswith(MASK_SUFFIXES)


def mask_fields(role: str | None, data: Any) -> Any:
    """viewer 이면 비용·포상금액·개인연락처 키를 **제거한** 사본을 돌려준다.

    dict / list / tuple 을 재귀적으로 처리한다. finance/admin 은 원본 그대로 반환.
    """
    if role_level(role) >= ROLE_LEVEL[ROLE_FINANCE]:
        return data
    if isinstance(data, dict):
        return {k: mask_fields(role, v) for k, v in data.items() if not (isinstance(k, str) and is_masked_key(k))}
    if isinstance(data, list):
        return [mask_fields(role, v) for v in data]
    if isinstance(data, tuple):
        return tuple(mask_fields(role, v) for v in data)
    return data


def visible_columns(role: str | None, columns: Iterable[str]) -> list[str]:
    """열 이름 목록에서 role 이 볼 수 없는 열을 뺀다 (Tabulator 열 정의·엑셀 내보내기용)."""
    if role_level(role) >= ROLE_LEVEL[ROLE_FINANCE]:
        return list(columns)
    return [c for c in columns if not is_masked_key(c)]


# ─────────────────────────── passcode ───────────────────────────
def passcode_setting_key(role: str) -> str:
    return f"passcode_{role}"


def set_passcode(db_session, role: str, passcode: str) -> None:
    """passcode 를 scrypt 해시로 저장한다 (커밋은 호출자)."""
    from app.models import set_setting

    if role not in ELEVATED_ROLES:
        raise ValueError("passcode 는 finance/admin 에만 설정할 수 있습니다.")
    if not passcode or len(passcode) < 4:
        raise ValueError("passcode 는 4자 이상이어야 합니다.")
    set_setting(db_session, passcode_setting_key(role), generate_password_hash(passcode, method="scrypt"))


def has_passcode(db_session, role: str) -> bool:
    from app.models import get_setting
    return bool(get_setting(db_session, passcode_setting_key(role)))


def check_passcode(db_session, role: str, passcode: str) -> bool:
    """passcode 검증. 미설정이면 항상 False."""
    from app.models import get_setting

    if role not in ELEVATED_ROLES or not passcode:
        return False
    hashed = get_setting(db_session, passcode_setting_key(role))
    if not hashed:
        return False
    try:
        return check_password_hash(hashed, passcode)
    except Exception:  # 손상된 해시
        return False


# ─────────────────────────── 잠금 ───────────────────────────
def lock_remaining(ip: str | None) -> int:
    """잠금 남은 초 (0 = 잠금 아님)."""
    if not ip:
        return 0
    with _fail_lock:
        until = _locked_until.get(ip, 0)
        rem = int(until - time.time())
        if rem <= 0:
            _locked_until.pop(ip, None)
            return 0
        return rem


def register_failure(ip: str | None) -> tuple[int, bool]:
    """실패 1회 기록. (현재 실패횟수, 이번에 잠겼는지) 반환."""
    if not ip:
        return 0, False
    now = time.time()
    with _fail_lock:
        lst = [t for t in _fails.get(ip, []) if now - t < LOCK_SECONDS]
        lst.append(now)
        if len(lst) >= MAX_FAILS:
            _locked_until[ip] = now + LOCK_SECONDS
            _fails.pop(ip, None)
            return len(lst), True
        _fails[ip] = lst
        return len(lst), False


def clear_failures(ip: str | None) -> None:
    if not ip:
        return
    with _fail_lock:
        _fails.pop(ip, None)
        _locked_until.pop(ip, None)


def reset_lockouts() -> None:
    """(테스트용) 모든 잠금 초기화."""
    with _fail_lock:
        _fails.clear()
        _locked_until.clear()


def init_app(app) -> None:
    """before_request 훅 등록."""
    app.before_request(enforce_idle_timeout)


def abort_unless(min_role: str) -> None:
    """뷰 본문 안에서 쓰는 즉시 차단 (abort(403))."""
    if not has_role(min_role):
        abort(403, description=min_role)
