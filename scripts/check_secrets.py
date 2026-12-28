#!/usr/bin/env python3
"""Verificador de segredos e arquivos sensíveis para commits seguros (apenas biblioteca padrão).

Não usa rede e não envia nada para fora. Nunca imprime o valor completo de um segredo
(mostra só o início mascarado). Sai com código 1 se encontrar algo, o que bloqueia o commit.

Uso:
    python scripts/check_secrets.py --staged     # o que está preparado para o commit (padrão do hook)
    python scripts/check_secrets.py --all        # todos os arquivos versionáveis do projeto
    python scripts/check_secrets.py arq1 arq2    # arquivos específicos

Para liberar uma linha que NÃO é segredo (ex.: exemplo na documentação), acrescente nela:
    secret-scan: allow
"""
from __future__ import annotations

import fnmatch
import os
import re
import subprocess
import sys
from dataclasses import dataclass

MAX_BYTES = 1_000_000
ALLOW_MARKER = "secret-scan: allow"

# Arquivos que nunca devem entrar em um commit (por nome). Os de "exemplo" são permitidos.
FORBIDDEN_NAMES = [
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.ppk",
    "id_rsa*", "id_ed25519*", "secret.key", "credentials*.json", "service-account*.json",
    ".htpasswd", ".netrc", ".npmrc", ".pypirc",
    "*.db", "*.db-wal", "*.db-shm", "*.db-journal", "*.sqlite", "*.sqlite3",
    "*.log", "outbox.log", "*.bak", "*.backup",
    "contacerta-backup-*.json", "contacerta-contas-*.csv",
]
ALLOWED_NAMES = [".env.example", ".env.sample", ".env.template"]

# Regras de conteúdo: (nome, regex)
CONTENT_RULES = [
    ("chave privada", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("token do GitHub", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{40,}\b")),
    ("chave de API do Google", re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b")),
    ("token do Slack", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("chave estilo sk-", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")),
    ("Bearer token", re.compile(r"(?i)\bauthorization\b[^\n]{0,20}\bbearer\s+[A-Za-z0-9._\-]{20,}")),
    ("URL com usuário e senha", re.compile(r"[a-z][a-z0-9+.\-]*://[^/\s:@'\"]+:[^/\s:@'\"]{3,}@[^/\s'\"]+", re.I)),
]
ASSIGNMENT = re.compile(
    r"(?i)\b(password|passwd|senha|secret|token|api[_-]?key|chave)\b[\"']?\s*[:=]\s*[\"']([^\"'\s]{10,})[\"']")
PLACEHOLDER = re.compile(
    r"(?i)(exempl|example|changeme|troque|seu[_-]|sua[_-]|your[_-]|xxxx|\*{3,}|<[^>]+>|dummy|fake|placeholder|"
    r"redacted|sample|\$\{|\{[A-Za-z_][A-Za-z0-9_.]*\}|os\.environ|getenv)")  # inclui modelos como {variavel}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    masked: str


def mask(value: str) -> str:
    return f"{value[:4]}…({len(value)} caracteres)"


def is_forbidden_filename(path: str) -> str | None:
    """Retorna o padrão proibido que casa com o nome do arquivo, ou None."""
    name = os.path.basename(path)
    if any(fnmatch.fnmatch(name, pattern) for pattern in ALLOWED_NAMES):
        return None
    for pattern in FORBIDDEN_NAMES:
        if fnmatch.fnmatch(name, pattern):
            return pattern
    return None


def scan_text(text: str, path: str = "<texto>") -> list[Finding]:
    findings: list[Finding] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if ALLOW_MARKER in line or len(line) > 5000:
            continue
        for rule, regex in CONTENT_RULES:
            match = regex.search(line)
            if match:
                findings.append(Finding(path, number, rule, mask(match.group(0))))
        for match in ASSIGNMENT.finditer(line):
            value = match.group(2)
            if not PLACEHOLDER.search(value) and len(set(value)) > 3:
                findings.append(Finding(path, number, f"atribuição de {match.group(1).lower()}", mask(value)))
    return findings


def scan_bytes(data: bytes, path: str) -> list[Finding]:
    if b"\x00" in data[:4096] or len(data) > MAX_BYTES:
        return []  # binário ou grande demais: só vale a verificação por nome
    return scan_text(data.decode("utf-8", errors="replace"), path)


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def list_files(mode: str) -> list[str]:
    if mode == "staged":
        out = _git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
    else:
        out = _git("ls-files", "--cached", "--others", "--exclude-standard", "-z")
    return [p for p in out.decode("utf-8", errors="replace").split("\0") if p]


def read_file(path: str, mode: str) -> bytes:
    if mode == "staged":
        return _git("show", f":{path}")  # exatamente o conteúdo que irá para o commit
    with open(path, "rb") as handle:
        return handle.read()


def check(paths: list[str], mode: str) -> list[Finding]:
    findings: list[Finding] = []
    for path in paths:
        pattern = is_forbidden_filename(path)
        if pattern:
            findings.append(Finding(path, 0, f"arquivo sensível não deve ser versionado ({pattern})", "—"))
            continue
        try:
            findings.extend(scan_bytes(read_file(path, mode), path))
        except (OSError, subprocess.CalledProcessError):
            continue
    return findings


def main(argv: list[str]) -> int:
    args = argv[1:] or ["--staged"]
    try:
        if args[0] in ("--staged", "--all"):
            mode = args[0][2:]
            paths = list_files(mode)
        else:
            mode, paths = "files", args
    except (OSError, subprocess.CalledProcessError):
        print("Não foi possível consultar o Git (este diretório é um repositório? rode `git init`).", file=sys.stderr)
        return 2
    findings = check(paths, mode)
    if not findings:
        print(f"OK: nenhum segredo nem arquivo sensível em {len(paths)} arquivo(s) verificado(s).")
        return 0
    print("COMMIT BLOQUEADO: possível exposição de informação sensível (valores mascarados):", file=sys.stderr)
    for f in findings:
        where = f"{f.path}:{f.line}" if f.line else f.path
        print(f"  - {where}  [{f.rule}]  {f.masked}", file=sys.stderr)
    print("\nRemova o segredo do arquivo (use variável de ambiente), tire o arquivo do commit com\n"
          "`git restore --staged <arquivo>` e, se o valor era real, REVOGUE/ROTACIONE a credencial.\n"
          "Se for um falso positivo, acrescente `secret-scan: allow` na linha.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
