"""Verificações estáticas de segurança (sem servidor e sem navegador).

Falham se alguém reintroduzir padrões perigosos: innerHTML, eval, estilos/scripts inline,
recursos externos, SQL montado por texto ou segredos no frontend.
Executar: python -m unittest discover -s tests -p "test_frontend_security.py" -v
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"
read = lambda p: p.read_text(encoding="utf-8")


class FrontendSecurityTests(unittest.TestCase):
    def test_js_nao_usa_apis_que_interpretam_html_ou_codigo(self):
        js = read(STATIC / "app.js")
        for pattern in (r"innerHTML", r"outerHTML", r"insertAdjacentHTML", r"document\.write",
                        r"\beval\s*\(", r"new\s+Function", r"setTimeout\s*\(\s*['\"`]",
                        r"createContextualFragment", r"DOMParser"):
            self.assertIsNone(re.search(pattern, js), f"padrão proibido no app.js: {pattern}")

    def test_js_nao_guarda_dados_no_navegador_nem_segredos(self):
        js = read(STATIC / "app.js")
        for pattern in (r"localStorage", r"sessionStorage", r"indexedDB", r"document\.cookie",
                        r"console\.(log|debug|info)", r"api[_-]?key", r"Bearer ", r"Authorization"):
            self.assertIsNone(re.search(pattern, js, re.I), f"padrão proibido no app.js: {pattern}")

    def test_html_sem_script_ou_estilo_inline_nem_eventos(self):
        html = read(STATIC / "index.html")
        for tag in re.findall(r"<script\b[^>]*>(.*?)</script>", html, re.S):
            self.assertEqual(tag.strip(), "", "script inline no HTML")
        self.assertIsNone(re.search(r"<script\b(?![^>]*\bsrc=)", html), "script sem src")
        self.assertIsNone(re.search(r"\sstyle\s*=", html), "atributo style inline")
        self.assertIsNone(re.search(r"<style\b", html), "bloco <style> inline")
        self.assertIsNone(re.search(r"\son[a-z]+\s*=", html, re.I), "manipulador de evento inline")
        self.assertIsNone(re.search(r"javascript:", html, re.I), "URL javascript:")

    def test_sem_recursos_externos(self):
        for name in ("index.html", "app.js", "styles.css"):
            text = read(STATIC / name)
            for url in re.findall(r"https?://[^\s\"')]+", text):
                self.assertTrue(url.startswith("http://www.w3.org/"), f"recurso externo em {name}: {url}")
        self.assertIsNone(re.search(r"@import", read(STATIC / "styles.css")))

    def test_csp_estrita(self):
        security = read(ROOT / "app" / "security.py")
        csp = security.split("CSP = (")[1].split(")\n")[0]
        for required in ("default-src 'self'", "script-src 'self'", "style-src 'self'", "object-src 'none'",
                         "frame-ancestors 'none'", "base-uri 'self'", "form-action 'self'"):
            self.assertIn(required, csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertNotIn("unsafe-eval", csp)

    def test_sql_nunca_e_montado_com_dados_do_usuario(self):
        for name in ("database.py", "services.py", "main.py"):
            code = read(ROOT / "app" / name)
            for match in re.finditer(r"execute(?:script|many)?\(\s*(f?)(['\"]{1,3})", code):
                if match.group(1) == "f":
                    snippet = code[match.start():match.start() + 120]
                    self.assertIn("SCHEMA_VERSION", snippet, f"f-string em execute() de {name}: {snippet}")
            self.assertIsNone(re.search(r"execute\([^)]*(\.format\(|\s%\s)", code), f"formatação em execute() de {name}")
        self.assertNotIn("execute(", read(ROOT / "app" / "services.py"))  # regras não falam SQL
        self.assertNotIn("sqlite3.connect", read(ROOT / "app" / "main.py"))

    def test_gitignore_cobre_dados_locais(self):
        text = read(ROOT / ".gitignore")
        for entry in (".venv/", "__pycache__/", "data/", "*.db", "*.db-wal", ".env"):
            self.assertIn(entry, text)

    def test_nenhum_segredo_no_codigo(self):
        for path in list((ROOT / "app").rglob("*.py")) + list(STATIC.glob("*")):
            text = read(path)
            self.assertIsNone(re.search(r"(sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|BEGIN (RSA )?PRIVATE KEY)", text), str(path))


if __name__ == "__main__":
    unittest.main()
