"""엑셀 가져오기/내보내기 화면.

[WP1] 최초 가져오기: 업로드 → 미리보기(건수·점검 요약·표본) → 적용 → 결과
[WP7] 다시 올리기(변경 비교)·내보내기: 아래 '── WP7 ──' 구역에 imports.diff* / imports.export 엔드포인트를 추가한다.
      첫 화면의 카드는 해당 엔드포인트가 있으면 자동으로 링크가 켜진다(safe_url).

ImportBatch.summary_json (WP1 최초 가져오기):
    {"mode": "initial", "upload": 저장경로|None, "preview": preview_summary(), "result": apply 결과|None}
"""
from __future__ import annotations

import io
import json
import threading
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from sqlalchemy import func, select
from werkzeug.routing import BuildError

from app.auth.roles import current_actor, require_role
from app.db import get_session
from app.excel import cleaning as C
from app.excel.importer import ImportRefused, Staging, apply_initial, has_data, parse_workbook, preview_summary
from app.models import DataIssue, ImportBatch, LedgerEntry, Patent

bp = Blueprint("imports", __name__, url_prefix="/imports")

ALLOWED_EXT = {".xlsx", ".xlsm"}
_CACHE_MAX = 3
_cache: "OrderedDict[int, Staging]" = OrderedDict()
_cache_lock = threading.Lock()


# ───────────────────────── 헬퍼 ─────────────────────────
def safe_url(endpoint: str, **values: Any) -> str | None:
    """엔드포인트가 아직 없으면(다른 WP 미구현) None."""
    try:
        return url_for(endpoint, **values)
    except BuildError:
        return None


def upload_dir() -> Path:
    d = Path(current_app.config["DATA_DIR"]) / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cache_put(batch_id: int, st: Staging) -> None:
    with _cache_lock:
        _cache[batch_id] = st
        _cache.move_to_end(batch_id)
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)


def _cache_pop(batch_id: int) -> Staging | None:
    with _cache_lock:
        return _cache.pop(batch_id, None)


def _cache_get(batch_id: int) -> Staging | None:
    with _cache_lock:
        return _cache.get(batch_id)


def _batch_info(batch: ImportBatch) -> dict[str, Any]:
    try:
        return json.loads(batch.summary_json or "{}")
    except ValueError:
        return {}


def _load_staging(batch: ImportBatch) -> Staging | None:
    st = _cache_get(batch.id)
    if st is not None:
        return st
    info = _batch_info(batch)
    path = info.get("upload")
    if not path or not Path(path).exists():
        return None
    st = parse_workbook(path)
    _cache_put(batch.id, st)
    return st


def _remove_upload(info: dict[str, Any]) -> None:
    p = info.get("upload")
    if p:
        try:
            Path(p).unlink(missing_ok=True)
        except OSError:
            pass


def _db_counts(s) -> dict[str, int]:
    return {
        "patents": s.scalar(select(func.count()).select_from(Patent).where(Patent.deleted_at.is_(None))) or 0,
        "ledger": s.scalar(select(func.count()).select_from(LedgerEntry).where(LedgerEntry.deleted_at.is_(None))) or 0,
        "open_issues": s.scalar(select(func.count()).select_from(DataIssue)
                                .where(DataIssue.resolved_at.is_(None), DataIssue.severity == "review")) or 0,
    }


def _samples(st: Staging) -> dict[str, list[dict[str, Any]]]:
    pcols = ("kind", "no", "dup_seq", "status", "country", "filed_date", "app_no", "agent_name", "title")
    lcols = ("written_date", "no", "kind", "agent_text", "status_at", "content", "total", "total_only")
    return {
        "patents": [{c: p.get(c) for c in pcols} | {"_row": p["_row"]} for p in st.patents[:10]],
        "ledger_app": [{c: e.get(c) for c in lcols} | {"_row": e["_row"]} for e in st.ledger if e["ledger"] == "APP"][-5:],
        "ledger_reg": [{c: e.get(c) for c in lcols} | {"_row": e["_row"]} for e in st.ledger if e["ledger"] == "REG"][-5:],
        "placeholders": st.meta.get("placeholders", []),
        "reconcile": st.reconcile,
        "agents": [{"name": a["name"], "aliases": a.get("aliases"), "has_contact": bool(a.get("phone") or a.get("contact_name"))}
                   for a in st.agents],
    }


# ───────────────────────── WP1: 최초 가져오기 ─────────────────────────
@bp.get("/")
@require_role("admin")
def index():
    """엑셀 가져오기/내보내기 첫 화면."""
    s = get_session()
    batches = s.scalars(select(ImportBatch).order_by(ImportBatch.id.desc()).limit(10)).all()
    rows = []
    for b in batches:
        info = _batch_info(b)
        rows.append({"batch": b, "mode": info.get("mode"), "result": info.get("result"),
                     "preview": info.get("preview") if isinstance(info.get("preview"), dict) else None,
                     "legacy": info if "mode" not in info else None})
    return render_template(
        "imports/index.html", title="엑셀 가져오기/내보내기",
        db=_db_counts(s), batches=rows,
        diff_url=safe_url("imports.diff_upload"), export_url=safe_url("imports.export"),
    )


@bp.post("/upload")
@require_role("admin")
def upload():
    """엑셀 업로드 → 파싱 → 미리보기 배치 생성."""
    f = request.files.get("file")
    if f is None or not f.filename:
        flash("업로드할 엑셀 파일을 선택하세요.", "error")
        return redirect(url_for(".index"))
    ext = Path(f.filename).suffix.lower()
    if ext not in ALLOWED_EXT:
        flash("엑셀 파일(.xlsx, .xlsm)만 올릴 수 있습니다.", "error")
        return redirect(url_for(".index"))
    dest = upload_dir() / f"{uuid.uuid4().hex}{ext}"
    f.save(dest)
    try:
        st = parse_workbook(dest)
    except KeyError as e:
        dest.unlink(missing_ok=True)
        flash(f"원본 엑셀 형식이 아닙니다: {e}", "error")
        return redirect(url_for(".index"))
    except Exception as e:  # noqa: BLE001 — 손상 파일 등
        current_app.logger.exception("엑셀 파싱 실패")
        dest.unlink(missing_ok=True)
        flash(f"엑셀을 읽지 못했습니다: {e}", "error")
        return redirect(url_for(".index"))
    st.meta["filename"] = f.filename
    s = get_session()
    info = {"mode": "initial", "upload": str(dest), "preview": preview_summary(st), "result": None}
    info["preview"]["filename"] = f.filename
    batch = ImportBatch(filename=f.filename, sha256=st.meta.get("sha256"), actor=current_actor(),
                        status="preview", summary_json=json.dumps(info, ensure_ascii=False, default=str))
    s.add(batch)
    s.commit()
    _cache_put(batch.id, st)
    return redirect(url_for(".preview", batch_id=batch.id))


@bp.get("/preview/<int:batch_id>")
@require_role("admin")
def preview(batch_id: int):
    s = get_session()
    batch = s.get(ImportBatch, batch_id) or abort(404)
    info = _batch_info(batch)
    if batch.status != "preview":
        return redirect(url_for(".result", batch_id=batch_id))
    st = _load_staging(batch)
    if st is None:
        flash("업로드 파일이 없어 미리보기를 열 수 없습니다. 다시 올려 주세요.", "error")
        return redirect(url_for(".index"))
    return render_template(
        "imports/preview.html", title="가져오기 미리보기", batch=batch,
        summary=info.get("preview") or preview_summary(st), samples=_samples(st),
        db=_db_counts(s), has_data=has_data(s), rule_labels=C.RULE_LABELS,
    )


@bp.post("/apply/<int:batch_id>")
@require_role("admin")
def apply(batch_id: int):
    s = get_session()
    batch = s.get(ImportBatch, batch_id) or abort(404)
    if batch.status != "preview":
        flash("이미 처리한 가져오기입니다.", "warning")
        return redirect(url_for(".result", batch_id=batch_id))
    st = _load_staging(batch)
    if st is None:
        flash("업로드 파일이 없어 미리보기를 열 수 없습니다. 다시 올려 주세요.", "error")
        return redirect(url_for(".index"))
    replace = request.form.get("replace") == "1"
    if replace and request.form.get("confirm_text", "").strip() != "교체":
        flash("기존 데이터를 교체하려면 확인란에 '교체'를 입력하세요.", "error")
        return redirect(url_for(".preview", batch_id=batch_id))
    try:
        result = apply_initial(s, st, batch.id, replace=replace)
    except ImportRefused as e:
        s.rollback()
        flash(str(e), "error")
        return redirect(url_for(".preview", batch_id=batch_id))
    except Exception:
        s.rollback()
        current_app.logger.exception("가져오기 적용 실패")
        flash("가져오기 중 오류가 나서 아무것도 반영하지 않았습니다.", "error")
        return redirect(url_for(".preview", batch_id=batch_id))
    info = _batch_info(batch)
    _remove_upload(info)
    info.update({"upload": None, "result": result})
    batch.status = "applied"
    batch.summary_json = json.dumps(info, ensure_ascii=False, default=str)
    s.commit()
    _cache_pop(batch.id)
    try:
        from app import refresh_code_cache
        refresh_code_cache(current_app._get_current_object())  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass
    flash(f"가져오기를 마쳤습니다. 특허 {result['patents']}건, 원장 {result['ledger']}건.", "success")
    return redirect(url_for(".result", batch_id=batch_id))


@bp.post("/discard/<int:batch_id>")
@require_role("admin")
def discard(batch_id: int):
    """미리보기 취소: 업로드 파일과 배치 삭제."""
    s = get_session()
    batch = s.get(ImportBatch, batch_id) or abort(404)
    if batch.status != "preview":
        flash("이미 적용한 가져오기는 취소할 수 없습니다.", "error")
        return redirect(url_for(".result", batch_id=batch_id))
    _remove_upload(_batch_info(batch))
    _cache_pop(batch.id)
    s.delete(batch)
    s.commit()
    flash("미리보기를 취소했습니다.", "info")
    return redirect(url_for(".index"))


@bp.get("/result/<int:batch_id>")
@require_role("admin")
def result(batch_id: int):
    s = get_session()
    batch = s.get(ImportBatch, batch_id) or abort(404)
    if batch.status == "preview":
        return redirect(url_for(".preview", batch_id=batch_id))
    info = _batch_info(batch)
    issue_counts = dict(s.execute(
        select(DataIssue.severity, func.count()).where(DataIssue.batch_id == batch_id).group_by(DataIssue.severity)
    ).all())
    return render_template(
        "imports/result.html", title="가져오기 결과", batch=batch, info=info,
        result=info.get("result") or (info if "mode" not in info else {}),
        preview=info.get("preview") or {}, issue_counts=issue_counts,
        patents_url=safe_url("patents.index"), ledger_url=safe_url("ledger.index"),
    )


# ───────────────────────── WP7: 다시 올리기(변경 비교)·내보내기 ─────────────────────────
# WP7 이 이 아래에 imports.diff_upload / imports.diff* / imports.export 엔드포인트를 추가한다.
# (첫 화면 카드는 safe_url 로 엔드포인트 존재 여부를 확인해 자동 활성화)
from datetime import datetime as _dt  # noqa: E402

from flask import send_file  # noqa: E402

from app.auth.roles import ROLE_LABELS, current_role, has_role  # noqa: E402
from app.excel.diff import DiffApplyError, DiffResult, apply_diff, build_diff  # noqa: E402
from app.excel.exporter import FIELD_LABELS, export_bytes  # noqa: E402

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_diff_cache: "OrderedDict[int, DiffResult]" = OrderedDict()
DIFF_TABS = (("add", "추가"), ("update", "수정"), ("delete", "삭제 후보"), ("conflict", "충돌"), ("issues", "점검"))


def _diff_put(batch_id: int, diff: DiffResult) -> None:
    with _cache_lock:
        _diff_cache[batch_id] = diff
        _diff_cache.move_to_end(batch_id)
        while len(_diff_cache) > _CACHE_MAX:
            _diff_cache.popitem(last=False)


def _diff_load(batch: ImportBatch) -> DiffResult | None:
    """배치의 diff (메모리 캐시 → 서버 저장 JSON 파일)."""
    with _cache_lock:
        d = _diff_cache.get(batch.id)
    if d is not None:
        return d
    p = _batch_info(batch).get("diff_file")
    if not p or not Path(p).exists():
        return None
    d = DiffResult.from_json(Path(p).read_text(encoding="utf-8"))
    _diff_put(batch.id, d)
    return d


def _diff_batch(batch_id: int) -> tuple[ImportBatch, dict[str, Any]]:
    s = get_session()
    batch = s.get(ImportBatch, batch_id) or abort(404)
    info = _batch_info(batch)
    if info.get("mode") != "diff":
        abort(404)
    return batch, info


def _cleanup_diff_files(info: dict[str, Any]) -> None:
    _remove_upload(info)
    p = info.get("diff_file")
    if p:
        try:
            Path(p).unlink(missing_ok=True)
        except OSError:
            pass


def _choices_from_form(diff: DiffResult, form) -> dict[str, Any]:
    """폼 → apply_diff choices. 체크박스 apply_<i>, 충돌 라디오 pick_<i>_<필드>, 직접입력 custom_<i>_<필드>."""
    out: dict[str, Any] = {}
    for idx, it in enumerate(diff.items):
        ch: dict[str, Any] = {"apply": form.get(f"apply_{idx}") == "1", "fields": {}, "custom": {}}
        for fname in it.fields or {}:
            pick = form.get(f"pick_{idx}_{fname}")
            if pick in ("web", "excel", "custom"):
                ch["fields"][fname] = pick
                if pick == "custom":
                    ch["custom"][fname] = form.get(f"custom_{idx}_{fname}", "")
        out[str(idx)] = ch
    return out


@bp.route("/diff", methods=["GET", "POST"])
@require_role("admin")
def diff_upload():
    """다시 올리기: GET = 업로드 화면, POST = 업로드 → 파싱(staging) → 비교(diff) → 서버에 저장."""
    s = get_session()
    if request.method == "GET":
        recent = []
        for b in s.scalars(select(ImportBatch).order_by(ImportBatch.id.desc()).limit(30)):
            info = _batch_info(b)
            if info.get("mode") == "diff":
                recent.append({"batch": b, "summary": info.get("summary") or {}, "result": info.get("result")})
            if len(recent) >= 10:
                break
        return render_template("imports/diff.html", title="다시 올리기(변경 비교)", batch=None, recent=recent,
                               db=_db_counts(s))
    f = request.files.get("file")
    if f is None or not f.filename:
        flash("업로드할 엑셀 파일을 선택하세요.", "error")
        return redirect(url_for(".diff_upload"))
    ext = Path(f.filename).suffix.lower()
    if ext not in ALLOWED_EXT:
        flash("엑셀 파일(.xlsx, .xlsm)만 올릴 수 있습니다.", "error")
        return redirect(url_for(".diff_upload"))
    if not has_data(s):
        flash("DB 가 비어 있습니다. 먼저 '최초 가져오기'를 하세요.", "error")
        return redirect(url_for(".index"))
    dest = upload_dir() / f"{uuid.uuid4().hex}{ext}"
    f.save(dest)
    try:
        st = parse_workbook(dest)
        st.meta["filename"] = f.filename
        diff = build_diff(s, st)
    except KeyError as e:
        dest.unlink(missing_ok=True)
        flash(f"내보내기 형식(특허현황 시트)이 아닙니다: {e}", "error")
        return redirect(url_for(".diff_upload"))
    except Exception as e:  # noqa: BLE001
        current_app.logger.exception("변경 비교 실패")
        dest.unlink(missing_ok=True)
        flash(f"엑셀을 읽지 못했습니다: {e}", "error")
        return redirect(url_for(".diff_upload"))
    diff.meta["filename"] = f.filename
    diff_file = dest.with_suffix(".diff.json")
    diff_file.write_text(diff.to_json(), encoding="utf-8")
    info = {"mode": "diff", "upload": str(dest), "diff_file": str(diff_file), "summary": diff.summary,
            "base_export_id": diff.base_export_id, "diff_mode": diff.mode, "result": None}
    batch = ImportBatch(filename=f.filename, sha256=st.meta.get("sha256"), actor=current_actor(), status="preview",
                        summary_json=json.dumps(info, ensure_ascii=False, default=str))
    s.add(batch)
    s.commit()
    _diff_put(batch.id, diff)
    return redirect(url_for(".diff", batch_id=batch.id))


@bp.get("/diff/<int:batch_id>")
@require_role("admin")
def diff(batch_id: int):
    """변경 비교 미리보기: 탭(추가/수정/삭제 후보/충돌/점검), 행별 필드표, 체크박스·충돌 선택."""
    batch, info = _diff_batch(batch_id)
    if batch.status != "preview":
        return redirect(url_for(".diff_result", batch_id=batch_id))
    d = _diff_load(batch)
    if d is None:
        flash("비교 결과가 없어 열 수 없습니다. 파일을 다시 올려 주세요.", "error")
        return redirect(url_for(".diff_upload"))
    groups: dict[str, list[tuple[int, Any]]] = {k: [] for k, _ in DIFF_TABS}
    for idx, it in enumerate(d.items):
        groups[it.change].append((idx, it))
    return render_template("imports/diff.html", title="변경 비교 미리보기", batch=batch, d=d, groups=groups,
                           tabs=DIFF_TABS, field_labels=FIELD_LABELS, rule_labels=C.RULE_LABELS)


@bp.post("/diff/<int:batch_id>/apply")
@require_role("admin")
def diff_apply(batch_id: int):
    s = get_session()
    batch, info = _diff_batch(batch_id)
    if batch.status != "preview":
        flash("이미 처리한 비교입니다.", "warning")
        return redirect(url_for(".diff_result", batch_id=batch_id))
    d = _diff_load(batch)
    if d is None:
        flash("비교 결과가 없어 적용할 수 없습니다. 파일을 다시 올려 주세요.", "error")
        return redirect(url_for(".diff_upload"))
    choices = _choices_from_form(d, request.form)
    try:
        result = apply_diff(s, d, choices, current_actor(), batch_id=batch.id)
    except DiffApplyError as e:
        s.rollback()
        flash(str(e), "error")
        return redirect(url_for(".diff", batch_id=batch_id))
    except Exception:
        s.rollback()
        current_app.logger.exception("변경 적용 실패")
        flash("적용 중 오류가 나서 아무것도 반영하지 않았습니다.", "error")
        return redirect(url_for(".diff", batch_id=batch_id))
    info = _batch_info(batch)
    _cleanup_diff_files(info)
    info.update({"upload": None, "diff_file": None, "result": result})
    batch.status = "applied"
    batch.summary_json = json.dumps(info, ensure_ascii=False, default=str)
    s.commit()
    with _cache_lock:
        _diff_cache.pop(batch.id, None)
    flash(f"반영했습니다. 추가 {result['added']} · 수정 {result['updated']} · 삭제 {result['deleted']}건.", "success")
    return redirect(url_for(".diff_result", batch_id=batch_id))


@bp.post("/diff/<int:batch_id>/discard")
@require_role("admin")
def diff_discard(batch_id: int):
    s = get_session()
    batch, info = _diff_batch(batch_id)
    if batch.status != "preview":
        flash("이미 적용한 비교는 취소할 수 없습니다.", "error")
        return redirect(url_for(".diff_result", batch_id=batch_id))
    _cleanup_diff_files(info)
    with _cache_lock:
        _diff_cache.pop(batch.id, None)
    s.delete(batch)
    s.commit()
    flash("변경 비교를 취소했습니다.", "info")
    return redirect(url_for(".diff_upload"))


@bp.get("/diff/<int:batch_id>/result")
@require_role("admin")
def diff_result(batch_id: int):
    batch, info = _diff_batch(batch_id)
    if batch.status == "preview":
        return redirect(url_for(".diff", batch_id=batch_id))
    return render_template("imports/diff_result.html", title="변경 반영 결과", batch=batch, info=info,
                           result=info.get("result") or {}, history_url=safe_url("history.index"),
                           patents_url=safe_url("patents.index"))


# ── 내보내기 ──
EXPORT_TYPES = {
    # 종류: (필요 역할, exporter role, 파일명 접두어)
    "full": ("admin", "admin", "지식재산권현황"),
    "cost": ("finance", "finance", "지식재산권현황_재경"),
    "send": ("viewer", "viewer", "지식재산권현황_송부용"),
}


@bp.get("/export")
@require_role("viewer")
def export():
    """내보내기 화면: 역할별 버튼."""
    from app.models import ExportLog
    s = get_session()
    logs = s.scalars(select(ExportLog).order_by(ExportLog.id.desc()).limit(10)).all() if has_role("admin") else []
    return render_template("imports/export.html", title="엑셀 내보내기", role=current_role(),
                           can_full=has_role("admin"), can_cost=has_role("finance"), logs=logs,
                           role_labels=ROLE_LABELS, db=_db_counts(s))


def _stream_export(kind: str):
    min_role, exp_role, prefix = EXPORT_TYPES[kind]
    s = get_session()
    filename = f"{prefix}_{_dt.now():%Y%m%d_%H%M}.xlsx"
    try:
        data, info = export_bytes(s, exp_role, "send" if kind == "send" else "full")
    except Exception:
        s.rollback()
        current_app.logger.exception("엑셀 내보내기 실패")
        flash("엑셀을 만드는 중 오류가 났습니다.", "error")
        return redirect(url_for(".export"))
    from app.models import ExportLog
    row = s.get(ExportLog, info["export_id"]) if info.get("export_id") else \
        s.scalars(select(ExportLog).order_by(ExportLog.id.desc()).limit(1)).first()
    if row is not None:
        row.filename = filename
        row.role = current_role()
    from app.services import audit
    audit.log(s, "export", info.get("export_id"), "export", new={"type": kind, "filename": filename,
                                                               "patents": info.get("patents", info.get("rows"))})
    s.commit()
    return send_file(io.BytesIO(data), mimetype=XLSX_MIME, as_attachment=True, download_name=filename)


@bp.get("/export/full")
@require_role("admin")
def export_full_xlsx():
    """전체 엑셀 (관리자) — 재업로드 비교용 _meta/_id 포함."""
    return _stream_export("full")


@bp.get("/export/cost")
@require_role("finance")
def export_cost():
    """비용 포함 엑셀 (재경) — 업체 개인연락처 제외."""
    return _stream_export("cost")


@bp.get("/export/send")
@require_role("viewer")
def export_send():
    """송부용 목록 (누구나) — 등록 건, 비용·포상 없음."""
    return _stream_export("send")
