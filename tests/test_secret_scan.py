"""Testes do verificador de segredos (scripts/check_secrets.py). Sem rede e sem dependências.

Os "segredos" de teste são montados em tempo de execução com pedaços de texto, para que este arquivo
não contenha nenhum valor que pareça uma credencial real.
Executar: python -m unittest discover -s tests -p "test_secret_scan.py" -v
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("check_secrets", ROOT / "scripts" / "check_secrets.py")
cs = importlib.util.module_from_spec(spec)
sys.modules["check_secrets"] = cs  # necessário para @dataclass com anotações adiadas
spec.loader.exec_module(cs)

FAKE = {
    "aws": "AKIA" + "ABCDEFGHIJKLMNOP",
    "github": "ghp_" + "aB3dE5gH7jK9mN1pQ3sT5vX7zA9cD1fG3hJ5",
    "key": "-----BEGIN " + "RSA PRIVATE KEY-----",
    "google": "AIza" + "Sy" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q",
    "url": "postgres://" + "usuario:" + "S3nhaR3al9" + "@db.interno:5432/x",
}
ASSIGNED = "x9Kq2mZp4Lw8"


class FilenameRules(unittest.TestCase):
    def test_nomes_proibidos(self):
        for path in (".env", ".env.local", "a/b/.env.production", "chave.pem", "x.key", "secret.key", "data/contacerta.db",
                     "a.sqlite3", "x.db-wal", "app.log", "outbox.log", "id_rsa", "credentials.json", "dump.bak",
                     "contacerta-backup-2026-01-01.json", "contacerta-contas-todas.csv", ".npmrc"):
            with self.subTest(path=path):
                self.assertIsNotNone(cs.is_forbidden_filename(path))

    def test_nomes_permitidos(self):
        for path in (".env.example", "app/main.py", "README.md", "requirements.txt", "tests/test_api.py",
                     "app/static/index.html", ".gitignore", ".gitleaks.toml", "scripts/check_secrets.py"):
            with self.subTest(path=path):
                self.assertIsNone(cs.is_forbidden_filename(path))


class ContentRules(unittest.TestCase):
    def rules(self, text):
        return {f.rule for f in cs.scan_text(text, "x.txt")}

    def test_detecta_segredos_conhecidos(self):
        self.assertIn("AWS access key", self.rules(f"id = {FAKE['aws']}"))
        self.assertIn("token do GitHub", self.rules(f"t: {FAKE['github']}"))
        self.assertIn("chave privada", self.rules(FAKE["key"]))
        self.assertIn("chave de API do Google", self.rules(f"k={FAKE['google']}"))
        self.assertIn("URL com usuário e senha", self.rules(f"DATABASE_URL={FAKE['url']}"))

    def test_detecta_atribuicoes_de_senha_e_token(self):
        for line in (f'password = "{ASSIGNED}"', f"SENHA: '{ASSIGNED}'", f'api_key = "{ASSIGNED}"', f'"token": "{ASSIGNED}"'):
            with self.subTest(line=line):
                self.assertTrue(cs.scan_text(line), line)

    def test_nao_acusa_placeholders_nem_leitura_de_ambiente(self):
        for line in ('password = "troque-por-uma-senha"', 'token = "<seu-token-aqui>"', 'api_key = "seu_valor_aqui_123"',
                     'secret = os.environ.get("X")', 'password = "xxxxxxxxxxxx"', "senha = ''", 'token = "exemplo-de-token"',
                     'smtp_password = "${SMTP_PASSWORD}"'):
            with self.subTest(line=line):
                self.assertEqual(cs.scan_text(line), [], line)

    def test_marcador_de_liberacao(self):
        self.assertEqual(cs.scan_text(f'password = "{ASSIGNED}"  # secret-scan: allow'), [])

    def test_saida_nunca_traz_o_valor_completo(self):
        for finding in cs.scan_text(f"k={FAKE['github']}\npassword = \"{ASSIGNED}\""):
            text = f"{finding.path}:{finding.line} {finding.rule} {finding.masked}"
            self.assertNotIn(FAKE["github"], text)
            self.assertNotIn(ASSIGNED, text)
            self.assertIn("…", finding.masked)

    def test_binario_e_arquivo_grande_sao_ignorados(self):
        self.assertEqual(cs.scan_bytes(b"\x00\x01" + FAKE["aws"].encode(), "a.bin"), [])
        self.assertEqual(cs.scan_bytes(b"a" * (cs.MAX_BYTES + 1), "grande.txt"), [])


class ProjectIsClean(unittest.TestCase):
    def test_arquivos_do_projeto_nao_tem_segredos(self):
        skip = {".git", ".venv", "venv", "__pycache__", "node_modules", ".pytest_cache", "data"}
        paths = []
        for root, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in skip]
            paths += [os.path.relpath(os.path.join(root, f), ROOT) for f in files]
        old = os.getcwd()
        os.chdir(ROOT)
        try:
            findings = cs.check(paths, "files")
        finally:
            os.chdir(old)
        self.assertEqual(findings, [], [(f.path, f.line, f.rule) for f in findings])

    def test_gitignore_e_env_example(self):
        text = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for entry in (".env", ".env.*", "!.env.example", "*.db", "data/", ".venv/", "__pycache__/", "*.pem", "*.key",
                      "secret.key", "*.log", "*.bak", ".vscode/", "contacerta-backup-*.json"):
            self.assertIn(entry, text)
        example = (ROOT / ".env.example").read_text(encoding="utf-8")
        for line in example.splitlines():
            if "=" in line and not line.startswith("#"):
                name, _, value = line.partition("=")
                self.assertTrue(name.startswith("CONTACERTA_"), name)
                self.assertFalse(any(w in name for w in ("PASSWORD", "TOKEN", "SECRET", "KEY")), f"{name} parece segredo")


@unittest.skipUnless(shutil.which("git"), "git não encontrado")
class GitIntegration(unittest.TestCase):
    def run_git(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)

    def test_staged_bloqueia_arquivo_sensivel_e_conteudo_com_segredo(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_git(tmp, "init", "-q")
            (Path(tmp) / "scripts").mkdir()
            shutil.copy(ROOT / "scripts" / "check_secrets.py", Path(tmp) / "scripts" / "check_secrets.py")
            script = ["python3", "scripts/check_secrets.py", "--staged"]

            (Path(tmp) / "ok.py").write_text("print('olá')\n", encoding="utf-8")
            self.run_git(tmp, "add", "ok.py")
            self.assertEqual(subprocess.run(script, cwd=tmp, capture_output=True, text=True).returncode, 0)

            (Path(tmp) / ".env").write_text("A=1\n", encoding="utf-8")
            self.run_git(tmp, "add", "-f", ".env")
            blocked = subprocess.run(script, cwd=tmp, capture_output=True, text=True)
            self.assertEqual(blocked.returncode, 1)
            self.assertIn(".env", blocked.stderr)
            self.run_git(tmp, "rm", "-q", "--cached", ".env")

            (Path(tmp) / "config.py").write_text(f'senha = "{ASSIGNED}"\n', encoding="utf-8")
            self.run_git(tmp, "add", "config.py")
            blocked = subprocess.run(script, cwd=tmp, capture_output=True, text=True)
            self.assertEqual(blocked.returncode, 1)
            self.assertNotIn(ASSIGNED, blocked.stdout + blocked.stderr)  # o valor não é exibido


if __name__ == "__main__":
    unittest.main()
