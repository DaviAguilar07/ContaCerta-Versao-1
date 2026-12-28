"""Endpoints da API e montagem da aplicação FastAPI.

Responsabilidades: receber requisições, validar parâmetros, chamar `services` e responder.
Regras de negócio -> services.py | SQL -> database.py | validação -> schemas.py
"""
import logging
import sqlite3
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Query, Request
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import database, services
from .config import Settings
from .constants import APP_VERSION, ID_PATTERN, MONTH_PATTERN
from .errors import AppError, error_body
from .schemas import (
    BackupIn, BackupResultado, Categoria, ContaIn, ContaListOut, ContaOut, DashboardOut,
    DeleteOut, PagamentoOut,
)
from .security import (
    BodySizeLimitMiddleware, OriginCheckMiddleware, RateLimitMiddleware,
    SecurityHeadersMiddleware, json_error,
)

logger = logging.getLogger("contacerta")
STATIC_DIR = Path(__file__).resolve().parent / "static"


# ----------------------------------------------------------------------- dependências
def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_conn(request: Request):
    """Uma conexão por requisição, sempre fechada ao final."""
    conn = database.connect(request.app.state.settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


def get_today() -> date:
    """Data local do servidor (sobrescrevível nos testes)."""
    return date.today()


Conn = Annotated[sqlite3.Connection, Depends(get_conn)]
Today = Annotated[date, Depends(get_today)]
Cfg = Annotated[Settings, Depends(get_settings)]
AccountId = Annotated[str, PathParam(pattern=ID_PATTERN, max_length=64)]
MonthParam = Annotated[str | None, Query(pattern=MONTH_PATTERN)]


def _to_service_data(payload: ContaIn) -> dict:
    data = payload.model_dump()
    data["amount_cents"] = services.decimal_to_cents(data.pop("amount"))
    return data


# -------------------------------------------------------------- mensagens de validação
FIELD_LABELS = {
    "name": "Nome", "amount": "Valor", "category": "Categoria", "due_date": "Vencimento",
    "recurrence": "Recorrência", "notes": "Observação", "status": "Situação", "paid_at": "Data de pagamento",
    "accounts": "Contas", "app": "Arquivo", "version": "Versão do backup", "id": "ID",
    "recurrence_day": "Dia de cobrança", "created_at": "Criada em", "updated_at": "Atualizada em",
}
DEFAULT_HTTP_MESSAGES = {
    400: "Requisição inválida.", 403: "Acesso negado.", 404: "Recurso não encontrado.",
    405: "Método não permitido.", 413: "Requisição grande demais.", 429: "Muitas requisições.",
}


def _translate(err: dict) -> str:
    kind, ctx = err.get("type", ""), err.get("ctx") or {}
    if kind == "missing":
        return "campo obrigatório"
    if kind == "greater_than":
        return "deve ser maior que zero" if ctx.get("gt") == 0 else "valor abaixo do mínimo permitido"
    if kind in ("greater_than_equal", "less_than", "less_than_equal"):
        return "valor fora do intervalo permitido"
    if kind == "string_too_short":
        return "não pode ficar em branco" if ctx.get("min_length") == 1 else "texto curto demais"
    if kind == "string_too_long":
        return f"texto longo demais (máximo {ctx.get('max_length')} caracteres)"
    if kind in ("literal_error", "enum"):
        return "valor não permitido"
    if kind == "string_pattern_mismatch":
        return "formato inválido"
    if kind.startswith("date") or kind == "datetime_from_date_parsing":
        return "data inválida (use AAAA-MM-DD)"
    if kind == "decimal_max_places":
        return "use no máximo 2 casas decimais"
    if kind in ("decimal_max_digits", "decimal_whole_digits"):
        return "valor grande demais"
    if kind.startswith("decimal"):
        return "número inválido"
    if kind == "extra_forbidden":
        return "campo não reconhecido"
    if kind == "json_invalid":
        return "JSON malformado"
    if kind in ("model_attributes_type", "dict_type"):
        return "o corpo deve ser um objeto JSON"
    if kind == "too_long":
        return f"lista longa demais (máximo {ctx.get('max_length')} itens)"
    if kind == "value_error" and ctx.get("error") is not None:
        return str(ctx["error"])
    return "valor inválido"


def _field_path(err: dict) -> str:
    parts = [p for p in err.get("loc", ()) if p not in ("body", "query", "path")]
    pieces = []
    for index, part in enumerate(parts):
        if isinstance(part, int):
            pieces.append(f"{parts[index - 1] if index else 'item'} #{part + 1}")
        elif not (index + 1 < len(parts) and isinstance(parts[index + 1], int)):
            pieces.append(FIELD_LABELS.get(part, str(part)))
    return " › ".join(pieces)


# --------------------------------------------------------------------------- fábrica
def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        database.init_db(settings.db_path)  # cria o banco e as tabelas na primeira execução
        yield

    app = FastAPI(
        title="ContaCerta API", version=APP_VERSION, lifespan=lifespan,
        docs_url="/docs" if settings.enable_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.enable_docs else None,
    )
    app.state.settings = settings

    # Ordem: o ÚLTIMO adicionado é o mais externo.
    app.add_middleware(
        RateLimitMiddleware, read_limit=settings.rate_read, write_limit=settings.rate_write,
        heavy_limit=settings.rate_heavy, window_seconds=settings.rate_window_seconds,
    )
    app.add_middleware(OriginCheckMiddleware)
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_body_bytes)
    app.add_middleware(SecurityHeadersMiddleware, enable_docs=settings.enable_docs)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))

    # ---------------------------------------------------------------- tratamento de erros
    @app.exception_handler(AppError)
    async def app_error_handler(_: Request, exc: AppError):
        return json_error(exc.status_code, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_: Request, exc: RequestValidationError):
        details = [
            {"field": _field_path(err), "message": _translate(err)} for err in exc.errors()[:20]
        ]  # nunca devolve o valor enviado pelo usuário
        summary = "; ".join(
            f"{d['field']}: {d['message']}" if d["field"] else d["message"] for d in details[:3]
        )
        return json_error(422, "validation_error", f"Dados inválidos — {summary}.", details)

    @app.exception_handler(StarletteHTTPException)
    async def http_handler(_: Request, exc: StarletteHTTPException):
        message = DEFAULT_HTTP_MESSAGES.get(exc.status_code, "Não foi possível processar a requisição.")
        return json_error(exc.status_code, f"http_{exc.status_code}", message)

    @app.exception_handler(sqlite3.Error)
    async def sqlite_handler(_: Request, exc: sqlite3.Error):
        logger.error("Erro de banco de dados: %s", type(exc).__name__)
        return json_error(500, "database_error", "Falha ao acessar o banco de dados. Tente novamente.")

    @app.exception_handler(Exception)
    async def unexpected_handler(_: Request, exc: Exception):
        logger.exception("Erro inesperado")  # detalhes só no log do servidor
        return json_error(500, "internal_error", "Erro interno. Tente novamente mais tarde.")

    # ---------------------------------------------------------------------- endpoints
    @app.get("/api/health")
    def health(conn: Conn):
        try:
            conn.execute("SELECT 1").fetchone()
        except sqlite3.Error:
            return json_error(503, "database_unavailable", "Banco de dados indisponível.")
        return {"status": "ok", "database": "ok", "version": APP_VERSION}

    @app.get("/api/contas", response_model=ContaListOut)
    def list_contas(
        conn: Conn, today: Today,
        mes: MonthParam = None,
        status: Annotated[Literal["pending", "overdue", "paid"] | None, Query()] = None,
        categoria: Annotated[Categoria | None, Query()] = None,
        q: Annotated[str | None, Query(max_length=100)] = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 500,
        offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
    ):
        items, total = services.list_accounts(
            conn, month=mes, status=status, category=categoria, q=q or None,
            today=today, limit=limit, offset=offset,
        )
        return {"items": items, "total": total}

    @app.post("/api/contas", response_model=ContaOut, status_code=201)
    def create_conta(payload: ContaIn, conn: Conn, today: Today, cfg: Cfg):
        row = services.create_account(conn, _to_service_data(payload), cfg.max_accounts)
        return services.row_to_account(row, today)

    @app.get("/api/contas/{conta_id}", response_model=ContaOut)
    def get_conta(conta_id: AccountId, conn: Conn, today: Today):
        return services.row_to_account(services.get_account(conn, conta_id), today)

    @app.put("/api/contas/{conta_id}", response_model=ContaOut)
    def update_conta(conta_id: AccountId, payload: ContaIn, conn: Conn, today: Today):
        row = services.update_account(conn, conta_id, _to_service_data(payload))
        return services.row_to_account(row, today)

    @app.delete("/api/contas/{conta_id}", response_model=DeleteOut)
    def delete_conta(conta_id: AccountId, conn: Conn):
        services.delete_account(conn, conta_id)
        return {"id": conta_id, "deleted": True}

    @app.post("/api/contas/{conta_id}/pagar", response_model=PagamentoOut)
    def pagar_conta(conta_id: AccountId, conn: Conn, today: Today):
        """Apenas REGISTRA o pagamento no aplicativo; nenhuma transação financeira é feita."""
        paid, following = services.pay_account(conn, conta_id, today)
        return {
            "paid": services.row_to_account(paid, today),
            "next": services.row_to_account(following, today) if following else None,
        }

    @app.get("/api/dashboard/resumo", response_model=DashboardOut)
    def dashboard(conn: Conn, today: Today, mes: MonthParam = None):
        month = mes or today.strftime("%Y-%m")
        return services.build_summary(conn, month, today)

    @app.get("/api/relatorios/csv")
    def relatorio_csv(conn: Conn, today: Today, mes: MonthParam = None):
        content = services.build_csv(conn, mes, today)
        filename = f"contacerta-contas-{mes or 'todas'}-{today.isoformat()}.csv"
        return Response(
            content=content, media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/backup")
    def backup_export(conn: Conn, today: Today):
        data = services.export_backup(conn, today)
        return JSONResponse(
            content=data,
            headers={"Content-Disposition": f'attachment; filename="contacerta-backup-{today.isoformat()}.json"'},
        )

    @app.post("/api/backup", response_model=BackupResultado)
    def backup_import(payload: BackupIn, conn: Conn, cfg: Cfg):
        if not payload.confirm_replace:
            return json_error(
                400, "confirmation_required",
                "Confirme que deseja substituir todos os dados atuais pelo conteúdo do backup.",
            )
        imported = services.import_backup(conn, [a.as_dict() for a in payload.accounts], cfg.max_accounts)
        return {"imported": imported}

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"], include_in_schema=False)
    def api_not_found(rest: str):
        return JSONResponse(status_code=404, content=error_body("not_found", "Recurso não encontrado."))

    # Interface web (mesma origem: dispensa CORS). Deve ser montada por último.
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
    return app


app = create_app()
