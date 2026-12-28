"""Regras de negócio: dinheiro, datas/recorrência, pagamento, dashboard, CSV e backup.

Somente biblioteca padrão — assim as regras podem ser testadas sem o servidor web.
"""
from __future__ import annotations

import calendar
import csv
import io
import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from . import database as db
from .constants import (
    BACKUP_VERSION, APP_NAME, DUE_SOON_DAYS, MAX_AMOUNT_CENTS, RECURRENCE_LABELS_PT, STATUS_LABELS_PT,
)
from .errors import ConflictError, LimitReachedError, NotFoundError

MAX_CYCLES = 20_000  # trava de segurança para o cálculo de ciclos


# --------------------------------------------------------------------------- utilidades
def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id() -> str:
    """Estratégia de IDs: UUID versão 4 (aleatório, sem sequência previsível)."""
    return str(uuid.uuid4())


# ------------------------------------------------------------------------------ dinheiro
def decimal_to_cents(value: Decimal) -> int:
    """Reais (Decimal) -> centavos inteiros, sem usar float.

    Guarda defensiva (além do Pydantic e do CHECK do banco): o resultado precisa ser um
    inteiro estritamente positivo e dentro do limite.
    """
    cents = int((Decimal(value) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    if not 0 < cents <= MAX_AMOUNT_CENTS:
        raise ValueError("valor monetário fora do intervalo permitido")
    return cents


def cents_to_reais(cents: int) -> float:
    return int(cents) / 100


def format_cents_br(cents: int) -> str:
    reais, rest = divmod(int(cents), 100)
    return f"{reais},{rest:02d}"


# ------------------------------------------------------------------------------- datas
def last_day_of_month(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def shift_month(key: str, delta: int) -> str:
    """'2026-10' deslocado em `delta` meses."""
    index = int(key[:4]) * 12 + (int(key[5:7]) - 1) + delta
    year, month0 = divmod(index, 12)
    return f"{year:04d}-{month0 + 1:02d}"


def occurrence_date(base: date, recurrence: str, anchor_day: int, cycles: int) -> date:
    """Data da ocorrência `cycles` ciclos depois de `base`.

    Mensal/anual usam sempre o dia-âncora original (ex.: 31) e limitam ao último dia do mês
    de destino. Como o cálculo parte da base (não da data anterior já ajustada), não há
    "deriva": 31/jan -> 28 ou 29/fev -> 31/mar.
    """
    if recurrence == "weekly":
        return base + timedelta(days=7 * cycles)
    if recurrence in ("monthly", "yearly"):
        months = cycles if recurrence == "monthly" else 12 * cycles
        year, month0 = divmod(base.year * 12 + (base.month - 1) + months, 12)
        month = month0 + 1
        return date(year, month, min(anchor_day, last_day_of_month(year, month)))
    raise ValueError("Conta única não possui próxima ocorrência.")


def next_due_date(due: date, recurrence: str, anchor_day: int | None = None) -> date:
    """Próxima data de vencimento (um ciclo depois)."""
    return occurrence_date(due, recurrence, anchor_day or due.day, 1)


def next_future_due(due: date, recurrence: str, anchor_day: int | None, today: date) -> date:
    """Primeira ocorrência APÓS `due` cuja data não esteja vencida (>= hoje).

    Regra para contas pagas com atraso: os ciclos que já passaram são pulados (não geram
    contas vencidas). Ex.: mensal com vencimento 10/06, pagamento em 15/10 -> próxima: 10/11.
    """
    anchor = anchor_day or due.day
    for cycles in range(1, MAX_CYCLES + 1):
        candidate = occurrence_date(due, recurrence, anchor, cycles)
        if candidate >= today:
            return candidate
    raise ConflictError("Não foi possível calcular a próxima ocorrência.")


def effective_status(status: str, due_date_iso: str, today: date) -> str:
    """'overdue' nunca é gravado: é pendente com vencimento anterior a hoje."""
    if status == "paid":
        return "paid"
    return "overdue" if due_date_iso < today.isoformat() else "pending"


def row_to_account(row: sqlite3.Row, today: date) -> dict:
    due = date.fromisoformat(row["due_date"])
    return {
        "id": row["id"],
        "name": row["name"],
        "amount": cents_to_reais(row["amount_cents"]),
        "category": row["category"],
        "due_date": row["due_date"],
        "recurrence": row["recurrence"],
        "recurrence_day": row["recurrence_day"],
        "status": row["status"],
        "effective_status": effective_status(row["status"], row["due_date"], today),
        "paid_at": row["paid_at"],
        "notes": row["notes"],
        "days_until_due": (due - today).days,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


# --------------------------------------------------------------------------------- CRUD
def get_account(conn: sqlite3.Connection, account_id: str) -> sqlite3.Row:
    row = db.fetch_account(conn, account_id)
    if row is None:
        raise NotFoundError()
    return row


def create_account(conn: sqlite3.Connection, data: dict, max_accounts: int) -> sqlite3.Row:
    """`data`: name, amount_cents, category, due_date (date), recurrence, notes."""
    account_id = new_id()
    now = utc_now_iso()
    due: date = data["due_date"]
    with db.transaction(conn):
        if db.count_accounts(conn) >= max_accounts:
            raise LimitReachedError(f"Limite de {max_accounts} contas atingido. Exclua contas antigas.")
        db.insert_account(conn, {
            "id": account_id,
            "name": data["name"],
            "amount_cents": data["amount_cents"],
            "category": data["category"],
            "due_date": due.isoformat(),
            "recurrence": data["recurrence"],
            "recurrence_day": None if data["recurrence"] == "once" else due.day,
            "status": "pending",
            "paid_at": None,
            "notes": data.get("notes") or None,
            "origin_id": None,
            "created_at": now,
            "updated_at": now,
        })
    return get_account(conn, account_id)


def update_account(conn: sqlite3.Connection, account_id: str, data: dict) -> sqlite3.Row:
    due: date = data["due_date"]
    recurrence = data["recurrence"]
    with db.transaction(conn):
        current = db.fetch_account(conn, account_id)
        if current is None:
            raise NotFoundError()
        if recurrence == "once":
            anchor = None
        elif (current["due_date"] == due.isoformat() and current["recurrence"] == recurrence
              and current["recurrence_day"]):
            anchor = current["recurrence_day"]  # preserva o dia original (ex.: 31)
        else:
            anchor = due.day
        db.update_account(conn, {
            "id": account_id,
            "name": data["name"],
            "amount_cents": data["amount_cents"],
            "category": data["category"],
            "due_date": due.isoformat(),
            "recurrence": recurrence,
            "recurrence_day": anchor,
            "notes": data.get("notes") or None,
            "updated_at": utc_now_iso(),
        })
    return get_account(conn, account_id)


def delete_account(conn: sqlite3.Connection, account_id: str) -> None:
    with db.transaction(conn):
        if db.delete_account(conn, account_id) == 0:
            raise NotFoundError()


def list_accounts(conn, *, month, status, category, q, today: date, limit: int, offset: int):
    rows, total = db.query_accounts(
        conn, month=month, status=status, category=category, q=q,
        today=today.isoformat(), limit=limit, offset=offset,
    )
    return [row_to_account(r, today) for r in rows], total


# ------------------------------------------------------------------------------ pagamento
def pay_account(conn: sqlite3.Connection, account_id: str, today: date):
    """Registra o pagamento NO APLICATIVO (não movimenta dinheiro) e gera a próxima ocorrência.

    Marcação como paga e criação da próxima ocorrência ocorrem na MESMA transação:
    ou as duas são gravadas, ou nenhuma.
    """
    now = utc_now_iso()
    next_id = None
    with db.transaction(conn):
        row = db.fetch_account(conn, account_id)
        if row is None:
            raise NotFoundError()
        if row["status"] == "paid":
            raise ConflictError("Esta conta já está marcada como paga.")
        if db.mark_paid_if_pending(conn, account_id, today.isoformat(), now) != 1:
            raise ConflictError("Esta conta já está marcada como paga.")
        if row["recurrence"] != "once":
            due = date.fromisoformat(row["due_date"])
            next_due = next_future_due(due, row["recurrence"], row["recurrence_day"], today)
            next_id = new_id()
            db.insert_account(conn, {
                "id": next_id,
                "name": row["name"],
                "amount_cents": row["amount_cents"],
                "category": row["category"],
                "due_date": next_due.isoformat(),
                "recurrence": row["recurrence"],
                "recurrence_day": row["recurrence_day"] or due.day,
                "status": "pending",
                "paid_at": None,
                "notes": row["notes"],
                "origin_id": account_id,
                "created_at": now,
                "updated_at": now,
            })
    paid = db.fetch_account(conn, account_id)
    following = db.fetch_account(conn, next_id) if next_id else None
    return paid, following


# ------------------------------------------------------------------------------ dashboard
def build_summary(conn: sqlite3.Connection, month: str, today: date) -> dict:
    """Resumo do mês `month` (AAAA-MM), agrupando as contas pela data de vencimento.

    - total: soma de todas as contas do mês
    - open ("em aberto"): contas não pagas (inclui as vencidas)
    - overdue ("vencido"): subconjunto de open com vencimento anterior a hoje
    - paid: contas marcadas como pagas
    - counts.pending: em aberto e ainda dentro do prazo (não inclui vencidas)
    """
    rows = db.month_rows(conn, month)
    total = paid = overdue = open_ = 0
    n_pending = n_overdue = n_paid = recurring = 0
    by_category: dict[str, list[int]] = {}
    for row in rows:
        cents = row["amount_cents"]
        status = effective_status(row["status"], row["due_date"], today)
        total += cents
        if status == "paid":
            paid += cents
            n_paid += 1
        elif status == "overdue":
            overdue += cents
            open_ += cents
            n_overdue += 1
        else:
            open_ += cents
            n_pending += 1
        if row["recurrence"] != "once":
            recurring += 1
        bucket = by_category.setdefault(row["category"], [0, 0])
        bucket[0] += cents
        bucket[1] += 1

    count = len(rows)
    categories = [
        {
            "category": name,
            "count": values[1],
            "total": cents_to_reais(values[0]),
            "percent": round(values[0] / total * 100, 1) if total else 0.0,
        }
        for name, values in sorted(by_category.items(), key=lambda kv: (-kv[1][0], kv[0]))
    ]
    average_cents = (
        int((Decimal(total) / count).quantize(Decimal(1), rounding=ROUND_HALF_UP)) if count else 0
    )
    months = [shift_month(month, offset) for offset in range(-5, 1)]
    sums = db.monthly_totals(conn, months)
    soon_limit = (today + timedelta(days=DUE_SOON_DAYS)).isoformat()
    gc = db.global_counts(conn, today.isoformat(), soon_limit)

    return {
        "month": month,
        "totals": {
            "total": cents_to_reais(total), "open": cents_to_reais(open_),
            "overdue": cents_to_reais(overdue), "paid": cents_to_reais(paid),
        },
        "counts": {
            "total": count, "pending": n_pending, "overdue": n_overdue,
            "paid": n_paid, "open": n_pending + n_overdue,
        },
        "metrics": {
            "average_amount": cents_to_reais(average_cents),
            "paid_rate": round(n_paid / count * 100, 1) if count else 0.0,
            "recurring_count": recurring,
        },
        "categories": categories,
        "monthly": [{"month": m, "total": cents_to_reais(sums.get(m, 0))} for m in months],
        "upcoming": [row_to_account(r, today) for r in db.upcoming(conn, 4)],
        "global_counts": {
            "total": gc["total"], "pending": gc["pending"], "overdue": gc["overdue"],
            "paid": gc["paid"], "open": gc["pending"] + gc["overdue"], "due_soon": gc["due_soon"],
        },
        "months": db.distinct_months(conn),
    }


# ----------------------------------------------------------------------------------- CSV
CSV_HEADER = ["Nome", "Categoria", "Valor (R$)", "Vencimento", "Recorrência", "Status", "Pago em", "Observação"]
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value: object) -> str:
    """Neutraliza 'injeção de fórmulas' em planilhas (=, +, -, @ no início da célula)."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_PREFIXES) else text


def _br_date(iso: str | None) -> str:
    return date.fromisoformat(iso).strftime("%d/%m/%Y") if iso else ""


def build_csv(conn: sqlite3.Connection, month: str | None, today: date) -> bytes:
    """CSV para planilhas no Brasil: UTF-8 com BOM, separador ';', decimal com vírgula."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=";", quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    writer.writerow(CSV_HEADER)
    for row in db.export_rows(conn, month=month, today=today.isoformat()):
        status = effective_status(row["status"], row["due_date"], today)
        writer.writerow([
            _csv_safe(row["name"]),
            row["category"],
            format_cents_br(row["amount_cents"]),
            _br_date(row["due_date"]),
            RECURRENCE_LABELS_PT[row["recurrence"]],
            STATUS_LABELS_PT[status],
            _br_date(row["paid_at"]),
            _csv_safe(row["notes"]),
        ])
    return buffer.getvalue().encode("utf-8-sig")


# --------------------------------------------------------------------------------- backup
def export_backup(conn: sqlite3.Connection, today: date) -> dict:
    rows = db.export_rows(conn, month=None, today=today.isoformat())
    accounts = []
    for row in rows:
        accounts.append({
            "id": row["id"], "name": row["name"], "amount": cents_to_reais(row["amount_cents"]),
            "category": row["category"], "due_date": row["due_date"], "recurrence": row["recurrence"],
            "recurrence_day": row["recurrence_day"], "status": row["status"], "paid_at": row["paid_at"],
            "notes": row["notes"], "created_at": row["created_at"], "updated_at": row["updated_at"],
        })
    return {"app": APP_NAME, "version": BACKUP_VERSION, "exported_at": utc_now_iso(), "accounts": accounts}


def import_backup(conn: sqlite3.Connection, items: list[dict], max_accounts: int) -> int:
    """Substitui TODOS os dados pelos do backup, em uma única transação (tudo ou nada).

    `items` já foi validado pelo esquema Pydantic (tipos, enums, limites).
    """
    if len(items) > max_accounts:
        raise LimitReachedError(f"O backup excede o limite de {max_accounts} contas.")
    now = utc_now_iso()
    records, seen = [], set()
    for item in items:
        account_id = item.get("id") or new_id()
        if account_id in seen:
            raise ConflictError("O backup contém IDs repetidos.")
        seen.add(account_id)
        due: date = item["due_date"]
        recurrence = item["recurrence"]
        anchor = None if recurrence == "once" else (item.get("recurrence_day") or due.day)
        paid_at = item.get("paid_at")
        records.append({
            "id": account_id,
            "name": item["name"],
            "amount_cents": decimal_to_cents(item["amount"]),
            "category": item["category"],
            "due_date": due.isoformat(),
            "recurrence": recurrence,
            "recurrence_day": anchor,
            "status": item["status"],
            "paid_at": paid_at.isoformat() if paid_at else None,
            "notes": item.get("notes") or None,
            "origin_id": None,
            "created_at": item.get("created_at") or now,
            "updated_at": item.get("updated_at") or now,
        })
    with db.transaction(conn):
        db.replace_all(conn, records)
    return len(records)
