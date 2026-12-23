"""
Стейкинг, заморозка и разморозка Stars.

Ключевое изменение: staking_days в referral_rewards хранит
реальное накопленное время подписки реферала.

При отписке: фиксируем накопленные дни в staking_days.
При возврате: subscribed_at = NOW(), стейкинг считается от
              staking_days + (now - subscribed_at).days
Итог: максимум 12⭐ с одного реферала за всё время, независимо
      от количества уходов и возвратов.
"""

import logging
import math
from datetime import datetime, timezone
from typing import Any

import config as cfg
from db.connection import get_pool

logger = logging.getLogger(__name__)


def _stars_for_days(days: int) -> int:
    """Возвращает сколько Stars стоит реферал по дням стейкинга."""
    for min_days, stars in cfg.STAKING_SCHEDULE:
        if days >= min_days:
            return stars
    return 0


def _effective_days(staking_days: int, subscribed_at) -> int:
    """
    Реальное количество накопленных дней стейкинга.
    staking_days — дни накопленные до последней отписки.
    subscribed_at — момент последней подписки (текущий цикл).
    """
    if subscribed_at is None:
        return staking_days
    sub_at = subscribed_at
    if sub_at.tzinfo is None:
        sub_at = sub_at.replace(tzinfo=timezone.utc)
    current_cycle_days = (datetime.now(timezone.utc) - sub_at).days
    return staking_days + current_cycle_days


async def grant_initial_reward(referrer_id: int, referee_id: int) -> None:
    """
    Начисляет Stars (день 0) рефереру за нового реферала.
    Идемпотентна — если запись уже есть, ничего не делает.
    """
    initial = _stars_for_days(0)
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="serializable"):
            existing = await conn.fetchrow(
                "SELECT paid_stars FROM referral_rewards "
                "WHERE referrer_id = $1 AND referee_id = $2",
                referrer_id, referee_id,
            )
            if existing is not None:
                return

            await conn.execute(
                "UPDATE users SET balance = balance + $1 WHERE user_id = $2",
                initial, referrer_id,
            )
            await conn.execute(
                "INSERT INTO referral_rewards "
                "(referrer_id, referee_id, paid_stars, staking_days) "
                "VALUES ($1, $2, $3, 0)",
                referrer_id, referee_id, initial,
            )


async def mark_unsubscribed(user_id: int) -> dict:
    """
    Помечает реферала как неактивного и замораживает Stars реферера.
    Фиксирует накопленные дни стейкинга в referral_rewards.staking_days.

    Заморозка:
      - До дня 7 → замораживаем ВСЕ paid_stars
      - После дня 7 → замораживаем ПОЛОВИНУ (ceil), остаток доступен

    Возвращает dict: referrer_id, frozen, paid_stars, after_day7
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="serializable"):
            row = await conn.fetchrow(
                """
                SELECT u.referrer_id, u.subscribed_at, u.is_active,
                       COALESCE(rr.paid_stars,    0) AS paid_stars,
                       COALESCE(rr.staking_days,  0) AS staking_days
                FROM users u
                LEFT JOIN referral_rewards rr
                    ON rr.referrer_id = u.referrer_id AND rr.referee_id = u.user_id
                WHERE u.user_id = $1
                FOR UPDATE OF u
                """,
                user_id,
            )

            if row is None or row["is_active"] == 0:
                return {"referrer_id": None, "frozen": 0, "paid_stars": 0, "after_day7": False}

            await conn.execute(
                "UPDATE users SET is_active = 0 WHERE user_id = $1", user_id
            )

            referrer_id = row["referrer_id"]
            paid_stars  = row["paid_stars"]

            if referrer_id is None or paid_stars == 0:
                return {"referrer_id": referrer_id, "frozen": 0, "paid_stars": 0, "after_day7": False}

            # Считаем реальные накопленные дни и фиксируем их
            effective = _effective_days(row["staking_days"], row["subscribed_at"])
            after_day7 = effective >= 7

            # Сохраняем накопленные дни — при возврате продолжим отсюда
            if referrer_id is not None:
                await conn.execute(
                    """
                    UPDATE referral_rewards SET staking_days = $1
                    WHERE referrer_id = $2 AND referee_id = $3
                    """,
                    effective, referrer_id, user_id,
                )

            freeze_amount = math.ceil(paid_stars / 2) if after_day7 else paid_stars

            await conn.execute(
                "UPDATE users SET frozen_balance = frozen_balance + $1 WHERE user_id = $2",
                freeze_amount, referrer_id,
            )
            await conn.execute(
                "INSERT INTO frozen_penalties (referrer_id, referee_id, amount) "
                "VALUES ($1, $2, $3)",
                referrer_id, user_id, freeze_amount,
            )
            await conn.execute(
                "UPDATE referral_rewards SET paid_stars = 0, frozen_stars = $1 "
                "WHERE referrer_id = $2 AND referee_id = $3",
                freeze_amount, referrer_id, user_id,
            )

            return {
                "referrer_id": referrer_id,
                "frozen":      freeze_amount,
                "paid_stars":  paid_stars,
                "after_day7":  after_day7,
            }


def _calc_unfreeze(amount: int, unfrozen_50: bool, days: int) -> tuple[int, bool]:
    """
    Чистая функция без IO — считает сколько разморозить.
    Возвращает (сколько_разморозить, удалить_ли_запись_полностью).
    """
    if days >= 7:
        already = math.ceil(amount / 2) if unfrozen_50 else 0
        return amount - already, True
    elif days >= 3 and not unfrozen_50:
        return math.ceil(amount / 2), False
    return 0, False


async def try_unfreeze(referrer_id: int, referee_id: int, days: int) -> int:
    """
    Размораживает Stars реферера по прогрессу реферала.
    День 3 → 50%, день 7 → остаток.
    """
    if days < 3:
        return 0

    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="serializable"):
            fp = await conn.fetchrow(
                """
                SELECT id, amount, unfrozen_50 FROM frozen_penalties
                WHERE referrer_id = $1 AND referee_id = $2
                ORDER BY created_at ASC LIMIT 1
                """,
                referrer_id, referee_id,
            )
            if fp is None:
                return 0

            unfrozen, delete_fp = _calc_unfreeze(fp["amount"], bool(fp["unfrozen_50"]), days)
            if unfrozen > 0:
                await conn.execute(
                    "UPDATE users SET frozen_balance = GREATEST(0, frozen_balance - $1) "
                    "WHERE user_id = $2",
                    unfrozen, referrer_id,
                )
                if delete_fp:
                    await conn.execute(
                        "DELETE FROM frozen_penalties WHERE id = $1", fp["id"]
                    )
                else:
                    await conn.execute(
                        "UPDATE frozen_penalties SET unfrozen_50 = 1 WHERE id = $1", fp["id"]
                    )
            return unfrozen


async def apply_staking_upgrades(referrer_id: int) -> tuple[int, list[dict]]:
    """
    Доначисляет Stars за апгрейды стейкинга и размораживает по прогрессу.
    Использует эффективные дни (staking_days + текущий цикл).
    Не превышает STAKING_MAX суммарно.
    Возвращает (stars_added, unfreeze_events).
    unfreeze_events: [{unfrozen, first_name, username, days}, ...]
    """
    pool = get_pool()
    now = datetime.now(timezone.utc)

    async with pool.acquire() as conn:
        async with conn.transaction(isolation="serializable"):
            referrals = await conn.fetch(
                """
                SELECT u.user_id AS referee_id, u.subscribed_at,
                       COALESCE(rr.paid_stars,   0) AS paid_stars,
                       COALESCE(rr.staking_days, 0) AS staking_days
                FROM users u
                LEFT JOIN referral_rewards rr
                    ON rr.referrer_id = $1 AND rr.referee_id = u.user_id
                WHERE u.referrer_id = $1 AND u.is_active = 1
                  AND u.subscribed_at IS NOT NULL
                """,
                referrer_id,
            )

            if not referrals:
                return 0, []

            total_added     = 0
            unfreeze_events = []

            for r in referrals:
                sub_at = r["subscribed_at"]
                if sub_at.tzinfo is None:
                    sub_at = sub_at.replace(tzinfo=timezone.utc)
                current_cycle_days = (now - sub_at).days
                effective_days = r["staking_days"] + current_cycle_days

                # Новый уровень — не выше STAKING_MAX
                current_level = min(_stars_for_days(effective_days), cfg.STAKING_MAX)
                diff = current_level - r["paid_stars"]

                if diff > 0:
                    await conn.execute(
                        "UPDATE users SET balance = balance + $1 WHERE user_id = $2",
                        diff, referrer_id,
                    )
                    await conn.execute(
                        """
                        INSERT INTO referral_rewards
                            (referrer_id, referee_id, paid_stars, staking_days)
                        VALUES ($1, $2, $3, $4)
                        ON CONFLICT (referrer_id, referee_id)
                        DO UPDATE SET paid_stars = $3
                        """,
                        referrer_id, r["referee_id"], current_level, r["staking_days"],
                    )
                    total_added += diff

                # Разморозка по прогрессу следующего реферала
                if effective_days >= 3:
                    fp = await conn.fetchrow(
                        """
                        SELECT id, amount, unfrozen_50 FROM frozen_penalties
                        WHERE referrer_id = $1 AND referee_id != $2
                        ORDER BY created_at ASC LIMIT 1
                        """,
                        referrer_id, r["referee_id"],
                    )
                    if fp:
                        unfrozen, delete_fp = _calc_unfreeze(
                            fp["amount"], bool(fp["unfrozen_50"]), effective_days
                        )
                        if unfrozen > 0:
                            await conn.execute(
                                "UPDATE users SET frozen_balance = "
                                "GREATEST(0, frozen_balance - $1) WHERE user_id = $2",
                                unfrozen, referrer_id,
                            )
                            if delete_fp:
                                await conn.execute(
                                    "DELETE FROM frozen_penalties WHERE id = $1", fp["id"]
                                )
                            else:
                                await conn.execute(
                                    "UPDATE frozen_penalties SET unfrozen_50 = 1 "
                                    "WHERE id = $1", fp["id"],
                                )
                            # Запоминаем событие для уведомления
                            ref_info = await conn.fetchrow(
                                "SELECT first_name, username FROM users WHERE user_id = $1",
                                r["referee_id"],
                            )
                            unfreeze_events.append({
                                "unfrozen":   unfrozen,
                                "first_name": ref_info["first_name"] if ref_info else "",
                                "username":   ref_info["username"]   if ref_info else "",
                                "days":       effective_days,
                            })

            return total_added, unfreeze_events


async def get_staking_snapshot(referrer_id: int) -> list[dict]:
    """Список рефералов реферера с текущей ценой и потенциалом."""
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT u.user_id AS referee_id, u.first_name, u.username,
                   u.subscribed_at, u.is_active,
                   COALESCE(rr.paid_stars,   0) AS paid_stars,
                   COALESCE(rr.frozen_stars, 0) AS frozen_stars,
                   COALESCE(rr.staking_days, 0) AS staking_days
            FROM users u
            LEFT JOIN referral_rewards rr
                ON rr.referrer_id = $1 AND rr.referee_id = u.user_id
            WHERE u.referrer_id = $1
            ORDER BY u.subscribed_at DESC NULLS LAST
            """,
            referrer_id,
        )

    now = datetime.now(timezone.utc)
    result = []
    for r in rows:
        if r["subscribed_at"]:
            sub_at = r["subscribed_at"]
            if sub_at.tzinfo is None:
                sub_at = sub_at.replace(tzinfo=timezone.utc)
            current_cycle = (now - sub_at).days
        else:
            current_cycle = 0

        effective = r["staking_days"] + current_cycle

        if r["is_active"]:
            current_stars = min(_stars_for_days(effective), cfg.STAKING_MAX)
            max_stars     = cfg.STAKING_MAX
        else:
            current_stars = r["paid_stars"]
            max_stars     = r["paid_stars"]

        result.append({
            "referee_id":    r["referee_id"],
            "first_name":    r["first_name"],
            "username":      r["username"],
            "subscribed_at": r["subscribed_at"],
            "is_active":     r["is_active"],
            "days":          effective,          # эффективные дни для прогресс-бара
            "current_stars": current_stars,
            "max_stars":     max_stars,
            "paid_stars":    r["paid_stars"],
            "frozen_stars":  r["frozen_stars"],
        })
    return result


async def get_balance_with_potential(user_id: int) -> tuple[int, int, int]:
    """
    Возвращает (баланс, потенциал на день 7, заморожено).
    Потенциал = доступно + сколько ещё добавится до STAKING_MAX.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT balance, frozen_balance FROM users WHERE user_id = $1", user_id
        )
    balance        = row["balance"]        if row else 0
    frozen_balance = row["frozen_balance"] if row else 0

    snapshot = await get_staking_snapshot(user_id)
    # Сколько ещё Stars добавится до максимума по активным рефералам
    extra = sum(
        max(0, cfg.STAKING_MAX - r["current_stars"])
        for r in snapshot
        if r["is_active"]
    )
    available = max(0, balance - frozen_balance)
    return (balance, available + extra, frozen_balance)


async def get_frozen_details(referrer_id: int) -> list[dict]:
    """Список активных заморозок с именами рефералов и датами разморозки."""
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT fp.id, fp.referee_id, fp.amount, fp.unfrozen_50, fp.created_at,
                   u.first_name, u.username, u.subscribed_at,
                   COALESCE(rr.staking_days, 0) AS staking_days
            FROM frozen_penalties fp
            JOIN users u ON u.user_id = fp.referee_id
            LEFT JOIN referral_rewards rr
                ON rr.referrer_id = $1 AND rr.referee_id = fp.referee_id
            WHERE fp.referrer_id = $1
            ORDER BY fp.created_at ASC
            """,
            referrer_id,
        )

    now = datetime.now(timezone.utc)
    result = []
    for r in rows:
        still_frozen = (
            r["amount"] - math.ceil(r["amount"] / 2)
            if r["unfrozen_50"]
            else r["amount"]
        )

        next_unfreeze_label = None
        if r["subscribed_at"]:
            sub_at = r["subscribed_at"]
            if sub_at.tzinfo is None:
                sub_at = sub_at.replace(tzinfo=timezone.utc)
            current_cycle = (now - sub_at).days
            effective = r["staking_days"] + current_cycle
            if not r["unfrozen_50"] and effective < 3:
                days_left = 3 - effective
                next_unfreeze_label = f"через {days_left} д." if days_left > 1 else "завтра"
            elif effective < 7:
                days_left = 7 - effective
                next_unfreeze_label = f"через {days_left} д." if days_left > 1 else "завтра"
            else:
                next_unfreeze_label = "скоро (планировщик)"

        result.append({
            "referee_id":          r["referee_id"],
            "first_name":          r["first_name"] or "Без имени",
            "username":            r["username"] or "",
            "still_frozen":        still_frozen,
            "total_frozen":        r["amount"],
            "unfrozen_50":         bool(r["unfrozen_50"]),
            "next_unfreeze_label": next_unfreeze_label,
        })
    return result


async def check_frozen_consistency(user_id: int) -> bool:
    """
    Диагностика: проверяет что frozen_balance == реальная сумма незакрытых заморозок.
    При расхождении автоисправляет и возвращает False.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT frozen_balance FROM users WHERE user_id = $1", user_id
        )
        stored = row["frozen_balance"] if row else 0

        row2 = await conn.fetchrow(
            """
            SELECT COALESCE(SUM(
                CASE WHEN unfrozen_50 = 0 THEN amount
                     ELSE amount - ((amount + 1) / 2)
                END
            ), 0) AS real_frozen
            FROM frozen_penalties WHERE referrer_id = $1
            """,
            user_id,
        )
        real = int(row2["real_frozen"]) if row2 else 0

        if stored != real:
            logger.error(
                "frozen_balance mismatch for user %s: stored=%d real=%d — fixing",
                user_id, stored, real,
            )
            await conn.execute(
                "UPDATE users SET frozen_balance = $1 WHERE user_id = $2", real, user_id
            )
            return False
        return True
