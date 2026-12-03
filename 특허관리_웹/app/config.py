"""설정 로딩.

우선순위: 기본값(DEFAULTS) < instance/config.toml < create_app(config_overrides).
경로 값(data_dir, backup_dir)은 상대경로면 patent_web 폴더 기준으로 절대경로화한다.
세션 서명키는 instance/secret.key 에 최초 1회 자동 생성한다.
"""
from __future__ import annotations

import secrets
import sys
import tomllib
from pathlib import Path
from typing import Any

# exe(PyInstaller)로 실행 중인지 여부
FROZEN = bool(getattr(sys, "frozen", False))

# 데이터·설정(data/, instance/)이 놓이는 기준 폴더.
#   - 소스 실행: 프로젝트 폴더
#   - exe 실행: exe 파일이 있는 폴더 (exe 내부 임시폴더에 데이터가 저장되면 안 되므로)
PROJECT_ROOT = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent.parent

# 프로그램에 포함된 읽기 전용 리소스(migrations 등)의 기준 폴더
RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))

# 기본 포트: 흔히 쓰이는 8080 과 겹치지 않도록 8573 사용
DEFAULT_PORT = 8573

DEFAULTS: dict[str, Any] = {
    "host": "0.0.0.0",
    "port": DEFAULT_PORT,
    "data_dir": "data",
    "backup_dir": "",  # 빈 값 = data_dir/backups 만 사용
    "backup_times": ["12:30", "18:30"],
    "retention_daily": 30,
    "retention_monthly": 12,
    "session_idle_minutes": 30,
    # 아래는 내부용(테스트에서 덮어쓰기)
    "instance_dir": str(PROJECT_ROOT / "instance"),
    "migrations_dir": str(RESOURCE_ROOT / "migrations"),
}


def _abs(p: str | Path) -> Path:
    path = Path(p)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


def load_config(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """기본값 + instance/config.toml + overrides 를 합쳐 최종 설정 dict 를 돌려준다.

    반환 dict 에는 파생 키가 추가된다:
      DATA_DIR, DB_PATH, ATTACH_DIR, EXPORT_DIR, LOCAL_BACKUP_DIR, BACKUP_DIR(추가경로 or None), INSTANCE_DIR
    """
    overrides = dict(overrides or {})
    cfg: dict[str, Any] = dict(DEFAULTS)

    instance_dir = _abs(overrides.get("instance_dir", cfg["instance_dir"]))
    toml_path = instance_dir / "config.toml"
    if toml_path.exists():
        with open(toml_path, "rb") as f:
            cfg.update(tomllib.load(f))
    cfg.update(overrides)
    cfg["instance_dir"] = str(instance_dir)

    data_dir = _abs(cfg["data_dir"])
    cfg["DATA_DIR"] = data_dir
    cfg["DB_PATH"] = data_dir / "patent.db"
    cfg["ATTACH_DIR"] = data_dir / "attachments"
    cfg["EXPORT_DIR"] = data_dir / "exports"
    cfg["LOCAL_BACKUP_DIR"] = data_dir / "backups"
    cfg["BACKUP_DIR"] = _abs(cfg["backup_dir"]) if cfg.get("backup_dir") else None
    cfg["INSTANCE_DIR"] = instance_dir
    cfg["port"] = int(cfg["port"])
    cfg["session_idle_minutes"] = int(cfg["session_idle_minutes"])
    return cfg


def ensure_dirs(cfg: dict[str, Any]) -> None:
    """데이터/인스턴스 폴더를 만든다 (추가 백업경로는 백업 시점에 만든다)."""
    for key in ("DATA_DIR", "ATTACH_DIR", "EXPORT_DIR", "LOCAL_BACKUP_DIR", "INSTANCE_DIR"):
        Path(cfg[key]).mkdir(parents=True, exist_ok=True)


def load_secret_key(instance_dir: str | Path) -> str:
    """instance/secret.key 를 읽고, 없으면 새로 생성한다."""
    path = Path(instance_dir) / "secret.key"
    if path.exists():
        key = path.read_text(encoding="utf-8").strip()
        if key:
            return key
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_hex(32)
    path.write_text(key, encoding="utf-8")
    return key
