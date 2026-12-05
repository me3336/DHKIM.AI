"""알림 종 카운트 — 담당: WP2.

/api/alerts 가 5분마다 호출한다. 등록 건(수백 건) 계산이라 캐시 없이도 충분히 빠르다.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.roles import ROLE_ADMIN, ROLE_FINANCE, role_level
from app.models import BackupLog, DataIssue
from app.services import deadlines as dl

ALERT_KEYS = ("overdue", "d30", "d90", "issues", "backup_failed", "total")


def alert_counts(session: Session, role: str, today: date | None = None) -> dict:
    """역할별 알림 수.

    반환 키(계약 — views/api.py ALERT_KEYS):
      overdue       : 기한 경과 건수 (finance 이상, viewer 는 0)
      d30           : 30일 이내 납기 건수 (finance 이상)
      d90           : 31~90일 납기 건수 (finance 이상, total 에는 포함하지 않음)
      issues        : 미해결 데이터 점검(severity='review', resolved_at NULL) 건수 (admin, 그 외 0)
      backup_failed : 가장 최근 backup_log 상태가 'failed' 이면 True (admin, 그 외 False).
                      'partial'(로컬 백업은 성공, 추가 경로·엑셀만 실패)은 알림 종에 넣지 않고
                      대시보드 배너(warn)로만 알린다 — backup.backup_banner 와 같은 기준.
      total         : overdue + d30 + issues + int(backup_failed)
    viewer 는 모든 값 0/False (기한은 finance 이상 정보).
    """
    out = {"overdue": 0, "d30": 0, "d90": 0, "issues": 0, "backup_failed": False, "total": 0}
    lvl = role_level(role)
    if lvl < role_level(ROLE_FINANCE):
        return out

    counts = dl.band_counts(dl.compute_all(session, today))
    out["overdue"] = counts["overdue"]
    out["d30"] = counts["d30"]
    out["d90"] = counts["d90"]

    if lvl >= role_level(ROLE_ADMIN):
        out["issues"] = int(session.scalar(
            select(func.count(DataIssue.id)).where(DataIssue.severity == "review", DataIssue.resolved_at.is_(None))
        ) or 0)
        last = session.scalar(select(BackupLog).order_by(BackupLog.ts.desc(), BackupLog.id.desc()).limit(1))
        from app.services.backup import STATUS_FAILED
        out["backup_failed"] = bool(last is not None and (last.status or "").lower() == STATUS_FAILED)

    out["total"] = out["overdue"] + out["d30"] + out["issues"] + int(out["backup_failed"])
    return out
