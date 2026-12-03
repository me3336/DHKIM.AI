"""백업·복원 (DESIGN §7) — 담당: WP6.

- 매일 backup_times(기본 12:30, 18:30; setting ``backup_times`` 가 config 보다 우선),
  기동 시 마지막 성공 백업이 24h 초과면 즉시 1회, 가져오기·복원 직전(reason='pre_import'/'pre_restore').
- 한 번의 백업 = ``<대상>/<YYYYMMDD_HHMMSS>/`` 폴더 1개:
    patent_YYYYMMDD_HHMMSS.db   (sqlite3 online backup → PRAGMA integrity_check 통과 후 이름 확정)
    patent_YYYYMMDD_HHMMSS.xlsx (전체 엑셀 — exporter 미구현/실패 시 생략, manifest 에 기록)
    manifest.json               (테이블별 건수, db sha256, 앱/스키마 버전, 사유, xlsx 포함 여부)
  첨부는 ``<대상>/attachments/`` 에 sha256 기준 증분 미러(백업 폴더마다 복사하지 않음).
- 대상: 로컬 ``data/backups`` + 추가 경로(setting ``backup_dir`` > config backup_dir, UNC 가능).
- 보존: 최근 retention_daily 개 날짜의 백업 전부 + 최근 retention_monthly 개월 각 달의 마지막 백업.
- 결과는 backup_log 에 1행 (status: ok | partial | failed). 호출자에게 예외를 던지지 않는다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import socket
import sqlite3
import threading
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Literal

from flask import Flask, current_app
from sqlalchemy.orm import Session

log = logging.getLogger("patent_web.backup")

BackupReason = Literal["scheduled", "startup", "pre_import", "pre_restore", "manual"]

APP_VERSION = "0.1"
STATUS_OK = "ok"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"

# setting 키 (관리자 화면에서 변경)
SETTING_BACKUP_DIR = "backup_dir"
SETTING_BACKUP_TIMES = "backup_times"          # "12:30,18:30"
SETTING_RETENTION_DAILY = "retention_daily"
SETTING_RETENTION_MONTHLY = "retention_monthly"

STAMP_FMT = "%Y%m%d_%H%M%S"
_STAMP_RE = re.compile(r"^(\d{8}_\d{6})(?:_\d+)?$")
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
ATTACH_INDEX = ".mirror_index.json"

STALE_HOURS = 24          # 기동 시 catch-up 기준
BANNER_HOURS = 36         # 대시보드 배너 기준

_run_lock = threading.Lock()


# ───────────────────────── 설정 조회 ─────────────────────────
def _app(app: Flask | None) -> Flask:
    return app if app is not None else current_app._get_current_object()  # type: ignore[attr-defined]


def _session(app: Flask) -> Session:
    return app.extensions["db_session_factory"]()


def _get_setting(app: Flask, key: str) -> str | None:
    from app.models import get_setting
    s = _session(app)
    try:
        return get_setting(s, key)
    except Exception:  # noqa: BLE001 — 설정 조회 실패는 config 기본값으로
        return None
    finally:
        s.close()


def parse_times(value: Any) -> list[str]:
    """'12:30, 18:30' 또는 ['12:30','18:30'] → 정규화된 'HH:MM' 목록 (잘못된 값은 버림, 중복 제거, 정렬)."""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else re.split(r"[,\s;]+", str(value))
    out: set[str] = set()
    for it in items:
        m = _TIME_RE.match(str(it).strip())
        if m:
            out.add(f"{int(m.group(1)):02d}:{m.group(2)}")
    return sorted(out)


def backup_times(app: Flask | None = None) -> list[str]:
    app = _app(app)
    t = parse_times(_get_setting(app, SETTING_BACKUP_TIMES))
    return t or parse_times(app.config.get("backup_times")) or ["12:30", "18:30"]


def extra_backup_dir(app: Flask | None = None) -> Path | None:
    """추가 백업 경로 (setting 우선, 없으면 config). 없으면 None."""
    app = _app(app)
    val = _get_setting(app, SETTING_BACKUP_DIR)
    if val is not None:
        val = val.strip()
        return Path(val) if val else None
    cfg = app.config.get("BACKUP_DIR")
    return Path(cfg) if cfg else None


def retention(app: Flask | None = None) -> tuple[int, int]:
    app = _app(app)

    def _int(key: str, default: int) -> int:
        try:
            v = _get_setting(app, key)
            return max(1, int(v)) if v not in (None, "") else int(app.config.get(key, default))
        except (TypeError, ValueError):
            return default

    return _int(SETTING_RETENTION_DAILY, 30), _int(SETTING_RETENTION_MONTHLY, 12)


# ───────────────────────── 유틸 ─────────────────────────
def sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def integrity_ok(db_path: str | Path) -> tuple[bool, str]:
    """PRAGMA integrity_check (읽기 전용으로 연다)."""
    p = Path(db_path)
    if not p.is_file():
        return False, f"파일이 없습니다: {p}"
    try:
        conn = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
        try:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
        finally:
            conn.close()
    except sqlite3.DatabaseError as e:
        return False, f"DB 파일이 아닙니다: {e}"
    msg = "; ".join(str(r[0]) for r in rows[:5])
    return (len(rows) == 1 and rows[0][0] == "ok"), msg


# 건수를 세는 테이블 화이트리스트 (migrations/*.sql 의 CREATE TABLE 과 schema_version).
# 새 마이그레이션이 테이블을 추가하면 여기에 등록해야 manifest/시스템 정보에 건수가 나온다.
KNOWN_TABLES: frozenset[str] = frozenset({
    "agent", "annuity_rule", "attachment", "audit_log", "backup_log", "code_business_unit", "code_status",
    "country", "data_issue", "deadline_ack", "export_log", "import_batch", "ledger_entry", "patent",
    "patent_inventor", "person", "reconcile_book", "reward", "saved_filter", "schema_version", "setting",
    "term_rule",
})
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def count_sql(table: str) -> str | None:
    """테이블 건수 조회 SQL. 식별자 형식 + 화이트리스트를 모두 통과한 이름만 허용(아니면 None).

    식별자는 바인딩 파라미터로 넘길 수 없으므로 검증 후 큰따옴표로 인용한다.
    """
    if not isinstance(table, str) or not _IDENT_RE.fullmatch(table) or table not in KNOWN_TABLES:
        return None
    quoted = '"' + table.replace('"', '""') + '"'
    return "SELECT COUNT(*) FROM " + quoted


def list_tables(conn: Any) -> list[str]:
    """sqlite_master 의 사용자 테이블 이름 (sqlite3 Connection 또는 SQLAlchemy Connection)."""
    sql = "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    rows = conn.exec_driver_sql(sql) if hasattr(conn, "exec_driver_sql") else conn.execute(sql)
    return [r[0] for r in rows]


def table_counts(db_path: str | Path) -> dict[str, int]:
    """화이트리스트 테이블별 건수 (목록에 없는 테이블은 제외)."""
    conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    try:
        out: dict[str, int] = {}
        for n in list_tables(conn):
            sql = count_sql(n)
            if sql is None:
                continue
            # 테이블명은 _IDENT_RE + KNOWN_TABLES 화이트리스트 검증 후 인용됨 (사용자 입력 아님)
            out[n] = int(conn.execute(sql).fetchone()[0])  # nosemgrep -- 검증된 화이트리스트 식별자
        return out
    finally:
        conn.close()


def schema_version_of(db_path: str | Path) -> int:
    conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    try:
        return int(conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] or 0)
    except sqlite3.DatabaseError:
        return 0
    finally:
        conn.close()


def _online_backup(src_path: Path, dst_path: Path) -> None:
    """sqlite3 온라인 백업 (사용 중인 DB 도 일관된 스냅샷)."""
    src = sqlite3.connect(str(src_path), timeout=30)
    try:
        dst = sqlite3.connect(str(dst_path))
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")   # 백업 파일은 단일 파일로
        finally:
            dst.close()
    finally:
        src.close()


def _dir_size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def _stamp_of(name: str) -> datetime | None:
    m = _STAMP_RE.match(name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), STAMP_FMT)
    except ValueError:
        return None


# ───────────────────────── 첨부 미러 ─────────────────────────
def mirror_attachments(src_root: Path, dst_root: Path) -> dict[str, int]:
    """첨부 폴더를 sha256 기준으로 증분 복사한다. 반환: {'files','copied','skipped'}.

    대상 폴더의 인덱스(.mirror_index.json: relpath → sha256)로 변경 여부를 판단하고,
    인덱스와 실제 파일이 어긋나면 다시 복사한다. 원본에서 지워진 파일은 지우지 않는다(보존).
    """
    stats = {"files": 0, "copied": 0, "skipped": 0}
    if not src_root.is_dir():
        return stats
    dst_root.mkdir(parents=True, exist_ok=True)
    idx_path = dst_root / ATTACH_INDEX
    try:
        index: dict[str, dict] = json.loads(idx_path.read_text(encoding="utf-8")) if idx_path.exists() else {}
    except (OSError, ValueError):
        index = {}
    for f in sorted(src_root.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(src_root).as_posix()
        stats["files"] += 1
        digest = sha256_file(f)
        target = dst_root / rel
        known = index.get(rel)
        if known and known.get("sha256") == digest and target.is_file() and target.stat().st_size == f.stat().st_size:
            stats["skipped"] += 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, target)
        index[rel] = {"sha256": digest, "size": f.stat().st_size}
        stats["copied"] += 1
    tmp = idx_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, idx_path)
    return stats


# ───────────────────────── 보존 정책 ─────────────────────────
def select_to_keep(stamps: Iterable[datetime], keep_daily: int, keep_monthly: int) -> set[datetime]:
    """보존할 백업 시각 집합.

    - 최근 keep_daily 개 '날짜'에 속한 백업 전부
    - 최근 keep_monthly 개 '월' 각각의 마지막 백업
    """
    stamps = sorted(set(stamps), reverse=True)
    keep: set[datetime] = set()
    days: list[date] = []
    for s in stamps:
        d = s.date()
        if d not in days:
            days.append(d)
    recent_days = set(days[:max(0, keep_daily)])
    keep.update(s for s in stamps if s.date() in recent_days)
    months: list[tuple[int, int]] = []
    for s in stamps:  # 최신순 → 각 월의 첫 원소가 그 달의 마지막 백업
        ym = (s.year, s.month)
        if ym not in months:
            months.append(ym)
            if len(months) <= keep_monthly:
                keep.add(s)
    return keep


def prune_backups(root: Path, keep_daily: int = 30, keep_monthly: int = 12) -> list[str]:
    """root 아래 타임스탬프 폴더 중 보존 대상이 아닌 것을 삭제. 삭제한 폴더 이름 목록."""
    if not root.is_dir():
        return []
    entries: dict[datetime, list[Path]] = {}
    for p in root.iterdir():
        st = _stamp_of(p.name) if p.is_dir() else None
        if st is not None:
            entries.setdefault(st, []).append(p)
    keep = select_to_keep(entries.keys(), keep_daily, keep_monthly)
    removed: list[str] = []
    for st, paths in sorted(entries.items()):
        if st in keep:
            continue
        for p in paths:
            try:
                shutil.rmtree(p)
                removed.append(p.name)
            except OSError as e:
                log.warning("오래된 백업 삭제 실패 %s: %s", p, e)
    return removed


# ───────────────────────── 백업 실행 ─────────────────────────
def _write_xlsx(app: Flask, path: Path) -> tuple[bool, str]:
    """전체 엑셀 내보내기. (포함 여부, 메모)"""
    try:
        from app.excel.exporter import export_full
    except Exception as e:  # noqa: BLE001
        return False, f"xlsx 생략: exporter 불러오기 실패({e})"
    s = _session(app)
    try:
        export_full(s, str(path), "admin")
        s.commit()
        return path.is_file(), "xlsx 포함" if path.is_file() else "xlsx 생략: 파일 생성 안 됨"
    except NotImplementedError:
        s.rollback()
        return False, "xlsx 생략(내보내기 미구현)"
    except Exception as e:  # noqa: BLE001
        s.rollback()
        log.exception("백업 xlsx 생성 실패")
        return False, f"xlsx 생략: 오류 {e}"
    finally:
        s.close()


def _log_result(app: Flask, reason: str, status: str, path: str | None, message: str, size: int | None,
                ts: datetime | None = None) -> None:
    from app.models import BackupLog
    s = _session(app)
    try:
        row = BackupLog(reason=reason, status=status, path=path, message=message[:2000], size=size)
        if ts is not None:
            row.ts = ts.replace(microsecond=0)
        s.add(row)
        s.commit()
    except Exception:  # noqa: BLE001
        s.rollback()
        log.exception("backup_log 기록 실패")
    finally:
        s.close()


def _unique_dir(root: Path, stamp: str) -> Path:
    p = root / stamp
    n = 1
    while p.exists():
        p = root / f"{stamp}_{n}"
        n += 1
    return p


def run_backup(reason: str, app: Flask | None = None, *, now: datetime | None = None) -> dict:
    """백업 1회 실행 (예외를 던지지 않는다). app 생략 시 current_app. now 는 테스트용 시각.

    반환: {"status": "ok"|"partial"|"failed", "path": str|None(로컬 db 경로), "paths": [백업 폴더들],
           "size": int, "message": str, "xlsx": bool, "manifest": dict|None, "pruned": [..]}
    backup_log 에 1행 기록.
    """
    try:
        app = _app(app)
    except RuntimeError:
        return {"status": STATUS_FAILED, "path": None, "paths": [], "size": 0,
                "message": "앱 컨텍스트가 없습니다.", "xlsx": False, "manifest": None, "pruned": []}
    if not _run_lock.acquire(timeout=600):
        msg = "다른 백업이 진행 중이어서 건너뛰었습니다."
        _log_result(app, reason, STATUS_FAILED, None, msg, None)
        return {"status": STATUS_FAILED, "path": None, "paths": [], "size": 0, "message": msg,
                "xlsx": False, "manifest": None, "pruned": []}
    try:
        return _run_backup_locked(app, reason, now or datetime.now())
    except Exception as e:  # noqa: BLE001 — 스케줄러/호출자에게 예외를 넘기지 않는다
        log.exception("백업 실패")
        msg = f"백업 실패: {e}"
        _log_result(app, reason, STATUS_FAILED, None, msg, None)
        return {"status": STATUS_FAILED, "path": None, "paths": [], "size": 0, "message": msg,
                "xlsx": False, "manifest": None, "pruned": []}
    finally:
        _run_lock.release()


def _run_backup_locked(app: Flask, reason: str, now: datetime) -> dict:
    stamp = now.strftime(STAMP_FMT)
    local_root = Path(app.config["LOCAL_BACKUP_DIR"])
    local_root.mkdir(parents=True, exist_ok=True)
    target = _unique_dir(local_root, stamp)
    target.mkdir(parents=True)
    notes: list[str] = []
    status = STATUS_OK

    # 1) DB 온라인 백업 → integrity_check → 이름 확정
    db_name = f"patent_{stamp}.db"
    tmp_db = target / f".{db_name}.tmp"
    try:
        _online_backup(Path(app.config["DB_PATH"]), tmp_db)
        ok, detail = integrity_ok(tmp_db)
        if not ok:
            raise RuntimeError(f"integrity_check 실패: {detail}")
        final_db = target / db_name
        os.replace(tmp_db, final_db)
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(target, ignore_errors=True)
        msg = f"DB 백업 실패: {e}"
        _log_result(app, reason, STATUS_FAILED, None, msg, None, now)
        return {"status": STATUS_FAILED, "path": None, "paths": [], "size": 0, "message": msg,
                "xlsx": False, "manifest": None, "pruned": []}

    # 2) 전체 xlsx (생략 가능)
    xlsx_path = target / f"patent_{stamp}.xlsx"
    xlsx_ok, xlsx_note = _write_xlsx(app, xlsx_path)
    notes.append(xlsx_note)
    if not xlsx_ok and "오류" in xlsx_note:
        status = STATUS_PARTIAL

    # 3) 첨부 증분 미러 (로컬)
    attach_src = Path(app.config["ATTACH_DIR"])
    try:
        att = mirror_attachments(attach_src, local_root / "attachments")
        notes.append(f"첨부 {att['files']}개(복사 {att['copied']})")
    except Exception as e:  # noqa: BLE001
        att = {"files": 0, "copied": 0, "skipped": 0}
        status = STATUS_PARTIAL
        notes.append(f"첨부 복사 실패: {e}")

    # 4) manifest
    manifest = {
        "created_at": now.isoformat(timespec="seconds"),
        "reason": reason,
        "app_version": app.config.get("APP_VERSION", APP_VERSION),
        "schema_version": schema_version_of(final_db),
        "host": socket.gethostname(),
        "source_db": str(app.config["DB_PATH"]),
        "db_file": db_name,
        "db_sha256": sha256_file(final_db),
        "db_size": final_db.stat().st_size,
        "counts": table_counts(final_db),
        "xlsx_included": xlsx_ok,
        "xlsx_file": xlsx_path.name if xlsx_ok else None,
        "xlsx_note": xlsx_note,
        "attachments": att,
        "id": uuid.uuid4().hex,
    }
    (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    paths = [str(target)]
    keep_daily, keep_monthly = retention(app)
    pruned = prune_backups(local_root, keep_daily, keep_monthly)

    # 5) 추가 경로(공유폴더 등)
    extra = None
    try:
        extra = extra_backup_dir(app)
    except Exception as e:  # noqa: BLE001
        notes.append(f"추가 경로 설정 오류: {e}")
    if extra is not None:
        try:
            if extra.resolve() == local_root.resolve():
                raise ValueError("추가 경로가 로컬 백업 폴더와 같습니다")
            extra.mkdir(parents=True, exist_ok=True)
            ext_target = _unique_dir(extra, target.name)
            shutil.copytree(target, ext_target)
            if sha256_file(ext_target / db_name) != manifest["db_sha256"]:
                raise RuntimeError("복사본 sha256 불일치")
            mirror_attachments(attach_src, extra / "attachments")
            paths.append(str(ext_target))
            pruned += [f"{extra.name}/{n}" for n in prune_backups(extra, keep_daily, keep_monthly)]
            notes.append(f"추가 경로 저장: {extra}")
        except Exception as e:  # noqa: BLE001
            status = STATUS_PARTIAL
            notes.append(f"추가 경로 저장 실패({extra}): {e}")
            log.warning("추가 백업 경로 실패: %s", e)

    size = _dir_size(target)
    message = " / ".join(notes)
    _log_result(app, reason, status, str(final_db), message, size, now)
    log.info("백업 %s (%s): %s — %s", status, reason, final_db, message)
    return {"status": status, "path": str(final_db), "paths": paths, "size": size, "message": message,
            "xlsx": xlsx_ok, "manifest": manifest, "pruned": pruned}


# ───────────────────────── 조회 ─────────────────────────
def list_local_backups(app: Flask | None = None) -> list[dict]:
    """로컬 백업 폴더 목록 (최신순). 각: {name, ts, db, xlsx, size, manifest}."""
    app = _app(app)
    root = Path(app.config["LOCAL_BACKUP_DIR"])
    out: list[dict] = []
    if not root.is_dir():
        return out
    for p in root.iterdir():
        st = _stamp_of(p.name) if p.is_dir() else None
        if st is None:
            continue
        dbs = sorted(p.glob("patent_*.db"))
        xlsx = sorted(p.glob("patent_*.xlsx"))
        manifest = None
        mf = p / "manifest.json"
        if mf.exists():
            try:
                manifest = json.loads(mf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                manifest = None
        out.append({"name": p.name, "ts": st, "db": str(dbs[0]) if dbs else None,
                    "xlsx": str(xlsx[0]) if xlsx else None, "size": _dir_size(p),
                    "reason": (manifest or {}).get("reason"), "manifest": manifest})
    out.sort(key=lambda d: d["ts"], reverse=True)
    return out


def last_backup_status(session: Session) -> dict | None:
    """최근 백업 상태 (대시보드 배너용).

    반환: {"ts": datetime, "status": "ok"|"partial"|"failed", "path": str, "message": str,
           "stale": bool(마지막 성공 24h 초과 또는 성공 없음), "last_ok_ts": datetime|None, "reason": str}
    또는 None(기록 없음)
    """
    from app.models import BackupLog
    last = session.query(BackupLog).order_by(BackupLog.ts.desc(), BackupLog.id.desc()).first()
    if last is None:
        return None
    ok = (session.query(BackupLog).filter(BackupLog.status.in_((STATUS_OK, STATUS_PARTIAL)))
          .order_by(BackupLog.ts.desc(), BackupLog.id.desc()).first())
    last_ok_ts = ok.ts if ok else None
    stale = last_ok_ts is None or datetime.now() - last_ok_ts > timedelta(hours=STALE_HOURS)
    return {"ts": last.ts, "status": last.status, "path": last.path, "message": last.message or "",
            "stale": stale, "last_ok_ts": last_ok_ts, "reason": last.reason}


def backup_banner(session: Session) -> dict | None:
    """대시보드 배너용: 마지막 성공이 36h 초과이거나 마지막 실행이 실패면 {level, message}, 아니면 None."""
    st = last_backup_status(session)
    if st is None:
        return {"level": "warn", "message": "아직 백업 기록이 없습니다. 관리자 설정에서 '지금 백업'을 실행하세요."}
    if st["status"] == STATUS_FAILED:
        when = st["ts"].strftime("%m-%d %H:%M") if st["ts"] else ""
        return {"level": "danger", "message": f"최근 백업({when})이 실패했습니다: {st['message'][:120]}"}
    if st["status"] == STATUS_PARTIAL:
        when = st["ts"].strftime("%m-%d %H:%M") if st["ts"] else ""
        return {"level": "warn",
                "message": f"최근 백업({when})은 로컬에만 저장되었습니다(일부 실패): {st['message'][:120]}"}
    last_ok = st["last_ok_ts"]
    if last_ok is None or datetime.now() - last_ok > timedelta(hours=BANNER_HOURS):
        hours = int((datetime.now() - last_ok).total_seconds() // 3600) if last_ok else None
        msg = f"마지막 백업 후 {hours}시간이 지났습니다." if hours is not None else "성공한 백업이 없습니다."
        return {"level": "warn", "message": msg + " 백업 설정을 확인하세요."}
    return None


def check_backup_path(path: str | Path) -> dict:
    """경로에 쓰기 테스트(프로브 파일 생성·삭제). 반환: {"ok": bool, "message": str}."""
    p = Path(str(path).strip()) if str(path).strip() else None
    if p is None:
        return {"ok": False, "message": "경로가 비어 있습니다."}
    probe = p / f".write_test_{uuid.uuid4().hex[:8]}.tmp"
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe.write_text("patent_web backup probe", encoding="utf-8")
        ok = probe.read_text(encoding="utf-8") == "patent_web backup probe"
        probe.unlink()
        free = shutil.disk_usage(p).free
        return {"ok": ok, "message": f"쓰기 가능 (여유 공간 {free / 1024 ** 3:.1f} GB)" if ok else "읽기 확인 실패"}
    except Exception as e:  # noqa: BLE001
        try:
            if probe.exists():
                probe.unlink()
        except OSError:
            pass
        return {"ok": False, "message": f"쓰기 실패: {e}"}


# 과제 명세의 이름 (pytest 가 테스트로 수집하지 않도록 모듈 속성으로만 노출)
test_backup_path = check_backup_path
test_backup_path.__test__ = False  # type: ignore[attr-defined]


# ───────────────────────── 복원 ─────────────────────────
def restore_backup(db_path: str, app: Flask | None = None) -> dict:
    """백업 DB 로 복원.

    1) 원본 integrity_check  2) 현재 DB 를 ``data/backups/pre_restore_<ts>.db`` 로 온라인 백업
    3) 엔진 dispose → sqlite backup API 로 현재 DB 파일 내용을 교체  4) 마이그레이션 재적용  5) audit 'restore'
    반환: {"status": "ok"|"failed", "message": str, "pre_backup_path": str|None}
    """
    app = _app(app)
    src = Path(db_path)
    ok, detail = integrity_ok(src)
    if not ok:
        return {"status": STATUS_FAILED, "message": f"복원 파일 검사 실패: {detail}", "pre_backup_path": None}
    live = Path(app.config["DB_PATH"])
    if src.resolve() == live.resolve():
        return {"status": STATUS_FAILED, "message": "현재 DB 와 같은 파일입니다.", "pre_backup_path": None}

    if not _run_lock.acquire(timeout=600):
        return {"status": STATUS_FAILED, "message": "백업이 진행 중입니다. 잠시 후 다시 시도하세요.",
                "pre_backup_path": None}
    try:
        stamp = datetime.now().strftime(STAMP_FMT)
        root = Path(app.config["LOCAL_BACKUP_DIR"])
        root.mkdir(parents=True, exist_ok=True)
        pre = root / f"pre_restore_{stamp}.db"
        try:
            _online_backup(live, pre)
        except Exception as e:  # noqa: BLE001
            return {"status": STATUS_FAILED, "message": f"복원 전 백업 실패: {e}", "pre_backup_path": None}

        from app.db import run_migrations
        engine = app.extensions["db_engine"]
        engine.dispose()
        try:
            s_conn = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)
            try:
                d_conn = sqlite3.connect(str(live), timeout=30)
                try:
                    s_conn.backup(d_conn)
                finally:
                    d_conn.close()
            finally:
                s_conn.close()
        except Exception as e:  # noqa: BLE001
            # 되돌리기
            try:
                _online_backup(pre, live)
            except Exception:  # noqa: BLE001
                log.exception("복원 실패 후 되돌리기 실패")
            engine.dispose()
            return {"status": STATUS_FAILED, "message": f"복원 실패(원래 DB 로 되돌림): {e}",
                    "pre_backup_path": str(pre)}
        engine.dispose()
        applied = run_migrations(engine, app.config["migrations_dir"])
        try:
            from app import refresh_code_cache
            refresh_code_cache(app)
        except Exception:  # noqa: BLE001
            pass
        from app.services import audit
        s = _session(app)
        try:
            audit.log(s, "backup", src.name, "restore", old=str(pre), new=str(src))
            s.commit()
        finally:
            s.close()
        msg = f"복원 완료: {src.name}"
        if applied:
            msg += f" (마이그레이션 적용: {', '.join(applied)})"
        _log_result(app, "restore", STATUS_OK, str(src), msg + f" / 복원 전 DB: {pre.name}", src.stat().st_size)
        return {"status": STATUS_OK, "message": msg, "pre_backup_path": str(pre)}
    finally:
        _run_lock.release()


# ───────────────────────── 스케줄러 ─────────────────────────
def _scheduled_job(app: Flask, reason: str) -> None:
    try:
        with app.app_context():
            run_backup(reason, app)
    except Exception:  # noqa: BLE001
        log.exception("예약 백업 실행 오류")


def _add_cron_jobs(app: Flask, sched: Any) -> list[str]:
    from apscheduler.triggers.cron import CronTrigger
    for job in list(sched.get_jobs()):
        if job.id.startswith("backup_cron_"):
            job.remove()
    times = backup_times(app)
    for t in times:
        hh, mm = t.split(":")
        sched.add_job(_scheduled_job, CronTrigger(hour=int(hh), minute=int(mm)), args=[app, "scheduled"],
                      id=f"backup_cron_{hh}{mm}", replace_existing=True, misfire_grace_time=3600, coalesce=True)
    return times


def reschedule(app: Flask) -> list[str] | None:
    """관리자 화면에서 시간 변경 후 호출. 스케줄러가 없으면 None."""
    sched = app.extensions.get("backup_scheduler")
    if sched is None:
        return None
    return _add_cron_jobs(app, sched)


def _needs_catch_up(app: Flask) -> bool:
    s = _session(app)
    try:
        st = last_backup_status(s)
    finally:
        s.close()
    return st is None or st["last_ok_ts"] is None or \
        datetime.now() - st["last_ok_ts"] > timedelta(hours=STALE_HOURS)


def start_scheduler(app: Flask, *, force: bool = False) -> Any:
    """APScheduler BackgroundScheduler 시작 (serve.py 에서만 호출).

    TESTING 앱에서는 시작하지 않고 None 을 돌려준다(force=True 면 시작하되 catch-up 은 하지 않음).
    기동 시 마지막 성공 백업이 24h 초과면 즉시 1회(백그라운드). 반환: 스케줄러 객체.
    """
    testing = bool(app.config.get("TESTING"))
    if testing and not force:
        return None
    if app.extensions.get("backup_scheduler") is not None:
        return app.extensions["backup_scheduler"]
    from apscheduler.schedulers.background import BackgroundScheduler

    sched = BackgroundScheduler(daemon=True, job_defaults={"max_instances": 1})
    _add_cron_jobs(app, sched)
    if not testing and _needs_catch_up(app):
        sched.add_job(_scheduled_job, "date", run_date=datetime.now() + timedelta(seconds=20),
                      args=[app, "startup"], id="backup_startup")
    sched.start()
    app.extensions["backup_scheduler"] = sched
    return sched
