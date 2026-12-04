"""모든 모델을 한곳에서 import 할 수 있게 노출한다.

    from app.models import Patent, LedgerEntry, ...
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from app.db import Base
from app.models.ledger import LEDGER_ACCOUNT_LABELS, LEDGER_LABELS, LEDGERS, Agent, LedgerEntry
from app.models.patent import CLOSED_STATUSES, KINDS, STATUSES, Attachment, DeadlineAck, Patent
from app.models.people import REWARD_STATUSES, REWARD_TYPES, REWARD_UNIT, PatentInventor, Person, Reward
from app.models.rules import AnnuityRule, CodeBusinessUnit, CodeStatus, Country, ReconcileBook, TermRule
from app.models.system import (
    AuditLog, BackupLog, DataIssue, ExportLog, ImportBatch, SavedFilter, Setting, get_setting, set_setting,
)

__all__ = [
    "Base", "Patent", "Attachment", "DeadlineAck", "Agent", "LedgerEntry", "Person", "PatentInventor",
    "Reward", "CodeStatus", "CodeBusinessUnit", "Country", "TermRule", "AnnuityRule", "ReconcileBook",
    "AuditLog", "ImportBatch", "ExportLog", "DataIssue", "Setting", "SavedFilter", "BackupLog",
    "get_setting", "set_setting", "model_to_dict",
    "KINDS", "STATUSES", "CLOSED_STATUSES", "LEDGERS", "LEDGER_LABELS", "LEDGER_ACCOUNT_LABELS",
    "REWARD_TYPES", "REWARD_STATUSES", "REWARD_UNIT",
]


def model_to_dict(obj: Any, *, iso: bool = False, exclude: tuple[str, ...] = ()) -> dict[str, Any]:
    """모델 인스턴스의 컬럼값을 dict 로 (관계 제외). iso=True 면 날짜를 ISO 문자열로.

    audit.diff_and_log 의 before/after, JSON 응답 직렬화(mask_fields 전)에 사용.
    """
    out: dict[str, Any] = {}
    for col in obj.__table__.columns:
        if col.key in exclude:
            continue
        v = getattr(obj, col.key)
        if iso and isinstance(v, (date, datetime)):
            v = v.isoformat(sep=" ") if isinstance(v, datetime) else v.isoformat()
        out[col.key] = v
    return out
