import logging
from typing import Optional

from aiogram import Router, Bot, types, F
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

import config as cfg
import db
from constants import ORDER_EMOJI, ORDER_LABEL
from filters import IsAdmin
from keyboards import (
    AdminListCb,
    ArchiveCb,
    CheckRefsCb,
    OrderActionCb,
    PendingListCb,
    PendingRefActionCb,
    get_admin_main_kb,
    get_archive_pagination_kb,
    get_back_to_menu_kb,
    get_order_kb,
    get_paid_kb,
    get_pagination_kb,
    get_user_found_kb,
)

logger = logging.getLogger(__name__)

router = Router()
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())


class AdminSearch(StatesGroup):
    waiting_for_query = State()


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------

async def build_panel_text(count: int, total: int) -> tuple[str, bool]:
    pending  = await db.get_pending_orders()
    approved = await db.get_approved_orders()
    pending_refs_count = await db.get_pending_referrals_count()
    has_active = bool(pending or approved or pending_refs_count)

    text = (
        f"📊 <b>АДМИН-ПАНЕЛЬ</b>\n\n"
        f"👤 Юзеров: <code>{count}</code>\n"
        f"💰 Всего Stars: <code>{total}</code>"
    )
    if pending or approved:
        text += f"\n\n🔔 Необработанных заявок: <code>{len(pending) + len(approved)}</code>"
    if pending_refs_count:
        text += f"\n🔍 Рефералов на модерации: <code>{pending_refs_count}</code>"

    return text, has_active


async def notify_user(bot: Bot, user_id: int, text: str) -> None:
    from services.notifications import safe_send
    await safe_send(bot, user_id, text, parse_mode="HTML")


# ---------------------------------------------------------------------------
# Главная панель
# ---------------------------------------------------------------------------

@router.message(F.text == "⚙️ Админ панель")
@router.message(Command("admin"))
async def admin_main(message: types.Message) -> None:
    count, total = await db.get_admin_stats()
    text, has_active = await build_panel_text(count, total)
    await message.answer(text, reply_markup=get_admin_main_kb(has_active), parse_mode="HTML")


@router.callback_query(F.data == "adm_back")
async def admin_back_cb(callback: types.CallbackQuery) -> None:
    count, total = await db.get_admin_stats()
    text, has_active = await build_panel_text(count, total)
    if callback.message:
        await callback.message.edit_text(
            text, reply_markup=get_admin_main_kb(has_active), parse_mode="HTML"
        )
    await callback.answer()


# ---------------------------------------------------------------------------
# Необработанные заявки
# ---------------------------------------------------------------------------

@router.callback_query(PendingListCb.filter())
async def pending_list_cb(callback: types.CallbackQuery, bot: Bot) -> None:
    pending  = await db.get_pending_orders()
    approved = await db.get_approved_orders()

    if not pending and not approved:
        await callback.answer("Все заявки обработаны!", show_alert=True)
        return

    await callback.answer()

    for o in pending:
        user_label = db.format_user(o["first_name"], o["username"], o["user_id"])
        await bot.send_message(
            callback.from_user.id,
            cfg.MSG_ADMIN_NEW_ORDER.format(
                order_id=o["order_id"], info=user_label, amount=o["amount"]
            ),
            reply_markup=get_order_kb(o["order_id"]),
            parse_mode="HTML",
        )

    for o in approved:
        user_label = db.format_user(o["first_name"], o["username"], o["user_id"])
        await bot.send_message(
            callback.from_user.id,
            cfg.MSG_ADMIN_NEW_ORDER.format(
                order_id=o["order_id"], info=user_label, amount=o["amount"]
            ) + "\n\n✅ <i>Одобрено — отправьте подарок и нажмите Оплачено</i>",
            reply_markup=get_paid_kb(o["order_id"]),
            parse_mode="HTML",
        )


# ---------------------------------------------------------------------------
# Обработка заявок
# ---------------------------------------------------------------------------

@router.callback_query(OrderActionCb.filter())
async def order_action_cb(
    callback: types.CallbackQuery,
    callback_data: OrderActionCb,
    bot: Bot,
) -> None:
    order_id = callback_data.order_id
    action   = callback_data.action

    if action == "approve":
        result = await db.approve_order(order_id)
        if result is None:
            await callback.answer("Заявка уже обработана.", show_alert=True)
            return
        user_id, amount = result
        await notify_user(bot, user_id, cfg.MSG_ORDER_APPROVED.format(order_id=order_id, amount=amount))
        if callback.message:
            await callback.message.edit_text(
                callback.message.text + "\n\n✅ <i>Одобрено — отправьте подарок и нажмите Оплачено</i>",
                reply_markup=get_paid_kb(order_id),
                parse_mode="HTML",
            )

    elif action == "paid":
        result = await db.mark_order_paid(order_id)
        if result is None:
            await callback.answer("Заявка уже обработана.", show_alert=True)
            return
        user_id, amount = result
        await notify_user(bot, user_id, cfg.MSG_ORDER_PAID.format(order_id=order_id, amount=amount))
        if callback.message:
            await callback.message.edit_text(
                callback.message.text + "\n\n💸 <i>Оплачено — заявка закрыта</i>",
                reply_markup=None,
                parse_mode="HTML",
            )

    elif action == "reject":
        result = await db.reject_order(order_id)
        if result is None:
            await callback.answer("Заявка уже обработана.", show_alert=True)
            return
        user_id, amount = result
        await notify_user(bot, user_id, cfg.MSG_ORDER_REJECTED.format(order_id=order_id, amount=amount))
        if callback.message:
            await callback.message.edit_text(
                callback.message.text + "\n\n❌ <i>Отклонено — звёзды возвращены</i>",
                reply_markup=None,
                parse_mode="HTML",
            )

    await callback.answer()


# ---------------------------------------------------------------------------
# Списки и топы
# ---------------------------------------------------------------------------

@router.callback_query(AdminListCb.filter())
async def admin_list_cb(callback: types.CallbackQuery, callback_data: AdminListCb) -> None:
    limit  = 20
    offset = max(0, callback_data.offset)
    users  = await db.get_users_paginated(limit, offset)
    total, _ = await db.get_admin_stats()

    lines = "\n".join(
        f"{i}. {db.format_user(u['first_name'], u['username'], u['user_id'])} — {u['balance']} ⭐"
        for i, u in enumerate(users, start=offset + 1)
    )
    text = f"📋 <b>Список юзеров:</b>\n\n{lines}" if lines else "📋 Список пуст."

    if callback.message:
        await callback.message.edit_text(
            text,
            reply_markup=get_pagination_kb(offset, total, limit),
            parse_mode="HTML",
        )
    await callback.answer()


@router.callback_query(F.data == "adm_top_bal")
async def admin_top_bal_cb(callback: types.CallbackQuery) -> None:
    rows  = await db.get_top_by_balance()
    lines = "\n".join(
        f"{i}. {db.format_user(r['first_name'], r['username'], r['user_id'])} — {r['balance']} ⭐"
        for i, r in enumerate(rows, 1)
    )
    text = f"💰 <b>ТОП по балансу:</b>\n\n{lines}" if lines else "Список пуст."
    if callback.message:
        await callback.message.edit_text(text, reply_markup=get_back_to_menu_kb(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "adm_top_ref")
async def admin_top_ref_cb(callback: types.CallbackQuery) -> None:
    rows  = await db.get_top_by_refs()
    lines = "\n".join(
        f"{i}. {db.format_user(r['first_name'], r['username'], r['user_id'])} — {r['cnt']} рефов"
        for i, r in enumerate(rows, 1)
    )
    text = f"🔥 <b>ТОП по рефералам:</b>\n\n{lines}" if lines else "Список пуст."
    if callback.message:
        await callback.message.edit_text(text, reply_markup=get_back_to_menu_kb(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(ArchiveCb.filter())
async def admin_archive_cb(callback: types.CallbackQuery, callback_data: ArchiveCb) -> None:
    limit  = 10
    offset = max(0, callback_data.offset)
    rows   = await db.get_orders_archive(limit, offset)
    total  = await db.get_archive_total()

    if not rows:
        text = "🗂 <b>Архив заявок</b>\n\nПока пусто."
    else:
        lines = []
        for r in rows:
            emoji = ORDER_EMOJI.get(r["status"], "•")
            label = ORDER_LABEL.get(r["status"], r["status"])
            user_label = db.format_user(r["first_name"], r["username"], r["user_id"])
            lines.append(
                f"{emoji} #{r['order_id']} · {r['amount']} ⭐ · {label}\n"
                f"   {user_label}"
            )
        text = f"🗂 <b>Архив заявок</b> ({total} всего):\n\n" + "\n\n".join(lines)

    if callback.message:
        await callback.message.edit_text(
            text,
            reply_markup=get_archive_pagination_kb(offset, total, limit),
            parse_mode="HTML",
        )
    await callback.answer()


# ---------------------------------------------------------------------------
# /checkuser
# ---------------------------------------------------------------------------

@router.message(Command("checkuser"))
async def checkuser_handler(message: types.Message, command: CommandObject) -> None:
    if not command.args:
        await message.answer(
            "Использование:\n"
            "<code>/checkuser @юзернейм</code>\n"
            "<code>/checkuser 123456789</code>",
            parse_mode="HTML",
        )
        return

    arg = command.args.strip()
    row = (
        await db.find_user_by_username(arg)
        if arg.startswith("@") or not arg.isdigit()
        else await db.find_user_by_id(int(arg))
    )

    if row is None:
        await message.answer(cfg.MSG_CHECKUSER_NOT_FOUND)
        return

    user_label = db.format_user(row["first_name"], row["username"], row["user_id"])
    await message.answer(
        cfg.MSG_CHECKUSER_FOUND.format(info=user_label, balance=row["balance"]),
        parse_mode="HTML",
    )


# ---------------------------------------------------------------------------
# /checkrefs — список рефералов
# ---------------------------------------------------------------------------

def _build_referrals_text(user_label: str, referrals: list) -> list[str]:
    total      = len(referrals)
    active     = sum(1 for r in referrals if r["is_active"] == 1)
    suspicious = sum(1 for r in referrals if 0 <= r["trust_score"] < cfg.TRUST_SCORE_MIN)
    unchecked  = sum(1 for r in referrals if r["trust_score"] == -1)
    activators = sum(1 for r in referrals if r["is_active"] == 1 and r["own_refs_count"] > 0)

    header = (
        f"👤 {user_label}\n\n"
        f"📊 <b>Статистика рефералов:</b>\n"
        f"Всего: <code>{total}</code>\n"
        f"✅ Подписаны: <code>{active}</code>\n"
        f"🟢 Из них активных: <code>{activators}</code>\n"
        f"❌ Отписались: <code>{total - active}</code>\n"
        f"⚠️ Подозрительных: <code>{suspicious}</code>\n"
    )
    if unchecked:
        header += f"❓ Не проверено: <code>{unchecked}</code>\n"

    lines = []
    for r in referrals:
        ref_label = db.referral_status(r["is_active"], r["own_refs_count"])
        score = r["trust_score"]
        if score == -1:
            score_str = "❓"
        else:
            stars     = "⭐" * score if score > 0 else "—"
            flag      = " ⚠️" if score < cfg.TRUST_SCORE_MIN else ""
            score_str = f"{score}/6 {stars}{flag}"

        ref_line = db.format_user(r["first_name"] or "", r["username"] or "", r["user_id"])
        lines.append(f"{ref_label}\n{ref_line}\n   Доверие: {score_str}")

    CHUNK  = 15
    result = []
    for idx, chunk in enumerate(
        [lines[i:i + CHUNK] for i in range(0, len(lines), CHUNK)]
    ):
        if idx == 0:
            result.append(header + "\n📋 <b>Список:</b>\n\n" + "\n\n".join(chunk))
        else:
            result.append(f"📋 <b>Продолжение ({idx + 1}):</b>\n\n" + "\n\n".join(chunk))
    return result


@router.message(Command("checkrefs"))
async def checkrefs_handler(message: types.Message, command: CommandObject) -> None:
    if not command.args:
        await message.answer(
            "Использование:\n"
            "<code>/checkrefs @юзернейм</code>\n"
            "<code>/checkrefs 123456789</code>",
            parse_mode="HTML",
        )
        return

    arg = command.args.strip()
    row = (
        await db.find_user_by_username(arg)
        if arg.startswith("@") or not arg.isdigit()
        else await db.find_user_by_id(int(arg))
    )

    if row is None:
        await message.answer(cfg.MSG_CHECKUSER_NOT_FOUND)
        return

    referrer_id = row["user_id"]
    referrals   = await db.get_referrals_detailed(referrer_id)
    user_label  = db.format_user(row["first_name"], row["username"], referrer_id)

    if not referrals:
        await message.answer(f"👤 {user_label}\n\n📋 Рефералов нет.", parse_mode="HTML")
        return

    for text in _build_referrals_text(user_label, referrals):
        await message.answer(text, parse_mode="HTML")


# ---------------------------------------------------------------------------
# 🔍 Поиск — FSM
# ---------------------------------------------------------------------------

@router.message(F.text == "🔍 Найти юзера")
async def search_user_start(message: types.Message, state: FSMContext) -> None:
    await state.set_state(AdminSearch.waiting_for_query)
    await message.answer(
        "🔍 <b>Поиск пользователя</b>\n\n"
        "Введите <code>@юзернейм</code> или числовой <code>ID</code>:\n\n"
        "Для отмены напишите /cancel",
        parse_mode="HTML",
    )


@router.message(Command("cancel"), AdminSearch.waiting_for_query)
async def search_cancel(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("❌ Поиск отменён.")


@router.message(AdminSearch.waiting_for_query)
async def search_user_query(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    arg = (message.text or "").strip()
    if not arg:
        await message.answer("❌ Пустой запрос.")
        return

    row = (
        await db.find_user_by_username(arg)
        if arg.startswith("@") or not arg.isdigit()
        else await db.find_user_by_id(int(arg))
    )

    if row is None:
        await message.answer(cfg.MSG_CHECKUSER_NOT_FOUND)
        return

    referrals   = await db.get_referrals_detailed(row["user_id"])
    total_refs  = len(referrals)
    active_refs = sum(1 for r in referrals if r["is_active"] == 1)
    user_label  = db.format_user(row["first_name"], row["username"], row["user_id"])
    subscribed  = str(row["subscribed_at"])[:16] if row["subscribed_at"] else "неизвестно"

    text = (
        f"🔍 <b>Пользователь найден</b>\n\n"
        f"👤 {user_label}\n"
        f"💰 Баланс: <code>{row['balance']}</code> Stars\n"
        f"📅 В боте с: {subscribed}\n"
        f"👥 Рефералов: {total_refs} (активных: {active_refs})"
    )
    await message.answer(
        text,
        reply_markup=get_user_found_kb(row["user_id"]) if total_refs > 0 else None,
        parse_mode="HTML",
    )


@router.callback_query(CheckRefsCb.filter())
async def checkrefs_inline_cb(callback: types.CallbackQuery, callback_data: CheckRefsCb) -> None:
    user_id   = callback_data.user_id
    referrals = await db.get_referrals_detailed(user_id)
    row       = await db.find_user_by_id(user_id)

    if not row:
        await callback.answer("Пользователь не найден.", show_alert=True)
        return
    if not referrals:
        await callback.answer("У этого пользователя нет рефералов.", show_alert=True)
        return

    user_label = db.format_user(row["first_name"], row["username"], user_id)
    for text in _build_referrals_text(user_label, referrals):
        await callback.message.answer(text, parse_mode="HTML")
    await callback.answer()


# ---------------------------------------------------------------------------
# Модерация подозрительных рефералов
# ---------------------------------------------------------------------------

@router.callback_query(PendingRefActionCb.filter())
async def pending_ref_action_cb(
    callback: types.CallbackQuery,
    callback_data: PendingRefActionCb,
    bot: Bot,
) -> None:
    referrer_id = callback_data.referrer_id
    referee_id  = callback_data.referee_id
    action      = callback_data.action

    ref_row   = await db.find_user_by_id(referee_id)
    rer_row   = await db.find_user_by_id(referrer_id)

    ref_label = db.format_user(
        ref_row["first_name"] if ref_row else "",
        ref_row["username"]   if ref_row else "",
        referee_id,
    )
    rer_label = db.format_user(
        rer_row["first_name"] if rer_row else "",
        rer_row["username"]   if rer_row else "",
        referrer_id,
    )

    if action == "approve":
        ok = await db.approve_pending_referral(referrer_id, referee_id)
        if not ok:
            await callback.answer("Уже обработано.", show_alert=True)
            return

        initial = cfg.STAKING_SCHEDULE[-1][1]  # = 2 Stars (день 0)
        await notify_user(
            bot, referrer_id,
            cfg.MSG_REFERRAL_APPROVED_REFERRER.format(info=ref_label, initial=initial),
        )
        if callback.message:
            await callback.message.edit_text(
                callback.message.text + f"\n\n✅ <i>Одобрено — +{initial}⭐ начислено рефереру</i>",
                reply_markup=None,
                parse_mode="HTML",
            )
        logger.info("Pending referral approved: referrer=%s referee=%s", referrer_id, referee_id)

    elif action == "reject":
        ok = await db.reject_pending_referral(referrer_id, referee_id)
        if not ok:
            await callback.answer("Уже обработано.", show_alert=True)
            return

        await notify_user(
            bot, referrer_id,
            cfg.MSG_REFERRAL_REJECTED_REFERRER.format(info=ref_label),
        )
        if callback.message:
            await callback.message.edit_text(
                callback.message.text + "\n\n❌ <i>Отклонено — реферал деактивирован</i>",
                reply_markup=None,
                parse_mode="HTML",
            )
        logger.info("Pending referral rejected: referrer=%s referee=%s", referrer_id, referee_id)

    await callback.answer()


# ---------------------------------------------------------------------------
# Ручное управление базой
# ---------------------------------------------------------------------------

def _parse_two_ints(args: str | None) -> Optional[tuple[int, int]]:
    if not args:
        return None
    parts = args.strip().split()
    if len(parts) != 2:
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


@router.message(Command("setbalance"))
async def cmd_set_balance(message: types.Message, command: CommandObject) -> None:
    parsed = _parse_two_ints(command.args)
    if not parsed:
        await message.answer("Использование: <code>/setbalance &lt;user_id&gt; &lt;amount&gt;</code>", parse_mode="HTML")
        return
    user_id, amount = parsed
    if amount < 0:
        await message.answer("❌ Баланс не может быть отрицательным.")
        return
    ok = await db.admin_set_balance(user_id, amount)
    if not ok:
        await message.answer(f"❌ Пользователь <code>{user_id}</code> не найден.", parse_mode="HTML")
        return
    await message.answer(f"✅ Баланс <code>{user_id}</code> → <b>{amount}⭐</b>", parse_mode="HTML")
    logger.info("Admin %s set_balance user=%s amount=%s", message.from_user.id, user_id, amount)


@router.message(Command("addbalance"))
async def cmd_add_balance(message: types.Message, command: CommandObject) -> None:
    parsed = _parse_two_ints(command.args)
    if not parsed:
        await message.answer(
            "Использование: <code>/addbalance &lt;user_id&gt; &lt;delta&gt;</code>\n"
            "delta может быть отрицательным",
            parse_mode="HTML",
        )
        return
    user_id, delta = parsed
    new_balance = await db.admin_add_balance(user_id, delta)
    if new_balance is None:
        await message.answer(f"❌ Пользователь <code>{user_id}</code> не найден.", parse_mode="HTML")
        return
    sign = "+" if delta >= 0 else ""
    await message.answer(
        f"✅ Баланс <code>{user_id}</code>: {sign}{delta}⭐ → теперь <b>{new_balance}⭐</b>",
        parse_mode="HTML",
    )


@router.message(Command("setreferrer"))
async def cmd_set_referrer(message: types.Message, command: CommandObject) -> None:
    parsed = _parse_two_ints(command.args)
    if not parsed:
        await message.answer(
            "Использование: <code>/setreferrer &lt;user_id&gt; &lt;referrer_id&gt;</code>\n"
            "referrer_id = 0 чтобы убрать реферера",
            parse_mode="HTML",
        )
        return
    user_id, ref_id = parsed
    new_ref = None if ref_id == 0 else ref_id
    ok = await db.admin_set_referrer(user_id, new_ref)
    if not ok:
        await message.answer(
            f"❌ Пользователь <code>{user_id}</code> не найден или самореферал.",
            parse_mode="HTML",
        )
        return
    ref_str = f"<code>{new_ref}</code>" if new_ref else "убран"
    await message.answer(f"✅ Реферер <code>{user_id}</code> → {ref_str}", parse_mode="HTML")


@router.message(Command("settrust"))
async def cmd_set_trust(message: types.Message, command: CommandObject) -> None:
    parsed = _parse_two_ints(command.args)
    if not parsed:
        await message.answer(
            f"Использование: <code>/settrust &lt;user_id&gt; &lt;score 0–6&gt;</code>\n"
            f"Порог: {cfg.TRUST_SCORE_MIN} и ниже = ⚠️",
            parse_mode="HTML",
        )
        return
    user_id, score = parsed
    ok = await db.admin_set_trust(user_id, score)
    if not ok:
        await message.answer("❌ Пользователь не найден или score вне диапазона 0–6.", parse_mode="HTML")
        return
    flag = " ⚠️ подозрительный" if score < cfg.TRUST_SCORE_MIN else " ✅ надёжный"
    await message.answer(f"✅ Trust score <code>{user_id}</code> → <b>{score}/6</b>{flag}", parse_mode="HTML")


@router.message(Command("setactive"))
async def cmd_set_active(message: types.Message, command: CommandObject) -> None:
    parsed = _parse_two_ints(command.args)
    if not parsed or parsed[1] not in (0, 1):
        await message.answer(
            "Использование: <code>/setactive &lt;user_id&gt; &lt;0|1&gt;</code>",
            parse_mode="HTML",
        )
        return
    user_id, flag = parsed
    ok = await db.admin_set_active(user_id, bool(flag))
    if not ok:
        await message.answer(f"❌ Пользователь <code>{user_id}</code> не найден.", parse_mode="HTML")
        return
    status = "🟢 подписан" if flag else "🔴 отписан"
    await message.answer(f"✅ Статус <code>{user_id}</code> → {status}", parse_mode="HTML")


@router.message(Command("deleteorder"))
async def cmd_delete_order(message: types.Message, command: CommandObject) -> None:
    if not command.args or not command.args.strip().isdigit():
        await message.answer("Использование: <code>/deleteorder &lt;order_id&gt;</code>", parse_mode="HTML")
        return
    order_id = int(command.args.strip())
    result = await db.admin_delete_order(order_id)
    if not result:
        await message.answer(f"❌ Заявка <code>{order_id}</code> не найдена.", parse_mode="HTML")
        return
    refund_line = (
        f"\n💫 <b>{result['refunded']}⭐ возвращено</b> на баланс."
        if result["refunded"]
        else f"\nВозврат не требовался (статус: {result['status']})."
    )
    await message.answer(f"✅ Заявка <code>{order_id}</code> удалена.{refund_line}", parse_mode="HTML")


@router.message(Command("dbhelp"))
async def cmd_dbhelp(message: types.Message) -> None:
    await message.answer(
        "🛠 <b>Команды управления базой</b>\n\n"
        "<code>/setbalance &lt;user_id&gt; &lt;amount&gt;</code> — установить баланс\n\n"
        "<code>/addbalance &lt;user_id&gt; &lt;delta&gt;</code> — добавить/вычесть\n\n"
        "<code>/setreferrer &lt;user_id&gt; &lt;ref_id&gt;</code> — сменить реферера (0 = убрать)\n\n"
        f"<code>/settrust &lt;user_id&gt; &lt;0–6&gt;</code> — trust score (порог: {cfg.TRUST_SCORE_MIN})\n\n"
        "<code>/setactive &lt;user_id&gt; &lt;0|1&gt;</code> — статус подписки\n\n"
        "<code>/deleteorder &lt;order_id&gt;</code> — удалить заявку\n\n"
        "<code>/checkuser</code>, <code>/checkrefs</code> — поиск\n\n"
        "<b>Управление офферами:</b>\n"
        "<code>/addchannel &lt;channel_id&gt;</code> — добавить канал\n\n"
        "<code>/delchannel &lt;channel_id&gt;</code> — удалить канал\n\n"
        "<code>/setinvite &lt;channel_id&gt; &lt;ссылка&gt;</code> — ручная ссылка\n\n"
        "<code>/newinvite &lt;channel_id&gt;</code> — ссылка через API\n\n"
        "<code>/setperiod &lt;channel_id&gt; &lt;дней&gt;</code> — период ротации\n\n"
        "<code>/invitehistory</code> — история ссылок",
        parse_mode="HTML",
    )


# ---------------------------------------------------------------------------
# Офферы и инвайт-ссылки
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "adm_offers")
async def offers_panel_cb(callback: types.CallbackQuery) -> None:
    """Панель офферов — список активных каналов со статистикой."""
    await callback.answer()
    channels = await db.get_channels_with_stats()

    if not channels:
        await callback.message.answer(
            "📢 <b>Офферы</b>\n\n"
            "Каналов пока нет.\n\n"
            "Добавить: <code>/addchannel &lt;channel_id&gt;</code>",
            reply_markup=get_back_to_menu_kb(),
            parse_mode="HTML",
        )
        return

    lines = []
    for i, ch in enumerate(channels, 1):
        title   = ch["title"] or f"ID {ch['channel_id']}"
        period  = ch["rotate_days"]
        links   = ch["total_links"]
        added   = str(ch["added_at"])[:10]
        lines.append(
            f"{i}. <b>{title}</b>\n"
            f"   ID: <code>{ch['channel_id']}</code>\n"
            f"   Ротация: {period} дн. · Ссылок за всё время: {links}\n"
            f"   Добавлен: {added}"
        )

    text = (
        "📢 <b>Офферы (активные каналы)</b>\n\n"
        + "\n\n".join(lines)
        + "\n\n"
        "➕ <code>/addchannel &lt;channel_id&gt;</code>\n"
        "➖ <code>/delchannel &lt;channel_id&gt;</code>\n"
        "🔗 <code>/setinvite &lt;channel_id&gt; &lt;ссылка&gt;</code>\n"
        "🔄 <code>/newinvite &lt;channel_id&gt;</code>\n"
        "⏱ <code>/setperiod &lt;channel_id&gt; &lt;дней&gt;</code>"
    )

    await callback.message.answer(
        text,
        reply_markup=get_back_to_menu_kb(),
        parse_mode="HTML",
    )


@router.message(Command("addchannel"))
async def cmd_add_channel(message: types.Message, bot: Bot) -> None:
    """
    Добавляет канал в список обязательной подписки.
    Бот должен быть администратором канала — иначе не сможет проверять подписку.

    Использование: /addchannel -1001234567890
    """
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2:
        await message.answer(
            "Использование: <code>/addchannel &lt;channel_id&gt;</code>\n\n"
            "channel_id — отрицательное число, например <code>-1001234567890</code>\n"
            "Узнать ID: добавь @userinfobot в канал или перешли сообщение из канала боту @getidsbot",
            parse_mode="HTML",
        )
        return

    try:
        channel_id = int(args[1].strip())
    except ValueError:
        await message.answer("❌ channel_id должен быть числом.", parse_mode="HTML")
        return

    # Пробуем получить название канала через Telegram API
    title = ""
    try:
        chat  = await bot.get_chat(channel_id)
        title = chat.title or ""
    except Exception as e:
        logger.warning("Cannot get chat info for %s: %s", channel_id, e)

    ok = await db.add_channel(channel_id, title)
    if not ok:
        await message.answer(
            f"⚠️ Канал <code>{channel_id}</code> уже активен.",
            parse_mode="HTML",
        )
        return

    display = f"<b>{title}</b> (<code>{channel_id}</code>)" if title else f"<code>{channel_id}</code>"
    await message.answer(
        f"✅ Канал {display} добавлен.\n\n"
        "Теперь все пользователи обязаны на него подписаться.\n"
        "Не забудь установить инвайт-ссылку:\n"
        f"<code>/setinvite {channel_id} https://t.me/+...</code>\n"
        f"или через API: <code>/newinvite {channel_id}</code>",
        parse_mode="HTML",
    )
    logger.info("Admin %s added channel %s (%s)", message.from_user.id, channel_id, title)


@router.message(Command("delchannel"))
async def cmd_del_channel(message: types.Message) -> None:
    """
    Удаляет канал из списка обязательной подписки.
    История ссылок сохраняется.

    Использование: /delchannel -1001234567890
    """
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2:
        await message.answer(
            "Использование: <code>/delchannel &lt;channel_id&gt;</code>",
            parse_mode="HTML",
        )
        return

    try:
        channel_id = int(args[1].strip())
    except ValueError:
        await message.answer("❌ channel_id должен быть числом.", parse_mode="HTML")
        return

    ok = await db.remove_channel(channel_id)
    if not ok:
        await message.answer(
            f"❌ Канал <code>{channel_id}</code> не найден или уже неактивен.",
            parse_mode="HTML",
        )
        return

    await message.answer(
        f"✅ Канал <code>{channel_id}</code> удалён из списка офферов.\n\n"
        "Бот больше не требует подписку на него и не проверяет её.\n"
        "История ссылок сохранена.",
        parse_mode="HTML",
    )
    logger.info("Admin %s removed channel %s", message.from_user.id, channel_id)


@router.message(Command("setinvite"))
async def cmd_setinvite(message: types.Message) -> None:
    """
    Ручная установка инвайт-ссылки. Архивирует старую, сохраняет новую.

    Использование: /setinvite -1001234567890 https://t.me/+xxxxx
    """
    from db.invite import set_invite_link

    args = (message.text or "").split(maxsplit=2)
    if len(args) < 3:
        await message.answer(
            "Использование:\n"
            "<code>/setinvite &lt;channel_id&gt; &lt;ссылка&gt;</code>\n\n"
            "Пример:\n<code>/setinvite -1001234567890 https://t.me/+AbcXyz</code>",
            parse_mode="HTML",
        )
        return

    try:
        channel_id = int(args[1].strip())
    except ValueError:
        await message.answer("❌ channel_id должен быть числом.", parse_mode="HTML")
        return

    invite_link = args[2].strip()
    if not (invite_link.startswith("https://t.me/+") or
            invite_link.startswith("https://t.me/joinchat/")):
        await message.answer(
            "❌ Ссылка должна начинаться с <code>https://t.me/+</code> "
            "или <code>https://t.me/joinchat/</code>",
            parse_mode="HTML",
        )
        return

    # Канал должен быть в списке офферов
    ch = await db.get_channel(channel_id)
    if not ch:
        await message.answer(
            f"❌ Канал <code>{channel_id}</code> не найден в списке офферов.\n"
            f"Сначала добавь его: <code>/addchannel {channel_id}</code>",
            parse_mode="HTML",
        )
        return

    try:
        number = await set_invite_link(channel_id, invite_link)
    except Exception as e:
        await message.answer(f"❌ Ошибка: <code>{e}</code>", parse_mode="HTML")
        return

    await message.answer(
        f"✅ <b>Инвайт-ссылка №{number} сохранена</b>\n\n"
        f"Канал: <code>{channel_id}</code>\n"
        f"Ссылка: <code>{invite_link}</code>",
        parse_mode="HTML",
    )


@router.message(Command("newinvite"))
async def cmd_new_invite(message: types.Message, bot: Bot) -> None:
    """
    Создаёт инвайт-ссылку через Telegram API. Архивирует старую.
    Бот должен быть администратором канала.

    Использование: /newinvite -1001234567890
    """
    from db.invite import create_invite_link

    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2:
        await message.answer(
            "Использование: <code>/newinvite &lt;channel_id&gt;</code>",
            parse_mode="HTML",
        )
        return

    try:
        channel_id = int(args[1].strip())
    except ValueError:
        await message.answer("❌ channel_id должен быть числом.", parse_mode="HTML")
        return

    ch = await db.get_channel(channel_id)
    if not ch:
        await message.answer(
            f"❌ Канал <code>{channel_id}</code> не найден в списке офферов.\n"
            f"Сначала добавь его: <code>/addchannel {channel_id}</code>",
            parse_mode="HTML",
        )
        return

    try:
        invite_link, number = await create_invite_link(bot, channel_id)
    except Exception as e:
        await message.answer(
            f"❌ Не удалось создать ссылку: <code>{e}</code>\n\n"
            "Убедись что бот является администратором канала с правом приглашения.",
            parse_mode="HTML",
        )
        return

    await message.answer(
        f"✅ <b>Инвайт-ссылка №{number} создана</b>\n\n"
        f"Канал: <code>{channel_id}</code>\n"
        f"Ссылка: <code>{invite_link}</code>",
        parse_mode="HTML",
    )


@router.message(Command("setperiod"))
async def cmd_setperiod(message: types.Message) -> None:
    """
    Устанавливает период ротации инвайт-ссылки для конкретного канала.

    Использование: /setperiod -1001234567890 14
    """
    args = (message.text or "").split(maxsplit=2)
    if len(args) < 3:
        await message.answer(
            "Использование: <code>/setperiod &lt;channel_id&gt; &lt;дней&gt;</code>\n\n"
            "Пример: <code>/setperiod -1001234567890 14</code>",
            parse_mode="HTML",
        )
        return

    try:
        channel_id = int(args[1].strip())
        days       = int(args[2].strip())
        if days < 1 or days > 365:
            raise ValueError
    except ValueError:
        await message.answer(
            "❌ channel_id — число, дней — от 1 до 365.",
            parse_mode="HTML",
        )
        return

    ok = await db.set_rotate_period(channel_id, days)
    if not ok:
        await message.answer(
            f"❌ Канал <code>{channel_id}</code> не найден.",
            parse_mode="HTML",
        )
        return

    await message.answer(
        f"✅ Период ротации канала <code>{channel_id}</code> → <b>{days} дн.</b>",
        parse_mode="HTML",
    )


@router.message(Command("invitehistory"))
async def cmd_invite_history(message: types.Message) -> None:
    """История инвайт-ссылок по всем активным каналам."""
    from db.invite import get_invite_history

    channels = await db.get_active_channels()
    if not channels:
        await message.answer("📋 Нет активных каналов.", parse_mode="HTML")
        return

    lines = []
    for ch in channels:
        ch_id   = ch["channel_id"]
        title   = ch["title"] or f"ID {ch_id}"
        history = await get_invite_history(ch_id, limit=5)

        if not history:
            lines.append(f"📢 <b>{title}</b> (<code>{ch_id}</code>)\n   История пуста.")
            continue

        ch_lines = [f"📢 <b>{title}</b> (<code>{ch_id}</code>)"]
        for h in history:
            period_start = str(h["period_start"])[:10]
            period_end   = str(h["period_end"])[:10]
            ch_lines.append(
                f"\n📅 {period_start} — {period_end}\n"
                f"   Ссылка №{h['link_number']} · 👥 {h['new_referrals']} рефералов\n"
                f"   <code>{h['invite_link']}</code>"
            )
        lines.append("\n".join(ch_lines))

    await message.answer(
        "📋 <b>История инвайт-ссылок</b>\n\n" + "\n\n".join(lines),
        parse_mode="HTML",
    )


# ---------------------------------------------------------------------------
# /setinvite — ручная установка ссылки без Telegram API
# ---------------------------------------------------------------------------

@router.message(Command("setinvite"))
async def cmd_setinvite(message: types.Message) -> None:
    """
    Ручная установка инвайт-ссылки для канала.
    Используется когда бот НЕ является администратором канала,
    но оффер передал готовую ссылку.

    Использование:
        /setinvite -1001234567890 https://t.me/+xxxxx
    """
    from db.invite import set_invite_link

    args = (message.text or "").split(maxsplit=2)
    if len(args) < 3:
        await message.answer(
            "❌ <b>Неверный формат</b>\n\n"
            "Использование:\n"
            "<code>/setinvite &lt;channel_id&gt; &lt;ссылка&gt;</code>\n\n"
            "Пример:\n"
            "<code>/setinvite -1001234567890 https://t.me/+AbcXyz123</code>",
            parse_mode="HTML",
        )
        return

    raw_channel_id = args[1]
    invite_link    = args[2].strip()

    try:
        channel_id = int(raw_channel_id)
    except ValueError:
        await message.answer(
            f"❌ <code>{raw_channel_id}</code> — не число.\n"
            "channel_id должен быть отрицательным числом, например <code>-1001234567890</code>.",
            parse_mode="HTML",
        )
        return

    if not (invite_link.startswith("https://t.me/+") or
            invite_link.startswith("https://t.me/joinchat/")):
        await message.answer(
            "❌ Ссылка должна начинаться с <code>https://t.me/+</code> "
            "или <code>https://t.me/joinchat/</code>",
            parse_mode="HTML",
        )
        return

    try:
        await set_invite_link(channel_id, invite_link)
    except Exception as e:
        await message.answer(f"❌ Ошибка при сохранении: <code>{e}</code>", parse_mode="HTML")
        return

    await message.answer(
        f"✅ <b>Инвайт-ссылка сохранена</b>\n\n"
        f"Канал: <code>{channel_id}</code>\n"
        f"Ссылка: <code>{invite_link}</code>\n\n"
        "Теперь эта ссылка будет показываться пользователям при подписке.\n"
        "⚠️ Проверка отписок работает только если бот — администратор канала.",
        parse_mode="HTML",
    )


# ---------------------------------------------------------------------------
# /setperiod — период ротации для конкретного канала
# ---------------------------------------------------------------------------

@router.message(Command("setperiod"))
async def cmd_setperiod(message: types.Message) -> None:
    """
    Устанавливает период автоматической ротации инвайт-ссылки для канала.
    По умолчанию — глобальный дефолт 7 дней.

    Использование:
        /setperiod -1001234567890 14
    """
    from db.invite import set_channel_rotate_period

    args = (message.text or "").split(maxsplit=2)
    if len(args) < 3:
        await message.answer(
            "❌ <b>Неверный формат</b>\n\n"
            "Использование:\n"
            "<code>/setperiod &lt;channel_id&gt; &lt;дней&gt;</code>\n\n"
            "Пример:\n"
            "<code>/setperiod -1001234567890 14</code>",
            parse_mode="HTML",
        )
        return

    raw_channel_id = args[1]
    raw_days       = args[2].strip()

    try:
        channel_id = int(raw_channel_id)
    except ValueError:
        await message.answer(
            f"❌ <code>{raw_channel_id}</code> — не число.",
            parse_mode="HTML",
        )
        return

    try:
        days = int(raw_days)
        if days < 1 or days > 365:
            raise ValueError
    except ValueError:
        await message.answer(
            "❌ Количество дней должно быть числом от 1 до 365.",
            parse_mode="HTML",
        )
        return

    try:
        await set_channel_rotate_period(channel_id, days)
    except Exception as e:
        await message.answer(f"❌ Ошибка при сохранении: <code>{e}</code>", parse_mode="HTML")
        return

    await message.answer(
        f"✅ <b>Период ротации обновлён</b>\n\n"
        f"Канал: <code>{channel_id}</code>\n"
        f"Новый период: <b>{days} дн.</b>",
        parse_mode="HTML",
    )
