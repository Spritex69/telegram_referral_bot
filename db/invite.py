"""
Инвайт-ссылки: одна активная ссылка на канал + архив.

Правило: на один канал всегда максимум одна активная ссылка.

Команды:
  /setinvite [channel_id] [ссылка] — ручная установка, старую архивирует
  /newinvite [channel_id]          — создать через API, старую архивирует
"""

import logging
from datetime import datetime, timezone
from typing import Optional

from db.connection import get_pool

logger = logging.getLogger(__name__)


async def get_invite_link(channel_id: int) -> Optional[str]:
    """Текущая активная инвайт-ссылка для канала или None."""
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT invite_link FROM invite_links WHERE channel_id = $1",
            channel_id,
        )
    return row["invite_link"] if row else None


async def get_all_invite_links() -> list:
    """Все текущие активные ссылки с метаданными."""
    pool = get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            "SELECT channel_id, invite_link, link_number, created_at "
            "FROM invite_links ORDER BY channel_id"
        )


async def _get_next_link_number(conn, channel_id: int) -> int:
    """Следующий порядковый номер ссылки для канала."""
    archived = await conn.fetchval(
        "SELECT COUNT(*) FROM invite_links_archive WHERE channel_id = $1",
        channel_id,
    )
    has_current = await conn.fetchval(
        "SELECT COUNT(*) FROM invite_links WHERE channel_id = $1",
        channel_id,
    )
    return int(archived) + int(has_current) + 1


async def _count_referrals_since(conn, since: datetime) -> int:
    """Количество новых рефералов за период — приближённая цифра."""
    row = await conn.fetchrow(
        "SELECT COUNT(*) AS cnt FROM users WHERE subscribed_at >= $1 AND is_active = 1",
        since,
    )
    return row["cnt"] if row else 0


async def _archive_current_link(conn, channel_id: int) -> None:
    """
    Архивирует текущую активную ссылку канала если она есть.
    Вызывается внутри транзакции перед установкой новой ссылки.
    """
    old = await conn.fetchrow(
        "SELECT invite_link, link_number, created_at FROM invite_links WHERE channel_id = $1",
        channel_id,
    )
    if not old:
        return

    new_referrals = await _count_referrals_since(conn, old["created_at"])
    await conn.execute(
        """
        INSERT INTO invite_links_archive
            (channel_id, invite_link, link_number, period_start, period_end, new_referrals, note)
        VALUES ($1, $2, $3, $4, NOW(), $5, 'archived')
        """,
        channel_id, old["invite_link"], old["link_number"],
        old["created_at"], new_referrals,
    )
    await conn.execute(
        "DELETE FROM invite_links WHERE channel_id = $1", channel_id
    )
    logger.info(
        "Archived invite link №%s for channel=%s (referrals=%d)",
        old["link_number"], channel_id, new_referrals,
    )


async def set_invite_link(channel_id: int, invite_link: str) -> int:
    """
    /setinvite — ручная установка ссылки.
    Архивирует старую, сохраняет новую.
    Возвращает номер новой ссылки.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await _archive_current_link(conn, channel_id)
            number = await _get_next_link_number(conn, channel_id)
            await conn.execute(
                """
                INSERT INTO invite_links (channel_id, invite_link, link_number, created_at)
                VALUES ($1, $2, $3, NOW())
                """,
                channel_id, invite_link, number,
            )
    logger.info("Manual invite link №%d set: channel=%s", number, channel_id)
    return number


async def create_invite_link(bot, channel_id: int) -> tuple[str, int]:
    """
    /newinvite — создаёт ссылку через Telegram API.
    Архивирует старую, сохраняет новую.
    Возвращает (invite_link, номер).
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await _archive_current_link(conn, channel_id)
            number = await _get_next_link_number(conn, channel_id)
            link_name = f"Bot Traffic №{number}"

            new = await bot.create_chat_invite_link(
                channel_id,
                name=link_name,
                creates_join_request=False,
            )

            await conn.execute(
                """
                INSERT INTO invite_links (channel_id, invite_link, link_number, created_at)
                VALUES ($1, $2, $3, NOW())
                """,
                channel_id, new.invite_link, number,
            )

    logger.info("API invite link №%d created: channel=%s", number, channel_id)
    return new.invite_link, number


async def get_invite_history(channel_id: int, limit: int = 10) -> list:
    """История архивных ссылок для канала — от новых к старым."""
    pool = get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            """
            SELECT id, channel_id, invite_link, link_number,
                   period_start, period_end, new_referrals, note
            FROM invite_links_archive
            WHERE channel_id = $1
            ORDER BY period_end DESC
            LIMIT $2
            """,
            channel_id, limit,
        )


async def get_invite_links_for_channels(channel_ids: list[int]) -> dict[int, str]:
    """
    Возвращает {channel_id: invite_link} для списка каналов.
    Каналы без ссылки не попадают в словарь.
    """
    if not channel_ids:
        return {}
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT channel_id, invite_link FROM invite_links "
            "WHERE channel_id = ANY($1::bigint[])",
            channel_ids,
        )
    return {r["channel_id"]: r["invite_link"] for r in rows}
