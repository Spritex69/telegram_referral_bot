"""
Единая точка отправки уведомлений пользователям и рефереру.
"""

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

import db

logger = logging.getLogger(__name__)


async def safe_send(bot: Bot, user_id: int, text: str, **kwargs) -> bool:
    import asyncio
    try:
        await bot.send_message(user_id, text, **kwargs)
        return True
    except TelegramRetryAfter as e:
        logger.warning("FloodWait %ds for user %s — waiting", e.retry_after, user_id)
        await asyncio.sleep(e.retry_after)
        try:
            await bot.send_message(user_id, text, **kwargs)
            return True
        except Exception as e2:
            logger.info("Retry failed for user %s: %s", user_id, e2)
            return False
    except TelegramForbiddenError:
        logger.info("User %s blocked the bot", user_id)
        return False
    except TelegramBadRequest as e:
        logger.info("Bad request for user %s: %s", user_id, e)
        return False


async def notify_freeze(
    bot: Bot,
    referrer_id: int,
    referee_first_name: str,
    referee_username: str,
    referee_id: int,
    result: dict,
) -> None:
    """
    Уведомляет реферера об отписке реферала.
    """
    frozen   = result["frozen"]
    paid     = result["paid_stars"]
    after_d7 = result["after_day7"]

    name  = referee_first_name or "Без имени"
    uname = f" @{referee_username}" if referee_username else ""
    label = f"<b>{name}</b>{uname}"

    if frozen == 0:
        text = (
            f"👤 {label} отписался от канала.\n\n"
            "Реферал ушёл слишком быстро — Stars за него не начислялись.\n"
            "Продолжай приглашать, это не повлияло на твой баланс."
        )
    elif after_d7:
        available = paid - frozen
        half = frozen // 2 or 1
        text = (
            f"👤 {label} отписался от канала.\n\n"
            f"Реферал отработал больше 7 дней:\n"
            f"• {available}⭐ — доступны, можешь выводить\n"
            f"• {frozen}⭐ — заморожены\n\n"
            f"Чтобы вернуть {frozen}⭐ — пригласи нового реферала:\n"
            f"  День 3 → разморозится {half}⭐\n"
            f"  День 7 → разморозится остаток"
        )
    else:
        half = frozen // 2 or frozen
        text = (
            f"👤 {label} отписался от канала.\n\n"
            f"{frozen}⭐ заморожены — реферал не дожил до 7 дней.\n"
            f"Баланс не уменьшился, Stars просто заблокированы.\n\n"
            f"Как разморозить:\n"
            f"  Вариант 1: пригласи нового реферала\n"
            f"    День 3 → разморозится {half}⭐\n"
            f"    День 7 → разморозится остаток\n\n"
            f"  Вариант 2: если {label.split('<')[0].strip()} вернётся "
            f"и снова подпишется — всё разморозится сразу"
        )

    await safe_send(bot, referrer_id, text, parse_mode="HTML")


async def notify_unfreeze(
    bot: Bot,
    referrer_id: int,
    unfrozen_amount: int,
    trigger_first_name: str,
    trigger_username: str,
    trigger_days: int,
) -> None:
    """
    Уведомляет реферера о разморозке Stars.
    Вызывается из планировщика когда активный реферал достигает дня 3 или 7.
    """
    name  = trigger_first_name or "Без имени"
    uname = f" @{trigger_username}" if trigger_username else ""
    label = f"<b>{name}</b>{uname}"

    if trigger_days >= 7:
        text = (
            f"✅ <b>Разморожено {unfrozen_amount}⭐</b>\n\n"
            f"Твой реферал {label} достиг 7 дней.\n"
            f"Все замороженные Stars вернулись — доступны для вывода."
        )
    else:
        text = (
            f"✅ <b>Разморожено {unfrozen_amount}⭐</b>\n\n"
            f"Твой реферал {label} достиг 3 дней.\n"
            f"Когда он доживёт до 7 дней — разморозится остаток."
        )

    await safe_send(bot, referrer_id, text, parse_mode="HTML")


async def notify_mercy(
    bot: Bot,
    referrer_id: int,
    referee_first_name: str,
    referee_username: str,
    restored_stars: int,
    mercy_used: int,
    mercy_limit: int,
    was_frozen: bool,
    is_maxed: bool = False,
) -> None:
    """
    Уведомляет реферера когда старый реферал вернулся (прощение).
    is_maxed=True — реферал уже достиг 12⭐, новых Stars не будет.
    """
    name  = referee_first_name or "Без имени"
    uname = f" @{referee_username}" if referee_username else ""
    label = f"<b>{name}</b>{uname}"
    remaining = mercy_limit - mercy_used

    if was_frozen and restored_stars > 0:
        frozen_line = f"✅ {restored_stars}⭐ разморожены и снова доступны.\n"
    else:
        frozen_line = ""

    if is_maxed:
        staking_line = "Реферал уже принёс максимум 12⭐ — новых Stars не будет.\n"
    else:
        staking_line = "Стейкинг продолжается с того места где остановился.\n"

    remaining_line = (
        f"Осталось возвратов для этого реферала: {remaining}"
        if remaining > 0
        else "⚠️ Это был последний возврат для этого реферала."
    )

    text = (
        f"🔄 {label} вернулся и снова подписался.\n\n"
        f"{frozen_line}"
        f"{staking_line}\n"
        f"{remaining_line}"
    )

    await safe_send(bot, referrer_id, text, parse_mode="HTML")
