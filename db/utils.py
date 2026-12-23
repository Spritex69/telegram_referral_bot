"""
Вспомогательные функции форматирования — без IO, без зависимостей от других модулей db/.
"""

import html

import config as cfg


def format_user(first_name: str, username: str, user_id: int) -> str:
    safe  = html.escape(first_name or "Без имени")
    uname = f" (@{html.escape(username)})" if username else ""
    return f"{safe}{uname} · ID: <code>{user_id}</code>"


def format_referral_summary(s: dict) -> str:
    """Форматирует сводку get_referral_summary() в HTML-блок для сообщения админу."""
    if s["total"] == 0:
        return "👥 Рефералов нет"

    ret = f"{s['retention']}%" if s["retention"] is not None else "—"
    lines = [
        "👥 <b>Рефералы:</b>",
        f"  Всего: <code>{s['total']}</code>  |  "
        f"Активных: <code>{s['active']}</code>  |  "
        f"Отписались: <code>{s['unsubbed']}</code>",
        f"  Удержание: <code>{ret}</code>",
    ]
    flags = []
    if s["suspicious"] > 0:
        flags.append(f"⚠️ подозрительных: {s['suspicious']}")
    if s["unchecked"] > 0:
        flags.append(f"❓ не проверено: {s['unchecked']}")
    if flags:
        lines.append("  " + " · ".join(flags))

    return "\n".join(lines)


def referral_status(is_active: int, own_refs_count: int) -> str:
    if is_active == 0:
        return "🔴 Отписался"
    if own_refs_count > 0:
        return "🟢 Активный"
    return "🔵 Удержанный"
