"""Короткая память одного чата. Данные заказа заново проверяются инструментами."""

import re

from app.agent import MAX_STEPS, EMAIL_PATTERN, ORDER_ID, ORDER_LIST, run_agent_with_trace, write_intent
from app.tools import CURRENT_DATE
from app.tracing import AgentResult, save_trace


EMAIL_REPLY = re.compile(
    rf"(?:(?:мо[йя]\s+)?(?:e-?mail|почта|адрес|электронная почта)\s*[:—-]?\s*)?"
    rf"(?P<email>{EMAIL_PATTERN.pattern})[.!]?",
    re.IGNORECASE,
)
FOLLOW_UP = re.compile(
    r"\b(он|она|него|нему|ним|его|это[тм]|этих|них|ещё у меня)\b"
    r"|какая сумма|смогу вернуть|оформим возврат|мой прогресс",
    re.I,
)


class Dialog:
    def __init__(self):
        self.reset()

    def reset(self):
        self.pending = None
        self.pending_order = None
        self.email = None
        self.orders = []
        self.selected = None

    def reply(self, text, confirm=None, max_steps=MAX_STEPS):
        # Сохраняем и короткие ответы, для которых модель не вызывалась.
        result = self._reply(text, confirm, max_steps)
        save_trace(result)
        return result

    def _reply(self, text, confirm, max_steps):
        text = text.strip()
        if text.lower() == "отмена":
            self.reset()
            return AgentResult(answer="Запрос отменён.", stop_reason="cancelled")

        if self.pending_order and ORDER_ID.fullmatch(text):
            text = f"{self.pending_order}\nЗаказ: {text.upper()}"
        self.pending_order = None
        reply = EMAIL_REPLY.fullmatch(text)
        if reply and not self.pending:
            self.reset()
            return AgentResult(
                answer="Что вы хотите узнать? Укажите запрос вместе с email.",
                stop_reason="clarification",
            )
        if self.pending:
            if reply:
                text = f"{self.pending}\nEmail: {reply['email']}"
            elif "@" in text and " " not in text:
                return AgentResult(
                    answer="Укажите один корректный email покупателя.", stop_reason="missing_email"
                )

        # Разница между ценой курса и суммой возврата относится к выбранному заказу.
        amount_question = (
            self.selected and not EMAIL_PATTERN.search(text) and not ORDER_ID.search(text)
            and re.search(r"почему .*(?:получу|верн|сумм)", text, re.I)
        )
        if amount_question:
            text = f"Какая сумма возврата по нему? {text}"

        # Новые реквизиты и смена темы не наследуют прошлый адрес.
        if EMAIL_PATTERN.search(text) or ORDER_ID.search(text) or not FOLLOW_UP.search(text):
            self.reset()
        elif self.email:
            if ORDER_LIST.search(text):
                self.selected = None
            elif re.search(r"не начал|не стартовал", text, re.I):
                future = [o for o in self.orders if o["start_date"] > CURRENT_DATE]
                if len(future) != 1:
                    self.selected = None
                    return AgentResult(
                        answer="Будущие курсы: " + ", ".join(o["title"] for o in future)
                        if future
                        else "Курсов с будущей датой начала нет.",
                        stop_reason="completed",
                    )
                self.selected = future[0]["id"]
            elif "прогресс" in text.lower() and "самый большой" in text.lower() and self.orders:
                self.selected = max(self.orders, key=lambda o: o["progress_pct"])["id"]
            elif not self.selected:
                return AgentResult(answer="Уточните номер заказа.", stop_reason="clarification")

            if self.selected:
                text += f"\nЗаказ: {self.selected}"
            text += f"\nEmail: {self.email}"

        address = EMAIL_PATTERN.search(text)
        if address and not ORDER_ID.search(text) and write_intent(text):
            self.pending_order = text
            return AgentResult(answer="Уточните номер заказа.", stop_reason="clarification")

        result = run_agent_with_trace(text, confirm=confirm, max_steps=max_steps)
        if result.stop_reason == "missing_email":
            self.reset()
            self.pending = EMAIL_PATTERN.sub("", text).strip()
        elif result.stop_reason == "confirmation_denied":
            self.reset()
            if address:
                self.email = address.group().lower()
        elif result.stop_reason != "completed":
            self.reset()
        elif address:
            for call in result.trace:
                if call["type"] != "tool":
                    continue
                data = call["result"]
                if call["name"] == "find_orders" and isinstance(data, list):
                    self.email = address.group().lower()
                    self.orders = data
                    self.selected = data[0]["id"] if len(data) == 1 else None
                elif call["name"] == "get_order" and isinstance(data, dict) and data.get("id"):
                    self.email = address.group().lower()
                    self.selected = data["id"]
                elif call["name"] == "check_refund" and isinstance(data, dict) and data.get("amount"):
                    self.email = address.group().lower()
                    self.selected = call["arguments"]["order_id"]
                elif call["name"] in {"issue_certificate", "refund_order"}:
                    self.reset()
        return result
