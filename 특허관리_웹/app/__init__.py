"""특허관리 웹 — Flask 앱 팩토리.

    from app import create_app
    app = create_app()                       # instance/config.toml 사용
    app = create_app({"data_dir": tmp, ...}) # 테스트

블루프린트는 BLUEPRINTS 고정 목록에서 등록한다. 각 모듈은 ``bp`` (flask.Blueprint)를 노출하고
대표 화면 엔드포인트 ``<bp이름>.index`` 를 유지해야 한다 (좌측 메뉴가 사용).
"""
from __future__ import annotations

import importlib
from datetime import date, datetime, timedelta
from typing import Any

from flask import Flask, jsonify, render_template, request

from app.config import ensure_dirs, load_config, load_secret_key

# (모듈 경로) — 각 모듈은 bp 를 노출. url_prefix 는 각 모듈의 Blueprint 정의에 있다.
BLUEPRINTS: tuple[str, ...] = (
    "app.auth.views",        # /auth
    "app.views.dashboard",   # /
    "app.views.patents",     # /patents
    "app.views.ledger",      # /ledger
    "app.views.agents",      # /agents
    "app.views.deadlines",   # /deadlines
    "app.views.stats",       # /stats
    "app.views.people",      # /people
    "app.views.imports",     # /imports
    "app.views.issues",      # /issues
    "app.views.history",     # /history
    "app.views.admin",       # /admin
    "app.views.api",         # /api
    "app.views.reconcile",   # /reconcile
    "app.views.summary",     # /summary
)


def create_app(config_overrides: dict[str, Any] | None = None) -> Flask:
    """앱 생성: 설정 → 폴더 → DB(+마이그레이션) → 권한 훅 → 블루프린트 → 템플릿 헬퍼."""
    cfg = load_config(config_overrides)
    ensure_dirs(cfg)

    app = Flask(__name__, instance_path=str(cfg["INSTANCE_DIR"]), instance_relative_config=False)
    app.config.update(cfg)
    app.config.update(
        SECRET_KEY=cfg.get("SECRET_KEY") or load_secret_key(cfg["INSTANCE_DIR"]),
        SESSION_COOKIE_NAME="patent_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        MAX_CONTENT_LENGTH=200 * 1024 * 1024,   # 엑셀·첨부 업로드 상한
        JSON_AS_ASCII=False,
    )
    app.json.ensure_ascii = False  # type: ignore[attr-defined]

    from app.db import init_db
    init_db(app)

    from app.auth import roles
    roles.init_app(app)

    from app import csrf
    csrf.init_app(app)

    @app.after_request
    def _security_headers(resp):
        # 클릭재킹·MIME 스니핑 방지, 외부로 URL(검색어 등) 유출 방지
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        return resp

    for mod_path in BLUEPRINTS:
        mod = importlib.import_module(mod_path)
        app.register_blueprint(mod.bp)

    _register_template_helpers(app)
    _register_error_handlers(app)
    return app


# ───────────────────────── 템플릿 헬퍼 ─────────────────────────
def refresh_code_cache(app: Flask) -> None:
    """code_status 등 코드표 캐시를 다시 읽는다 (관리자 설정에서 색 변경 후 호출)."""
    app.extensions.pop("code_cache", None)


def _code_cache(app: Flask) -> dict[str, Any]:
    cache = app.extensions.get("code_cache")
    if cache is None:
        from app.db import session_scope
        from app.models import CodeBusinessUnit, CodeStatus, Country

        with session_scope(app) as s:
            cache = {
                "status_codes": [(c.name, c.color) for c in s.query(CodeStatus).order_by(CodeStatus.sort)],
                "business_units": [c.name for c in s.query(CodeBusinessUnit).order_by(CodeBusinessUnit.sort)],
                "countries": [c.code for c in s.query(Country).order_by(Country.sort)],
            }
        app.extensions["code_cache"] = cache
    return cache


def _register_template_helpers(app: Flask) -> None:
    from app.nav import NAV_GROUPS, NAV_ITEMS

    @app.context_processor
    def inject_globals():
        cache = _code_cache(app)
        return {
            "NAV_ITEMS": NAV_ITEMS,
            "NAV_GROUPS": NAV_GROUPS,
            "status_codes": cache["status_codes"],
            "business_units": cache["business_units"],
            "countries": cache["countries"],
            "today": date.today(),
        }

    @app.template_filter("won")
    def won(v: Any, unit: str = "") -> str:
        """정수 금액 → '1,234,000' (None·정의 안 된 값 → '')."""
        from jinja2 import Undefined
        if v is None or v == "" or isinstance(v, Undefined):
            return ""
        try:
            return f"{int(round(float(v))):,}{unit}"
        except (TypeError, ValueError):
            return str(v)

    @app.template_filter("ymd")
    def ymd(v: Any) -> str:
        """date/datetime → 'YYYY-MM-DD'."""
        if v is None:
            return ""
        if isinstance(v, datetime):
            return v.strftime("%Y-%m-%d")
        if isinstance(v, date):
            return v.isoformat()
        return str(v)

    @app.template_filter("ymdhm")
    def ymdhm(v: Any) -> str:
        if isinstance(v, datetime):
            return v.strftime("%Y-%m-%d %H:%M")
        return ymd(v)

    @app.template_filter("dash")
    def dash(v: Any) -> Any:
        """빈 값은 '–' 로."""
        return "–" if v is None or v == "" else v


def _register_error_handlers(app: Flask) -> None:
    def _json_wanted() -> bool:
        return request.path.startswith("/api") or request.is_json

    @app.errorhandler(403)
    def _403(e):
        # abort(403, description="admin") 처럼 필요 역할을 description 으로 넘길 수 있다
        from app.auth.roles import ELEVATED_ROLES, ROLE_FINANCE, forbidden_response
        desc = getattr(e, "description", None)
        return forbidden_response(desc if desc in ELEVATED_ROLES else ROLE_FINANCE)

    @app.errorhandler(404)
    def _404(e):
        if _json_wanted():
            return jsonify(error="not_found", message="찾을 수 없습니다."), 404
        return render_template("errors/error.html", code=404, title="페이지를 찾을 수 없습니다",
                               message="주소가 바뀌었거나 삭제된 항목입니다."), 404

    @app.errorhandler(409)
    def _409(e):
        msg = "다른 사용자가 먼저 수정했습니다. 새로고침 후 다시 시도하세요."
        if _json_wanted() or request.headers.get("HX-Request"):
            return jsonify(error="conflict", message=msg), 409
        return render_template("errors/error.html", code=409, title="수정 충돌", message=msg), 409

    @app.errorhandler(NotImplementedError)
    def _not_impl(e):
        msg = f"아직 구현되지 않은 기능입니다. ({e})" if str(e) else "아직 구현되지 않은 기능입니다."
        if _json_wanted():
            return jsonify(error="not_implemented", message=msg), 501
        return render_template("errors/error.html", code=501, title="준비 중", message=msg), 501

    @app.errorhandler(500)
    def _500(e):
        if _json_wanted():
            return jsonify(error="server_error", message="서버 오류가 발생했습니다."), 500
        return render_template("errors/error.html", code=500, title="서버 오류",
                               message="잠시 후 다시 시도하세요. 문제가 계속되면 관리자에게 알려 주세요."), 500
