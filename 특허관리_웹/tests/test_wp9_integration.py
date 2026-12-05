"""WP9 — 통합 점검: 스키마·모델 일치, 백업 테이블 목록, 링크·메뉴, CSRF."""
from __future__ import annotations

import re

import pytest
from sqlalchemy import text

from tests.conftest import set_role


# ───────────────────────── 스키마 ↔ 모델 ─────────────────────────
def _db_columns(app) -> dict[str, set[str]]:
    eng = app.extensions["db_engine"]
    out: dict[str, set[str]] = {}
    with eng.connect() as c:
        tables = [r[0] for r in c.execute(text(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))]
        for t in tables:
            out[t] = {r[1] for r in c.exec_driver_sql(f'PRAGMA table_info("{t}")')}
    return out


def test_models_match_sql_schema(app):
    """migrations/*.sql 로 만든 테이블·열 == SQLAlchemy 모델 테이블·열 (드리프트 방지)."""
    from app.models import Base

    db = _db_columns(app)
    model = {t.name: {c.name for c in t.columns} for t in Base.metadata.sorted_tables}
    # schema_version 은 마이그레이션 관리용(모델 없음)
    assert set(db) - {"schema_version"} == set(model), (set(db) ^ set(model))
    diffs = {t: (db[t] ^ cols) for t, cols in model.items() if db[t] != cols}
    assert diffs == {}, diffs


def test_backup_known_tables_cover_all(app):
    from app.services.backup import KNOWN_TABLES

    assert set(_db_columns(app)) == set(KNOWN_TABLES)


# ───────────────────────── 링크·메뉴 ─────────────────────────
def test_all_url_for_endpoints_in_templates_exist(app):
    """템플릿·파이썬의 url_for('x.y') 가 모두 실제 엔드포인트인지."""
    from pathlib import Path

    root = Path(app.root_path)
    pat = re.compile(r"url_for\(\s*['\"]([A-Za-z_][\w.]*)['\"]")
    used: dict[str, str] = {}
    for f in list(root.rglob("*.html")) + list(root.rglob("*.py")):
        for m in pat.finditer(f.read_text(encoding="utf-8")):
            used.setdefault(m.group(1), str(f.relative_to(root)))
    endpoints = set(app.view_functions)
    missing = {ep: where for ep, where in used.items() if ep not in endpoints}
    assert missing == {}, missing


def test_nav_endpoints_exist_and_visible_per_role(app, client):
    from app.nav import NAV_ITEMS

    for item in NAV_ITEMS:
        ep = item["endpoint"] if isinstance(item, dict) else getattr(item, "endpoint", None)
        assert ep in app.view_functions, item
    for role in ("viewer", "finance", "admin"):
        set_role(client, role)
        r = client.get("/")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        # 관리자 메뉴는 admin 에게만
        assert ("/admin/" in html) == (role == "admin"), role


# ───────────────────────── CSRF ─────────────────────────
@pytest.fixture()
def csrf_app(app):
    app.config["CSRF_ENABLED"] = True
    return app


def _raw_client(app):
    from flask.testing import FlaskClient
    return FlaskClient(app, app.response_class, use_cookies=True)


def test_csrf_blocks_post_without_token(csrf_app):
    c = _raw_client(csrf_app)
    set_role(c, "admin")
    r = c.post("/auth/lock")
    assert r.status_code == 400
    r = c.post("/api/saved-filters", json={"name": "x", "query": {}})
    assert r.status_code == 400


def test_csrf_accepts_form_and_header_token(csrf_app):
    c = _raw_client(csrf_app)
    set_role(c, "admin")
    html = c.get("/").get_data(as_text=True)
    m = re.search(r'<meta name="csrf-token" content="([^"]+)"', html)
    assert m, "base.html 에 csrf-token meta 가 있어야 함"
    token = m.group(1)
    assert c.post("/auth/actor", data={"actor_name": "홍길동", "csrf_token": token}).status_code < 400
    r = c.post("/api/saved-filters", json={"name": "x", "query": {}}, headers={"X-CSRFToken": token})
    assert r.status_code < 400, r.get_data(as_text=True)
    # 다른 세션의 토큰은 거부
    c2 = _raw_client(csrf_app)
    set_role(c2, "admin")
    assert c2.post("/auth/lock", data={"csrf_token": token}).status_code == 400


def test_forms_include_csrf_field(csrf_app):
    """POST 폼을 렌더하는 주요 화면의 모든 <form method=post> 에 csrf_token 이 들어간다."""
    c = csrf_app.test_client()
    set_role(c, "admin")
    for url in ("/", "/admin/", "/imports/", "/patents/new", "/agents/new", "/auth/"):
        html = c.get(url).get_data(as_text=True)
        for form in re.findall(r"<form\b[^>]*method=[\"']post[\"'][^>]*>.*?</form>", html, flags=re.S | re.I):
            assert 'name="csrf_token"' in form, (url, form[:200])
