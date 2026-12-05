"""권한 전환(unlock/lock) 뷰 + 템플릿 컨텍스트 주입."""
from __future__ import annotations

from flask import Blueprint, flash, g, jsonify, redirect, render_template, request, url_for

from app.auth import roles
from app.db import get_session
from app.services import audit

bp = Blueprint("auth", __name__, url_prefix="/auth")


def _payload() -> dict:
    if request.is_json:
        return request.get_json(silent=True) or {}
    return request.form.to_dict()


def _wants_json() -> bool:
    return request.is_json or request.headers.get("X-Requested-With") == "fetch" \
        or request.accept_mimetypes.best == "application/json"


def _reply(ok: bool, message: str, status: int = 200, **extra):
    if _wants_json():
        resp = jsonify(ok=ok, message=message, role=roles.current_role(), **extra)
        resp.status_code = status
        return resp
    flash(message, "success" if ok else "error")
    return redirect(_safe_next(request.form.get("next")) or _safe_referrer() or url_for("dashboard.index"))


def _safe_next(raw: str | None) -> str | None:
    """같은 사이트 안의 상대 경로만 허용 (오픈 리다이렉트 방지)."""
    raw = (raw or "").strip()
    if raw.startswith("/") and not raw.startswith("//") and "\\" not in raw:
        return raw
    return None


def _safe_referrer() -> str | None:
    """Referer 가 같은 호스트일 때만 그 경로로 돌아간다."""
    from urllib.parse import urlparse

    ref = request.referrer
    if not ref:
        return None
    u = urlparse(ref)
    if u.netloc and u.netloc != request.host:
        return None
    return _safe_next(u.path + (f"?{u.query}" if u.query else ""))


@bp.get("/")
def index():
    """권한 상태 페이지 (모달을 쓸 수 없는 환경용)."""
    return render_template("auth/index.html")


@bp.post("/unlock")
def unlock():
    """passcode 로 역할 상승. 입력: role(finance|admin), passcode, actor_name(선택)."""
    data = _payload()
    role = (data.get("role") or "").strip()
    passcode = data.get("passcode") or ""
    actor_name = (data.get("actor_name") or "").strip()
    ip = roles.client_ip()
    s = get_session()

    remaining = roles.lock_remaining(ip)
    if remaining:
        return _reply(False, f"시도 횟수 초과로 잠겼습니다. {remaining // 60 + 1}분 후 다시 시도하세요.",
                      429, locked_seconds=remaining)

    if role not in roles.ELEVATED_ROLES:
        return _reply(False, "전환할 권한을 선택하세요.", 400)

    if not roles.has_passcode(s, role):
        return _reply(False, f"{roles.ROLE_LABELS[role]} 암호가 아직 설정되지 않았습니다. "
                             f"서버에서 'manage.py set-passcode {role}' 를 실행하세요.", 400)

    if not roles.check_passcode(s, role, passcode):
        count, locked = roles.register_failure(ip)
        audit.log(s, "auth", ip, "lockout" if locked else "login_fail", field="role",
                  new=f"{role} ({actor_name})" if actor_name else role)
        s.commit()
        if locked:
            return _reply(False, f"암호가 {roles.MAX_FAILS}회 틀려 {roles.LOCK_SECONDS // 60}분간 잠겼습니다.",
                          429, locked_seconds=roles.LOCK_SECONDS)
        return _reply(False, f"암호가 올바르지 않습니다. ({count}/{roles.MAX_FAILS})", 401,
                      fails=count)

    roles.clear_failures(ip)
    roles.set_session_role(role, actor_name)
    audit.log(s, "auth", ip, "unlock", field="role", new=role)
    s.commit()
    return _reply(True, f"{roles.ROLE_LABELS[role]} 권한으로 전환했습니다.", actor_name=actor_name or None)


@bp.post("/lock")
def lock():
    """조회(viewer) 권한으로 되돌린다."""
    prev = roles.current_role()
    roles.set_session_role(roles.ROLE_VIEWER)
    if prev != roles.ROLE_VIEWER:
        s = get_session()
        audit.log(s, "auth", roles.client_ip(), "lock", field="role", old=prev, new=roles.ROLE_VIEWER)
        s.commit()
    return _reply(True, "조회 권한으로 전환했습니다.")


@bp.post("/actor")
def set_actor():
    """작성자 이름만 변경 (localStorage 동기화용)."""
    name = (_payload().get("actor_name") or "").strip()[:40]
    from flask import session
    session[roles.SESSION_ACTOR] = name or None
    return _reply(True, "이름을 저장했습니다.", actor_name=name or None)


@bp.app_context_processor
def inject_auth():
    """모든 템플릿에 role, role_label, actor_name, can(min_role) 주입."""
    role = roles.current_role()
    return {
        "role": role,
        "role_label": roles.ROLE_LABELS.get(role, role),
        "role_labels": roles.ROLE_LABELS,
        "actor_name": roles.current_actor(),
        "can": lambda min_role: roles.has_role(min_role, role),
        "role_expired": bool(g.get("role_expired")),
    }
