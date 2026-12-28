#!/usr/bin/env python3
"""Instala o hook de pre-commit que roda scripts/check_secrets.py antes de cada commit.

Uso (na raiz do projeto, depois de `git init`):   python scripts/install_git_hooks.py
Não sobrescreve um hook que você já tenha criado por conta própria.
"""
import os
import stat
import subprocess
import sys

MARK = "# ContaCerta: verificação de segredos (scripts/install_git_hooks.py)"
HOOK = f"""#!/bin/sh
{MARK}
PY=$(command -v python3 || command -v python || command -v py)
if [ -z "$PY" ]; then
  echo "Python não encontrado: a verificação de segredos NÃO rodou. Commit bloqueado." >&2
  exit 1
fi
exec "$PY" scripts/check_secrets.py --staged
"""


def main() -> int:
    try:
        git_dir = subprocess.run(["git", "rev-parse", "--git-dir"], check=True, capture_output=True, text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        print("Este diretório não é um repositório Git. Rode `git init` primeiro.", file=sys.stderr)
        return 1
    hook_path = os.path.join(git_dir, "hooks", "pre-commit")
    if os.path.exists(hook_path):
        with open(hook_path, encoding="utf-8", errors="replace") as handle:
            if MARK not in handle.read():
                print(f"Já existe um hook em {hook_path} que não é deste projeto. Nada foi alterado.", file=sys.stderr)
                return 1
    os.makedirs(os.path.dirname(hook_path), exist_ok=True)
    with open(hook_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(HOOK)
    os.chmod(hook_path, os.stat(hook_path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"Hook instalado em {hook_path}. A cada `git commit`, os arquivos preparados serão verificados.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
