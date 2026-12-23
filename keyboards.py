from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder
from aiogram.types import InlineKeyboardMarkup, ReplyKeyboardMarkup
from aiogram.filters.callback_data import CallbackData

import config as cfg


# ---------------------------------------------------------------------------
# CallbackData-классы
# ---------------------------------------------------------------------------

class WithdrawCb(CallbackData, prefix="withdraw"):
    amount: int


class AdminListCb(CallbackData, prefix="adm_list"):
    offset: int


class ArchiveCb(CallbackData, prefix="adm_arch"):
    offset: int


class OrderActionCb(CallbackData, prefix="order"):
    order_id: int
    action: str  # approve | reject | paid


class PendingListCb(CallbackData, prefix="adm_pending"):
    pass


class MyRefsCb(CallbackData, prefix="my_refs"):
    page: int = 0


class CheckRefsCb(CallbackData, prefix="checkrefs"):
    user_id: int


class FreezeDetailCb(CallbackData, prefix="freeze_detail"):
    pass


class PendingRefActionCb(CallbackData, prefix="pendref"):
    referrer_id: int
    referee_id:  int
    action:      str  # approve | reject


# ---------------------------------------------------------------------------
# Клавиатуры пользователя
# ---------------------------------------------------------------------------

def get_main_menu(is_admin: bool = False) -> ReplyKeyboardMarkup:
    builder = ReplyKeyboardBuilder()
    builder.button(text="👤 Профиль")
    builder.button(text="💎 Вывод")
    builder.button(text="👥 Мои рефералы")
    builder.button(text="❓ Помощь")
    if is_admin:
        builder.button(text="⚙️ Админ панель")
        builder.button(text="🔍 Найти юзера")
    builder.adjust(2)
    return builder.as_markup(resize_keyboard=True)


def get_help_kb() -> InlineKeyboardMarkup | None:
    if not cfg.ADMIN_USERNAME:
        return None
    builder = InlineKeyboardBuilder()
    builder.button(text="💬 Написать в поддержку", url=f"https://t.me/{cfg.ADMIN_USERNAME}")
    return builder.as_markup()


def get_profile_kb(has_frozen: bool = False) -> InlineKeyboardMarkup | None:
    if not has_frozen:
        return None
    builder = InlineKeyboardBuilder()
    builder.button(text="🧊 Детализация заморозки", callback_data=FreezeDetailCb())
    return builder.as_markup()


def get_pending_ref_kb(referrer_id: int, referee_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ Одобрить",
        callback_data=PendingRefActionCb(referrer_id=referrer_id, referee_id=referee_id, action="approve"),
    )
    builder.button(
        text="❌ Отклонить",
        callback_data=PendingRefActionCb(referrer_id=referrer_id, referee_id=referee_id, action="reject"),
    )
    builder.adjust(2)
    return builder.as_markup()


def get_my_refs_keyboard(page: int, total: int, page_size: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if page > 0:
        builder.button(text="⬅️ Назад", callback_data=MyRefsCb(page=page - 1))
    if (page + 1) * page_size < total:
        builder.button(text="Вперёд ➡️", callback_data=MyRefsCb(page=page + 1))
    builder.adjust(2)
    return builder.as_markup()


def get_user_found_kb(user_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="👥 Посмотреть рефералов",
        callback_data=CheckRefsCb(user_id=user_id),
    )
    return builder.as_markup()


def get_sub_keyboard(missing_channels: list[dict]) -> InlineKeyboardMarkup:
    """
    Клавиатура подписки — показывает только недостающие каналы.
    missing_channels: список {channel_id, title, invite_link (или None)}
    """
    builder = InlineKeyboardBuilder()
    for i, ch in enumerate(missing_channels, start=1):
        link = ch.get("invite_link") or f"https://t.me/c/{str(ch['channel_id']).replace('-100', '')}"
        title = ch.get("title") or f"Канал {i}"
        builder.button(text=f"📢 {title}", url=link)
    builder.button(text=cfg.BTN_CHECK_SUB, callback_data="check_subs")
    builder.adjust(1)
    return builder.as_markup()


def get_withdraw_keyboard(available: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for amount in [15, 25, 50, 100]:
        if available >= amount:
            builder.button(text=f"💎 {amount}", callback_data=WithdrawCb(amount=amount))
        else:
            builder.button(text=f"❌ {amount}", callback_data="low_balance")
    builder.adjust(2)
    return builder.as_markup()


# ---------------------------------------------------------------------------
# Клавиатуры админа
# ---------------------------------------------------------------------------

def get_admin_main_kb(has_pending: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if has_pending:
        builder.button(
            text="🔔 Необработанные заявки",
            callback_data=PendingListCb(),
        )
    builder.button(text="👥 Список юзеров", callback_data=AdminListCb(offset=0))
    builder.button(text="💰 ТОП Баланс",    callback_data="adm_top_bal")
    builder.button(text="🔥 ТОП Рефы",      callback_data="adm_top_ref")
    builder.button(text="🗂 Архив заявок",  callback_data=ArchiveCb(offset=0))
    builder.button(text="📢 Офферы",        callback_data="adm_offers")  # вместо Инвайт-ссылок
    builder.adjust(1)
    return builder.as_markup()


def get_back_to_menu_kb() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🏠 Меню", callback_data="adm_back")
    return builder.as_markup()


def get_pagination_kb(offset: int, total: int, limit: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if offset > 0:
        builder.button(text="⬅️ Назад", callback_data=AdminListCb(offset=max(0, offset - limit)))
    if offset + limit < total:
        builder.button(text="Вперед ➡️", callback_data=AdminListCb(offset=offset + limit))
    builder.button(text="🏠 Меню", callback_data="adm_back")
    builder.adjust(2)
    return builder.as_markup()


def get_archive_pagination_kb(offset: int, total: int, limit: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if offset > 0:
        builder.button(text="⬅️ Назад", callback_data=ArchiveCb(offset=max(0, offset - limit)))
    if offset + limit < total:
        builder.button(text="Вперед ➡️", callback_data=ArchiveCb(offset=offset + limit))
    builder.button(text="🏠 Меню", callback_data="adm_back")
    builder.adjust(2)
    return builder.as_markup()


def get_order_kb(order_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ Одобрить",
        callback_data=OrderActionCb(order_id=order_id, action="approve"),
    )
    builder.button(
        text="❌ Отклонить",
        callback_data=OrderActionCb(order_id=order_id, action="reject"),
    )
    builder.adjust(2)
    return builder.as_markup()


def get_paid_kb(order_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="💸 Отметить оплаченной",
        callback_data=OrderActionCb(order_id=order_id, action="paid"),
    )
    return builder.as_markup()
