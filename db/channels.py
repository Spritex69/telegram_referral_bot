"""
Управление каналами (офферами).

Каналы хранятся в БД — никакого REQUIRED_CHANNELS из конфига.
Везде в боте используется get_active_channels() вместо cfg.REQUIRED_CHANNELS.
"""

import logging
from typing import Optional

from db.connection import get_pool

logger = logging.getLogger(__name__)


async def get_active_channels() -> list[dict]:
    """
    Возвращает список активных каналов.
    Используется везде вместо cfg.REQUIRED_CHANNELS.
    Каждый элемент: {channel_id, title, rotate_days}
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT channel_id, title, rotate_days "
            "FROM channels WHERE is_active = TRUE ORDER BY added_at"
        )
    return [dict(r) for r in rows]


async def get_active_channel_ids() -> list[int]:
    """Просто список ID активных каналов — для проверок подписки."""
    channels = await get_active_channels()
    return [c["channel_id"] for c in channels]


async def add_channel(channel_id: int, title: str) -> bool:
    """
    Добавляет канал в список активных.
    Если канал уже есть (но неактивен) — реактивирует.
    Возвращает True если добавлен/реактивирован, False если уже активен.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        existing = await conn.fetchrow(
            "SELECT channel_id, is_active FROM channels WHERE channel_id = $1",
            channel_id,
        )
        if existing:
            if existing["is_active"]:
                return False  # уже активен
            await conn.execute(
                "UPDATE channels SET is_active = TRUE, title = $1, added_at = NOW() "
                "WHERE channel_id = $2",
                title, channel_id,
            )
        else:
            await conn.execute(
                "INSERT INTO channels (channel_id, title, is_active, rotate_days) "
                "VALUES ($1, $2, TRUE, 7)",
                channel_id, title,
            )
    logger.info("Channel added: %s (%s)", channel_id, title)
    return True


async def remove_channel(channel_id: int) -> bool:
    """
    Деактивирует канал — убирает из всех проверок.
    Ссылки и история остаются в архиве.
    Возвращает True если канал найден и деактивирован.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE channels SET is_active = FALSE WHERE channel_id = $1 AND is_active = TRUE",
            channel_id,
        )
    if result == "UPDATE 0":
        return False
    logger.info("Channel removed: %s", channel_id)
    return True


async def set_rotate_period(channel_id: int, days: int) -> bool:
    """Устанавливает период ротации для канала. False если канал не найден."""
    pool = get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE channels SET rotate_days = $1 WHERE channel_id = $2",
            days, channel_id,
        )
    if result == "UPDATE 0":
        return False
    logger.info("Rotate period set: channel=%s days=%d", channel_id, days)
    return True


async def get_channel(channel_id: int) -> Optional[dict]:
    """Возвращает данные канала (активного или нет) или None."""
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT channel_id, title, is_active, rotate_days, added_at "
            "FROM channels WHERE channel_id = $1",
            channel_id,
        )
    return dict(row) if row else None


async def get_channels_with_stats() -> list[dict]:
    """
    Все активные каналы с количеством ссылок за всё время.
    Для панели офферов.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT
                c.channel_id,
                c.title,
                c.rotate_days,
                c.added_at,
                (SELECT COUNT(*) FROM invite_links_archive a
                 WHERE a.channel_id = c.channel_id) +
                (SELECT COUNT(*) FROM invite_links i
                 WHERE i.channel_id = c.channel_id) AS total_links
            FROM channels c
            WHERE c.is_active = TRUE
            ORDER BY c.added_at
            """
        )
    return [dict(r) for r in rows]
