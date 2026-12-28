"""Acesso ao SQLite: conexão, criação do esquema e consultas parametrizadas.

Todas as consultas usam parâmetros (`:nome`), nunca concatenam dados do usuário no SQL.
Os únicos trechos de SQL montados dinamicamente são fragmentos FIXOS definidos aqui.
"""
from __future__ import annotations

import os
import sqlite3
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .constants import CATEGORIES, MAX_AMOUNT_CENTS

SCHEMA_VERSION = 1

_CATEGORY_SQL = ", ".join("'" + c + "'" for c in CATEGORIES)  # constantes do código, não do usuário

SCHEMA_SQL = f"""
CREATE TABLE IF NOT EXISTS contas (
    id             TEXT PRIMARY KEY CHECK (length(id) BETWEEN 1 AND 64),
    name           TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    amount_cents   INTEGER NOT NULL CHECK (amount_cents > 0 AND amount_cents <= {MAX_AMOUNT_CENTS}),
    category       TEXT NOT NULL CHECK (category IN ({_CATEGORY_SQL})),
    due_date       TEXT NOT NULL CHECK (due_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    recurrence     TEXT NOT NULL CHECK (recurrence IN ('once', 'weekly', 'monthly', 'yearly')),
    recurrence_day INTEGER CHECK (recurrence_day IS NULL OR recurrence_day BETWEEN 1 AND 31),
    status         TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'paid')),
    paid_at        TEXT,
    notes          TEXT CHECK (notes IS NULL OR length(notes) <= 500),
    origin_id      TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    CHECK ((status = 'paid' AND paid_at IS NOT NULL) OR (status = 'pending' AND paid_at IS NULL))
);
CREATE INDEX IF NOT EXISTS ix_contas_due_date ON contas (due_date);
CREATE INDEX IF NOT EXISTS ix_contas_status ON contas (status);
CREATE INDEX IF NOT EXISTS ix_contas_category ON contas (category);
-- Cada ocorrência paga gera, no máximo, UMA próxima ocorrência (defesa extra contra duplicação).
CREATE UNIQUE INDEX IF NOT EXISTS ux_contas_origin ON contas (origin_id) WHERE origin_id IS NOT NULL;
"""

_INSERT_COLUMNS = (
    "id", "name", "amount_cents", "category", "due_date", "recurrence", "recurrence_day",
    "status", "paid_at", "notes", "origin_id", "created_at", "updated_at",
)
_INSERT_SQL = (
    "INSERT INTO contas (" + ", ".join(_INSERT_COLUMNS) + ") VALUES ("
    + ", ".join(":" + c for c in _INSERT_COLUMNS) + ")"
)


def fold_text(value: object) -> str:
    """Minúsculas e sem acentos, para busca 'energia' == 'Energía'/'ENERGIA'."""
    if value is None:
        return ""
    normalized = unicodedata.normalize("NFKD", str(value).casefold())
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_ALLOWED_ACTIONS = {
    sqlite3.SQLITE_SELECT, sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
    sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT,
}
if hasattr(sqlite3, "SQLITE_RECURSIVE"):
    _ALLOWED_ACTIONS.add(sqlite3.SQLITE_RECURSIVE)


def _authorizer(action, arg1, arg2, db_name, source):
    """Defesa em profundidade: mesmo que um bug deixasse passar SQL indevido, as conexões das
    requisições NÃO podem criar/apagar tabelas, anexar outros bancos nem alterar PRAGMAs."""
    return sqlite3.SQLITE_OK if action in _ALLOWED_ACTIONS else sqlite3.SQLITE_DENY


def connect(db_path: str, *, restricted: bool = True) -> sqlite3.Connection:
    """Abre uma conexão em modo autocommit (transações explícitas via `transaction`).

    `restricted=True` (padrão) só permite SELECT/INSERT/UPDATE/DELETE e controle de transação.
    Somente `init_db` usa `restricted=False`, para criar o esquema.
    """
    conn = sqlite3.connect(db_path, timeout=5.0, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA trusted_schema = OFF")
    conn.create_function("fold", 1, fold_text, deterministic=True)
    if restricted:
        conn.set_authorizer(_authorizer)  # sempre por último
    return conn


def init_db(db_path: str) -> None:
    """Cria a pasta, o arquivo e as tabelas na primeira execução."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path, restricted=False)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.executescript(SCHEMA_SQL)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    finally:
        conn.close()
    try:  # melhor esforço: só o dono lê/escreve o arquivo (sem efeito no Windows)
        os.chmod(db_path, 0o600)
    except OSError:
        pass


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """BEGIN IMMEDIATE ... COMMIT; qualquer exceção desfaz tudo (ROLLBACK)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    else:
        conn.execute("COMMIT")


# ----------------------------------------------------------------------------- escrita
def insert_account(conn: sqlite3.Connection, record: dict) -> None:
    conn.execute(_INSERT_SQL, {column: record.get(column) for column in _INSERT_COLUMNS})


def update_account(conn: sqlite3.Connection, record: dict) -> int:
    cursor = conn.execute(
        "UPDATE contas SET name = :name, amount_cents = :amount_cents, category = :category, "
        "due_date = :due_date, recurrence = :recurrence, recurrence_day = :recurrence_day, "
        "notes = :notes, updated_at = :updated_at WHERE id = :id",
        record,
    )
    return cursor.rowcount


def delete_account(conn: sqlite3.Connection, account_id: str) -> int:
    return conn.execute("DELETE FROM contas WHERE id = :id", {"id": account_id}).rowcount


def mark_paid_if_pending(conn: sqlite3.Connection, account_id: str, paid_at: str, now: str) -> int:
    """UPDATE condicional: só afeta a linha se ainda estiver 'pending' (evita pagamento duplicado)."""
    return conn.execute(
        "UPDATE contas SET status = 'paid', paid_at = :paid_at, updated_at = :now "
        "WHERE id = :id AND status = 'pending'",
        {"id": account_id, "paid_at": paid_at, "now": now},
    ).rowcount


def replace_all(conn: sqlite3.Connection, records: list[dict]) -> None:
    conn.execute("DELETE FROM contas")
    for record in records:
        insert_account(conn, record)


# --------------------------------------------------------------------------- consultas
def fetch_account(conn: sqlite3.Connection, account_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM contas WHERE id = :id", {"id": account_id}).fetchone()


def count_accounts(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM contas").fetchone()[0]


def _filters(month, status, category, q, today):
    clauses: list[str] = []
    params: dict = {"today": today}
    if month:
        clauses.append("substr(due_date, 1, 7) = :month")
        params["month"] = month
    if status == "paid":
        clauses.append("status = 'paid'")
    elif status == "overdue":
        clauses.append("status = 'pending' AND due_date < :today")
    elif status == "pending":
        clauses.append("status = 'pending' AND due_date >= :today")
    if category:
        clauses.append("category = :category")
        params["category"] = category
    if q:
        clauses.append("(fold(name) LIKE :q ESCAPE '\\' OR fold(COALESCE(notes, '')) LIKE :q ESCAPE '\\')")
        params["q"] = "%" + escape_like(fold_text(q.strip())) + "%"
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params


_ORDER = (
    " ORDER BY CASE WHEN status = 'paid' THEN 2 WHEN due_date < :today THEN 0 ELSE 1 END, "
    "due_date, name COLLATE NOCASE, id"
)


def query_accounts(conn, *, month=None, status=None, category=None, q=None, today: str,
                   limit: int = 500, offset: int = 0):
    where, params = _filters(month, status, category, q, today)
    total = conn.execute("SELECT COUNT(*) FROM contas" + where, params).fetchone()[0]
    rows = conn.execute(
        "SELECT * FROM contas" + where + _ORDER + " LIMIT :limit OFFSET :offset",
        {**params, "limit": limit, "offset": offset},
    ).fetchall()
    return rows, total


def export_rows(conn, *, month=None, today: str):
    where, params = _filters(month, None, None, None, today)
    return conn.execute(
        "SELECT * FROM contas" + where + " ORDER BY due_date, name COLLATE NOCASE, id", params
    ).fetchall()


def month_rows(conn, month: str):
    return conn.execute(
        "SELECT amount_cents, category, status, due_date, recurrence FROM contas "
        "WHERE substr(due_date, 1, 7) = :month",
        {"month": month},
    ).fetchall()


def monthly_totals(conn, months: list[str]) -> dict[str, int]:
    placeholders = ", ".join("?" for _ in months)  # só "?" — valores vão como parâmetros
    rows = conn.execute(
        "SELECT substr(due_date, 1, 7) AS m, SUM(amount_cents) AS t FROM contas "
        "WHERE substr(due_date, 1, 7) IN (" + placeholders + ") GROUP BY m",
        months,
    ).fetchall()
    return {row["m"]: row["t"] for row in rows}


def global_counts(conn, today: str, soon_limit: str) -> dict:
    row = conn.execute(
        "SELECT COUNT(*) AS total, "
        "COALESCE(SUM(status = 'paid'), 0) AS paid, "
        "COALESCE(SUM(status = 'pending' AND due_date < :today), 0) AS overdue, "
        "COALESCE(SUM(status = 'pending' AND due_date >= :today), 0) AS pending, "
        "COALESCE(SUM(status = 'pending' AND due_date >= :today AND due_date <= :soon), 0) AS due_soon "
        "FROM contas",
        {"today": today, "soon": soon_limit},
    ).fetchone()
    return dict(row)


def upcoming(conn, limit: int):
    return conn.execute(
        "SELECT * FROM contas WHERE status = 'pending' ORDER BY due_date, name COLLATE NOCASE, id LIMIT :limit",
        {"limit": limit},
    ).fetchall()


def distinct_months(conn) -> list[str]:
    rows = conn.execute("SELECT DISTINCT substr(due_date, 1, 7) AS m FROM contas ORDER BY m").fetchall()
    return [row["m"] for row in rows]
