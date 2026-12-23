import logging

from aiogram import Router, Bot, types, F
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject

import config as cfg
import db
from keyboards import (
    FreezeDetailCb,
    MyRefsCb,
    WithdrawCb,
    get_help_kb,
    get_main_menu,
    get_my_refs_keyboard,
    get_order_kb,
    get_profile_kb,
    get_sub_keyboard,
    get_withdraw_keyboard,
)
from services.notifications import notify_freeze as _notify_freeze
from services.trust import calculate_trust_score

logger = logging.getLogger(__name__)

router = Router()
bot_username: str = ""


def is_admin(user_id: int) -> bool:
    return user_id in cfg.ADMIN_IDS


async def _notify_freeze_from_user(bot: Bot, result: dict, from_user) -> None:
    await _notify_freeze(
        bot=bot,
        referrer_id=result["referrer_id"],
        referee_first_name=from_user.first_name or "",
        referee_username=from_user.username or "",
        referee_id=from_user.id,
        result=result,
    )


async def _get_missing_channels(bot: Bot, user_id: int) -> list[dict]:
    """
    Возвращает список каналов на которые пользователь НЕ подписан.
    Каждый элемент: {channel_id, title, invite_link}
    """
    channels = await db.get_active_channels()
    if not channels:
        return []

    channel_ids  = [c["channel_id"] for c in channels]
    invite_links = await db.get_invite_links_for_channels(channel_ids)

    missing = []
    for ch in channels:
        ch_id = ch["channel_id"]
        try:
            member = await bot.get_chat_member(ch_id, user_id)
            if member.status in ("left", "kicked"):
                missing.append({
                    "channel_id":  ch_id,
                    "title":       ch["title"],
                    "invite_link": invite_links.get(ch_id),
                })
        except TelegramForbiddenError:
            logger.warning("Bot is not admin of channel %s — check skipped", ch_id)
        except TelegramBadRequest as e:
            logger.warning("Bad request checking channel %s: %s", ch_id, e)
        except Exception as e:
            logger.error("Unexpected error checking channel %s: %s", ch_id, e)

    return missing


async def check_subscriptions(bot: Bot, user_id: int) -> bool:
    """True — подписан на все активные каналы."""
    missing = await _get_missing_channels(bot, user_id)
    return len(missing) == 0


async def require_subscription(bot: Bot, message: types.Message) -> bool:
    """
    Если есть недостающие каналы — блокирует и показывает ТОЛЬКО их.
    Возвращает False если доступ заблокирован.
    """
    user_id = message.from_user.id
    missing = await _get_missing_channels(bot, user_id)

    if not missing:
        return True

    result = await db.mark_unsubscribed(user_id)
    if result["referrer_id"]:
        await _notify_freeze_from_user(bot, result, message.from_user)

    await message.answer(
        cfg.MSG_NOT_SUBSCRIBED,
        reply_markup=get_sub_keyboard(missing),
        parse_mode="HTML",
    )
    return False


# ---------------------------------------------------------------------------
# /start
# ---------------------------------------------------------------------------

@router.message(Command("start"))
async def start_handler(message: types.Message, command: CommandObject, bot: Bot) -> None:
    user    = message.from_user
    user_id = user.id

    ref_id: int | None = None
    if command.args and command.args.isdigit():
        parsed = int(command.args)
        if parsed != user_id:
            ref_id = parsed

    await db.add_user(
        user_id=user_id,
        referrer_id=ref_id,
        first_name=user.first_name or "",
        username=user.username or "",
    )

    missing = await _get_missing_channels(bot, user_id)
    if missing:
        await message.answer(
            cfg.MSG_START_NO_SUB,
            reply_markup=get_sub_keyboard(missing),
            parse_mode="HTML",
        )
        return

    await message.answer(
        cfg.MSG_START_AUTH.format(name=user.first_name),
        reply_markup=get_main_menu(is_admin=is_admin(user_id)),
        parse_mode="HTML",
    )


# ---------------------------------------------------------------------------
# Помощь
# ---------------------------------------------------------------------------

@router.message(Command("help"))
@router.message(F.text == "❓ Помощь")
async def help_handler(message: types.Message) -> None:
    support_line = (
        f"Если что-то пошло не так — напиши администратору: @{cfg.ADMIN_USERNAME}"
        if cfg.ADMIN_USERNAME
        else "Свяжитесь с администратором бота."
    )
    await message.answer(
        cfg.MSG_HELP.format(support_line=support_line),
        reply_markup=get_help_kb(),
        parse_mode="HTML",
    )


# ---------------------------------------------------------------------------
# Callback: проверка подписки
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "check_subs")
async def check_subs_callback(callback: types.CallbackQuery, bot: Bot) -> None:
    user = callback.from_user
    await callback.answer()

    missing = await _get_missing_channels(bot, user.id)
    if missing:
        if callback.message:
            await callback.message.answer(
                cfg.MSG_SUB_ERROR,
                reply_markup=get_sub_keyboard(missing),
            )
        return

    activation  = await db.activate_user(user.id)
    referrer_id = activation["referrer_id"]

    if activation["is_first"]:
        trust = await calculate_trust_score(bot, user)
        await db.save_trust_score(user.id, trust.score)
        suspicious = trust.score < cfg.TRUST_SCORE_MIN

        logger.info(
            "New referral user_id=%s trust=%d/6 suspicious=%s",
            user.id, trust.score, "YES" if suspicious else "no",
        )

        if referrer_id is not None:
            user_label = db.format_user(user.first_name or "", user.username or "", user.id)

            if suspicious:
                await db.add_pending_referral(referrer_id, user.id, trust.score)
                try:
                    await bot.send_message(
                        referrer_id,
                        cfg.MSG_NEW_REFERRAL_PENDING.format(
                            info=user_label, score=trust.score,
                        ),
                        parse_mode="HTML",
                    )
                except (TelegramForbiddenError, TelegramBadRequest) as exc:
                    logger.info("Cannot notify referrer %s: %s", referrer_id, exc)

                rer_row   = await db.find_user_by_id(referrer_id)
                rer_label = db.format_user(
                    rer_row["first_name"] if rer_row else "",
                    rer_row["username"]   if rer_row else "",
                    referrer_id,
                )
                from keyboards import get_pending_ref_kb
                for admin_id in cfg.ADMIN_IDS:
                    try:
                        await bot.send_message(
                            admin_id,
                            cfg.MSG_ADMIN_PENDING_REF.format(
                                ref_info=user_label,
                                score=trust.score,
                                breakdown=trust.breakdown(),
                                rer_info=rer_label,
                            ),
                            reply_markup=get_pending_ref_kb(referrer_id, user.id),
                            parse_mode="HTML",
                        )
                    except (TelegramForbiddenError, TelegramBadRequest) as exc:
                        logger.warning("Cannot notify admin %s: %s", admin_id, exc)
            else:
                await db.grant_initial_reward(referrer_id, user.id)
                initial_amount = cfg.STAKING_SCHEDULE[-1][1]
                try:
                    await bot.send_message(
                        referrer_id,
                        cfg.MSG_NEW_REFERRAL.format(
                            info=user_label, amount=initial_amount
                        ),
                        parse_mode="HTML",
                    )
                except (TelegramForbiddenError, TelegramBadRequest) as exc:
                    logger.info("Cannot notify referrer %s: %s", referrer_id, exc)

    elif activation["mercy_granted"] and referrer_id is not None:
        # Старый реферал вернулся — уведомляем реферера
        from services.notifications import notify_mercy
        import config as _cfg
        # Проверяем достиг ли реферал максимума
        rr = await db.find_user_by_id(user.id)
        snap = await db.get_staking_snapshot(referrer_id)
        ref_snap = next((r for r in snap if r["referee_id"] == user.id), None)
        is_maxed = ref_snap is not None and ref_snap["current_stars"] >= _cfg.STAKING_MAX
        await notify_mercy(
            bot=bot,
            referrer_id=referrer_id,
            referee_first_name=user.first_name or "",
            referee_username=user.username or "",
            restored_stars=activation["restored_stars"],
            mercy_used=activation["mercy_used"],
            mercy_limit=db.MERCY_LIMIT,
            was_frozen=activation["was_frozen"],
            is_maxed=is_maxed,
        )

    if callback.message:
        await callback.message.answer(
            cfg.MSG_SUB_SUCCESS,
            reply_markup=get_main_menu(is_admin=is_admin(user.id)),
        )


# ---------------------------------------------------------------------------
# Профиль
# ---------------------------------------------------------------------------

@router.message(F.text == "👤 Профиль")
async def profile_handler(message: types.Message, bot: Bot) -> None:
    if not await require_subscription(bot, message):
        return

    user_id     = message.from_user.id
    balance, potential, frozen = await db.get_balance_with_potential(user_id)
    ref_count   = await db.get_referrals_count(user_id)
    frozen_line = f" · 🧊 <code>{frozen}</code>⭐ заморожено" if frozen > 0 else ""
    available   = max(0, balance - frozen)
    link        = f"https://t.me/{bot_username}?start={user_id}"

    await message.answer(
        cfg.MSG_PROFILE.format(
            balance=balance,
            available=available,
            frozen_line=frozen_line,
            potential=potential,
            ref_count=ref_count,
            link=link,
        ),
        reply_markup=get_profile_kb(has_frozen=frozen > 0),
        parse_mode="HTML",
    )


@router.callback_query(FreezeDetailCb.filter())
async def freeze_detail_callback(callback: types.CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    user_id = callback.from_user.id
    details = await db.get_frozen_details(user_id)

    if not details:
        if callback.message:
            await callback.message.answer(cfg.MSG_FREEZE_DETAIL_EMPTY)
        return

    lines = []
    for d in details:
        name  = d["first_name"][:20]
        uname = f" @{d['username']}" if d["username"] else ""
        when  = f" · {d['next_unfreeze_label']}" if d["next_unfreeze_label"] else ""
        lines.append(
            f"• <b>{name}</b>{uname}\n"
            f"  🧊 {d['still_frozen']}⭐{when}"
        )

    if callback.message:
        await callback.message.answer(
            cfg.MSG_FREEZE_DETAIL_HEADER.format(entries="\n\n".join(lines)),
            parse_mode="HTML",
        )


# ---------------------------------------------------------------------------
# Мои рефералы
# ---------------------------------------------------------------------------

PAGE_SIZE = 10


def _staking_progress(days: int, cur: int) -> str:
    from datetime import date, timedelta

    schedule = cfg.STAKING_SCHEDULE
    max_days = schedule[0][0]
    BAR      = max_days
    filled   = max(1, min(days, BAR))
    bar      = "🟩" * filled + "⬜" * (BAR - filled)

    next_upgrade = None
    for min_d, stars in reversed(schedule):
        if stars > cur:
            next_upgrade = (min_d, stars)
            break

    if next_upgrade is None:
        return f"{bar} ✅ {cur}⭐ максимум!"

    next_stars = next_upgrade[1]
    # days_left — сколько дней до апгрейда с учётом что планировщик
    # считает дни начиная со следующего запуска (завтра).
    # Реферал на дне 0 → апгрейд на день 2 → планировщик увидит это
    # через 1 сутки (завтра считает день 1, послезавтра — день 2).
    # Поэтому показываем days_left - 1 как реальное ожидание.
    days_left = max(0, next_upgrade[0] - days - 1)

    if days_left == 0:
        when = "сегодня ночью"
    elif days_left == 1:
        when = "завтра"
    else:
        target = date.today() + timedelta(days=days_left)
        when = target.strftime("%d %b").lstrip("0").lower()

    return (
        f"{bar} {min(days, max_days)}/{max_days} дн.\n"
        f"  сейчас {cur}⭐ → следующий {next_stars}⭐ · {when}"
    )


def _build_staking_text(snapshot: list, page: int) -> str:
    start = page * PAGE_SIZE
    chunk = snapshot[start:start + PAGE_SIZE]

    lines = []
    for r in chunk:
        name        = (r["first_name"] or "Без имени")[:20]
        uname       = f" @{r['username']}" if r["username"] else ""
        header_line = f"<b>{name}</b>{uname}"

        if r["is_active"]:
            cur = r["current_stars"]
            mx  = r["max_stars"]
            progress = (
                f"🟩🟩🟩🟩🟩🟩🟩 ✅ {cur}⭐ максимум!"
                if cur >= mx
                else _staking_progress(r["days"], cur)
            )
            lines.append(f"• {header_line}\n  {progress}")
        else:
            frozen = r.get("frozen_stars", 0)
            if frozen > 0:
                lines.append(f"• {header_line}\n  🔴 Отписался · 🧊 заморожено {frozen}⭐")
            else:
                lines.append(f"• {header_line}\n  🔴 Отписался · Stars не начислялись")

    total  = len(snapshot)
    pages  = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    header = f"👥 <b>Мои рефералы</b> (стр. {page+1}/{pages}):\n\n"
    return header + "\n\n".join(lines) if lines else header + "Рефералов пока нет."


@router.message(F.text == "👥 Мои рефералы")
async def my_refs_handler(message: types.Message, bot: Bot) -> None:
    if not await require_subscription(bot, message):
        return
    user_id  = message.from_user.id
    snapshot = await db.get_staking_snapshot(user_id)
    text     = _build_staking_text(snapshot, page=0)
    kb       = get_my_refs_keyboard(0, len(snapshot), PAGE_SIZE)
    await message.answer(
        text,
        reply_markup=kb if len(snapshot) > PAGE_SIZE else None,
        parse_mode="HTML",
    )


@router.callback_query(MyRefsCb.filter())
async def my_refs_page_cb(
    callback: types.CallbackQuery, callback_data: MyRefsCb, bot: Bot
) -> None:
    if not await check_subscriptions(bot, callback.from_user.id):
        await callback.answer("❌ Подпишитесь на каналы чтобы продолжить.", show_alert=True)
        return
    user_id  = callback.from_user.id
    snapshot = await db.get_staking_snapshot(user_id)
    page     = callback_data.page
    text     = _build_staking_text(snapshot, page)
    kb       = get_my_refs_keyboard(page, len(snapshot), PAGE_SIZE)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


# ---------------------------------------------------------------------------
# Вывод Stars
# ---------------------------------------------------------------------------

@router.message(F.text == "💎 Вывод")
async def withdraw_menu_handler(message: types.Message, bot: Bot) -> None:
    if not await require_subscription(bot, message):
        return
    user_id     = message.from_user.id
    balance, potential, frozen = await db.get_balance_with_potential(user_id)
    available   = max(0, balance - frozen)
    frozen_line = f" · 🧊 <code>{frozen}</code>⭐ заморожено" if frozen > 0 else ""
    await message.answer(
        cfg.MSG_WITHDRAW_MAIN.format(
            balance=balance,
            available=available,
            frozen_line=frozen_line,
            potential=potential,
        ),
        reply_markup=get_withdraw_keyboard(available),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "low_balance")
async def low_balance_callback(callback: types.CallbackQuery) -> None:
    await callback.answer(cfg.MSG_WITHDRAW_LOW_BAL, show_alert=True)


@router.callback_query(WithdrawCb.filter())
async def withdraw_callback(
    callback: types.CallbackQuery,
    callback_data: WithdrawCb,
    bot: Bot,
) -> None:
    user   = callback.from_user
    amount = callback_data.amount

    success, order_id, reason = await db.create_order_safe(user.id, amount)
    if not success:
        msg = (
            cfg.MSG_WITHDRAW_LOW_BAL if reason == "low_balance"
            else "⚠️ У вас уже есть активная заявка!\nДождитесь её обработки."
        )
        await callback.answer(msg, show_alert=True)
        return

    user_label    = db.format_user(user.first_name or "", user.username or "", user.id)
    summary       = await db.get_referral_summary(user.id)
    summary_block = db.format_referral_summary(summary)

    for admin_id in cfg.ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                cfg.MSG_ADMIN_NEW_ORDER.format(
                    order_id=order_id, info=user_label, amount=amount
                ) + f"\n\n{summary_block}",
                reply_markup=get_order_kb(order_id),
                parse_mode="HTML",
            )
        except (TelegramForbiddenError, TelegramBadRequest) as exc:
            logger.warning("Cannot notify admin %s: %s", admin_id, exc)

    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(
            cfg.MSG_WITHDRAW_SENT.format(order_id=order_id, amount=amount),
            parse_mode="HTML",
        )
    await callback.answer()
