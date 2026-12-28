"""Configuração da aplicação, lida de variáveis de ambiente (sem segredos no código)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "contacerta.db"


def _int_env(name: str, default: int, minimum: int = 1, maximum: int = 100_000_000) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


@dataclass(frozen=True)
class Settings:
    db_path: str = str(DEFAULT_DB_PATH)
    # Limites por IP e por janela (padrão: 60 s)
    rate_read: int = 240          # GET em /api
    rate_write: int = 60          # POST/PUT/DELETE em /api
    rate_heavy: int = 10          # backup e CSV (operações mais caras)
    rate_window_seconds: int = 60
    max_body_bytes: int = 3_000_000
    max_accounts: int = 5000
    allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1")
    enable_docs: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        hosts_raw = os.environ.get("CONTACERTA_ALLOWED_HOSTS", "").strip()
        hosts = tuple(h.strip() for h in hosts_raw.split(",") if h.strip()) or cls.allowed_hosts
        return cls(
            db_path=os.environ.get("CONTACERTA_DB", str(DEFAULT_DB_PATH)),
            rate_read=_int_env("CONTACERTA_RATE_READ", cls.rate_read),
            rate_write=_int_env("CONTACERTA_RATE_WRITE", cls.rate_write),
            rate_heavy=_int_env("CONTACERTA_RATE_HEAVY", cls.rate_heavy),
            rate_window_seconds=_int_env("CONTACERTA_RATE_WINDOW", cls.rate_window_seconds, 1, 3600),
            max_body_bytes=_int_env("CONTACERTA_MAX_BODY", cls.max_body_bytes, 1_000),
            max_accounts=_int_env("CONTACERTA_MAX_ACCOUNTS", cls.max_accounts),
            allowed_hosts=hosts,
            enable_docs=os.environ.get("CONTACERTA_ENABLE_DOCS", "") == "1",
        )
