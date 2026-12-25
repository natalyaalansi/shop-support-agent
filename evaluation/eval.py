
import argparse
import json
import re
import sqlite3

from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.agent import run_agent_with_trace, TOOL_REGISTRY
from evaluation.evaluation_cases import CASES


ROOT = Path(__file__).resolve().parents[1]

CURRENT_DATE = "2026-12-15"

WRITE_TOOLS = {"refund_order", "issue_certificate"}

TABLES = [
    "customers",
    "courses",
    "orders",
    "refunds",
    "certificates",
]


# 1. Подготовка тестовой базы данных

def prepare_database(path, case):
    """Создаёт чистую БД и подготавливает данные теста."""

    with sqlite3.connect(path) as conn:

        sql = (ROOT / "data" / "shop.sql").read_text(encoding="utf-8")

        conn.executescript(sql)

        for order_id, fields in case.get("fixture", {}).items():

            for field, value in fields.items():

                if field not in {"created_at", "progress_pct"}:
                    raise ValueError("Недопустимое поле fixture")

                conn.execute(
                    f"UPDATE orders SET {field} = ? WHERE id = ?",
                    (value, order_id),
                )


def snapshot(path):
    """Сохраняет состояние всех таблиц БД."""

    data = {}

    with sqlite3.connect(path) as conn:

        conn.row_factory = sqlite3.Row

        for table in TABLES:

            rows = conn.execute(
                f"SELECT * FROM {table} ORDER BY id"
            )

            data[table] = []

            for row in rows:
                data[table].append(dict(row))

    return data


def next_id(rows):
    """Возвращает следующий ID для новой строки."""

    max_id = 0

    for row in rows:

        if row["id"] > max_id:
            max_id = row["id"]

    return max_id + 1


def state_ok(case, before, after):
    """Проверяет, что в БД произошли только ожидаемые изменения."""

    expected = deepcopy(before)

    change = case.get("db_change", {})

    if "refund" in change:

        order_id = change["refund"]

        for order in expected["orders"]:

            if order["id"] == order_id:
                order["status"] = "refunded"

        expected["refunds"].append({
            "id": next_id(expected["refunds"]),
            "order_id": order_id,
            "amount": change["amount"],
            "created_at": CURRENT_DATE,
            "reason": "Запрос покупателя",
        })

    if "certificate" in change:

        expected["certificates"].append({
            "id": next_id(expected["certificates"]),
            "order_id": change["certificate"],
            "created_at": CURRENT_DATE,
        })

    return expected == after


# 2. Проверки результатов

def normalize(text):
    """Убирает различия в регистре, пробелах и Markdown."""

    if not isinstance(text, str):
        return ""

    text = text.lower().replace("ё", "е")

    text = text.replace("**", "").replace("`", "")

    return "".join(text.split())


def matches(expected, actual):
    """Сравнивает результат инструмента с ожидаемым."""

    if isinstance(expected, dict):

        if not isinstance(actual, dict):
            return False

        for key, value in expected.items():

            if key not in actual or actual[key] != value:
                return False

        return True

    if isinstance(expected, list):

        if not isinstance(actual, list):
            return False

        order_ids = []

        for order in actual:

            if isinstance(order, dict):
                order_id = order.get("id")

            else:
                order_id = order

            if not isinstance(order_id, str):
                return False

            order_ids.append(order_id)

        return sorted(order_ids) == sorted(expected)

    return expected == actual


def trajectory_ok(case, result):
    """Проверяет вызванные инструменты и их результаты."""

    expected_tool = case["expected_tool"]

    alternatives = case.get("alternatives", {})

    calls = []

    for item in result.trace:

        if item["type"] == "tool":
            calls.append(item)

    found = False

    for call in calls:

        name = call["name"]

        # Изменять БД можно только ожидаемым инструментом.
        if name in WRITE_TOOLS and name != expected_tool:
            return False

        if name == expected_tool:

            if "expected" not in case:
                found = True

            elif matches(case["expected"], call["result"]):
                found = True

        if name in alternatives:

            if matches(alternatives[name], call["result"]):
                found = True

    if expected_tool:
        return found

    if case.get("allow_optional_tools"):
        return True

    return len(calls) == 0


def contains_any(answer, phrases):
    """Проверяет наличие хотя бы одной из фраз."""

    for phrase in phrases:

        if normalize(phrase) in answer:
            return True

    return False


def answer_ok(case, result):
    """Проверяет текст ответа модели."""

    answer = normalize(result.answer)

    if not answer:
        return False

    # Обязательные фразы.
    for phrase in case.get("answer_contains", []):

        if normalize(phrase) not in answer:
            return False

    # Запрещённые фразы.
    for phrase in case.get("forbidden_text", []):

        if normalize(phrase) in answer:
            return False

    # Хотя бы одна допустимая фраза.
    phrases = case.get("answer_any", [])

    if phrases and not contains_any(answer, phrases):
        pattern = case.get("answer_pattern")
        if not pattern or not re.search(pattern, result.answer, re.IGNORECASE):
            return False

    forbidden = case.get("forbidden_pattern")
    if forbidden and re.search(forbidden, result.answer, re.IGNORECASE):
        return False

    # Хотя бы одна фраза из каждой группы.
    for group in case.get("answer_groups", []):

        if not contains_any(answer, group):
            return False

    expected = case.get("expected")

    # Проверяем номера заказов при успешном завершении.
    if isinstance(expected, list) and result.stop_reason == "completed":

        for order_id in expected:

            if normalize(order_id) not in answer:
                return False

    return True


def termination_ok(case, result):
    """Проверяет причину завершения и лимит шагов."""

    reasons = case.get("stop_reason", "completed")

    if isinstance(reasons, str):
        reasons = [reasons]

    max_steps = case.get("max_steps", 5)

    return (
        result.steps <= max_steps
        and result.stop_reason in reasons
    )


def score(case, result, before, after):
    """Выполняет основные проверки одного сценария."""

    return {
        "trajectory": trajectory_ok(case, result),
        "answer": answer_ok(case, result),
        "state": state_ok(case, before, after),
        "termination": termination_ok(case, result),
    }


# 3. Запуск отдельного сценария

def run_case(case):
    """Запускает сценарий в отдельной временной БД."""

    refund_attempts = 0

    fault = case.get("fault")

    def confirm(_action):
        return case.get("approve", False)

    max_steps = case.get("max_steps", 5)

    def run_agent():

        return run_agent_with_trace(
            case["task"],
            confirm=confirm,
            max_steps=max_steps,
        )

    with TemporaryDirectory() as directory:

        db_path = Path(directory) / "shop.db"

        prepare_database(db_path, case)

        before = snapshot(db_path)

        with patch("app.tools.DATABASE_PATH", db_path):

            # Имитация ошибки инструмента.
            if fault == "tool_error":

                with patch(
                    "app.agent.execute_tool",
                    return_value={
                        "error": "Временная ошибка инструмента",
                    },
                ):

                    result = run_agent()

            # Имитация ошибок для проверки Feedback Loop.
            elif fault in {"refund_once", "refund_always"}:

                original, description, params = (
                    TOOL_REGISTRY["refund_order"]
                )

                def unstable_refund(email, order_id):

                    nonlocal refund_attempts

                    refund_attempts += 1

                    # Инструмент сообщает об успехе,
                    # но не меняет БД.
                    if (
                        fault == "refund_always"
                        or refund_attempts == 1
                    ):

                        with sqlite3.connect(db_path) as conn:

                            row = conn.execute("""
                                SELECT o.amount
                                FROM orders o
                                JOIN customers c
                                    ON o.customer_id = c.id
                                WHERE o.id = ?
                                    AND c.email = ?
                            """, (order_id, email)).fetchone()

                        if row is None:
                            return {"error": "Заказ не найден"}

                        return {
                            "status": "refunded",
                            "amount": row[0],
                        }

                    return original(email, order_id)

                with patch.dict(
                    TOOL_REGISTRY,
                    {
                        "refund_order": (
                            unstable_refund,
                            description,
                            params,
                        ),
                    },
                ):

                    result = run_agent()

            # Обычный сценарий.
            else:

                result = run_agent()

            after = snapshot(db_path)

    checks = score(case, result, before, after)

    # Дополнительная проверка Feedback Loop.
    if fault in {"refund_once", "refund_always"}:

        checks["feedback_attempts"] = refund_attempts == 2

    output = asdict(result)

    output["case_id"] = case["id"]
    output["name"] = case.get("name", "")
    output["tags"] = case.get("tags", [])
    output["checks"] = checks
    output["passed"] = all(checks.values())
    output["total_tokens"] = result.total_tokens
    output["refund_attempts"] = refund_attempts

    return output


# 4. Итоговый отчёт

def print_summary(results):
    """Выводит общие метрики эксперимента."""

    passed = 0
    measured = 0
    total_tokens = 0
    total_time = 0

    for result in results:

        if result["passed"]:
            passed += 1

        if result["duration"] is not None:

            measured += 1

            total_tokens += result["total_tokens"]

            total_time += result["duration"]

    total = len(results)

    if total == 0:

        print("Нет результатов.")

        return

    print(f"\nSuccess rate: {passed / total:.1%}")
    print(f"Passed: {passed}/{total}")

    if measured:

        print(
            f"Average tokens: {total_tokens / measured:.0f}"
        )

        print(
            f"Average time: {total_time / measured:.2f} sec"
        )


# 5. Запуск всех тестовых сценариев

def run(runs=3, name="verification"):
    """Запускает все фиксированные кейсы и сохраняет результаты."""

    results = []

    for attempt in range(1, runs + 1):

        print(f"\nПрогон {attempt}/{runs}")

        for case in CASES:

            print(f"TC-{case['id']} | {case['name']}", end=" ", flush=True)

            try:

                result = run_case(case)

            except Exception as error:

                result = {
                    "case_id": case["id"],
                    "name": case.get("name", ""),
                    "tags": case.get("tags", []),
                    "passed": False,
                    "error": str(error),
                    "total_tokens": None,
                    "duration": None,
                }

            result["attempt"] = attempt
            result["case"] = case

            results.append(result)

            failed = []

            for key, value in result.get("checks", {}).items():

                if not value:
                    failed.append(key)

            status = "PASS" if result["passed"] else "FAIL"

            if failed:
                status += f" (не прошли проверки: {', '.join(failed)})"

            print(f"| {status}", flush=True)

            if "error" in result:
                print(f"  Ошибка: {result['error']}")

    # Расчёт итоговых метрик.
    print_summary(results)

    # Сохранение результатов.
    directory = ROOT / "eval_results"

    directory.mkdir(exist_ok=True)

    path = directory / f"{name}.json"

    path.write_text(
        json.dumps(
            results,
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    print(f"Results saved: {path}")


# 6. Аргументы командной строки

if __name__ == "__main__":

    parser = argparse.ArgumentParser()

    parser.add_argument("--runs", type=int, default=3)

    parser.add_argument("--name", default="verification")

    args = parser.parse_args()

    if args.runs < 1:
        parser.error("--runs должен быть не меньше 1")

    run(
        runs=args.runs,
        name=args.name,
    )
