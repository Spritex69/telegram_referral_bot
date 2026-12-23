import asyncio
import logging
import os
from aiohttp import web

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage

import config as cfg
import db
from routers import user as user_router
from routers import admin_router
from services.scheduler import start_scheduler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def _health(request: web.Request) -> web.Response:
    """Минимальный health-check эндпоинт для Koyeb."""
    return web.Response(text="ok")


async def _start_health_server() -> None:
    """
    Запускает HTTP-сервер на порту из PORT (Koyeb задаёт автоматически).
    Локально переменная не задана → сервер не запускается.

    Запускается ДО init_db чтобы Koyeb не считал сервис недоступным
    пока идёт подключение к PostgreSQL.
    """
    port_str = os.getenv("PORT")
    if not port_str:
        return
    port = int(port_str)
    app = web.Application()
    app.router.add_get("/", _health)
    app.router.add_get("/health", _health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info("Health server started on port %d", port)


async def main() -> None:
    bot = Bot(token=cfg.BOT_TOKEN)
    dp  = Dispatcher(storage=MemoryStorage())

    # 1. Health-сервер первым — Koyeb сразу видит сервис живым
    await _start_health_server()

    # 2. БД — после health-сервера, подключение к Neon может занять секунды
    await db.init_db()

    me = await bot.get_me()
    user_router.bot_username = me.username
    logger.info("Bot @%s started", me.username)

    dp.include_router(admin_router.router)
    dp.include_router(user_router.router)

    scheduler_task = asyncio.create_task(
        start_scheduler(bot),
        name="scheduler",
    )

    try:
        await dp.start_polling(bot)
    finally:
        scheduler_task.cancel()
        try:
            await scheduler_task
        except asyncio.CancelledError:
            pass
        await db.close_db()
        await bot.session.close()
        logger.info("Bot stopped")


if __name__ == "__main__":
    asyncio.run(main())
