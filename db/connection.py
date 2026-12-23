"""
Пул соединений asyncpg.
"""

import logging
from typing import Optional

import asyncpg

import config as cfg

logger = logging.getLogger(__name__)

_pool: Optional[asyncpg.Pool] = None


async def init_db() -> None:
    global _pool
    _pool = await asyncpg.create_pool(
        cfg.DATABASE_URL,
        min_size=2,
        max_size=10,
        command_timeout=30,
    )
    logger.info("asyncpg pool created (min=2, max=10)")
    await _run_migrations()
    logger.info("Database initialised")


async def close_db() -> None:
    global _pool
    if _pool:
        await _pool.close()
        _pool = None
        logger.info("asyncpg pool closed")


def get_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("Database pool is not initialised. Call init_db() first.")
    return _pool


async def _run_migrations() -> None:
    async with _pool.acquire() as conn:
        async with conn.transaction():

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id        BIGINT   PRIMARY KEY,
                    referrer_id    BIGINT,
                    balance        INTEGER  NOT NULL DEFAULT 0,
                    frozen_balance INTEGER  NOT NULL DEFAULT 0,
                    is_active      SMALLINT NOT NULL DEFAULT 0,
                    first_name     TEXT     NOT NULL DEFAULT '',
                    username       TEXT     NOT NULL DEFAULT '',
                    trust_score    SMALLINT NOT NULL DEFAULT -1,
                    subscribed_at  TIMESTAMPTZ
                )
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS orders (
                    order_id   BIGSERIAL PRIMARY KEY,
                    user_id    BIGINT    NOT NULL,
                    amount     INTEGER   NOT NULL,
                    status     TEXT      NOT NULL DEFAULT 'pending',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS referral_rewards (
                    id                BIGSERIAL PRIMARY KEY,
                    referrer_id       BIGINT   NOT NULL,
                    referee_id        BIGINT   NOT NULL,
                    paid_stars        INTEGER  NOT NULL DEFAULT 0,
                    frozen_stars      INTEGER  NOT NULL DEFAULT 0,
                    forgiveness_count SMALLINT NOT NULL DEFAULT 0,
                    staking_days      INTEGER  NOT NULL DEFAULT 0,
                    UNIQUE (referrer_id, referee_id)
                )
            """)

            # Миграция: staking_days для существующих БД
            await conn.execute("""
                DO $$ BEGIN
                    ALTER TABLE referral_rewards
                        ADD COLUMN staking_days INTEGER NOT NULL DEFAULT 0;
                EXCEPTION WHEN duplicate_column THEN NULL;
                END $$
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS frozen_penalties (
                    id          BIGSERIAL PRIMARY KEY,
                    referrer_id BIGINT   NOT NULL,
                    referee_id  BIGINT   NOT NULL,
                    amount      INTEGER  NOT NULL,
                    unfrozen_50 SMALLINT NOT NULL DEFAULT 0,
                    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS pending_referrals (
                    id          BIGSERIAL PRIMARY KEY,
                    referrer_id BIGINT   NOT NULL,
                    referee_id  BIGINT   NOT NULL,
                    trust_score SMALLINT NOT NULL,
                    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE (referrer_id, referee_id)
                )
            """)

            # channels — динамический список каналов (офферов)
            # rotate_days — период ротации инвайт-ссылки (дефолт 7)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS channels (
                    channel_id  BIGINT  PRIMARY KEY,
                    title       TEXT    NOT NULL DEFAULT '',
                    is_active   BOOLEAN NOT NULL DEFAULT TRUE,
                    rotate_days INTEGER NOT NULL DEFAULT 7,
                    added_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)

            # invite_links — одна активная ссылка на канал
            # link_number — порядковый номер ссылки (Bot Traffic №N)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS invite_links (
                    channel_id  BIGINT  PRIMARY KEY,
                    invite_link TEXT    NOT NULL,
                    link_number INTEGER NOT NULL DEFAULT 1,
                    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)

            # invite_links_archive — история всех ссылок
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS invite_links_archive (
                    id            BIGSERIAL PRIMARY KEY,
                    channel_id    BIGINT  NOT NULL,
                    invite_link   TEXT    NOT NULL,
                    link_number   INTEGER NOT NULL DEFAULT 1,
                    period_start  TIMESTAMPTZ NOT NULL,
                    period_end    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    new_referrals INTEGER NOT NULL DEFAULT 0,
                    note          TEXT
                )
            """)

            # Миграция: добавляем link_number если таблицы уже существуют
            # (для тех у кого бот уже задеплоен)
            await conn.execute("""
                DO $$ BEGIN
                    ALTER TABLE invite_links ADD COLUMN link_number INTEGER NOT NULL DEFAULT 1;
                EXCEPTION WHEN duplicate_column THEN NULL;
                END $$
            """)
            await conn.execute("""
                DO $$ BEGIN
                    ALTER TABLE invite_links_archive ADD COLUMN link_number INTEGER NOT NULL DEFAULT 1;
                EXCEPTION WHEN duplicate_column THEN NULL;
                END $$
            """)
            await conn.execute("""
                DO $$ BEGIN
                    ALTER TABLE channels ADD COLUMN title TEXT NOT NULL DEFAULT '';
                EXCEPTION WHEN duplicate_column THEN NULL;
                END $$
            """)
            await conn.execute("""
                DO $$ BEGIN
                    ALTER TABLE channels ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT TRUE;
                EXCEPTION WHEN duplicate_column THEN NULL;
                END $$
            """)
            await conn.execute("""
                DO $$ BEGIN
                    ALTER TABLE channels ADD COLUMN added_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
                EXCEPTION WHEN duplicate_column THEN NULL;
                END $$
            """)

            # Индексы
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_users_referrer  ON users(referrer_id)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_users_active    ON users(is_active)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_orders_status   ON orders(status)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_orders_user     ON orders(user_id)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_rr_referrer     ON referral_rewards(referrer_id)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_fp_referrer     ON frozen_penalties(referrer_id)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pr_referrer     ON pending_referrals(referrer_id)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ila_channel     ON invite_links_archive(channel_id)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_channels_active ON channels(is_active)"
            )

    logger.info("Migrations applied")
