from aiogram.filters import BaseFilter
from aiogram.types import Message, CallbackQuery

import config as cfg


class IsAdmin(BaseFilter):
    """Проверяет что отправитель — администратор из ADMIN_IDS."""

    async def __call__(self, event: Message | CallbackQuery) -> bool:
        user = event.from_user
        return user is not None and user.id in cfg.ADMIN_IDS
