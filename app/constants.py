"""Constantes compartilhadas (apenas biblioteca padrão)."""
from datetime import date

APP_NAME = "ContaCerta"
APP_VERSION = "1.0.0"
BACKUP_VERSION = 1

CATEGORIES = (
    "Moradia", "Serviços", "Transporte", "Alimentação",
    "Saúde", "Educação", "Assinaturas", "Outros",
)
RECURRENCES = ("once", "weekly", "monthly", "yearly")
STATUSES = ("pending", "paid")  # persistidos; "overdue" é sempre calculado

CATEGORY_LABELS_PT = {c: c for c in CATEGORIES}
RECURRENCE_LABELS_PT = {"once": "Única", "weekly": "Semanal", "monthly": "Mensal", "yearly": "Anual"}
STATUS_LABELS_PT = {"pending": "Em aberto", "overdue": "Vencida", "paid": "Paga"}

# Intervalo aceito para datas de vencimento (evita datas absurdas e laços longos).
MIN_DUE_DATE = date(2000, 1, 1)
MAX_DUE_DATE = date(2100, 12, 31)

MAX_AMOUNT_CENTS = 999_999_999  # R$ 9.999.999,99
DUE_SOON_DAYS = 3

ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"
