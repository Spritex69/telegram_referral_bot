"""
Операции с пользователями: регистрация, активация, trust score.
"""

import logging
from typing import Any, Optional

from db.connection import get_pool

logger = logging.getLogger(__name__)

MERCY_LIMIT = 3


async def add_user(
    user_id: int,
    referrer_id: Optional[int] = None,
    first_name: str = "",
    username: str = "",
) -> bool:
    """
    Создаёт пользователя или обновляет имя/юзернейм.
    Возвращает True если пользователь новый.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            existing = await conn.fetchrow(
                "SELECT user_id FROM users WHERE user_id = $1", user_id
            )
            if existing:
                await conn.execute(
                    "UPDATE users SET first_name = $1, username = $2 WHERE user_id = $3",
                    first_name, username, user_id,
                )
                return False

            await conn.execute(
                "INSERT INTO users (user_id, referrer_id, first_name, username) "
                "VALUES ($1, $2, $3, $4)",
                user_id, referrer_id, first_name, username,
            )
            return True


async def activate_user(user_id: int) -> dict:
    """
    Активирует пользователя (первая подписка или возврат после отписки).

    При возврате:
      - Размораживаем Stars этого реферала если они заморожены
      - НЕ начисляем новые Stars
      - НЕ сбрасываем стейкинг — subscribed_at = NOW() для продолжения
        с накопленных дней (staking_days уже зафиксированы при отписке)
      - Максимум 12⭐ за всё время с одного реферала

    Возвращает dict с ключами:
      referrer_id, is_first, defer_reward, mercy_granted,
      mercy_used, restored_stars, was_frozen, mercy_exhausted
    """
    _default = {
        "referrer_id": None, "is_first": False, "defer_reward": False,
        "mercy_granted": False, "mercy_used": 0, "restored_stars": 0,
        "was_frozen": False, "mercy_exhausted": False,
    }

    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="serializable"):
            row = await conn.fetchrow(
                "SELECT referrer_id, is_active, subscribed_at "
                "FROM users WHERE user_id = $1 FOR UPDATE",
                user_id,
            )
            if row is None or row["is_active"] == 1:
                return _default

            referrer_id: Optional[int] = row["referrer_id"]
            is_first = row["subscribed_at"] is None

            await conn.execute(
                "UPDATE users SET is_active = 1 WHERE user_id = $1", user_id
            )

            if referrer_id is None:
                if is_first:
                    await conn.execute(
                        "UPDATE users SET subscribed_at = NOW() WHERE user_id = $1", user_id
                    )
                return {**_default, "referrer_id": None, "is_first": is_first}

            rr = await conn.fetchrow(
                "SELECT paid_stars, forgiveness_count, staking_days "
                "FROM referral_rewards "
                "WHERE referrer_id = $1 AND referee_id = $2",
                referrer_id, user_id,
            )

            if is_first:
                # Первая активация — Stars начислит trust-проверка
                await conn.execute(
                    "UPDATE users SET subscribed_at = NOW() WHERE user_id = $1", user_id
                )
                return {
                    **_default,
                    "referrer_id": referrer_id,
                    "is_first":    True,
                    "defer_reward": True,
                }

            # Повторная активация (возврат после отписки)
            forgiveness_count = rr["forgiveness_count"] if rr else 0
            staking_days      = rr["staking_days"]      if rr else 0
            paid_stars        = rr["paid_stars"]         if rr else 0

            if forgiveness_count >= MERCY_LIMIT:
                return {
                    **_default,
                    "referrer_id":    referrer_id,
                    "mercy_exhausted": True,
                    "mercy_used":     forgiveness_count,
                }

            new_forgiveness = forgiveness_count + 1

            # Проверяем замороженные Stars за этого реферала
            fp_row = await conn.fetchrow(
                "SELECT COALESCE(SUM(amount), 0) AS total FROM frozen_penalties "
                "WHERE referrer_id = $1 AND referee_id = $2",
                referrer_id, user_id,
            )
            still_frozen = int(fp_row["total"]) if fp_row else 0

            restored = 0
            was_frozen = False

            if still_frozen > 0:
                # Размораживаем Stars — не начисляем новые
                restored   = still_frozen
                was_frozen = True
                await conn.execute(
                    "UPDATE users SET frozen_balance = GREATEST(0, frozen_balance - $1) "
                    "WHERE user_id = $2",
                    still_frozen, referrer_id,
                )
                await conn.execute(
                    "DELETE FROM frozen_penalties "
                    "WHERE referrer_id = $1 AND referee_id = $2",
                    referrer_id, user_id,
                )
            # Если заморозки не было — ничего не начисляем.
            # paid_stars уже на балансе реферера, стейкинг продолжится
            # с staking_days через apply_staking_upgrades.

            # Обновляем forgiveness_count, paid_stars не трогаем
            await conn.execute(
                """
                INSERT INTO referral_rewards
                    (referrer_id, referee_id, paid_stars, staking_days, forgiveness_count)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (referrer_id, referee_id)
                DO UPDATE SET forgiveness_count = $5
                """,
                referrer_id, user_id, paid_stars, staking_days, new_forgiveness,
            )

            # subscribed_at = NOW() — новый цикл отсчёта.
            # Реальные накопленные дни уже в staking_days,
            # стейкинг продолжится с staking_days + дней с NOW().
            await conn.execute(
                "UPDATE users SET subscribed_at = NOW() WHERE user_id = $1", user_id
            )

            return {
                **_default,
                "referrer_id":    referrer_id,
                "mercy_granted":  True,
                "mercy_used":     new_forgiveness,
                "restored_stars": restored,
                "was_frozen":     was_frozen,
            }


async def get_user_balance(user_id: int) -> int:
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT balance FROM users WHERE user_id = $1", user_id
        )
        return row["balance"] if row else 0


async def save_trust_score(user_id: int, score: int) -> None:
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET trust_score = $1 WHERE user_id = $2", score, user_id
        )


async def get_user_trust_score(user_id: int) -> int:
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT trust_score FROM users WHERE user_id = $1", user_id
        )
        return row["trust_score"] if row else -1


async def find_user_by_username(username: str) -> Optional[Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT user_id, first_name, username, balance, frozen_balance, "
            "subscribed_at, is_active "
            "FROM users WHERE username = $1",
            username.lstrip("@"),
        )


async def find_user_by_id(user_id: int) -> Optional[Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT user_id, first_name, username, balance, frozen_balance, "
            "subscribed_at, is_active "
            "FROM users WHERE user_id = $1",
            user_id,
        )


async def add_stars(user_id: int, amount: int) -> None:
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET balance = balance + $1 WHERE user_id = $2", amount, user_id
        )


async def get_referrals_count(user_id: int) -> int:
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT COUNT(*) AS cnt FROM users WHERE referrer_id = $1 AND is_active = 1",
            user_id,
        )
        return row["cnt"] if row else 0


async def get_active_referrals() -> list:
    """Все активные рефералы — используется планировщиком."""
    pool = get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            """
            SELECT u.user_id, u.first_name, u.username, u.referrer_id,
                   r.first_name AS ref_first_name, r.username AS ref_username
            FROM users u
            LEFT JOIN users r ON r.user_id = u.referrer_id
            WHERE u.is_active = 1 AND u.referrer_id IS NOT NULL
            """
        )
