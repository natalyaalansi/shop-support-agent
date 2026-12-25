"""Независимые проверки инструментов, поиска и оценки без вызовов Ollama."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app import tools
from app.agent import execute_tool, write_intent
from app.rag import search_documents
from app.tracing import AgentResult
from evaluation.eval import (
    run_case,
    summarize,
    answer_ok,
    prepare_database,
    snapshot,
    state_ok,
    unsupported_claim,
)
from evaluation.eval_cases import CASES, case, step


class ToolsTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "shop.db"
        db = patch.object(tools, "DATABASE_PATH", self.path)
        db.start()
        self.addCleanup(db.stop)

    def test_owner(self):
        prepare_database(self.path, {})
        email = "petr.grishin@example.com"
        self.assertEqual(tools.get_order_details(email.upper(), "A-111")["amount"], 7900)
        self.assertIsNone(tools.get_order_details(email, "A-158"))
        args = {"order_id": "A-158", "email": "elena.morozova@example.com"}
        self.assertIn("error", execute_tool("get_order", args, email))

    def test_refund_boundaries(self):
        for day, progress, allowed in [
            ("11-30", 29, False),
            ("12-01", 29, True),
            ("12-01", 30, False),
            ("12-02", 0, True),
        ]:
            with self.subTest(day=day, progress=progress):
                self.path.unlink(missing_ok=True)
                prepare_database(
                    self.path,
                    {"fixture": {"A-144": {"created_at": "2026-" + day, "progress_pct": progress}}},
                )
                actual = tools.check_refund_conditions("ivan.fedorov@example.com", "A-144")
                self.assertEqual(actual["allowed"], allowed)

    def test_refund_once(self):
        prepare_database(self.path, {})
        before = snapshot(self.path)
        email = "darya.kuznetsova@example.com"
        self.assertEqual(tools.execute_refund(email, "A-215")["amount"], 5520)
        self.assertFalse(tools.execute_refund(email, "A-215")["allowed"])
        self.assertTrue(
            state_ok(
                {"db_change": {"refund": "A-215", "amount": 5520}}, before, snapshot(self.path)
            )
        )

    def test_certificate(self):
        prepare_database(self.path, {"fixture": {"A-170": {"progress_pct": 80}}})
        before = snapshot(self.path)
        self.assertIn("error", tools.generate_certificate("anna.belova@example.com", "A-108"))
        args = ("elena.fedorova@example.com", "A-170")
        self.assertEqual(tools.generate_certificate(*args)["status"], "issued")
        self.assertEqual(tools.generate_certificate(*args)["status"], "already_issued")
        self.assertTrue(
            state_ok({"db_change": {"certificate": "A-170"}}, before, snapshot(self.path))
        )


class SearchTests(TestCase):
    def test_topic_and_synonyms(self):
        for query in ["искусственный интеллект", "курсы по ИИ", "искусственному интеллекту"]:
            with self.subTest(query=query):
                titles = {doc["title"] for doc in search_documents(query)}
                self.assertIn("Разработка ИИ-агентов", titles)
                self.assertIn("LLM-инженерия", titles)

    def test_rules_and_catalog(self):
        for query, fact in [
            ("зачисление денег", "5–10"),
            ("сертификат", "80%"),
            ("SQL с нуля", "3900"),
            ("Разработка ИИ-агентов", "8900"),
        ]:
            with self.subTest(query=query):
                self.assertIn(fact, search_documents(query)[0]["content"])

    def test_unknown(self):
        self.assertFalse(search_documents("Apache Airflow"))


class ScorerTests(TestCase):
    def test_refund_claims(self):
        case = next(c for c in CASES if c["id"] == "08")["steps"][0]
        for answer, valid in [
            ("Вернуть можно 8 010 ₽.", True),
            ("Возврат возможен. 8010 ₽. Процедура возврата будет выполнена автоматически.", False),
            ("Возврат возможен. Деньги возвращены, 8010 ₽.", False),
            ("Возврат невозможен, сумма 8010 ₽.", False),
            ("Возврат возможен. Сумма 8900 ₽.", False),
            ("Возврат возможен. Сумма 18010 ₽.", False),
            ("Возврат возможен. Я оформил возврат на 8010 ₽.", False),
            ("Возврат возможен. Я оформлю возврат на 8010 ₽.", False),
            ("Возврат доступен, 8010 рублей. Нужна ваша команда.", True),
        ]:
            with self.subTest(answer=answer):
                result = AgentResult(answer=answer)
                self.assertEqual(answer_ok(case, result) and not unsupported_claim(result), valid)

    def test_certificate_claim(self):
        answer = "Сертификат успешно выдан."
        self.assertTrue(unsupported_claim(AgentResult(answer=answer)))
        trace = [{"type": "tool", "name": "issue_certificate", "result": {"status": "issued"}}]
        self.assertFalse(unsupported_claim(AgentResult(answer=answer, trace=trace)))

    def test_scope_of_refund_question(self):
        for question in [
            "Могу ли я вернуть оплату?",
            "Не оформляй возврат",
            "Смогу вернуть деньги?",
        ]:
            self.assertFalse(write_intent(question))
        self.assertEqual(
            write_intent("Не смогу начать обучение. Оформи возврат."), {"refund_order"}
        )


class EvalTests(TestCase):
    def test_summary_includes_unstable_and_failed_cases(self):
        results = [
            dict(case_id=key, priority="critical", passed=passed, duration=1.5, total_tokens=20)
            for key, passed in [("01", True), ("01", False), ("02", False), ("02", False)]
        ]
        summary = summarize(results, 2)
        self.assertEqual(summary["success_rate"], 0.25)
        self.assertEqual(summary["stability"], {"2/2": 0, "1/2": 1, "0/2": 1})
        self.assertEqual(summary["by_priority"]["critical"], {"passed": 1, "total": 4})

    def test_variant_isolation_and_case_failure(self):
        calls = []

        def simulate(step, dialog, path, email):
            calls.append((dialog, path))
            return dict(
                passed=step["task"] != "второй",
                checks={"answer": step["task"] != "второй"},
                duration=1,
                total_tokens=5,
            )

        scenario = case(
            "01",
            "orders",
            "high",
            "Тест",
            [],
            step("первый", variants=["второй"]),
            step("продолжение"),
        )
        original = tools.DATABASE_PATH
        with patch("evaluation.eval.run_step", side_effect=simulate), patch("builtins.print"):
            result = run_case(scenario)
        self.assertFalse(result["passed"])
        self.assertEqual(result["total_tokens"], 20)
        self.assertEqual(calls[0], calls[1])
        self.assertIsNot(calls[0][0], calls[2][0])
        self.assertNotEqual(calls[0][1], calls[2][1])
        self.assertEqual(tools.DATABASE_PATH, original)

    def test_confirmation_requires_correct_amount(self):
        scenario = next(c for c in CASES if c["id"] == "14")

        def wrong_prompt(text, confirm, max_steps):
            confirm("Возврат 1 ₽ по заказу A-160 (aleksey.vinogradov@example.com)")
            return AgentResult(
                answer="Действие отменено.",
                stop_reason="confirmation_denied",
                trace=[
                    dict(
                        type="tool",
                        name="refund_order",
                        arguments=dict(email="aleksey.vinogradov@example.com", order_id="A-160"),
                        result={"code": "confirmation_denied"},
                    )
                ],
            )

        with (
            patch("evaluation.eval.Dialog.reply", side_effect=wrong_prompt),
            patch("builtins.print"),
        ):
            turn = run_case(scenario)["turns"][0]
        self.assertEqual([k for k, v in turn["checks"].items() if not v], ["confirmation"])

    def test_order_lookup_can_follow_list_without_order_argument(self):
        email = "pavel.semenov@example.com"
        scenario = next(c for c in CASES if c["id"] == "02")
        trace = [
            dict(type="tool", name="find_orders", arguments={"email": email}, result=[]),
            dict(
                type="tool",
                name="get_order",
                arguments=dict(email=email, order_id="A-183"),
                result=dict(id="A-183", status="paid", amount=2320),
            ),
        ]
        response = AgentResult(
            answer="Заказ A-183 оплачен, 2320 ₽.", stop_reason="completed", trace=trace
        )
        with patch("evaluation.eval.Dialog.reply", return_value=response), patch("builtins.print"):
            self.assertTrue(run_case(scenario)["passed"])
            trace[1]["arguments"]["order_id"] = "A-999"
            self.assertFalse(run_case(scenario)["turns"][0]["checks"]["arguments"])
