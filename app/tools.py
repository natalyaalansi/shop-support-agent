import sqlite3
from contextlib import closing
from pathlib import Path


DATABASE_PATH = Path(__file__).resolve().parents[1] / "data" / "shop.db"
CURRENT_DATE = "2026-12-15"
REFUND_FROM = "2026-12-01"
REFUND_PROGRESS_LIMIT = 30
MIN_CERTIFICATE_PROGRESS = 80


def find_orders(email):
    """Находит список заказов по email покупателя."""

    with closing(sqlite3.connect(DATABASE_PATH)) as conn, conn:

        conn.row_factory = sqlite3.Row

        rows = conn.execute("""
            SELECT o.id, c.title, o.status, o.amount, o.progress_pct, c.start_date
            FROM orders o
            JOIN customers u ON o.customer_id = u.id
            JOIN courses c ON o.course_id = c.id
            WHERE u.email = ? COLLATE NOCASE
        """, (email,)).fetchall()

        orders = []

        for row in rows:
            orders.append(dict(row))

        return orders


def get_order_details(email, order_id):
    """Возвращает информацию о конкретном заказе."""

    with closing(sqlite3.connect(DATABASE_PATH)) as conn, conn:

        conn.row_factory = sqlite3.Row

        row = conn.execute("""
            SELECT o.id, o.amount, o.status, o.created_at,
                   o.progress_pct, c.title, c.start_date
            FROM orders o
            JOIN customers u ON o.customer_id = u.id
            JOIN courses c ON o.course_id = c.id
            WHERE u.email = ? COLLATE NOCASE AND o.id = ?
        """, (email, order_id)).fetchone()

        if row is None:
            return None

        return dict(row)


def check_refund_conditions(email, order_id):
    """Проверяет соответствие заказа условиям возврата."""

    order = get_order_details(email, order_id)

    if not order:
        return {
            "allowed": False,
            "reason": "Заказ не найден",
        }

    if order["status"] != "paid":
        return {
            "allowed": False,
            "reason": "Заказ не оплачен или уже возвращён",
        }

    course_not_started = order["start_date"] > CURRENT_DATE

    recent_payment = order["created_at"] >= REFUND_FROM

    low_progress = order["progress_pct"] < REFUND_PROGRESS_LIMIT

    if course_not_started or (recent_payment and low_progress):

        return {
            "allowed": True,
            "amount": order["amount"],
        }

    return {
        "allowed": False,
        "reason": "Условия возврата не выполнены",
    }


def execute_refund(email, order_id):
    """Оформляет возврат и обновляет статус заказа."""

    with closing(sqlite3.connect(DATABASE_PATH)) as conn, conn:

        conn.execute("BEGIN IMMEDIATE")

        result = check_refund_conditions(email, order_id)

        if not result["allowed"]:
            return result

        amount = result["amount"]

        conn.execute("""
            INSERT INTO refunds (order_id, amount, created_at, reason)
            VALUES (?, ?, ?, ?)
        """, (
            order_id,
            amount,
            CURRENT_DATE,
            "Запрос покупателя",
        ))

        conn.execute("""
            UPDATE orders
            SET status = 'refunded'
            WHERE id = ?
        """, (order_id,))

    return {
        "status": "refunded",
        "amount": amount,
    }


def generate_certificate(email, order_id):
    """Выдаёт сертификат при выполнении условий."""

    with closing(sqlite3.connect(DATABASE_PATH)) as conn, conn:

        conn.execute("BEGIN IMMEDIATE")

        order = get_order_details(email, order_id)

        if not order:
            return {"error": "Заказ не найден"}

        # Проверяем, выдавался ли сертификат ранее.
        existing = conn.execute("""
            SELECT created_at
            FROM certificates
            WHERE order_id = ?
        """, (order_id,)).fetchone()

        if existing:

            return {
                "status": "already_issued",
                "date": existing[0],
            }

        is_paid = order["status"] == "paid"

        enough_progress = (
            order["progress_pct"] >= MIN_CERTIFICATE_PROGRESS
        )

        if not is_paid or not enough_progress:

            return {
                "error": "Условия выдачи не выполнены",
            }

        conn.execute("""
            INSERT INTO certificates (order_id, created_at)
            VALUES (?, ?)
        """, (order_id, CURRENT_DATE))

    return {
        "status": "issued",
        "date": CURRENT_DATE,
    }


def check_refund_status(email, order_id, amount):
    """Проверяет корректность выполнения возврата в базе данных."""

    with closing(sqlite3.connect(DATABASE_PATH)) as conn, conn:

        row = conn.execute("""
            SELECT o.status, COUNT(r.order_id), MAX(r.amount)
            FROM orders o
            JOIN customers c ON o.customer_id = c.id
            LEFT JOIN refunds r ON r.order_id = o.id
            WHERE c.email = ? COLLATE NOCASE AND o.id = ?
            GROUP BY o.id, o.status
        """, (email, order_id)).fetchone()

    if row is None:

        return {
            "verified": False,
            "retryable": False,
        }

    status, count, refunded_amount = row

    verified = (
        status == "refunded"
        and count == 1
        and refunded_amount == amount
    )

    retryable = status == "paid" and count == 0

    return {
        "verified": verified,
        "retryable": retryable,
    }