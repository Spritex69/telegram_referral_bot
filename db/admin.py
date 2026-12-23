"""
Административные функции: статистика, поиск, ручное управление базой.
"""

import logging
from typing import Optional

import config as cfg
from db.connection import get_pool

logger = logging.getLogger(__name__)


async def get_admin_stats() -> tuple[int, int]:
    """Возвращает (количество пользователей, суммарный баланс)."""
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(balance), 0) AS total FROM users"
        )
        return (row["cnt"], row["total"])


async def get_users_paginated(limit: int, offset: int) -> list:
    pool = get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            "SELECT user_id, balance, frozen_balance, first_name, username "
            "FROM users ORDER BY user_id LIMIT $1 OFFSET $2",
            limit, offset,
        )


async def get_top_by_balance(limit: int = 20) -> list:
    pool = get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            "SELECT user_id, balance, frozen_balance, first_name, username "
            "FROM users ORDER BY balance DESC LIMIT $1",
            limit,
        )


async def get_top_by_refs(limit: int = 20) -> list:
    pool = get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            """
            SELECT u.user_id, COUNT(*) AS cnt, u.first_name, u.username
            FROM users refs
            JOIN users u ON u.user_id = refs.referrer_id
            WHERE refs.referrer_id IS NOT NULL AND refs.is_active = 1
            GROUP BY u.user_id, u.first_name, u.username
            ORDER BY cnt DESC LIMIT $1
            """,
            limit,
        )


async def get_referrals_detailed(referrer_id: int) -> list:
    """Список рефералов с деталями для /checkrefs и поиска."""
    pool = get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            """
            SELECT
                u.user_id, u.first_name, u.username,
                u.trust_score, u.is_active, u.subscribed_at,
                COUNT(r.user_id) AS own_refs_count
            FROM users u
            LEFT JOIN users r ON r.referrer_id = u.user_id AND r.is_active = 1
            WHERE u.referrer_id = $1
            GROUP BY u.user_id, u.first_name, u.username,
                     u.trust_score, u.is_active, u.subscribed_at
            ORDER BY u.subscribed_at DESC NULLS LAST
            """,
            referrer_id,
        )


async def get_referral_summary(user_id: int) -> dict:
    """Сводка по рефералам для уведомления админа о заявке на вывод."""
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT
                COUNT(*)                                                       AS total,
                SUM(CASE WHEN is_active = 1 THEN 1 ELSE 0 END)               AS active,
                SUM(CASE WHEN is_active = 0
                          AND subscribed_at IS NOT NULL THEN 1 ELSE 0 END)    AS unsubbed,
                SUM(CASE WHEN trust_score >= 0
                          AND trust_score < $2   THEN 1 ELSE 0 END)           AS suspicious,
                SUM(CASE WHEN trust_score = -1   THEN 1 ELSE 0 END)           AS unchecked
            FROM users
            WHERE referrer_id = $1
            """,
            user_id, cfg.TRUST_SCORE_MIN,
        )

    total      = row["total"]      or 0
    active     = row["active"]     or 0
    unsubbed   = row["unsubbed"]   or 0
    suspicious = row["suspicious"] or 0
    unchecked  = row["unchecked"]  or 0
    retention  = round(active / total * 100) if total > 0 else None

    return {
        "total":      total,
        "active":     active,
        "unsubbed":   unsubbed,
        "retention":  retention,
        "suspicious": suspicious,
        "unchecked":  unchecked,
    }


# ---------------------------------------------------------------------------
# Ручное управление базой
# ---------------------------------------------------------------------------

async def admin_set_balance(user_id: int, new_balance: int) -> bool:
    if new_balance < 0:
        return False
    pool = get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE users SET balance = $1 WHERE user_id = $2", new_balance, user_id
        )
        if result == "UPDATE 0":
            return False
    logger.info("admin_set_balance: user=%s balance=%d", user_id, new_balance)
    return True


async def admin_add_balance(user_id: int, delta: int) -> Optional[int]:
    """
    Добавляет delta к балансу (delta может быть отрицательным).
    Баланс не уходит ниже 0. Возвращает новый баланс или None.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="serializable"):
            row = await conn.fetchrow(
                "SELECT balance FROM users WHERE user_id = $1 FOR UPDATE", user_id
            )
            if not row:
                return None
            new_balance = max(0, row["balance"] + delta)
            await conn.execute(
                "UPDATE users SET balance = $1 WHERE user_id = $2", new_balance, user_id
            )
    logger.info("admin_add_balance: user=%s delta=%d new=%d", user_id, delta, new_balance)
    return new_balance


async def admin_set_referrer(user_id: int, new_referrer_id: Optional[int]) -> bool:
    if new_referrer_id is not None and new_referrer_id == user_id:
        return False
    if new_referrer_id is not None and new_referrer_id <= 0:
        return False
    pool = get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE users SET referrer_id = $1 WHERE user_id = $2",
            new_referrer_id, user_id,
        )
        if result == "UPDATE 0":
            return False
    logger.info("admin_set_referrer: user=%s referrer=%s", user_id, new_referrer_id)
    return True


async def admin_set_trust(user_id: int, score: int) -> bool:
    if not (0 <= score <= 6):
        return False
    pool = get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE users SET trust_score = $1 WHERE user_id = $2", score, user_id
        )
        if result == "UPDATE 0":
            return False
    logger.info("admin_set_trust: user=%s trust_score=%d", user_id, score)
    return True


async def admin_set_active(user_id: int, is_active: bool) -> bool:
    pool = get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE users SET is_active = $1 WHERE user_id = $2",
            1 if is_active else 0, user_id,
        )
        if result == "UPDATE 0":
            return False
    logger.info("admin_set_active: user=%s is_active=%s", user_id, is_active)
    return True


async def admin_delete_order(order_id: int) -> Optional[dict]:
    """
    Удаляет заявку. Если pending/approved — возвращает Stars.
    Возвращает dict или None если не найдена.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="serializable"):
            row = await conn.fetchrow(
                "SELECT order_id, user_id, amount, status FROM orders WHERE order_id = $1 FOR UPDATE",
                order_id,
            )
            if not row:
                return None

            refunded = 0
            if row["status"] in ("pending", "approved"):
                await conn.execute(
                    "UPDATE users SET balance = balance + $1 WHERE user_id = $2",
                    row["amount"], row["user_id"],
                )
                refunded = row["amount"]

            await conn.execute("DELETE FROM orders WHERE order_id = $1", order_id)

    logger.info(
        "admin_delete_order: order=%s user=%s amount=%s refunded=%s",
        order_id, row["user_id"], row["amount"], refunded,
    )
    return {
        "order_id": order_id,
        "user_id":  row["user_id"],
        "amount":   row["amount"],
        "status":   row["status"],
        "refunded": refunded,
    }
