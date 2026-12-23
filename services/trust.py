"""
Балльная система оценки качества аккаунта реферала.

Максимум: 5 баллов
Порог нормального реферала: задаётся в config.py (TRUST_SCORE_MIN)

Критерии:
  +1  есть юзернейм (@username)
  +1  есть аватарка
  +1  аккаунт старый (ID < 8 млрд, создан до ~2023)
  +1  язык интерфейса СНГ (ru, uk, be, kz)
  +1  Telegram Premium
"""

import logging
from dataclasses import dataclass

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import User

logger = logging.getLogger(__name__)

# Языки которые считаем "своими"
_CIS_LANGUAGES = {"ru", "uk", "be", "kz"}

# Граница ID: аккаунты с меньшим ID созданы до ~2024
# Telegram растёт быстро — порог актуален на начало 2025
# ID ~8 млрд соответствует примерно 2023 году регистрации
_OLD_ACCOUNT_ID_THRESHOLD = 8_000_000_000


@dataclass
class TrustResult:
    """Результат проверки — баллы и детали для логирования."""
    score: int
    has_username: bool
    has_avatar: bool
    is_old_account: bool
    is_cis_language: bool
    has_premium: bool

    def breakdown(self) -> str:
        """Читаемое описание баллов для лога и админки."""
        parts = []
        if self.has_username:    parts.append("юзернейм +1")
        if self.has_avatar:      parts.append("аватарка +1")
        if self.is_old_account:  parts.append("старый аккаунт +1")
        if self.is_cis_language: parts.append("язык СНГ +1")
        if self.has_premium:     parts.append("Premium +2")
        return ", ".join(parts) if parts else "нет признаков"


async def calculate_trust_score(bot: Bot, user: User) -> TrustResult:
    """
    Вычисляет trust_score для пользователя.

    Вызывается один раз — в момент когда реферал подписался на каналы.
    Делает один дополнительный API-запрос (проверка аватарки).
    Остальные данные берутся из объекта user который уже есть.
    """
    has_username    = bool(user.username)
    is_old_account  = user.id < _OLD_ACCOUNT_ID_THRESHOLD
    is_cis_language = (user.language_code or "").lower() in _CIS_LANGUAGES
    has_premium     = bool(user.is_premium)

    # Единственный дополнительный API-запрос — проверка аватарки
    has_avatar = False
    try:
        photos = await bot.get_user_profile_photos(user.id, limit=1)
        has_avatar = photos.total_count > 0
    except TelegramBadRequest as e:
        logger.warning("Cannot check avatar for user %s: %s", user.id, e)
    except Exception as e:
        logger.error("Unexpected error checking avatar for user %s: %s", user.id, e)

    score = sum([
        1 if has_username    else 0,
        1 if has_avatar      else 0,
        1 if is_old_account  else 0,
        1 if is_cis_language else 0,
        1 if has_premium     else 0,
    ])

    result = TrustResult(
        score=score,
        has_username=has_username,
        has_avatar=has_avatar,
        is_old_account=is_old_account,
        is_cis_language=is_cis_language,
        has_premium=has_premium,
    )

    logger.info(
        "Trust check for user %s: %d/6 (%s)",
        user.id, score, result.breakdown()
    )

    return result
