# Publicar no GitHub com segurança (ContaCerta — Versão 1)

A Versão 1 **não usa senhas, chaves de API nem tokens**: o código lê apenas variáveis de ambiente de configuração
(sem segredos). Mesmo assim, o projeto gera arquivos que **não podem** ir para o GitHub: o banco com suas contas,
backups e CSVs exportados, logs e o ambiente virtual. Estas proteções evitam que isso aconteça por acidente.

## 1. O que já está protegido
- `.gitignore`: ignora `.env*` (exceto `.env.example`), chaves e certificados, `data/` e todos os bancos (`*.db`, `*.sqlite*`),
  backups e CSVs exportados, logs, ambientes virtuais, caches, pastas de IDE e arquivos temporários.
- `.env.example`: só nomes de variáveis com valores fictícios, seguro para publicar.
- `scripts/check_secrets.py`: verificador sem rede e sem dependências, que **bloqueia o commit** se achar arquivo sensível
  ou padrão de credencial (chaves privadas, tokens do GitHub/AWS/Google/Slack, JWT, URL com senha, `senha = "valor"`).
  Ele nunca imprime o valor completo, só o início mascarado.
- `scripts/install_git_hooks.py`: instala o hook `pre-commit` que roda o verificador.

## 2. Configurar as variáveis de ambiente
Nenhuma é obrigatória. Se quiser alterar algo, defina no terminal antes de iniciar o app (o app **não** lê um arquivo `.env`
sozinho):

```powershell
$env:CONTACERTA_MAX_ACCOUNTS = "2000"      # PowerShell
python -m app
```
```bash
export CONTACERTA_MAX_ACCOUNTS=2000        # Linux/macOS
python -m app
```
Use `.env.example` como referência dos nomes. Se criar um `.env` para você, ele fica fora do Git.

## 3. Primeiro commit seguro (passo a passo)
Na pasta do projeto:

```bash
git init
python scripts/install_git_hooks.py          # ativa a verificação automática a cada commit
git status                                   # confira o que aparece (não deve haver .venv, data/, *.db, .env)
git add .
git diff --cached --name-only                # lista dos arquivos que irão no commit
python scripts/check_secrets.py --staged     # verificação manual (o hook faz o mesmo no commit)
git commit -m "Versão 1 do ContaCerta (sem login)"
```
Só depois, e por sua conta, crie o repositório no GitHub e rode `git remote add origin ...` e `git push`.

Antes de cada commit, vale rodar também `git diff --cached` e ler o que está indo.

## 4. Verificações disponíveis
| Comando | O que faz |
|---|---|
| `python scripts/check_secrets.py --staged` | verifica o que está preparado para o commit |
| `python scripts/check_secrets.py --all` | verifica todos os arquivos do projeto que podem ser versionados |
| `git ls-files --others --exclude-standard` | lista arquivos novos que o Git vai considerar |
| `git check-ignore -v caminho/arquivo` | mostra qual regra do `.gitignore` ignora um arquivo |
| `python -m unittest discover -s tests -p "test_secret_scan.py" -v` | testa o próprio verificador |
| `gitleaks detect --source . --config .gitleaks.toml` | opcional: scanner de segredos completo, se você instalar o Gitleaks |

Opcional: quem usa o framework *pre-commit* pode usar `.pre-commit-config.yaml` (inclui o Gitleaks).
O verificador do projeto não substitui um scanner completo como o Gitleaks; ele cobre os padrões mais comuns.

## 5. Se uma credencial vazar
1. **Revogue ou troque a credencial no serviço de origem imediatamente.** Apagar o arquivo ou o commit não basta:
   o valor já pode ter sido copiado.
2. Remova o segredo do código e use variável de ambiente.
3. Se o commit **ainda não foi enviado** (`git push`), desfaça-o com `git reset --soft HEAD~1`, corrija e commite de novo.
4. Se **já foi enviado**, considere a credencial comprometida; limpar o histórico (por exemplo com `git filter-repo`) é opcional
   e só reduz a exposição futura.
5. Se o banco `data/contacerta.db` ou um backup foi publicado, apague o repositório público ou torne-o privado e trate os
   dados financeiros como expostos.

## 6. Limites
- O verificador procura padrões conhecidos; um segredo em formato incomum pode passar. Revise o `git diff --cached`.
- Hooks locais podem ser ignorados com `git commit --no-verify`: não use isso.
- Este projeto não tem login: **não o publique em um servidor aberto à internet** (use só em `127.0.0.1`).
