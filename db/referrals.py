"""
Модерация рефералов с низким trust score.
"""

import logging

from db.connection import get_pool
from db.staking import _stars_for_days

logger = logging.getLogger(__name__)


async def add_pending_referral(referrer_id: int, referee_id: int, trust_score: int) -> None:
    """Добавляет реферала в очередь на модерацию (или обновляет score)."""
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO pending_referrals (referrer_id, referee_id, trust_score)
            VALUES ($1, $2, $3)
            ON CONFLICT (referrer_id, referee_id)
            DO UPDATE SET trust_score = $3, created_at = NOW()
            """,
            referrer_id, referee_id, trust_score,
        )


async def approve_pending_referral(referrer_id: int, referee_id: int) -> bool:
    """
    Одобряет реферала: начисляет Stars рефереру, удаляет из pending.
    Возвращает True если запись найдена.
    """
    initial = _stars_for_days(0)
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="serializable"):
            row = await conn.fetchrow(
                "SELECT id FROM pending_referrals "
                "WHERE referrer_id = $1 AND referee_id = $2",
                referrer_id, referee_id,
            )
            if row is None:
                return False

            await conn.execute(
                "UPDATE users SET balance = balance + $1 WHERE user_id = $2",
                initial, referrer_id,
            )
            await conn.execute(
                """
                INSERT INTO referral_rewards (referrer_id, referee_id, paid_stars)
                VALUES ($1, $2, $3)
                ON CONFLICT (referrer_id, referee_id)
                DO UPDATE SET paid_stars = $3
                """,
                referrer_id, referee_id, initial,
            )
            await conn.execute(
                "DELETE FROM pending_referrals WHERE referrer_id = $1 AND referee_id = $2",
                referrer_id, referee_id,
            )
            return True


async def reject_pending_referral(referrer_id: int, referee_id: int) -> bool:
    """
    Отклоняет реферала: деактивирует, удаляет из pending.
    Stars не начисляются. Возвращает True если запись найдена.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="serializable"):
            row = await conn.fetchrow(
                "SELECT id FROM pending_referrals "
                "WHERE referrer_id = $1 AND referee_id = $2",
                referrer_id, referee_id,
            )
            if row is None:
                return False

            await conn.execute(
                "UPDATE users SET is_active = 0 WHERE user_id = $1", referee_id
            )
            await conn.execute(
                "DELETE FROM pending_referrals WHERE referrer_id = $1 AND referee_id = $2",
                referrer_id, referee_id,
            )
            return True


async def get_pending_referrals_for_admin() -> list:
    """Все рефералы ожидающие модерации."""
    pool = get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            """
            SELECT pr.id, pr.referrer_id, pr.referee_id, pr.trust_score, pr.created_at,
                   ref.first_name AS ref_first_name, ref.username AS ref_username,
                   rer.first_name AS rer_first_name, rer.username AS rer_username
            FROM pending_referrals pr
            JOIN users ref ON ref.user_id = pr.referee_id
            JOIN users rer ON rer.user_id = pr.referrer_id
            ORDER BY pr.created_at ASC
            """
        )


async def get_pending_referrals_count() -> int:
    """Количество рефералов на модерации — для бейджа в меню."""
    pool = get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval("SELECT COUNT(*) FROM pending_referrals") or 0
