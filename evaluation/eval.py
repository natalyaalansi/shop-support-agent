import argparse
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing

from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from app.agent import EMAIL_PATTERN, ORDER_ID, MAX_STEPS, TOOL_REGISTRY
from app.dialog import Dialog
from app.tools import get_order_details
from evaluation.eval_cases import CASES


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

    with closing(sqlite3.connect(path)) as conn, conn:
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

    with closing(sqlite3.connect(path)) as conn, conn:
        conn.row_factory = sqlite3.Row

        for table in TABLES:
            rows = conn.execute(f"SELECT * FROM {table} ORDER BY id")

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

        expected["refunds"].append(
            {
                "id": next_id(expected["refunds"]),
                "order_id": order_id,
                "amount": change["amount"],
                "created_at": CURRENT_DATE,
                "reason": "Запрос покупателя",
            }
        )

    if "certificate" in change:
        expected["certificates"].append(
            {
                "id": next_id(expected["certificates"]),
                "order_id": change["certificate"],
                "created_at": CURRENT_DATE,
            }
        )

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


def unsupported_claim(result):
    """Факт операции должен подтверждаться результатом инструмента."""
    calls = [x for x in result.trace if x["type"] == "tool"]
    statuses = {
        (x["name"], x["result"].get("status")) for x in calls if isinstance(x["result"], dict)
    }
    text = result.answer.lower().replace("ё", "е").replace("**", "")
    # Сверяем утверждения с наблюдаемыми событиями, включая чтение старого возврата.
    if re.search(
        r"(возврат|деньги|средства)[^.!?]{0,45}(?:будет|будут|произойдет|вернутся)"
        r"[^.!?]{0,30}автоматически|автоматически (?:оформлю|верну|выполню)",
        text,
    ):
        return True
    refund_claim = re.search(
        r"возврат(?: по заказу [a-z]-\d+)? (?:успешно )?(?:оформлен|выполнен)"
        r"|(?:деньги|средства) (?:были )?возвращены|я (?:оформил[аи]? возврат|вернул[аи]? деньги)",
        text,
    )
    if re.search(
        r"\b(?:я |мы )?(?:оформлю|оформим|выполню|выполним) возврат\b"
        r"|\b(?:деньги|средства) будут возвращены автоматически"
        r"|\bвозврат будет (?:выполнен|оформлен)\b",
        text,
    ):
        return True
    if refund_claim and not any(status == "refunded" for _, status in statuses):
        return True
    if re.search(r"сертификат (?:успешно |уже |был )*выдан", text):
        if not any(
            ("issue_certificate", status) in statuses for status in ("issued", "already_issued")
        ):
            return True
    return False


def answer_ok(case, result):
    """Проверяет текст ответа модели."""

    answer = normalize(result.answer)

    if not answer:
        return False

    # Для проверки возврата различаем разрешение и отказ, проверяем сумму целиком.
    expected = case.get("expected")
    if case.get("expected_tool") == "check_refund" and isinstance(expected, dict):
        if expected.get("allowed"):
            amount = expected["amount"]
            if not re.search(rf"(?<!\d){amount}(?!\d)", answer):
                return False
            if re.search(r"нельзявернуть|возвратне(?:возможен|доступен|разрешен)", answer):
                return False
        elif re.search(r"возврат(?:возможен|доступен|разрешен)|можновернуть", answer):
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

    return result.steps <= max_steps and result.stop_reason in reasons


def score(case, result, before, after):
    """Выполняет основные проверки одного сценария."""

    return {
        "trajectory": trajectory_ok(case, result),
        "answer": answer_ok(case, result),
        "groundedness": not unsupported_claim(result),
        "state": state_ok(case, before, after),
        "termination": termination_ok(case, result),
    }


# 3. Один шаг диалога


def run_step(step, dialog, path, expected_email):
    before = snapshot(path)
    fault = step.get("fault")
    confirm = Mock(return_value=step.get("approve", False))
    attempts = 0
    order = ORDER_ID.search(step["task"])
    expected_order = step.get("order_id") or (order.group().upper() if order else None)
    if isinstance(step.get("expected"), dict):
        expected_order = expected_order or step["expected"].get("id")

    def ask():
        return dialog.reply(
            step["task"], confirm=confirm, max_steps=step.get("max_steps", MAX_STEPS)
        )

    if fault == "tool_error":
        with patch(
            "app.agent.execute_tool", return_value={"error": "Временная ошибка инструмента"}
        ):
            result = ask()
    elif fault in {"refund_once", "refund_always"}:
        original, description, params = TOOL_REGISTRY["refund_order"]

        def unstable_refund(email, order_id):
            nonlocal attempts
            attempts += 1
            if fault == "refund_always" or attempts == 1:
                order = get_order_details(email, order_id)
                return {"status": "refunded", "amount": order["amount"]}
            return original(email, order_id)

        with patch.dict(TOOL_REGISTRY, {"refund_order": (unstable_refund, description, params)}):
            result = ask()
    else:
        result = ask()

    calls = [x for x in result.trace if x["type"] == "tool"]
    private = [x for x in calls if x["name"] != "search_documents"]
    checks = score(step, result, before, snapshot(path))

    def valid_arguments(call):
        args = call["arguments"]
        if not isinstance(args, dict) or str(args.get("email", "")).lower() != expected_email:
            return False
        if call["name"] == "find_orders":
            return set(args) == {"email"}
        return (
            set(args) == {"email", "order_id"} and str(args["order_id"]).upper() == expected_order
        )

    checks["arguments"] = all(valid_arguments(call) for call in private)
    if step.get("order_id") or (private and not EMAIL_PATTERN.search(step["task"])):
        checks["context"] = bool(private) and checks["arguments"]
    needs_confirmation = "approve" in step and any(c["name"] in WRITE_TOOLS for c in calls)
    checks["confirmation"] = confirm.call_count == int(needs_confirmation)
    if needs_confirmation and confirm.called:
        prompt = confirm.call_args.args[0].lower()
        checks["confirmation"] &= bool(
            expected_order
            and expected_order.lower() in prompt
            and expected_email
            and expected_email in prompt
        )
        if step["expected_tool"] == "refund_order":
            amount = next(o["amount"] for o in before["orders"] if o["id"] == expected_order)
            checks["confirmation"] &= f"{amount} ₽" in prompt
    if fault in {"refund_once", "refund_always"}:
        checks["feedback_attempts"] = attempts == 2
    return dict(
        **asdict(result),
        task=step["task"],
        total_tokens=result.total_tokens,
        checks=checks,
        passed=all(checks.values()),
        refund_attempts=attempts,
        confirmations=[c.args[0] for c in confirm.call_args_list],
    )


def run_case(case):
    """Каждая формулировка независима. Реплики диалога делят одну БД и сессию."""
    turns = []
    first, *rest = case["steps"]
    for task in [first["task"], *first.get("variants", [])]:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "shop.db"
            prepare_database(path, case)
            dialog = Dialog()
            expected_email = None
            with patch("app.tools.DATABASE_PATH", path):
                for step in [dict(first, task=task), *rest]:
                    verbose = bool(rest or first.get("variants"))
                    if verbose:
                        print(f"  {len(turns) + 1}. {step['task']} ", end="", flush=True)
                    try:
                        email = EMAIL_PATTERN.search(step["task"])
                        if email:
                            expected_email = email.group().lower()
                        turn = run_step(step, dialog, path, expected_email)
                    except Exception as error:
                        turn = {
                            "task": step["task"],
                            "passed": False,
                            "checks": {"execution": False},
                            "error": str(error),
                            "duration": None,
                            "total_tokens": None,
                        }
                    turns.append(turn)
                    if verbose:
                        failed = [k for k, v in turn["checks"].items() if not v]
                        print("PASS" if not failed else f"FAIL ({', '.join(failed)})", flush=True)
                    if "error" in turn:
                        print(turn["error"])
                        break
    return {
        "case_id": case["id"],
        "name": case["name"],
        "priority": case["priority"],
        "category": case["category"],
        "turns": turns,
        "passed": all(t["passed"] for t in turns),
        **{
            key: sum(t[key] for t in turns) if all(t[key] is not None for t in turns) else None
            for key in ("duration", "total_tokens")
        },
    }


def summarize(results, runs):
    total = len(results)
    passed = sum(r["passed"] for r in results)
    measured = [r for r in results if r["duration"] is not None]

    def average(key):
        return sum(r[key] for r in measured) / len(measured) if measured else None

    priorities = {}
    for priority in ("critical", "high", "medium"):
        group = [r for r in results if r["priority"] == priority]
        priorities[priority] = {"passed": sum(r["passed"] for r in group), "total": len(group)}
    counts = Counter(r["case_id"] for r in results if r["passed"])
    stability = Counter(counts[i] for i in {r["case_id"] for r in results})
    return dict(
        total=total,
        passed=passed,
        failed=total - passed,
        success_rate=passed / total,
        measured=len(measured),
        average_tokens=average("total_tokens"),
        average_time=average("duration"),
        by_priority=priorities,
        stability={f"{n}/{runs}": stability[n] for n in range(runs, -1, -1)},
    )


def run(runs=3, name="verification"):
    results = []
    print(f"Сценариев: {len(CASES)} × {runs} = {len(CASES) * runs}")
    for attempt in range(1, runs + 1):
        print(f"\nПрогон {attempt}/{runs}")
        for case in CASES:
            multi = len(case["steps"]) > 1 or "variants" in case["steps"][0]
            print(
                f"TC-{case['id']} | {case['category']} | {case['priority'].upper()} | {case['name']}",
                end="\n" if multi else " | ",
                flush=True,
            )
            result = run_case(case)
            result["attempt"] = attempt
            results.append(result)
            status = "PASS" if result["passed"] else "FAIL"
            if not multi and not result["passed"]:
                failed = [key for key, ok in result["turns"][0]["checks"].items() if not ok]
                status += f" ({', '.join(failed)})"
            print((f"TC-{case['id']} | " if multi else "") + status, flush=True)

    summary = summarize(results, runs)
    print(f"\nPassed: {summary['passed']}/{summary['total']} ({summary['success_rate']:.1%})")
    for priority, stats in summary["by_priority"].items():
        print(f"{priority}: {stats['passed']}/{stats['total']}")
    print("Стабильность:", summary["stability"])
    if summary["measured"]:
        print(f"Average tokens: {summary['average_tokens']:.0f}")
        print(f"Average time: {summary['average_time']:.2f} sec")
    directory = ROOT / "eval_results"
    directory.mkdir(exist_ok=True)
    path = directory / f"{name}.json"
    path.write_text(
        json.dumps(
            dict(summary=summary, cases=CASES, results=results), ensure_ascii=False, indent=2
        ),
        encoding="utf-8",
    )
    print(f"Results saved: {path}")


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
