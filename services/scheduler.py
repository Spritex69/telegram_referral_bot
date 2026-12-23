"""
Фоновый планировщик. Четыре независимых цикла через asyncio.gather:
  1. Проверка подписок + апгрейды стейкинга (каждые 24ч)
  2. Бэкап через pg_dump (каждые 24ч, отправляет SQL-файл админам)
  3. Авторотация инвайт-ссылок (по расписанию из конфига, если включена)
  4. (зарезервировано — Turso sync убран)
"""

import asyncio
import logging
import subprocess
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import FSInputFile

import config as cfg
import db
from services.notifications import notify_freeze, notify_unfreeze, safe_send

logger = logging.getLogger(__name__)

CHECK_INTERVAL_HOURS  = 24
BACKUP_INTERVAL_HOURS = 24


async def _get_unsubscribed_channels(bot: Bot, user_id: int, channel_ids: list[int]) -> list[int]:
    """Возвращает список ID каналов на которые пользователь не подписан."""
    missing = []
    for ch_id in channel_ids:
        try:
            member = await bot.get_chat_member(ch_id, user_id)
            if member.status in ("left", "kicked"):
                missing.append(ch_id)
        except TelegramForbiddenError:
            logger.warning("Cannot check channel %s — bot is not admin", ch_id)
        except TelegramBadRequest as e:
            logger.warning("Bad request for user %s channel %s: %s", user_id, ch_id, e)
        except Exception as e:
            logger.error("Unexpected error for user %s channel %s: %s", user_id, ch_id, e)
    return missing


async def _run_check(bot: Bot) -> None:
    """Один проход: проверка подписок + апгрейды стейкинга."""
    # Получаем актуальный список каналов из БД
    channel_ids = await db.get_active_channel_ids()
    if not channel_ids:
        logger.info("Subscription check: no active channels, skipping")
        return

    referrals = await db.get_active_referrals()

    if not referrals:
        logger.info("Subscription check: no active referrals")
        return

    logger.info("Subscription check: checking %d referrals against %d channels...",
                len(referrals), len(channel_ids))

    unsubscribed_count = 0
    referrers_to_upgrade: set[int] = set()

    for r in referrals:
        user_id     = r["user_id"]
        referrer_id = r["referrer_id"]

        missing = await _get_unsubscribed_channels(bot, user_id, channel_ids)

        if missing:
            result = await db.mark_unsubscribed(user_id)
            unsubscribed_count += 1
            logger.info(
                "User %s unsubscribed from channels %s — frozen=%d after_day7=%s",
                user_id, missing, result["frozen"], result["after_day7"],
            )
            if referrer_id:
                await notify_freeze(
                    bot=bot,
                    referrer_id=referrer_id,
                    referee_first_name=r["first_name"] or "",
                    referee_username=r["username"] or "",
                    referee_id=user_id,
                    result=result,
                )
        else:
            if referrer_id:
                referrers_to_upgrade.add(referrer_id)

        await asyncio.sleep(0.1)

    logger.info(
        "Subscription check done: %d checked, %d unsubscribed",
        len(referrals), unsubscribed_count,
    )

    total_stars_added = 0
    for referrer_id in referrers_to_upgrade:
        try:
            added, unfreeze_events = await db.apply_staking_upgrades(referrer_id)
            if added > 0:
                total_stars_added += added
                logger.info("Staking upgrade: referrer=%s +%d Stars", referrer_id, added)
                await safe_send(
                    bot, referrer_id,
                    f"📈 <b>Стейкинг: +{added}⭐</b>\n\n"
                    "Твои рефералы растут в цене — заходи в профиль чтобы посмотреть прогресс.",
                    parse_mode="HTML",
                )
            # Уведомления о разморозке
            for ev in unfreeze_events:
                await notify_unfreeze(
                    bot=bot,
                    referrer_id=referrer_id,
                    unfrozen_amount=ev["unfrozen"],
                    trigger_first_name=ev["first_name"],
                    trigger_username=ev["username"],
                    trigger_days=ev["days"],
                )
        except Exception:
            logger.exception("Staking upgrade failed for referrer=%s", referrer_id)

    if total_stars_added:
        logger.info("Staking done: +%d Stars total", total_stars_added)


async def _run_backup(bot: Bot) -> None:
    """
    Создаёт SQL-дамп через pg_dump и отправляет каждому администратору.
    Работает только если pg_dump доступен в системе.
    На Koyeb нужно добавить postgresql-client в Dockerfile.
    """
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y-%m-%d_%H-%M")
    backup_name = f"backup_{stamp}.sql.gz"

    with tempfile.TemporaryDirectory() as tmpdir:
        backup_path = Path(tmpdir) / backup_name

        try:
            result = subprocess.run(
                ["pg_dump", "--no-password", "-Fc", cfg.DATABASE_URL],
                capture_output=True,
                timeout=120,
            )
            if result.returncode != 0:
                logger.error("pg_dump failed: %s", result.stderr.decode())
                return
            backup_path.write_bytes(result.stdout)
        except FileNotFoundError:
            logger.warning("pg_dump not found — backup skipped. Add postgresql-client to Dockerfile.")
            return
        except subprocess.TimeoutExpired:
            logger.error("pg_dump timed out")
            return

        size_kb = backup_path.stat().st_size // 1024
        caption = (
            f"🗄 <b>Автобэкап базы данных</b>\n\n"
            f"📅 {now.strftime('%d.%m.%Y %H:%M')} UTC\n"
            f"💾 Размер: {size_kb} КБ\n"
            f"🔧 Формат: pg_dump custom (-Fc)\n\n"
            f"<i>Восстановление: pg_restore -d DATABASE backup.sql.gz</i>"
        )

        sent = 0
        for admin_id in cfg.ADMIN_IDS:
            try:
                await bot.send_document(
                    admin_id,
                    FSInputFile(backup_path, filename=backup_name),
                    caption=caption,
                    parse_mode="HTML",
                )
                sent += 1
            except TelegramForbiddenError:
                logger.warning("Backup: admin %s blocked the bot", admin_id)
            except TelegramBadRequest as e:
                logger.warning("Backup: cannot send to admin %s: %s", admin_id, e)
            except Exception as e:
                logger.error("Backup: unexpected error for admin %s: %s", admin_id, e)

    logger.info("Backup sent to %d/%d admins (%s, %d KB)", sent, len(cfg.ADMIN_IDS), backup_name, size_kb)


def _seconds_until_next_weekday(weekday: int, hour_utc: int) -> float:
    """
    Считает сколько секунд до ближайшего weekday (0=пн) в hour_utc UTC.
    Если сейчас уже этот момент — возвращает 7 дней (следующая неделя).
    """
    now = datetime.now(timezone.utc)
    days_ahead = (weekday - now.weekday()) % 7
    next_run = now.replace(hour=hour_utc, minute=0, second=0, microsecond=0)
    if days_ahead == 0 and now >= next_run:
        days_ahead = 7
    next_run += timedelta(days=days_ahead)
    return (next_run - now).total_seconds()


async def _rotate_links_and_notify(bot: Bot) -> None:
    """Авторотация ссылок для каналов у которых пришло время (по rotate_days)."""
    from db.invite import create_invite_link
    from db.channels import get_active_channels

    now      = datetime.now(timezone.utc)
    channels = await get_active_channels()

    if not channels:
        return

    rotated = []
    for ch in channels:
        ch_id      = ch["channel_id"]
        rotate_days = ch["rotate_days"]

        # Проверяем дату последней ссылки
        from db.invite import get_invite_link as _get_link
        pool = db.get_active_channel_ids  # просто чтобы не импортировать лишнее
        from db.connection import get_pool
        async with get_pool().acquire() as conn:
            row = await conn.fetchrow(
                "SELECT created_at FROM invite_links WHERE channel_id = $1", ch_id
            )

        if row:
            age_days = (now - row["created_at"].replace(tzinfo=timezone.utc if row["created_at"].tzinfo is None else row["created_at"].tzinfo)).days
            if age_days < rotate_days:
                continue  # ещё не пора

        try:
            invite_link, number = await create_invite_link(bot, ch_id)
            rotated.append({
                "channel_id": ch_id,
                "title":      ch["title"] or str(ch_id),
                "invite_link": invite_link,
                "number":     number,
                "success":    True,
            })
            logger.info("Auto-rotated invite №%d for channel=%s", number, ch_id)
        except Exception as e:
            rotated.append({"channel_id": ch_id, "title": ch["title"], "success": False, "error": str(e)})
            logger.error("Auto-rotation failed for channel %s: %s", ch_id, e)

    if not rotated:
        return

    lines = []
    for r in rotated:
        if r["success"]:
            lines.append(f"✅ {r['title']} (<code>{r['channel_id']}</code>)\n   Ссылка №{r['number']}: <code>{r['invite_link']}</code>")
        else:
            lines.append(f"❌ {r['title']} (<code>{r['channel_id']}</code>): {r.get('error', '?')}")

    text = (
        f"🔄 <b>Авторотация инвайт-ссылок</b>\n\n"
        + "\n\n".join(lines)
        + f"\n\n📅 {now.strftime('%d.%m.%Y %H:%M')} UTC"
    )

    for admin_id in cfg.ADMIN_IDS:
        try:
            await bot.send_message(admin_id, text, parse_mode="HTML")
        except Exception as e:
            logger.warning("Cannot notify admin %s about rotation: %s", admin_id, e)


async def _check_loop(bot: Bot) -> None:
    while True:
        await asyncio.sleep(CHECK_INTERVAL_HOURS * 3600)
        try:
            await _run_check(bot)
        except Exception:
            logger.exception("Scheduler: error during subscription check")


async def _backup_loop(bot: Bot) -> None:
    while True:
        await asyncio.sleep(BACKUP_INTERVAL_HOURS * 3600)
        try:
            await _run_backup(bot)
        except Exception:
            logger.exception("Scheduler: error during backup")


async def _invite_rotation_loop(bot: Bot) -> None:
    """
    Авторотация инвайт-ссылок по расписанию.
    Активна только если AUTO_ROTATE_INVITES = True в конфиге.
    """
    if not cfg.AUTO_ROTATE_INVITES:
        logger.info("Invite auto-rotation disabled (AUTO_ROTATE_INVITES=False)")
        return

    logger.info(
        "Invite rotation enabled — every %s at %02d:00 UTC",
        ["Mon","Tue","Wed","Thu","Fri","Sat","Sun"][cfg.AUTO_ROTATE_DAY],
        cfg.AUTO_ROTATE_HOUR_UTC,
    )

    while True:
        sleep_secs = _seconds_until_next_weekday(cfg.AUTO_ROTATE_DAY, cfg.AUTO_ROTATE_HOUR_UTC)
        logger.info("Next invite rotation in %.1f hours", sleep_secs / 3600)
        await asyncio.sleep(sleep_secs)
        try:
            await _rotate_links_and_notify(bot)
        except Exception:
            logger.exception("Scheduler: error during invite rotation")


async def start_scheduler(bot: Bot) -> None:
    logger.info(
        "Scheduler started — check every %dh, backup every %dh",
        CHECK_INTERVAL_HOURS, BACKUP_INTERVAL_HOURS,
    )
    await asyncio.gather(
        _check_loop(bot),
        _backup_loop(bot),
        _invite_rotation_loop(bot),
    )
