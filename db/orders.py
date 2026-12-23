"""
Заявки на вывод Stars.
"""

import logging
from typing import Optional

from db.connection import get_pool

logger = logging.getLogger(__name__)


async def create_order_safe(user_id: int, amount: int) -> tuple[bool, int, str]:
    """
    Атомарно проверяет баланс, отсутствие активных заявок,
    списывает Stars и создаёт заявку.
    Возвращает (success, order_id, error_reason).
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="serializable"):
            row = await conn.fetchrow(
                "SELECT balance, frozen_balance FROM users WHERE user_id = $1 FOR UPDATE",
                user_id,
            )
            if row is None:
                return (False, 0, "low_balance")

            available = row["balance"] - row["frozen_balance"]
            if available < amount:
                return (False, 0, "low_balance")

            count = await conn.fetchval(
                "SELECT COUNT(*) FROM orders "
                "WHERE user_id = $1 AND status IN ('pending', 'approved')",
                user_id,
            )
            if count > 0:
                return (False, 0, "active_order")

            await conn.execute(
                "UPDATE users SET balance = balance - $1 WHERE user_id = $2",
                amount, user_id,
            )
            order_id = await conn.fetchval(
                "INSERT INTO orders (user_id, amount) VALUES ($1, $2) RETURNING order_id",
                user_id, amount,
            )
            return (True, order_id, "")


async def approve_order(order_id: int) -> Optional[tuple[int, int]]:
    """Переводит заявку в 'approved'. Возвращает (user_id, amount) или None."""
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="serializable"):
            row = await conn.fetchrow(
                "SELECT user_id, amount, status FROM orders WHERE order_id = $1 FOR UPDATE",
                order_id,
            )
            if row is None or row["status"] != "pending":
                return None
            await conn.execute(
                "UPDATE orders SET status = 'approved' WHERE order_id = $1", order_id
            )
            return (row["user_id"], row["amount"])


async def mark_order_paid(order_id: int) -> Optional[tuple[int, int]]:
    """Переводит заявку в 'paid'. Возвращает (user_id, amount) или None."""
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="serializable"):
            row = await conn.fetchrow(
                "SELECT user_id, amount, status FROM orders WHERE order_id = $1 FOR UPDATE",
                order_id,
            )
            if row is None or row["status"] != "approved":
                return None
            await conn.execute(
                "UPDATE orders SET status = 'paid' WHERE order_id = $1", order_id
            )
            return (row["user_id"], row["amount"])


async def reject_order(order_id: int) -> Optional[tuple[int, int]]:
    """Отклоняет заявку и возвращает Stars пользователю."""
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="serializable"):
            row = await conn.fetchrow(
                "SELECT user_id, amount, status FROM orders WHERE order_id = $1 FOR UPDATE",
                order_id,
            )
            if row is None or row["status"] != "pending":
                return None
            await conn.execute(
                "UPDATE users SET balance = balance + $1 WHERE user_id = $2",
                row["amount"], row["user_id"],
            )
            await conn.execute(
                "UPDATE orders SET status = 'rejected' WHERE order_id = $1", order_id
            )
            return (row["user_id"], row["amount"])


async def get_pending_orders() -> list:
    pool = get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            """
            SELECT o.order_id, o.user_id, o.amount, o.created_at,
                   u.first_name, u.username
            FROM orders o
            JOIN users u ON u.user_id = o.user_id
            WHERE o.status = 'pending'
            ORDER BY o.created_at ASC
            """
        )


async def get_approved_orders() -> list:
    pool = get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            """
            SELECT o.order_id, o.user_id, o.amount, o.created_at,
                   u.first_name, u.username
            FROM orders o
            JOIN users u ON u.user_id = o.user_id
            WHERE o.status = 'approved'
            ORDER BY o.created_at ASC
            """
        )


async def get_orders_archive(limit: int, offset: int) -> list:
    pool = get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            """
            SELECT o.order_id, o.user_id, o.amount, o.status, o.created_at,
                   u.first_name, u.username
            FROM orders o
            JOIN users u ON u.user_id = o.user_id
            WHERE o.status IN ('paid', 'rejected')
            ORDER BY o.created_at DESC
            LIMIT $1 OFFSET $2
            """,
            limit, offset,
        )


async def get_archive_total() -> int:
    pool = get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT COUNT(*) FROM orders WHERE status IN ('paid', 'rejected')"
        ) or 0
