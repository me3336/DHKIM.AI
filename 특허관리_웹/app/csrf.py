"""가벼운 CSRF 방어 (세션 결합 토큰) — WP9.

- 토큰: 세션마다 1개(``session['_csrf']``), 처음 필요할 때 생성.
- 검사: POST/PUT/PATCH/DELETE 요청은 폼 필드 ``csrf_token`` 또는 헤더 ``X-CSRFToken`` 이
  세션 토큰과 같아야 한다. 다르면 400.
- 주입:
  · 템플릿 폼: ``{{ csrf_field() }}`` (Jinja 전역) → hidden input
  · fetch/HTMX: base.html 의 ``<meta name="csrf-token">`` 를 app.js 가 읽어 헤더로 붙인다
    (window.fetch 래핑 + htmx:configRequest). 동적으로 만든 폼은 submit 시 hidden 필드를 보충.
- ``app.config['CSRF_ENABLED'] = False`` 로 끌 수 있다(기본 켜짐).

SameSite=Lax 쿠키만으로도 대부분의 교차 사이트 POST 가 막히지만, 같은 사이트의 다른 사내 웹
(서브도메인·다른 포트 등)에서 오는 요청과 구형 브라우저까지 막기 위해 토큰을 추가로 검사한다.
"""
from __future__ import annotations

import hmac
import secrets

from flask import Flask, jsonify, render_template, request, session
from markupsafe import Markup, escape

SESSION_KEY = "_csrf"
FORM_FIELD = "csrf_token"
HEADER = "X-CSRFToken"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def csrf_token() -> str:
    tok = session.get(SESSION_KEY)
    if not tok:
        tok = secrets.token_urlsafe(32)
        session[SESSION_KEY] = tok
    return tok


def csrf_field() -> Markup:
    return Markup(f'<input type="hidden" name="{FORM_FIELD}" value="{escape(csrf_token())}">')


def _submitted_token() -> str:
    tok = request.headers.get(HEADER, "")
    if not tok and request.mimetype in ("application/x-www-form-urlencoded", "multipart/form-data"):
        tok = request.form.get(FORM_FIELD, "")
    return tok


def _reject():
    msg = "보안 토큰이 없거나 만료되었습니다. 페이지를 새로고침한 뒤 다시 시도하세요."
    if request.path.startswith("/api") or request.is_json or request.headers.get("X-Requested-With"):
        return jsonify(error="csrf", message=msg), 400
    return render_template("errors/error.html", code=400, title="요청을 처리할 수 없습니다", message=msg), 400


def check_csrf():
    """before_request 훅."""
    from flask import current_app

    if request.method not in UNSAFE_METHODS or not current_app.config.get("CSRF_ENABLED", True):
        return None
    expected = session.get(SESSION_KEY)
    got = _submitted_token()
    if not expected or not got or not hmac.compare_digest(str(expected), str(got)):
        return _reject()
    return None


def init_app(app: Flask) -> None:
    app.config.setdefault("CSRF_ENABLED", True)
    app.before_request(check_csrf)
    app.jinja_env.globals["csrf_token"] = csrf_token
    app.jinja_env.globals["csrf_field"] = csrf_field
