"""관리자 설정 화면 (WP6) — /admin

탭: 권한 비밀번호 · 백업 · 코드 관리 · 연차료/존속기간 규칙 · 알림 기준 · 시스템 정보.
모든 저장은 audit_log 에 남긴다 (entity='setting' | 'code_status' | 'annuity_rule' …).
"""
from __future__ import annotations

import json
import re
import socket
from pathlib import Path

from flask import (Blueprint, current_app, flash, g, jsonify, redirect, render_template, request, url_for)
from sqlalchemy import func

from app.auth.roles import ELEVATED_ROLES, ROLE_LABELS, has_passcode, require_role, set_passcode
from app.db import current_schema_version, get_engine, get_session
from app.models import (
    AnnuityRule, BackupLog, CodeBusinessUnit, CodeStatus, Country, Patent, TermRule, get_setting,
    model_to_dict, set_setting,
)
from app.services import audit
from app.services import backup as backup_svc

bp = Blueprint("admin", __name__, url_prefix="/admin")

TABS: tuple[tuple[str, str], ...] = (
    ("passcode", "권한 비밀번호"),
    ("backup", "백업"),
    ("codes", "코드 관리"),
    ("rules", "연차료·존속기간 규칙"),
    ("alerts", "알림 기준"),
    ("system", "시스템 정보"),
)
TAB_KEYS = {k for k, _ in TABS}

ALERT_D30_KEY = "alert_d30"
ALERT_D90_KEY = "alert_d90"
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
KINDS_ALL = ("특허", "실용신안", "디자인", "상표")


def _back(tab: str, anchor: str | None = None):
    return redirect(url_for("admin.index", tab=tab) + (f"#{anchor}" if anchor else ""))


def _wants_json() -> bool:
    return request.is_json or request.headers.get("HX-Request") == "true" or \
        request.accept_mimetypes.best == "application/json"


def _set_setting_audited(s, key: str, value: str | None, *, secret: bool = False) -> bool:
    old = get_setting(s, key)
    if (old or "") == (value or ""):
        return False
    set_setting(s, key, value)
    audit.log(s, "setting", key, "update", old=None if secret else old, new=None if secret else value)
    return True


def lan_ip() -> str:
    """서버의 LAN IP (외부로 패킷을 보내지 않는 UDP connect 트릭)."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("10.255.255.255", 1))
            ip = sock.getsockname()[0]
        finally:
            sock.close()
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return "127.0.0.1"


def alert_thresholds(s) -> tuple[int, int]:
    def _int(key: str, default: int) -> int:
        try:
            return int(get_setting(s, key) or default)
        except ValueError:
            return default
    return _int(ALERT_D30_KEY, 30), _int(ALERT_D90_KEY, 90)


# ───────────────────────── 화면 ─────────────────────────
@bp.get("/")
@require_role("admin")
def index():
    """관리자 설정 첫 화면."""
    tab = request.args.get("tab", "passcode")
    if tab not in TAB_KEYS:
        tab = "passcode"
    s = get_session()
    app = current_app
    ctx: dict = {"title": "관리자 설정", "tabs": TABS, "tab": tab}

    ctx["passcodes"] = {r: has_passcode(s, r) for r in ELEVATED_ROLES}
    ctx["role_labels"] = ROLE_LABELS

    if tab == "backup":
        page = max(1, request.args.get("page", 1, type=int))
        per = 20
        q = s.query(BackupLog).order_by(BackupLog.ts.desc(), BackupLog.id.desc())
        total = q.count()
        ctx.update(
            backup_logs=q.offset((page - 1) * per).limit(per).all(),
            page=page, pages=max(1, (total + per - 1) // per),
            backup_dir_setting=get_setting(s, backup_svc.SETTING_BACKUP_DIR),
            backup_dir_effective=backup_svc.extra_backup_dir(app),
            backup_dir_config=app.config.get("BACKUP_DIR"),
            local_backup_dir=app.config["LOCAL_BACKUP_DIR"],
            backup_times=", ".join(backup_svc.backup_times(app)),
            retention=backup_svc.retention(app),
            local_backups=backup_svc.list_local_backups(app)[:60],
            last_status=backup_svc.last_backup_status(s),
            banner=backup_svc.backup_banner(s),
            scheduler_running=app.extensions.get("backup_scheduler") is not None,
        )
    elif tab == "codes":
        used_status = dict(s.query(Patent.status, func.count()).filter(Patent.deleted_at.is_(None))
                           .group_by(Patent.status).all())
        used_bu = dict(s.query(Patent.business_unit, func.count()).filter(Patent.deleted_at.is_(None))
                       .group_by(Patent.business_unit).all())
        used_country = dict(s.query(Patent.country, func.count()).filter(Patent.deleted_at.is_(None))
                            .group_by(Patent.country).all())
        ctx.update(
            code_status=s.query(CodeStatus).order_by(CodeStatus.sort, CodeStatus.name).all(),
            code_bu=s.query(CodeBusinessUnit).order_by(CodeBusinessUnit.sort, CodeBusinessUnit.name).all(),
            code_country=s.query(Country).order_by(Country.sort, Country.code).all(),
            used_status=used_status, used_bu=used_bu, used_country=used_country,
        )
    elif tab == "rules":
        ctx.update(
            annuity_rules=s.query(AnnuityRule).order_by(AnnuityRule.country.is_(None), AnnuityRule.country,
                                                         AnnuityRule.kind, AnnuityRule.id).all(),
            term_rules=s.query(TermRule).all(),
            country_list=[c.code for c in s.query(Country).order_by(Country.sort)],
            kinds=KINDS_ALL,
        )
    elif tab == "alerts":
        d30, d90 = alert_thresholds(s)
        ctx.update(alert_d30=d30, alert_d90=d90)
    elif tab == "system":
        ctx.update(system=_system_info(s))
    return render_template("admin/index.html", **ctx)


def _system_info(s) -> dict:
    app = current_app
    db_path = Path(app.config["DB_PATH"])
    size = db_path.stat().st_size if db_path.exists() else 0
    for suffix in ("-wal", "-shm"):
        extra = Path(str(db_path) + suffix)
        if extra.exists():
            size += extra.stat().st_size
    engine = get_engine()
    with engine.connect() as c:
        counts = {}
        for n in backup_svc.list_tables(c):
            sql = backup_svc.count_sql(n)   # 식별자 정규식 + 화이트리스트 검증, 실패 시 None
            if sql is None:
                counts[n] = None
                continue
            # 테이블명은 검증·인용된 화이트리스트 값 (사용자 입력 아님)
            counts[n] = c.exec_driver_sql(sql).scalar()  # nosemgrep -- 검증된 화이트리스트 식별자
        versions = c.exec_driver_sql("SELECT version, name, applied_at FROM schema_version ORDER BY version").all()
    host, port = app.config["host"], app.config["port"]
    ip = lan_ip()
    return {
        "db_path": str(db_path), "db_size": size, "schema_version": current_schema_version(engine),
        "migrations": versions, "counts": counts, "host": host, "port": port,
        "hostname": socket.gethostname(), "lan_ip": ip, "share_url": f"http://{ip}:{port}",
        "data_dir": str(app.config["DATA_DIR"]), "app_version": app.config.get("APP_VERSION", backup_svc.APP_VERSION),
    }


# ───────────────────────── 권한 비밀번호 ─────────────────────────
@bp.post("/passcode")
@require_role("admin")
def passcode():
    role = request.form.get("role", "")
    new = request.form.get("passcode", "")
    confirm = request.form.get("confirm", "")
    if role not in ELEVATED_ROLES:
        flash("역할을 선택하세요.", "error")
        return _back("passcode")
    if new != confirm:
        flash("두 입력이 다릅니다.", "error")
        return _back("passcode")
    s = get_session()
    try:
        set_passcode(s, role, new)
    except ValueError as e:
        flash(str(e), "error")
        return _back("passcode")
    audit.log(s, "setting", f"passcode_{role}", "set_passcode")
    s.commit()
    flash(f"{ROLE_LABELS[role]} 암호를 변경했습니다.", "success")
    return _back("passcode")


# ───────────────────────── 백업 ─────────────────────────
@bp.post("/backup/settings")
@require_role("admin")
def backup_settings():
    s = get_session()
    f = request.form
    errors = []
    if "backup_dir" in f:
        _set_setting_audited(s, backup_svc.SETTING_BACKUP_DIR, f.get("backup_dir", "").strip())
    if "backup_times" in f:
        times = backup_svc.parse_times(f.get("backup_times"))
        if not times:
            errors.append("백업 시각은 '12:30, 18:30' 형식으로 입력하세요.")
        else:
            _set_setting_audited(s, backup_svc.SETTING_BACKUP_TIMES, ",".join(times))
    for key in (backup_svc.SETTING_RETENTION_DAILY, backup_svc.SETTING_RETENTION_MONTHLY):
        if key in f:
            try:
                v = int(f.get(key, ""))
                if not 1 <= v <= 365:
                    raise ValueError
                _set_setting_audited(s, key, str(v))
            except ValueError:
                errors.append("보존 개수는 1~365 사이 숫자입니다.")
    s.commit()
    backup_svc.reschedule(current_app)
    if errors:
        for e in errors:
            flash(e, "error")
    else:
        flash("백업 설정을 저장했습니다.", "success")
    return _back("backup")


@bp.post("/backup/test")
@require_role("admin")
def backup_test():
    path = (request.form.get("path") or (request.get_json(silent=True) or {}).get("path") or "").strip()
    if not path:
        eff = backup_svc.extra_backup_dir(current_app)
        path = str(eff) if eff else str(current_app.config["LOCAL_BACKUP_DIR"])
    result = backup_svc.check_backup_path(path)
    result["path"] = path
    if _wants_json():
        return jsonify(result)
    flash(f"{path}: {result['message']}", "success" if result["ok"] else "error")
    return _back("backup")


@bp.post("/backup/run")
@require_role("admin")
def backup_run():
    result = backup_svc.run_backup("manual", current_app._get_current_object())  # type: ignore[attr-defined]
    s = get_session()
    audit.log(s, "backup", result.get("path"), "backup", new=result.get("status"))
    s.commit()
    if _wants_json():
        return jsonify({k: v for k, v in result.items() if k != "manifest"})
    cat = {"ok": "success", "partial": "warning"}.get(result["status"], "error")
    flash(f"백업 {result['status']}: {result['message']}", cat)
    return _back("backup")


@bp.post("/backup/restore")
@require_role("admin")
def backup_restore():
    name = request.form.get("name", "")
    if request.form.get("confirm", "").strip() != "복원":
        flash("확인란에 '복원'을 정확히 입력해야 복원합니다.", "error")
        return _back("backup", "restore")
    match = next((b for b in backup_svc.list_local_backups(current_app) if b["name"] == name and b["db"]), None)
    if match is None:
        flash("선택한 백업을 찾을 수 없습니다.", "error")
        return _back("backup", "restore")
    # 요청 세션 연결을 먼저 반납 (엔진 dispose 전에)
    sess = g.pop("db_session", None)
    if sess is not None:
        sess.close()
    result = backup_svc.restore_backup(match["db"], current_app._get_current_object())  # type: ignore[attr-defined]
    if result["status"] == "ok":
        flash(f"{result['message']} — 복원 전 DB 는 {Path(result['pre_backup_path']).name} 로 보관했습니다.", "success")
    else:
        flash(result["message"], "error")
    return _back("backup")


# ───────────────────────── 코드 관리 ─────────────────────────
def _refresh_codes() -> None:
    from app import refresh_code_cache
    refresh_code_cache(current_app)


@bp.post("/codes/status")
@require_role("admin")
def codes_status():
    s = get_session()
    f = request.form
    changed = 0
    for row in s.query(CodeStatus).all():
        before = model_to_dict(row)
        color = f.get(f"color__{row.name}")
        sort = f.get(f"sort__{row.name}")
        if color is not None:
            if not _COLOR_RE.match(color):
                flash(f"'{row.name}' 색상 형식이 잘못되었습니다 (#RRGGBB).", "error")
                continue
            row.color = color.lower()
        if sort not in (None, ""):
            try:
                row.sort = int(sort)
            except ValueError:
                pass
        changed += len(audit.diff_and_log(s, "code_status", before, model_to_dict(row), entity_id=row.name))
    new_name = (f.get("new_name") or "").strip()
    if new_name:
        if s.get(CodeStatus, new_name):
            flash(f"이미 있는 상태입니다: {new_name}", "error")
        else:
            color = f.get("new_color") or "#6b7280"
            if not _COLOR_RE.match(color):
                color = "#6b7280"
            max_sort = s.query(func.max(CodeStatus.sort)).scalar() or 0
            row = CodeStatus(name=new_name[:20], color=color.lower(), sort=max_sort + 1)
            s.add(row)
            audit.diff_and_log(s, "code_status", None, model_to_dict(row), entity_id=row.name)
            changed += 1
    s.commit()
    _refresh_codes()
    flash(f"상태 코드를 저장했습니다 ({changed}건 변경).", "success")
    return _back("codes", "status")


def _simple_code_save(model, key_attr: str, entity: str, anchor: str, used: dict):
    s = get_session()
    f = request.form
    changed = 0
    for row in s.query(model).all():
        key = getattr(row, key_attr)
        if f.get(f"delete__{key}"):
            if used.get(key):
                flash(f"'{key}'은(는) {used[key]}건에서 사용 중이라 삭제할 수 없습니다.", "error")
                continue
            audit.diff_and_log(s, entity, model_to_dict(row), None, entity_id=key)
            s.delete(row)
            changed += 1
            continue
        sort = f.get(f"sort__{key}")
        if sort not in (None, ""):
            before = model_to_dict(row)
            try:
                row.sort = int(sort)
            except ValueError:
                continue
            changed += len(audit.diff_and_log(s, entity, before, model_to_dict(row), entity_id=key))
    new = (f.get("new_name") or "").strip()[:40]
    if new:
        if s.get(model, new):
            flash(f"이미 있습니다: {new}", "error")
        else:
            max_sort = s.query(func.max(model.sort)).scalar() or 0
            row = model(**{key_attr: new, "sort": max_sort + 1})
            s.add(row)
            audit.diff_and_log(s, entity, None, model_to_dict(row), entity_id=new)
            changed += 1
    s.commit()
    _refresh_codes()
    flash(f"저장했습니다 ({changed}건 변경).", "success")
    return _back("codes", anchor)


@bp.post("/codes/business_unit")
@require_role("admin")
def codes_business_unit():
    s = get_session()
    used = dict(s.query(Patent.business_unit, func.count()).filter(Patent.deleted_at.is_(None))
                .group_by(Patent.business_unit).all())
    return _simple_code_save(CodeBusinessUnit, "name", "code_business_unit", "bu", used)


@bp.post("/codes/country")
@require_role("admin")
def codes_country():
    s = get_session()
    used = dict(s.query(Patent.country, func.count()).filter(Patent.deleted_at.is_(None))
                .group_by(Patent.country).all())
    return _simple_code_save(Country, "code", "country", "country", used)


# ───────────────────────── 연차료·존속기간 규칙 ─────────────────────────
def _parse_months(text: str) -> str | None:
    text = (text or "").strip()
    if not text:
        return None
    nums = [int(x) for x in re.findall(r"\d+", text)]
    return json.dumps(nums) if nums else None


@bp.post("/rules/annuity")
@require_role("admin")
def rules_annuity():
    s = get_session()
    f = request.form
    changed = 0
    errors: list[str] = []

    def apply(row: AnnuityRule, prefix: str) -> bool:
        base = f.get(f"{prefix}base", row.base)
        rule = f.get(f"{prefix}rule", row.rule)
        if base not in ("REG", "FILE") or rule not in ("YEARLY", "US_MAINT", "TM_RENEW", "NONE"):
            errors.append("기준일/규칙 값이 잘못되었습니다.")
            return False
        row.base, row.rule = base, rule
        row.country = (f.get(f"{prefix}country") or "").strip() or None
        row.kind = (f.get(f"{prefix}kind") or "").strip() or None
        sy = (f.get(f"{prefix}start_year") or "").strip()
        try:
            row.start_year = int(sy) if sy else None
        except ValueError:
            errors.append(f"시작 연차는 숫자여야 합니다: {sy}")
            return False
        row.months_json = _parse_months(f.get(f"{prefix}months", ""))
        row.accuracy_note = (f.get(f"{prefix}accuracy_note") or "").strip() or None
        row.active = bool(f.get(f"{prefix}active"))
        return True

    for row in s.query(AnnuityRule).all():
        p = f"r{row.id}__"
        if f"{p}base" not in f:
            continue
        before = model_to_dict(row)
        if f.get(f"{p}delete"):
            audit.diff_and_log(s, "annuity_rule", before, None)
            s.delete(row)
            changed += 1
            continue
        if apply(row, p):
            changed += len(audit.diff_and_log(s, "annuity_rule", before, model_to_dict(row)))
    if (f.get("new__country") or f.get("new__kind")) and f.get("new__base"):
        row = AnnuityRule(base="REG", rule="YEARLY", active=True)
        if apply(row, "new__"):
            row.active = True if "new__active" not in f else bool(f.get("new__active"))
            s.add(row)
            s.flush()
            audit.diff_and_log(s, "annuity_rule", None, model_to_dict(row))
            changed += 1
    if errors:
        s.rollback()
        for e in errors:
            flash(e, "error")
        return _back("rules", "annuity")
    s.commit()
    flash(f"연차료 규칙을 저장했습니다 ({changed}건 변경).", "success")
    return _back("rules", "annuity")


@bp.post("/rules/term")
@require_role("admin")
def rules_term():
    s = get_session()
    f = request.form
    changed = 0
    for row in s.query(TermRule).all():
        base = f.get(f"base__{row.kind}")
        years = f.get(f"years__{row.kind}")
        if base is None:
            continue
        before = model_to_dict(row)
        if base in ("REG", "FILE"):
            row.base = base
        try:
            y = int(years or row.years)
            if 1 <= y <= 50:
                row.years = y
        except ValueError:
            flash(f"{row.kind}: 연수는 숫자여야 합니다.", "error")
        changed += len(audit.diff_and_log(s, "term_rule", before, model_to_dict(row), entity_id=row.kind))
    s.commit()
    flash(f"존속기간 규칙을 저장했습니다 ({changed}건 변경).", "success")
    return _back("rules", "term")


# ───────────────────────── 알림 기준 ─────────────────────────
@bp.post("/alerts")
@require_role("admin")
def alerts():
    s = get_session()
    try:
        d30 = int(request.form.get("alert_d30", "30"))
        d90 = int(request.form.get("alert_d90", "90"))
        if not (1 <= d30 < d90 <= 730):
            raise ValueError
    except ValueError:
        flash("임박(주황) < 주의(노랑) 이고 1~730 사이 숫자여야 합니다.", "error")
        return _back("alerts")
    _set_setting_audited(s, ALERT_D30_KEY, str(d30))
    _set_setting_audited(s, ALERT_D90_KEY, str(d90))
    s.commit()
    flash("알림 기준을 저장했습니다.", "success")
    return _back("alerts")
