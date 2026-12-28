"""Testes das regras de negócio (sem servidor web). Executam com pytest OU unittest:

    python -m unittest discover -s tests -p "test_services.py" -v
"""
import os
import sqlite3
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from unittest import mock

from app import database as db
from app import services
from app.errors import ConflictError, NotFoundError

TODAY = date(2026, 10, 15)


def new_account(**overrides):
    data = {
        "name": "Internet", "amount_cents": 10990, "category": "Serviços",
        "due_date": date(2026, 10, 20), "recurrence": "monthly", "notes": None,
    }
    data.update(overrides)
    return data


class DateRuleTests(unittest.TestCase):
    def test_mensal_atravessa_fim_de_mes(self):
        self.assertEqual(services.next_due_date(date(2026, 1, 31), "monthly"), date(2026, 2, 28))
        self.assertEqual(services.next_due_date(date(2026, 4, 30), "monthly"), date(2026, 5, 30))
        self.assertEqual(services.next_due_date(date(2026, 12, 31), "monthly"), date(2027, 1, 31))

    def test_mensal_ano_bissexto(self):
        self.assertEqual(services.next_due_date(date(2024, 1, 31), "monthly"), date(2024, 2, 29))
        self.assertEqual(services.next_due_date(date(2023, 1, 31), "monthly"), date(2023, 2, 28))

    def test_dia_ancora_evita_deriva(self):
        # 31/jan -> 28/fev; a próxima deve voltar para 31/mar (usa o dia-âncora 31)
        fev = services.next_due_date(date(2026, 1, 31), "monthly", 31)
        mar = services.next_due_date(fev, "monthly", 31)
        self.assertEqual((fev, mar), (date(2026, 2, 28), date(2026, 3, 31)))

    def test_anual_29_de_fevereiro(self):
        self.assertEqual(services.next_due_date(date(2024, 2, 29), "yearly"), date(2025, 2, 28))
        self.assertEqual(services.next_due_date(date(2024, 2, 29), "yearly", 29), date(2025, 2, 28))
        self.assertEqual(services.next_due_date(date(2027, 2, 28), "yearly", 29), date(2028, 2, 29))

    def test_semanal(self):
        self.assertEqual(services.next_due_date(date(2026, 12, 28), "weekly"), date(2027, 1, 4))

    def test_conta_unica_nao_tem_proxima(self):
        with self.assertRaises(ValueError):
            services.next_due_date(date(2026, 1, 1), "once")

    def test_pula_ciclos_ja_vencidos(self):
        # mensal 10/06, hoje 15/10 -> 10/jul..10/out já passaram -> próxima 10/11
        self.assertEqual(
            services.next_future_due(date(2026, 6, 10), "monthly", 10, TODAY), date(2026, 11, 10))
        # semanal 01/10 -> 08/10 passou; 15/10 == hoje (não vencida)
        self.assertEqual(
            services.next_future_due(date(2026, 10, 1), "weekly", 1, TODAY), date(2026, 10, 15))

    def test_vencimento_hoje_gera_proximo_ciclo(self):
        self.assertEqual(
            services.next_future_due(TODAY, "monthly", 15, TODAY), date(2026, 11, 15))

    def test_status_calculado(self):
        self.assertEqual(services.effective_status("pending", "2026-10-14", TODAY), "overdue")
        self.assertEqual(services.effective_status("pending", "2026-10-15", TODAY), "pending")
        self.assertEqual(services.effective_status("paid", "2020-01-01", TODAY), "paid")

    def test_shift_month(self):
        self.assertEqual(services.shift_month("2026-01", -5), "2025-08")
        self.assertEqual(services.shift_month("2026-10", 3), "2027-01")


class MoneyTests(unittest.TestCase):
    def test_guarda_defensiva_de_centavos(self):
        for bad in (Decimal("0"), Decimal("-1.00"), Decimal("10000000.00")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                services.decimal_to_cents(bad)

    def test_centavos_sem_float(self):
        self.assertEqual(services.decimal_to_cents(Decimal("109.90")), 10990)
        self.assertEqual(services.decimal_to_cents(Decimal("0.10")) + services.decimal_to_cents(Decimal("0.20")), 30)
        self.assertEqual(services.format_cents_br(123456), "1234,56")
        self.assertEqual(services.cents_to_reais(10990), 109.9)


class DatabaseRuleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "t.db")
        db.init_db(self.path)
        self.conn = db.connect(self.path)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def make(self, **kw):
        return services.create_account(self.conn, new_account(**kw), 5000)

    def test_cria_conta_e_dia_ancora(self):
        row = self.make(due_date=date(2026, 1, 31))
        self.assertEqual(row["amount_cents"], 10990)
        self.assertEqual(row["recurrence_day"], 31)
        self.assertEqual(row["status"], "pending")
        self.assertEqual(len(row["id"]), 36)  # UUID

    def test_pagar_cria_proxima_e_preserva_original(self):
        row = self.make(due_date=date(2099, 1, 31))
        paid, nxt = services.pay_account(self.conn, row["id"], TODAY)
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(paid["paid_at"], "2026-10-15")
        self.assertEqual(nxt["due_date"], "2099-02-28")
        self.assertEqual(nxt["recurrence_day"], 31)
        self.assertEqual(nxt["origin_id"], row["id"])
        self.assertNotEqual(nxt["id"], row["id"])
        self.assertEqual(db.count_accounts(self.conn), 2)
        _, nxt2 = services.pay_account(self.conn, nxt["id"], TODAY)
        self.assertEqual(nxt2["due_date"], "2099-03-31")

    def test_pagar_conta_atrasada_gera_proxima_futura(self):
        row = self.make(due_date=date(2026, 6, 10))
        _, nxt = services.pay_account(self.conn, row["id"], TODAY)
        self.assertEqual(nxt["due_date"], "2026-11-10")
        self.assertEqual(services.effective_status(nxt["status"], nxt["due_date"], TODAY), "pending")

    def test_pagar_unica_nao_gera_proxima(self):
        row = self.make(recurrence="once")
        _, nxt = services.pay_account(self.conn, row["id"], TODAY)
        self.assertIsNone(nxt)
        self.assertEqual(db.count_accounts(self.conn), 1)

    def test_pagar_duas_vezes_nao_duplica(self):
        row = self.make()
        services.pay_account(self.conn, row["id"], TODAY)
        with self.assertRaises(ConflictError):
            services.pay_account(self.conn, row["id"], TODAY)
        self.assertEqual(db.count_accounts(self.conn), 2)

    def test_indice_unico_impede_duas_proximas(self):
        row = self.make()
        services.pay_account(self.conn, row["id"], TODAY)
        with self.assertRaises(sqlite3.IntegrityError):
            db.insert_account(self.conn, {
                "id": "x1", "name": "dup", "amount_cents": 100, "category": "Outros",
                "due_date": "2026-12-01", "recurrence": "once", "status": "pending",
                "origin_id": row["id"], "created_at": "t", "updated_at": "t"})

    def test_transacao_tudo_ou_nada(self):
        row = self.make()
        with mock.patch.object(db, "insert_account", side_effect=sqlite3.OperationalError("falha")):
            with self.assertRaises(sqlite3.OperationalError):
                services.pay_account(self.conn, row["id"], TODAY)
        again = db.fetch_account(self.conn, row["id"])
        self.assertEqual(again["status"], "pending")  # pagamento desfeito
        self.assertIsNone(again["paid_at"])
        self.assertEqual(db.count_accounts(self.conn), 1)

    def test_inexistente(self):
        with self.assertRaises(NotFoundError):
            services.get_account(self.conn, "nao-existe")
        with self.assertRaises(NotFoundError):
            services.delete_account(self.conn, "nao-existe")
        with self.assertRaises(NotFoundError):
            services.pay_account(self.conn, "nao-existe", TODAY)

    def test_editar_preserva_dia_ancora(self):
        row = self.make(due_date=date(2026, 1, 31))
        _, nxt = services.pay_account(self.conn, row["id"], TODAY)  # próxima 2026-11-30? (hoje 15/10)
        self.assertEqual(nxt["recurrence_day"], 31)
        edited = services.update_account(self.conn, nxt["id"], new_account(
            name="Internet 2", due_date=date.fromisoformat(nxt["due_date"])))
        self.assertEqual(edited["recurrence_day"], 31)
        self.assertEqual(edited["name"], "Internet 2")

    def test_limite_de_contas(self):
        services.create_account(self.conn, new_account(), 1)
        with self.assertRaises(Exception) as ctx:
            services.create_account(self.conn, new_account(), 1)
        self.assertEqual(ctx.exception.status_code, 409)

    def test_conexao_restrita_nega_ddl_attach_e_pragma(self):
        for sql in ("DROP TABLE contas", "CREATE TABLE x (a)", "ALTER TABLE contas ADD COLUMN z TEXT",
                    "ATTACH DATABASE ':memory:' AS outro", "PRAGMA journal_mode = DELETE",
                    "CREATE TRIGGER t AFTER INSERT ON contas BEGIN SELECT 1; END"):
            with self.subTest(sql=sql), self.assertRaises(sqlite3.DatabaseError):
                self.conn.execute(sql)
        self.assertEqual(db.count_accounts(self.conn), 0)  # tabela segue intacta e utilizável
        self.make()
        self.assertEqual(db.count_accounts(self.conn), 1)

    def test_constraints_do_banco(self):
        base = {"id": "a", "name": "n", "amount_cents": 100, "category": "Outros", "due_date": "2026-01-01",
                "recurrence": "once", "status": "pending", "created_at": "t", "updated_at": "t"}
        for bad in ({"amount_cents": 0}, {"amount_cents": -5}, {"category": "Hackers"},
                    {"recurrence": "daily"}, {"status": "overdue"}, {"due_date": "01/01/2026"},
                    {"status": "paid"}):  # paga sem paid_at
            with self.subTest(bad=bad), self.assertRaises(sqlite3.IntegrityError):
                db.insert_account(self.conn, {**base, **bad})

    def test_dashboard(self):
        a = self.make(name="A", amount_cents=100000, category="Moradia", due_date=date(2026, 10, 5), recurrence="once")
        self.make(name="B", amount_cents=50050, category="Serviços", due_date=date(2026, 10, 20), recurrence="once")
        c = self.make(name="C", amount_cents=20000, category="Serviços", due_date=date(2026, 10, 25), recurrence="once")
        self.make(name="D", amount_cents=9950, category="Outros", due_date=date(2026, 9, 30), recurrence="once")
        services.pay_account(self.conn, c["id"], TODAY)
        s = services.build_summary(self.conn, "2026-10", TODAY)
        self.assertEqual(s["totals"], {"total": 1700.5, "open": 1500.5, "overdue": 1000.0, "paid": 200.0})
        self.assertEqual(s["counts"], {"total": 3, "pending": 1, "overdue": 1, "paid": 1, "open": 2})
        self.assertEqual(s["metrics"], {"average_amount": 566.83, "paid_rate": 33.3, "recurring_count": 0})
        self.assertEqual([(x["category"], x["count"], x["percent"]) for x in s["categories"]],
                         [("Moradia", 1, 58.8), ("Serviços", 2, 41.2)])
        self.assertEqual([m["month"] for m in s["monthly"]],
                         ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10"])
        self.assertEqual([m["total"] for m in s["monthly"]], [0, 0, 0, 0, 99.5, 1700.5])
        self.assertEqual([u["name"] for u in s["upcoming"]], ["D", "A", "B"])
        self.assertEqual(s["global_counts"], {"total": 4, "pending": 1, "overdue": 2, "paid": 1, "open": 3, "due_soon": 0})
        self.assertIn("2026-09", s["months"])
        self.assertEqual(a["id"] is not None, True)

    def test_filtros_busca_e_injecao(self):
        self.make(name="Energia elétrica", category="Serviços", notes="Conta de luz", due_date=date(2026, 10, 1))
        self.make(name="Aluguel", category="Moradia", due_date=date(2026, 11, 1))
        evil = "Robert'); DROP TABLE contas;--"
        self.make(name=evil, category="Outros", due_date=date(2026, 12, 1))

        def run(**kw):
            args = dict(month=None, status=None, category=None, q=None, today=TODAY, limit=100, offset=0)
            args.update(kw)
            return services.list_accounts(self.conn, **args)[0]

        self.assertEqual([x["name"] for x in run(q="ENERGIA ELETRICA")], ["Energia elétrica"])  # sem acento/caixa
        self.assertEqual([x["name"] for x in run(q="luz")], ["Energia elétrica"])               # observação
        self.assertEqual([x["category"] for x in run(category="Moradia")], ["Moradia"])
        self.assertEqual([x["name"] for x in run(status="overdue")], ["Energia elétrica"])
        self.assertEqual(len(run(status="pending")), 2)
        self.assertEqual(len(run(month="2026-11")), 1)
        self.assertEqual(run(q="' OR 1=1 --"), [])      # injeção em consulta não retorna nada extra
        self.assertEqual(run(q="%"), [])                  # '%' é literal, não curinga
        self.assertEqual(run(q="_"), [])
        self.assertEqual([x["name"] for x in run(q="drop table")], [evil])  # texto guardado como texto
        self.assertEqual(db.count_accounts(self.conn), 3)  # tabela intacta

    def test_csv(self):
        self.make(name="=HYPERLINK(\"http://x\")", amount_cents=123456, notes="a;b\nc", due_date=date(2026, 10, 5))
        raw = services.build_csv(self.conn, None, TODAY)
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        text = raw.decode("utf-8-sig")
        lines = text.split("\r\n")
        self.assertEqual(lines[0], "Nome;Categoria;Valor (R$);Vencimento;Recorrência;Status;Pago em;Observação")
        self.assertIn("'=HYPERLINK", lines[1])           # sem fórmula executável
        self.assertIn(";1234,56;05/10/2026;Mensal;Vencida;;", lines[1])
        self.assertEqual(services.build_csv(self.conn, "2030-01", TODAY).decode("utf-8-sig").count("\r\n"), 1)

    def test_backup_ida_e_volta(self):
        a = self.make(name="A", due_date=date(2026, 1, 31))
        services.pay_account(self.conn, a["id"], TODAY)
        data = services.export_backup(self.conn, TODAY)
        self.assertEqual(data["app"], "ContaCerta")
        self.assertEqual(len(data["accounts"]), 2)
        items = []
        for acc in data["accounts"]:
            item = dict(acc)
            item["amount"] = Decimal(str(acc["amount"]))
            item["due_date"] = date.fromisoformat(acc["due_date"])
            item["paid_at"] = date.fromisoformat(acc["paid_at"]) if acc["paid_at"] else None
            items.append(item)
        self.make(name="Será apagada")
        self.assertEqual(services.import_backup(self.conn, items, 5000), 2)
        self.assertEqual(db.count_accounts(self.conn), 2)
        again = services.export_backup(self.conn, TODAY)["accounts"]
        self.assertEqual({x["id"] for x in again}, {x["id"] for x in data["accounts"]})
        self.assertIn(31, {x["recurrence_day"] for x in again})


if __name__ == "__main__":
    unittest.main()
