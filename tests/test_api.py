"""Testes de integração da API (FastAPI + SQLite temporário). Executar com: pytest"""
import pytest

from tests.conftest import FIXED_TODAY, build_client, conta


def criar(client, **overrides):
    resp = client.post("/api/contas", json=conta(**overrides))
    assert resp.status_code == 201, resp.text
    return resp.json()


# ------------------------------------------------------------------------ cadastro
def test_health(client):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_cadastrar_conta_valida(client):
    resp = client.post("/api/contas", json=conta())
    assert resp.status_code == 201
    body = resp.json()
    assert len(body["id"]) == 36
    assert body["amount"] == 109.9
    assert body["status"] == "pending"
    assert body["effective_status"] == "pending"
    assert body["recurrence_day"] == 10
    assert body["paid_at"] is None
    assert client.get(f"/api/contas/{body['id']}").json()["name"] == "Internet residencial"


@pytest.mark.parametrize("amount", [0, -1, -0.01, 10.999, "abc", None, True, 10_000_000])
def test_rejeita_valor_invalido(client, amount):
    resp = client.post("/api/contas", json=conta(amount=amount))
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize("campo,valor", [
    ("category", "Hackers"), ("recurrence", "daily"), ("due_date", "2026-02-30"),
    ("due_date", "31/12/2026"), ("due_date", "1999-12-31"), ("name", ""), ("name", "   "),
    ("name", "a" * 121), ("name", "linha1\nlinha2"), ("notes", "x" * 501),
])
def test_rejeita_campos_invalidos(client, campo, valor):
    resp = client.post("/api/contas", json=conta(**{campo: valor}))
    assert resp.status_code == 422


def test_rejeita_campos_extras_e_status_forjado(client):
    resp = client.post("/api/contas", json={**conta(), "status": "paid", "paid_at": "2026-01-01"})
    assert resp.status_code == 422
    resp = client.post("/api/contas", json={**conta(), "id": "meu-id"})
    assert resp.status_code == 422


def test_erro_de_validacao_nao_ecoa_entrada(client):
    segredo = "SEGREDO-123"
    resp = client.post("/api/contas", json=conta(category=segredo))
    assert resp.status_code == 422
    assert segredo not in resp.text


def test_corpo_nao_json_e_nao_objeto(client):
    assert client.post("/api/contas", content="isto não é json",
                       headers={"Content-Type": "application/json"}).status_code == 422
    assert client.post("/api/contas", json=[1, 2, 3]).status_code == 422


def test_inexistente_retorna_404(client):
    inexistente = "00000000-0000-4000-8000-000000000000"
    for method, path in [("get", f"/api/contas/{inexistente}"), ("put", f"/api/contas/{inexistente}"),
                         ("delete", f"/api/contas/{inexistente}"), ("post", f"/api/contas/{inexistente}/pagar")]:
        kwargs = {"json": conta()} if method == "put" else {}
        resp = getattr(client, method)(path, **kwargs)
        assert resp.status_code == 404, (method, resp.text)
        assert resp.json()["error"]["code"] == "not_found"


def test_id_com_formato_invalido_retorna_422(client):
    assert client.get("/api/contas/id%20com%20espaco").status_code == 422
    assert client.get("/api/contas/" + "a" * 65).status_code == 422


def test_editar_e_excluir(client):
    c = criar(client)
    resp = client.put(f"/api/contas/{c['id']}", json=conta(name="Internet 500 MB", amount=129.9))
    assert resp.status_code == 200
    assert resp.json()["name"] == "Internet 500 MB"
    assert resp.json()["amount"] == 129.9
    assert client.delete(f"/api/contas/{c['id']}").json() == {"id": c["id"], "deleted": True}
    assert client.get(f"/api/contas/{c['id']}").status_code == 404


# ----------------------------------------------------------------------- pagamento
def test_marcar_como_paga(client):
    c = criar(client, recurrence="once", due_date="2026-10-20")
    resp = client.post(f"/api/contas/{c['id']}/pagar")
    assert resp.status_code == 200
    body = resp.json()
    assert body["paid"]["status"] == "paid"
    assert body["paid"]["effective_status"] == "paid"
    assert body["paid"]["paid_at"] == FIXED_TODAY.isoformat()
    assert body["next"] is None
    assert client.get(f"/api/contas/{c['id']}").json()["status"] == "paid"  # registro original mantido


def test_pagar_mensal_gera_proxima_ocorrencia(client):
    c = criar(client, due_date="2099-01-31", notes="obs", category="Assinaturas")
    body = client.post(f"/api/contas/{c['id']}/pagar").json()
    nxt = body["next"]
    assert nxt["id"] != c["id"]
    assert nxt["due_date"] == "2099-02-28"          # fim de mês
    assert nxt["recurrence_day"] == 31               # dia original preservado
    assert (nxt["name"], nxt["amount"], nxt["category"], nxt["recurrence"], nxt["notes"]) == (
        c["name"], c["amount"], "Assinaturas", "monthly", "obs")
    assert nxt["status"] == "pending"
    seguinte = client.post(f"/api/contas/{nxt['id']}/pagar").json()["next"]
    assert seguinte["due_date"] == "2099-03-31"      # volta ao dia 31
    assert client.get("/api/contas").json()["total"] == 3  # contas pagas antigas não são apagadas


def test_proxima_data_em_ano_bissexto(client):
    c = criar(client, due_date="2096-01-31")  # 2096 é bissexto
    assert client.post(f"/api/contas/{c['id']}/pagar").json()["next"]["due_date"] == "2096-02-29"
    anual = criar(client, due_date="2096-02-29", recurrence="yearly")
    assert client.post(f"/api/contas/{anual['id']}/pagar").json()["next"]["due_date"] == "2097-02-28"


def test_pagar_conta_atrasada_pula_ciclos_vencidos(client):
    c = criar(client, due_date="2026-06-10")  # vencida em relação a 2026-10-15
    assert c["effective_status"] == "overdue"
    nxt = client.post(f"/api/contas/{c['id']}/pagar").json()["next"]
    assert nxt["due_date"] == "2026-11-10"
    assert nxt["effective_status"] == "pending"


def test_pagar_duas_vezes_nao_duplica(client):
    c = criar(client)
    assert client.post(f"/api/contas/{c['id']}/pagar").status_code == 200
    again = client.post(f"/api/contas/{c['id']}/pagar")
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "conflict"
    assert client.get("/api/contas").json()["total"] == 2


# ------------------------------------------------------------------- dashboard
def test_dashboard_totais_e_status(client):
    def nova(name, amount, due, category):
        return criar(client, name=name, amount=amount, due_date=due, category=category, recurrence="once")

    nova("Conta A", 1000.00, "2026-10-05", "Moradia")
    nova("Conta B", 500.50, "2026-10-20", "Serviços")
    c = nova("Conta C", 200.00, "2026-10-25", "Serviços")
    nova("Conta D", 99.50, "2026-09-30", "Outros")
    client.post(f"/api/contas/{c['id']}/pagar")

    body = client.get("/api/dashboard/resumo", params={"mes": "2026-10"}).json()
    assert body["totals"] == {"total": 1700.5, "open": 1500.5, "overdue": 1000.0, "paid": 200.0}
    assert body["counts"] == {"total": 3, "pending": 1, "overdue": 1, "paid": 1, "open": 2}
    assert body["metrics"]["average_amount"] == pytest.approx(566.83)
    assert body["metrics"]["paid_rate"] == pytest.approx(33.3)
    assert [(x["category"], x["count"], x["percent"]) for x in body["categories"]] == [
        ("Moradia", 1, 58.8), ("Serviços", 2, 41.2)]
    assert [m["month"] for m in body["monthly"]][-1] == "2026-10"
    assert [m["total"] for m in body["monthly"]][-2:] == [99.5, 1700.5]
    assert [u["name"] for u in body["upcoming"]] == ["Conta D", "Conta A", "Conta B"]
    assert body["global_counts"]["overdue"] == 2


def test_dashboard_mes_padrao_e_invalido(client):
    assert client.get("/api/dashboard/resumo").json()["month"] == "2026-10"
    assert client.get("/api/dashboard/resumo", params={"mes": "2026-13"}).status_code == 422
    assert client.get("/api/dashboard/resumo", params={"mes": "' OR 1=1"}).status_code == 422


# ---------------------------------------------------------- filtros, busca e injeção
def test_filtrar_por_status_e_categoria(client):
    criar(client, name="Luz", category="Serviços", due_date="2026-10-01", recurrence="once")      # vencida
    criar(client, name="Aluguel", category="Moradia", due_date="2026-11-01", recurrence="once")   # a vencer
    pago = criar(client, name="Mercado", category="Alimentação", due_date="2026-11-05", recurrence="once")
    client.post(f"/api/contas/{pago['id']}/pagar")

    def nomes(**params):
        return [c["name"] for c in client.get("/api/contas", params=params).json()["items"]]

    assert nomes(status="overdue") == ["Luz"]
    assert nomes(status="pending") == ["Aluguel"]
    assert nomes(status="paid") == ["Mercado"]
    assert nomes(categoria="Moradia") == ["Aluguel"]
    assert nomes(q="luz", status="overdue") == ["Luz"]
    assert nomes(mes="2026-11") == ["Aluguel", "Mercado"]
    assert client.get("/api/contas", params={"status": "hacked"}).status_code == 422
    assert client.get("/api/contas", params={"categoria": "Hackers"}).status_code == 422
    assert client.get("/api/contas", params={"limit": 0}).status_code == 422
    assert client.get("/api/contas", params={"limit": 100000}).status_code == 422


def test_ordenacao_vencidas_primeiro(client):
    criar(client, name="Futura", due_date="2026-12-01", recurrence="once")
    criar(client, name="Atrasada", due_date="2026-10-01", recurrence="once")
    nomes = [c["name"] for c in client.get("/api/contas").json()["items"]]
    assert nomes == ["Atrasada", "Futura"]


def test_sql_injection_nao_afeta_o_banco(client):
    malicioso = "Robert'); DROP TABLE contas;--"
    c = criar(client, name=malicioso)
    assert client.get(f"/api/contas/{c['id']}").json()["name"] == malicioso   # guardado como texto
    for q in ["' OR 1=1 --", "%", "_", "\\", "'; DELETE FROM contas; --"]:
        resp = client.get("/api/contas", params={"q": q})
        assert resp.status_code == 200
        assert resp.json()["total"] == 0
    assert client.get("/api/contas").json()["total"] == 1                       # tabela intacta
    assert client.get("/api/contas", params={"q": "drop table"}).json()["total"] == 1


# ------------------------------------------------------------------------- CSV
def test_exportar_csv(client):
    criar(client, name="Aluguel", amount=1250, category="Moradia", due_date="2026-10-05",
          recurrence="monthly", notes="Apartamento")
    criar(client, name="=SOMA(A1:A2)", amount=10, due_date="2026-11-05", recurrence="once", notes=None)
    resp = client.get("/api/relatorios/csv", params={"mes": "2026-10"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in resp.headers["content-disposition"]
    assert resp.content.startswith(b"\xef\xbb\xbf")                 # BOM para Excel
    linhas = resp.content.decode("utf-8-sig").split("\r\n")
    assert linhas[0] == "Nome;Categoria;Valor (R$);Vencimento;Recorrência;Status;Pago em;Observação"
    assert linhas[1] == "Aluguel;Moradia;1250,00;05/10/2026;Mensal;Vencida;;Apartamento"
    assert len([l for l in linhas if l]) == 2                        # só o mês pedido
    todos = client.get("/api/relatorios/csv").content.decode("utf-8-sig")
    assert "'=SOMA(A1:A2)" in todos                                  # fórmula neutralizada


# ----------------------------------------------------------------------- backup
def test_backup_exportar_e_importar(client):
    a = criar(client, name="A", due_date="2099-01-31")
    client.post(f"/api/contas/{a['id']}/pagar")
    backup = client.get("/api/backup")
    assert backup.status_code == 200
    assert "attachment" in backup.headers["content-disposition"]
    dados = backup.json()
    assert dados["app"] == "ContaCerta" and len(dados["accounts"]) == 2

    criar(client, name="Será substituída")
    resp = client.post("/api/backup", json={**dados, "confirm_replace": True})
    assert resp.status_code == 200 and resp.json() == {"imported": 2}
    nomes = {c["name"] for c in client.get("/api/contas").json()["items"]}
    assert nomes == {"A"}
    assert {c["recurrence_day"] for c in client.get("/api/contas").json()["items"]} == {31}


def test_backup_exige_confirmacao(client):
    criar(client)
    resp = client.post("/api/backup", json={"app": "ContaCerta", "version": 1, "accounts": []})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "confirmation_required"
    assert client.get("/api/contas").json()["total"] == 1


@pytest.mark.parametrize("mutacao", [
    {"app": "Outro"}, {"version": 2}, {"accounts": "texto"}, {"extra": 1},
    {"accounts": [{"name": "x"}]},
    {"accounts": [{"name": "x", "amount": 0, "category": "Outros", "due_date": "2026-01-01"}]},
    {"accounts": [{"name": "x", "amount": 1, "category": "Hackers", "due_date": "2026-01-01"}]},
    {"accounts": [{"name": "x", "amount": 1, "category": "Outros", "due_date": "2026-01-01", "status": "paid"}]},
    {"accounts": [{"id": "../../etc", "name": "x", "amount": 1, "category": "Outros", "due_date": "2026-01-01"}]},
    {"accounts": [{"id": "dup", "name": "x", "amount": 1, "category": "Outros", "due_date": "2026-01-01"},
                  {"id": "dup", "name": "y", "amount": 1, "category": "Outros", "due_date": "2026-01-02"}]},
])
def test_backup_invalido_nao_altera_dados(client, mutacao):
    criar(client)
    corpo = {"app": "ContaCerta", "version": 1, "accounts": [], "confirm_replace": True, **mutacao}
    assert client.post("/api/backup", json=corpo).status_code == 422
    assert client.get("/api/contas").json()["total"] == 1  # nada foi substituído


# ------------------------------------------------------------------- segurança
def test_cabecalhos_de_seguranca(client):
    for path in ["/api/health", "/"]:
        resp = client.get(path)
        assert "default-src 'self'" in resp.headers["content-security-policy"]
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["x-frame-options"] == "DENY"
        assert resp.headers["referrer-policy"] == "no-referrer"
    assert client.get("/api/health").headers["cache-control"] == "no-store"


def test_interface_estatica_e_rota_api_inexistente(client):
    resp = client.get("/")
    assert resp.status_code == 200 and "ContaCerta" in resp.text
    nf = client.get("/api/nao-existe")
    assert nf.status_code == 404 and nf.json()["error"]["code"] == "not_found"


def test_host_invalido_e_bloqueado(client):
    assert client.get("/api/health", headers={"Host": "evil.example"}).status_code == 400


def test_origem_cruzada_e_bloqueada(client):
    resp = client.post("/api/contas", json=conta(), headers={"Origin": "https://evil.example"})
    assert resp.status_code == 403
    resp = client.post("/api/contas", json=conta(), headers={"Sec-Fetch-Site": "cross-site"})
    assert resp.status_code == 403
    assert client.get("/api/contas").json()["total"] == 0
    ok = client.post("/api/contas", json=conta(), headers={"Origin": "http://testserver"})
    assert ok.status_code == 201


def test_corpo_grande_demais_e_rejeitado(tmp_path):
    with build_client(tmp_path, max_body_bytes=1_000) as small:
        resp = small.post("/api/contas", json=conta(notes="x" * 400, name="n" * 100))
        assert resp.status_code == 201
        resp = small.post("/api/contas", content=b"{" + b" " * 5_000 + b"}",
                          headers={"Content-Type": "application/json"})
        assert resp.status_code == 413
        assert resp.json()["error"]["code"] == "payload_too_large"


def test_limite_de_requisicoes(tmp_path):
    with build_client(tmp_path, rate_read=5, rate_write=3, rate_heavy=2) as limited:
        assert [limited.get("/api/health").status_code for _ in range(5)] == [200] * 5
        resp = limited.get("/api/health")
        assert resp.status_code == 429
        assert resp.json()["error"]["code"] == "rate_limited"
        assert int(resp.headers["retry-after"]) >= 1
        assert [limited.post("/api/contas", json=conta()).status_code for _ in range(3)] == [201] * 3
        assert limited.post("/api/contas", json=conta()).status_code == 429
        assert limited.get("/api/relatorios/csv").status_code == 200
        assert limited.get("/api/relatorios/csv").status_code == 200
        assert limited.get("/api/relatorios/csv").status_code == 429  # operações pesadas têm limite próprio
        assert limited.get("/").status_code == 200                    # arquivos estáticos não são limitados


def test_limite_de_contas_cadastradas(tmp_path):
    with build_client(tmp_path, max_accounts=2) as small:
        criar(small)
        criar(small)
        resp = small.post("/api/contas", json=conta())
        assert resp.status_code == 409
        assert resp.json()["error"]["code"] == "limit_reached"


def test_docs_desativados_por_padrao(client):
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_csp_estrita_sem_inline(client):
    csp = client.get("/").headers["content-security-policy"]
    assert "script-src 'self';" in csp
    assert "style-src 'self';" in csp
    assert "'unsafe-inline'" not in csp and "'unsafe-eval'" not in csp
    assert "object-src 'none'" in csp and "frame-ancestors 'none'" in csp


def test_erro_inesperado_nao_vaza_detalhes(tmp_path, monkeypatch):
    from app import services

    def boom(*args, **kwargs):
        raise RuntimeError("segredo-interno-123")

    monkeypatch.setattr(services, "build_summary", boom)
    with build_client(tmp_path, raise_exceptions=False) as c:
        resp = c.get("/api/dashboard/resumo")
    assert resp.status_code == 500
    assert resp.json()["error"]["code"] == "internal_error"
    assert "segredo-interno-123" not in resp.text and "Traceback" not in resp.text


def test_erro_de_banco_nao_vaza_detalhes(tmp_path, monkeypatch):
    import sqlite3
    from app import services

    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("no such table: contas")

    monkeypatch.setattr(services, "build_summary", boom)
    with build_client(tmp_path, raise_exceptions=False) as c:
        resp = c.get("/api/dashboard/resumo")
    assert resp.status_code == 500
    assert resp.json()["error"]["code"] == "database_error"
    assert "no such table" not in resp.text
