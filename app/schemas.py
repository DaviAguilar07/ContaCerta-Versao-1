"""Esquemas Pydantic (validação de entrada no servidor e formato das respostas)."""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .constants import MAX_DUE_DATE, MIN_DUE_DATE

Categoria = Literal[
    "Moradia", "Serviços", "Transporte", "Alimentação", "Saúde", "Educação", "Assinaturas", "Outros"
]
Recorrencia = Literal["once", "weekly", "monthly", "yearly"]
StatusPersistido = Literal["pending", "paid"]
StatusEfetivo = Literal["pending", "overdue", "paid"]

_CONTROL_ANY = re.compile(r"[\x00-\x1f\x7f]")                 # nome: nenhum caractere de controle
_CONTROL_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # observação: permite \t \n \r
_ID_RE = r"^[A-Za-z0-9_-]{1,64}$"
_MAX_AMOUNT = Decimal("9999999.99")


def _check_due_range(value: date) -> date:
    if not (MIN_DUE_DATE <= value <= MAX_DUE_DATE):
        raise ValueError(f"deve estar entre {MIN_DUE_DATE.isoformat()} e {MAX_DUE_DATE.isoformat()}")
    return value


class _ContaCampos(BaseModel):
    """Campos e validações compartilhados entre cadastro/edição e backup."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    amount: Decimal = Field(gt=0, le=_MAX_AMOUNT, max_digits=9, decimal_places=2)
    category: Categoria
    due_date: date
    recurrence: Recorrencia = "once"
    notes: str | None = Field(default=None, max_length=500)

    @field_validator("amount", mode="before")
    @classmethod
    def _amount_not_bool(cls, value):
        if isinstance(value, bool):
            raise ValueError("número inválido")
        return value

    @field_validator("name")
    @classmethod
    def _name_clean(cls, value: str) -> str:
        if _CONTROL_ANY.search(value):
            raise ValueError("contém caracteres de controle não permitidos")
        return value

    @field_validator("notes")
    @classmethod
    def _notes_clean(cls, value: str | None) -> str | None:
        if value is not None and _CONTROL_TEXT.search(value):
            raise ValueError("contém caracteres de controle não permitidos")
        return value or None

    @field_validator("due_date")
    @classmethod
    def _due_range(cls, value: date) -> date:
        return _check_due_range(value)


class ContaIn(_ContaCampos):
    """Cadastro e edição. Status NÃO é aceito aqui: pagamento só por /pagar (evita mass assignment)."""


class ContaOut(BaseModel):
    id: str
    name: str
    amount: float
    category: str
    due_date: date
    recurrence: Recorrencia
    recurrence_day: int | None
    status: StatusPersistido
    effective_status: StatusEfetivo
    paid_at: date | None
    notes: str | None
    days_until_due: int
    created_at: str
    updated_at: str


class ContaListOut(BaseModel):
    items: list[ContaOut]
    total: int


class PagamentoOut(BaseModel):
    paid: ContaOut
    next: ContaOut | None


class DeleteOut(BaseModel):
    id: str
    deleted: bool


# ------------------------------------------------------------------------------ dashboard
class Totais(BaseModel):
    total: float
    open: float
    overdue: float
    paid: float


class Contagens(BaseModel):
    total: int
    pending: int
    overdue: int
    paid: int
    open: int


class ContagensGlobais(Contagens):
    due_soon: int


class Metricas(BaseModel):
    average_amount: float
    paid_rate: float
    recurring_count: int


class CategoriaResumo(BaseModel):
    category: str
    count: int
    total: float
    percent: float


class PontoMensal(BaseModel):
    month: str
    total: float


class DashboardOut(BaseModel):
    month: str
    totals: Totais
    counts: Contagens
    metrics: Metricas
    categories: list[CategoriaResumo]
    monthly: list[PontoMensal]
    upcoming: list[ContaOut]
    global_counts: ContagensGlobais
    months: list[str]


# --------------------------------------------------------------------------------- backup
class BackupConta(_ContaCampos):
    id: str | None = Field(default=None, pattern=_ID_RE)
    recurrence_day: int | None = Field(default=None, ge=1, le=31)
    status: StatusPersistido = "pending"
    paid_at: date | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @model_validator(mode="after")
    def _consistency(self):
        if self.status == "paid" and self.paid_at is None:
            raise ValueError("conta paga precisa ter a data de pagamento (paid_at)")
        if self.status == "pending" and self.paid_at is not None:
            raise ValueError("conta em aberto não pode ter data de pagamento")
        if self.recurrence == "once":
            self.recurrence_day = None
        elif self.recurrence_day is None:
            self.recurrence_day = self.due_date.day
        return self

    def as_dict(self) -> dict:
        def _utc(value: datetime | None) -> str | None:
            if value is None:
                return None
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat(timespec="seconds")

        data = self.model_dump(exclude={"created_at", "updated_at"})
        data["created_at"] = _utc(self.created_at)
        data["updated_at"] = _utc(self.updated_at)
        return data


class BackupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    app: Literal["ContaCerta"]
    version: Literal[1]
    exported_at: str | None = Field(default=None, max_length=40)
    accounts: list[BackupConta] = Field(max_length=5000)
    confirm_replace: bool = False

    @model_validator(mode="after")
    def _unique_ids(self):
        ids = [a.id for a in self.accounts if a.id]
        if len(ids) != len(set(ids)):
            raise ValueError("o backup contém IDs repetidos")
        return self


class BackupResultado(BaseModel):
    imported: int
