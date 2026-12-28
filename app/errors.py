"""Erros de domínio com código HTTP e mensagem segura para o usuário (apenas biblioteca padrão)."""
from __future__ import annotations


class AppError(Exception):
    status_code = 400
    code = "bad_request"
    default_message = "Requisição inválida."

    def __init__(self, message: str | None = None):
        self.message = message or self.default_message
        super().__init__(self.message)


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"
    default_message = "Conta não encontrada."


class ConflictError(AppError):
    status_code = 409
    code = "conflict"
    default_message = "A operação conflita com o estado atual do registro."


class LimitReachedError(AppError):
    status_code = 409
    code = "limit_reached"
    default_message = "Limite de contas atingido."


def error_body(code: str, message: str, details: list | None = None) -> dict:
    """Formato único de erro: {"error": {"code", "message", "details"?}}."""
    body: dict = {"error": {"code": code, "message": message}}
    if details:
        body["error"]["details"] = details
    return body
