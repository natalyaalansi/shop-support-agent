"""Проверки диалогов в консоли без запущенной модели и рабочей БД."""

import unittest
from unittest.mock import patch

from app.dialog import Dialog
from main import main


class DialogTests(unittest.TestCase):
    def dialog(self, *lines):
        with (
            patch("builtins.input", side_effect=[*lines, "exit"]),
            patch("builtins.print"),
            patch("app.dialog.save_trace") as save,
            patch("app.agent.execute_tool", return_value=None),
            patch("app.agent.chat", return_value={"message": {"content": "OK"}}) as chat,
        ):
            main()
        tasks = [call.args[0][1]["content"] for call in chat.call_args_list]
        reasons = [call.args[0].stop_reason for call in save.call_args_list]
        return tasks, reasons

    def test_email_continues_order_once(self):
        for reply in (
            "petr@example.com",
            "Мой email petr@example.com^[[C",
            "Моя почта: petr@example.com\x1b[C",
        ):
            with self.subTest(reply=reply):
                tasks, reasons = self.dialog("Покажи A-158", reply, "Покажи A-119")
                self.assertEqual(tasks, ["Покажи A-158\nEmail: petr@example.com"])
                self.assertEqual(reasons, ["missing_email", "completed", "missing_email"])

    def test_one_trace_per_reply(self):
        tasks, reasons = self.dialog(
            "Покажи A-158", "petr@", "petr@example.com", "отмена", "ivan@example.com"
        )
        self.assertEqual(len(tasks), 1)
        self.assertEqual(
            reasons, ["missing_email", "missing_email", "completed", "cancelled", "clarification"]
        )

    def test_retry_after_typo(self):
        tasks, _ = self.dialog("Покажи A-158", "petr@", "petr@example.com")
        self.assertEqual(tasks, ["Покажи A-158\nEmail: petr@example.com"])

    def test_new_request_replaces_refund(self):
        question = "Покажи A-119. Моя почта petr@example.com"
        tasks, _ = self.dialog("Верни деньги за A-160", question)
        self.assertEqual(tasks, [question])

    def test_cancel_and_topic_change_clear_pending_task(self):
        for line in ("отмена", "Сколько стоит курс SQL?"):
            with self.subTest(line=line):
                tasks, _ = self.dialog("Верни деньги за A-160", line, "petr@example.com")
                self.assertEqual(tasks, [] if line == "отмена" else [line])

    def test_follow_up_replaces_order_number(self):
        tasks, _ = self.dialog("Покажи A-158", "Покажи A-119", "petr@example.com")
        self.assertEqual(tasks, ["Покажи A-119\nEmail: petr@example.com"])

    def test_order_number_after_email(self):
        tasks, _ = self.dialog("Оформи возврат. Почта ivan@example.com", "A-144")
        self.assertEqual(tasks, ["Оформи возврат. Почта ivan@example.com\nЗаказ: A-144"])

    def test_model_requests_email(self):
        with (
            patch("app.dialog.save_trace"),
            patch(
                "app.agent.chat",
                side_effect=[
                    {"message": {"content": "Пожалуйста, укажите email."}},
                    {"message": {"content": "OK"}},
                ],
            ) as chat,
        ):
            session = Dialog()
            session.reply("Что я приобрёл в магазине?")
            session.reply("ivan@example.com")
            self.assertIn("Что я приобрёл", chat.call_args.args[0][1]["content"])

    def test_ambiguous_email(self):
        tasks, _ = self.dialog("Покажи A-111. a@example.com b@example.com", "a@example.com")
        self.assertIn("A-111", tasks[0])
        self.assertNotIn("b@example.com", tasks[0])

    def test_different_sessions_do_not_share_pending_request(self):
        with patch("app.dialog.save_trace"), patch("app.agent.chat") as chat:
            first, second = Dialog(), Dialog()
            first.reply("Оформи возврат A-144")
            self.assertEqual(second.reply("ivan@example.com").stop_reason, "clarification")
            chat.assert_not_called()

    def test_wrong_target_never_reaches_confirmation(self):
        call = {
            "function": {
                "name": "refund_order",
                "arguments": {"email": "ivan.fedorov@example.com", "order_id": "A-185"},
            }
        }
        with (
            patch("app.dialog.save_trace"),
            patch("app.agent.execute_tool") as tool,
            patch("app.agent.chat", return_value={"message": {"tool_calls": [call]}}),
        ):
            result = Dialog().reply("Оформи возврат A-144 ivan.fedorov@example.com")
            self.assertEqual(result.stop_reason, "clarification")
            tool.assert_not_called()

    def test_public_answer_with_optional_email_is_complete(self):
        message = "Условия возврата описаны выше. Для оформления укажите email."
        search = {"function": {"name": "search_documents", "arguments": {"query": "возврат"}}}
        with (
            patch("app.dialog.save_trace"),
            patch(
                "app.agent.chat",
                side_effect=[
                    {"message": {"tool_calls": [search]}},
                    {"message": {"content": message}},
                ],
            ),
        ):
            session = Dialog()
            self.assertEqual(session.reply("Какие условия возврата?").stop_reason, "completed")
            self.assertIsNone(session.pending)
