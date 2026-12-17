"""Shared Telegram /admin control panel for Primary Bot and Secondary Bot.

Lets admins manage live via inline buttons without touching hosting env vars:
- Primary & Secondary Bot Force-Sub Channel IDs & Invite Links
- Stream Player Display Mode (WebApp Only / External Only / Both)
- Live Bot Usage Stats
"""

from __future__ import annotations

import html as _html
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from pyrogram import Client
from pyrogram.enums import ParseMode
from pyrogram.errors import RPCError
from pyrogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from util import runtime_config

logger = logging.getLogger(__name__)


def _resolve_admin_ids(extra_admins: Any = None) -> set[int]:
    ids: set[int] = set()
    for src in (extra_admins,):
        if src:
            for item in src:
                try:
                    ids.add(int(item))
                except (TypeError, ValueError):
                    pass
    try:
        from info import ADMINS
        for item in ADMINS:
            try:
                ids.add(int(item))
            except (TypeError, ValueError):
                pass
    except Exception:
        pass
    try:
        import os
        for raw_key in ("ADMINS", "ADMIN_IDS"):
            for tok in (os.getenv(raw_key) or "").replace(",", " ").split():
                if tok.strip().lstrip("-").isdigit():
                    ids.add(int(tok.strip()))
    except Exception:
        pass
    return ids


def is_admin_user(user_id: int | None, extra_admins: Any = None) -> bool:
    if not user_id:
        return False
    return int(user_id) in _resolve_admin_ids(extra_admins)


def _get_effective_channels(bot_role: str) -> tuple[list[dict[str, str]], bool]:
    """Return `(channels_list, is_runtime_override)` for `'primary'` or `'secondary'`."""
    if bot_role == "primary":
        override = runtime_config.get_primary_auth_override()
        if override is not None:
            return override, True
        try:
            from autofilter_bot.config import load_primary_config
            cfg = load_primary_config()
            if cfg:
                invites = list(cfg.auth_channel_invite_urls)
                out = []
                for idx, raw in enumerate(cfg.auth_channels):
                    inv = invites[idx] if idx < len(invites) else ""
                    out.append({"target": str(raw).strip(), "url": inv.strip()})
                return out, False
        except Exception:
            pass
        return [], False

    override = runtime_config.get_secondary_auth_override()
    if override is not None:
        return override, True
    try:
        from info import AUTH_CHANNELS, AUTH_CHANNEL_INVITE_URLS
        invites = list(AUTH_CHANNEL_INVITE_URLS)
        out = []
        for idx, raw in enumerate(AUTH_CHANNELS):
            inv = invites[idx] if idx < len(invites) else ""
            out.append({"target": str(raw).strip(), "url": inv.strip()})
        return out, False
    except Exception:
        return [], False


def _stream_mode_meta(mode: str | None = None) -> tuple[str, str, str]:
    m = (mode or runtime_config.get_stream_player_mode()).lower()
    if m == "webapp":
        return "webapp", "📱 WebApp Only", "Sirf Telegram Mini App (WebApp) stream button dikhega"
    if m == "external":
        return "external", "🌐 External Only", "Sirf External Browser stream button dikhega"
    return "both", "📱🌐 Both", "Mini App + External Browser dono buttons dikhenge"


def _stream_mode_row(callback_prefix: str, current_mode: str) -> list[InlineKeyboardButton]:
    opts = [
        ("webapp", "📱 WebApp Only"),
        ("external", "🌐 External Only"),
        ("both", "📱🌐 Both"),
    ]
    return [
        InlineKeyboardButton(
            f"✅ {label}" if current_mode == val else label,
            callback_data=f"{callback_prefix}:{val}",
        )
        for val, label in opts
    ]


def _build_stream_view() -> tuple[str, InlineKeyboardMarkup]:
    mode, short_label, desc = _stream_mode_meta()
    text = (
        "📺 <b>Stream Player Display Mode</b>\n\n"
        f"• <b>Active Option:</b> {short_label}\n"
        f"• <b>Behavior:</b> <i>{desc}</i>\n\n"
        "<i>Neeche se simple option chunein — jab bhi bot movie file ya Stream Post bhejega, "
        "user ko sirf chune hue button(s) hi dikhenge:</i>"
    )
    kb = InlineKeyboardMarkup([
        _stream_mode_row("adm:stream_set", mode),
        [InlineKeyboardButton("🔙 Back to /admin", callback_data="adm:home")],
    ])
    return text, kb


def _build_ads_view() -> tuple[str, InlineKeyboardMarkup]:
    snap = runtime_config.get_snapshot()
    ads_on = bool(snap.get("ads_enabled"))
    admin_only = bool(snap.get("ads_admin_only"))
    pop_on = runtime_config.is_popunder_enabled()
    freq = runtime_config.get_ads_frequency()
    timer_s = runtime_config.get_ads_timer_seconds()
    timer_label = "Instant (0s — No Wait)" if timer_s <= 0 else f"{timer_s} seconds"
    web_ads = bool(snap.get("web_ads_enabled"))
    stream_mode, stream_short, _ = _stream_mode_meta()

    freq_desc = {
        "per_file": "Per File Link (Har file link gate se)",
        "verify_12h": "12-Hour Verify Pass (12h mein 1 baar)",
        "verify_24h": "24-Hour Verify Pass (24h mein 1 baar)",
    }.get(freq, "Per File Link")

    text = (
        "💰 <b>Ads &amp; Mode Controls</b>\n\n"
        f"• <b>Master Ads:</b> {'✅ ON' if ads_on else '❌ OFF (Sab ads band — Adsterra + Monetag)'}\n"
        f"• <b>Audience:</b> {'🧪 Admin Test Only' if admin_only else '🌍 All Users (LIVE)'}\n"
        f"• <b>Popunder (New Ad Tab):</b> {'🔥 ON' if pop_on else '❌ OFF (Sirf Banners)'}\n"
        f"• <b>Web Stream/DL Ads:</b> {'✅ ON' if web_ads else '❌ OFF'}\n"
        f"• <b>Gate Mode:</b> {freq_desc}\n"
        f"• <b>Gate Timer:</b> <code>{timer_label}</code>\n"
        f"• <b>Stream Option:</b> {stream_short}"
    )

    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                f"Master Ads: {'✅ ON' if ads_on else '❌ OFF'}",
                callback_data="adm:ads_toggle_master",
            ),
            InlineKeyboardButton(
                f"Audience: {'🧪 Admin Test' if admin_only else '🌍 All Users'}",
                callback_data="adm:ads_toggle_aud",
            ),
        ],
        [
            InlineKeyboardButton(
                f"🔥 Popunder: {'✅ ON' if pop_on else '❌ OFF'}",
                callback_data="adm:ads_toggle_pop",
            ),
            InlineKeyboardButton(
                f"Web Stream Ads: {'✅ ON' if web_ads else '❌ OFF'}",
                callback_data="adm:ads_toggle_web",
            ),
        ],
        [
            InlineKeyboardButton(
                f"Mode: {freq.upper().replace('_', ' ')}",
                callback_data="adm:ads_cycle_freq",
            ),
            InlineKeyboardButton("🔄 Reset Passes", callback_data="adm:ads_reset_passes"),
        ],
        _stream_mode_row("adm:ads_stream_set", stream_mode),
        [
            InlineKeyboardButton(f"{'✅ ' if timer_s == 0 else ''}⚡ 0s", callback_data="adm:ads_set_t:0"),
            InlineKeyboardButton(f"{'✅ ' if timer_s == 4 else ''}⚡ 4s", callback_data="adm:ads_set_t:4"),
            InlineKeyboardButton(f"{'✅ ' if timer_s == 8 else ''}⚡ 8s", callback_data="adm:ads_set_t:8"),
            InlineKeyboardButton(f"{'✅ ' if timer_s == 10 else ''}⚡ 10s", callback_data="adm:ads_set_t:10"),
        ],
        [
            InlineKeyboardButton("🔙 Back to /admin", callback_data="adm:home"),
        ],
    ])
    return text, kb


def _build_home_view() -> tuple[str, InlineKeyboardMarkup]:
    snap = runtime_config.get_snapshot()
    pri_list, pri_ovr = _get_effective_channels("primary")
    sec_list, sec_ovr = _get_effective_channels("secondary")
    _, stream_short, _ = _stream_mode_meta()
    fsub_admins = "✅ Checked" if runtime_config.get_force_sub_check_admins(True) else "⏭ Bypassed"

    ads_on = bool(snap.get("ads_enabled"))
    admin_only = bool(snap.get("ads_admin_only"))
    pop_on = runtime_config.is_popunder_enabled()
    if not ads_on:
        ads_status = "❌ OFF (Sab Ads Band)"
    elif admin_only:
        ads_status = "🧪 ON — Admin Test Only"
    else:
        ads_status = "🌍 ON — All Users LIVE"

    pri_tag = "Live DB" if pri_ovr else "Env"
    sec_tag = "Live DB" if sec_ovr else "Env"

    text = (
        "🛠 <b>iMovies Admin Control Center</b>\n\n"
        f"📢 <b>Primary Force-Sub:</b> <code>{len(pri_list)}</code> ch ({pri_tag})\n"
        f"📢 <b>Secondary Force-Sub:</b> <code>{len(sec_list)}</code> ch ({sec_tag})\n"
        f"👮 <b>Force-Sub on Admins:</b> {fsub_admins}\n\n"
        f"💰 <b>Ads Status:</b> {ads_status}\n"
        f"🔥 <b>Popunder:</b> {'✅ ON' if pop_on else '❌ OFF'} | "
        f"⏱ <b>Timer:</b> <code>{runtime_config.get_ads_timer_seconds()}s</code>\n"
        f"📺 <b>Stream Player:</b> {stream_short}"
    )

    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📢 Primary Force-Sub", callback_data="adm:fsub:primary"),
            InlineKeyboardButton("📢 Secondary Force-Sub", callback_data="adm:fsub:secondary"),
        ],
        [
            InlineKeyboardButton("💰 Ads & Mode Controls", callback_data="adm:ads"),
            InlineKeyboardButton(f"📺 Stream: {stream_short}", callback_data="adm:stream"),
        ],
        [
            InlineKeyboardButton("📊 Live Bot Stats", callback_data="adm:stats"),
            InlineKeyboardButton("🔄 Refresh", callback_data="adm:home"),
        ],
        [
            InlineKeyboardButton("🗑 Close", callback_data="adm:close"),
        ],
    ])
    return text, kb


def _build_fsub_view(target_bot: str) -> tuple[str, InlineKeyboardMarkup]:
    title = "Primary Bot" if target_bot == "primary" else "Secondary Bot"
    other_title = "Secondary" if target_bot == "primary" else "Primary"
    other_key = "secondary" if target_bot == "primary" else "primary"
    channels, is_ovr = _get_effective_channels(target_bot)

    lines = [
        f"📢 <b>{title} Force-Sub Settings</b>",
        f"<i>Source: {'Live MongoDB Override' if is_ovr else 'Environment Variables (Default)'}</i>\n",
    ]
    if not channels:
        lines.append("⚠️ <i>No Force-Sub channels active right now.</i>")
    else:
        for idx, ch in enumerate(channels, start=1):
            t_str = _html.escape(ch.get("target") or "N/A")
            u_str = _html.escape(ch.get("url") or "Auto-fetch from Telegram")
            lines.append(f"<b>{idx}.</b> <code>{t_str}</code>\n    🔗 {u_str}")

    fsub_admins = runtime_config.get_force_sub_check_admins(True)
    lines.append(f"\n👮 <b>Force-Sub check for Admins:</b> {'✅ ON' if fsub_admins else '❌ OFF (Bypass)'}")
    lines.append("\n<i>Tip: Private channel ke liye Bot ka Admin hona zaroori hai (Join Request updates ke liye).</i>")

    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton("➕ Add Channel ID + Link", callback_data=f"adm:fsub_add:{target_bot}")]
    ]
    for idx, _ in enumerate(channels):
        rows.append([
            InlineKeyboardButton(f"✏️ Edit Link #{idx + 1}", callback_data=f"adm:fsub_link:{target_bot}:{idx}"),
            InlineKeyboardButton(f"🗑 Remove #{idx + 1}", callback_data=f"adm:fsub_del:{target_bot}:{idx}"),
        ])
    rows.append([
        InlineKeyboardButton(f"📋 Copy from {other_title}", callback_data=f"adm:fsub_copy:{target_bot}:{other_key}"),
        InlineKeyboardButton("🚫 Clear All", callback_data=f"adm:fsub_clear:{target_bot}"),
    ])
    rows.append([
        InlineKeyboardButton("♻️ Reset to Env Defaults", callback_data=f"adm:fsub_reset:{target_bot}"),
        InlineKeyboardButton(
            f"👮 Admins Check: {'ON' if fsub_admins else 'OFF'}",
            callback_data=f"adm:fsub_adm:{target_bot}",
        ),
    ])
    rows.append([InlineKeyboardButton("🔙 Back to /admin", callback_data="adm:home")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def _build_stats_view() -> tuple[str, InlineKeyboardMarkup]:
    db = runtime_config.get_runtime_db()
    if db is None:
        return (
            "📊 <b>Live Bot Stats</b>\n\n⚠️ Database handle unavailable.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back to /admin", callback_data="adm:home")]]),
        )

    now_utc = datetime.now(timezone.utc)
    ist = timezone(timedelta(hours=5, minutes=30))
    now_ist = now_utc.astimezone(ist)
    today_start_utc = now_ist.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    last_24h_utc = now_utc - timedelta(hours=24)
    today_str = now_ist.date().isoformat()

    try:
        coll_name = "Telegram_files"
        try:
            from info import COLLECTION_NAME
            coll_name = COLLECTION_NAME or "Telegram_files"
        except Exception:
            pass
        pri_total = await db["bot_users"].count_documents({})
        pri_today = await db["bot_users"].count_documents({"last_active": {"$gte": today_start_utc}})
        pri_24h = await db["bot_users"].count_documents({"last_active": {"$gte": last_24h_utc}})
        pri_new = await db["bot_users"].count_documents({"joined_at": {"$gte": today_start_utc}})
        sec_total = await db["users"].count_documents({})
        sec_new = await db["users"].count_documents({"join_date": today_str})
        total_files = await db[coll_name].count_documents({})
        active_passes = await db["ad_verify_passes"].count_documents(
            {"expires_at": {"$gt": time.time()}, "epoch": int(runtime_config.get_snapshot().get("ad_verify_epoch", 0) or 0)}
        )
        text = (
            f"📊 <b>Live Bot Statistics</b> (<code>{now_ist.strftime('%d-%b %I:%M %p IST')}</code>)\n\n"
            f"🤖 <b>Primary Bot:</b>\n"
            f"  • Active Today (IST): <code>{pri_today:,}</code> (New: <code>{pri_new:,}</code>)\n"
            f"  • Active Last 24h: <code>{pri_24h:,}</code>\n"
            f"  • Total Users: <code>{pri_total:,}</code>\n\n"
            f"📦 <b>Secondary Bot:</b>\n"
            f"  • Total Users: <code>{sec_total:,}</code> (New Today: <code>{sec_new:,}</code>)\n\n"
            f"🗂 <b>Indexed Files:</b> <code>{total_files:,}</code>\n"
            f"🎫 <b>Active Verify Passes:</b> <code>{active_passes:,}</code>"
        )
    except Exception as exc:
        text = f"📊 <b>Live Bot Stats</b>\n\n❌ Error fetching stats: <code>{_html.escape(str(exc))}</code>"

    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔄 Refresh Stats", callback_data="adm:stats"),
            InlineKeyboardButton("🔙 Back to /admin", callback_data="adm:home"),
        ]
    ])
    return text, kb


async def _edit_or_send(target: Message | CallbackQuery, text: str, kb: InlineKeyboardMarkup) -> None:
    is_cb = (
        isinstance(target, CallbackQuery)
        if isinstance(CallbackQuery, type)
        else (hasattr(target, "message") and hasattr(target, "data"))
    )
    if is_cb:
        try:
            await target.message.edit_text(
                text,
                reply_markup=kb,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            return
        except RPCError as exc:
            if "MESSAGE_NOT_MODIFIED" in str(exc).upper():
                return
            await target.message.reply_text(
                text,
                reply_markup=kb,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            return
    await target.reply_text(
        text,
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


async def open_admin_panel(client: Client, message: Message, extra_admins: Any = None) -> None:
    user = getattr(message, "from_user", None)
    if not user or not is_admin_user(user.id, extra_admins):
        await message.reply_text("❌ Admins only.")
        return
    await runtime_config.load_runtime_config(force=True)
    text, kb = _build_home_view()
    await _edit_or_send(message, text, kb)


def _parse_channel_and_invite(raw_text: str) -> tuple[str, str] | None:
    parts = [p.strip() for p in raw_text.strip().replace("|", " ").split() if p.strip()]
    if not parts:
        return None
    target = parts[0]
    url = ""
    if len(parts) >= 2:
        cand = parts[1]
        if cand.startswith(("http://", "https://", "tg://")):
            url = cand
    # If user pasted an invite URL first and channel ID second, swap cleanly
    if target.startswith(("http://", "https://")) and len(parts) >= 2 and not url:
        target, url = parts[1], parts[0]
    # Clean numeric or @username target
    if target.lstrip("-").isdigit():
        return target, url
    if target.startswith("@"):
        return target, url
    if target.startswith(("http://", "https://")):
        return target, url or target
    return f"@{target}", url


async def handle_admin_callback(
    client: Client,
    query: CallbackQuery,
    *,
    bot_role: str = "secondary",
    extra_admins: Any = None,
) -> None:
    user = getattr(query, "from_user", None)
    if not user or not is_admin_user(user.id, extra_admins):
        try:
            await query.answer("❌ Admins only.", show_alert=True)
        except RPCError:
            pass
        return

    data = query.data or ""
    await runtime_config.load_runtime_config()

    if data == "adm:noop":
        await query.answer()
        return

    if data == "adm:close":
        runtime_config.clear_pending_admin_input(bot_role, user.id)
        try:
            await query.message.delete()
        except RPCError:
            pass
        return

    if data == "adm:cancel_input":
        runtime_config.clear_pending_admin_input(bot_role, user.id)
        await query.answer("Cancelled.")
        text, kb = _build_home_view()
        await _edit_or_send(query, text, kb)
        return

    if data == "adm:home":
        runtime_config.clear_pending_admin_input(bot_role, user.id)
        await runtime_config.load_runtime_config(force=True)
        await query.answer()
        text, kb = _build_home_view()
        await _edit_or_send(query, text, kb)
        return

    # Force-Sub menus
    if data in ("adm:fsub:primary", "adm:fsub:secondary"):
        target_bot = data.split(":")[-1]
        await query.answer()
        text, kb = _build_fsub_view(target_bot)
        await _edit_or_send(query, text, kb)
        return

    if data.startswith("adm:fsub_add:"):
        target_bot = data.split(":")[-1]
        runtime_config.set_pending_admin_input(bot_role, user.id, "fsub_add", {"target_bot": target_bot})
        await query.answer()
        title = "Primary Bot" if target_bot == "primary" else "Secondary Bot"
        await _edit_or_send(
            query,
            f"➕ <b>Add Force-Sub Channel for {title}</b>\n\n"
            "Send <code>channel_id invite_link</code> (or <code>@username</code>).\n"
            "Example:\n<code>-1001234567890 https://t.me/+YourInviteHash</code>\n\n"
            "<i>Send /cancel or tap Cancel below to go back.</i>",
            InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"adm:fsub:{target_bot}")]]),
        )
        return

    if data.startswith("adm:fsub_link:"):
        _, _, target_bot, idx_s = data.split(":", 3)
        idx = int(idx_s)
        channels, _ = _get_effective_channels(target_bot)
        if idx < 0 or idx >= len(channels):
            await query.answer("Channel not found.", show_alert=True)
            return
        runtime_config.set_pending_admin_input(
            bot_role, user.id, "fsub_link", {"target_bot": target_bot, "index": idx}
        )
        await query.answer()
        ch_id = _html.escape(channels[idx]["target"])
        await _edit_or_send(
            query,
            f"✏️ <b>Update Invite URL for</b> <code>{ch_id}</code>\n\n"
            "Send the new invite link (e.g. <code>https://t.me/+AbCdEf</code>), "
            "or send <code>clear</code> to auto-resolve.",
            InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"adm:fsub:{target_bot}")]]),
        )
        return

    if data.startswith("adm:fsub_del:"):
        _, _, target_bot, idx_s = data.split(":", 3)
        idx = int(idx_s)
        channels, _ = _get_effective_channels(target_bot)
        if 0 <= idx < len(channels):
            channels.pop(idx)
            key = "primary_auth_channels" if target_bot == "primary" else "secondary_auth_channels"
            await runtime_config.update_runtime_config({key: channels})
            await query.answer("Removed channel ✅")
        else:
            await query.answer("Channel index invalid.", show_alert=True)
        text, kb = _build_fsub_view(target_bot)
        await _edit_or_send(query, text, kb)
        return

    if data.startswith("adm:fsub_copy:"):
        _, _, dst_bot, src_bot = data.split(":", 3)
        src_channels, _ = _get_effective_channels(src_bot)
        key = "primary_auth_channels" if dst_bot == "primary" else "secondary_auth_channels"
        await runtime_config.update_runtime_config({key: src_channels})
        await query.answer(f"Copied {len(src_channels)} channel(s) ✅")
        text, kb = _build_fsub_view(dst_bot)
        await _edit_or_send(query, text, kb)
        return

    if data.startswith("adm:fsub_clear:"):
        target_bot = data.split(":")[-1]
        key = "primary_auth_channels" if target_bot == "primary" else "secondary_auth_channels"
        await runtime_config.update_runtime_config({key: []})
        await query.answer("Cleared Force-Sub channels ✅")
        text, kb = _build_fsub_view(target_bot)
        await _edit_or_send(query, text, kb)
        return

    if data.startswith("adm:fsub_reset:"):
        target_bot = data.split(":")[-1]
        key = "primary_auth_channels" if target_bot == "primary" else "secondary_auth_channels"
        await runtime_config.update_runtime_config({key: None})
        await query.answer("Reset to Env Defaults ✅")
        text, kb = _build_fsub_view(target_bot)
        await _edit_or_send(query, text, kb)
        return

    if data.startswith("adm:fsub_adm:"):
        target_bot = data.split(":")[-1]
        curr = runtime_config.get_force_sub_check_admins(True)
        await runtime_config.update_runtime_config({"force_sub_check_admins": not curr})
        await query.answer(f"Admins Force-Sub check: {'ON' if not curr else 'OFF'}")
        text, kb = _build_fsub_view(target_bot)
        await _edit_or_send(query, text, kb)
        return

    if data == "adm:ads":
        await query.answer()
        text, kb = _build_ads_view()
        await _edit_or_send(query, text, kb)
        return

    if data == "adm:ads_toggle_master":
        curr = runtime_config.is_ads_enabled()
        await runtime_config.update_runtime_config({"ads_enabled": not curr})
        await query.answer(f"Master Ads: {'ON ✅' if not curr else 'OFF ❌'}")
        text, kb = _build_ads_view()
        await _edit_or_send(query, text, kb)
        return

    if data == "adm:ads_toggle_aud":
        curr = runtime_config.is_ads_admin_only()
        await runtime_config.update_runtime_config({"ads_admin_only": not curr})
        await query.answer("Audience: Admin Test 🧪" if not curr else "Audience: All Users LIVE 🌍")
        text, kb = _build_ads_view()
        await _edit_or_send(query, text, kb)
        return

    if data == "adm:ads_toggle_pop":
        curr = runtime_config.is_popunder_enabled()
        await runtime_config.update_runtime_config({"popunder_enabled": not curr})
        await query.answer(f"Popunder: {'ON ✅' if not curr else 'OFF ❌'}")
        text, kb = _build_ads_view()
        await _edit_or_send(query, text, kb)
        return

    if data == "adm:ads_toggle_web":
        curr = runtime_config.is_web_ads_enabled()
        await runtime_config.update_runtime_config({"web_ads_enabled": not curr})
        await query.answer(f"Web Stream Ads: {'ON ✅' if not curr else 'OFF ❌'}")
        text, kb = _build_ads_view()
        await _edit_or_send(query, text, kb)
        return

    if data == "adm:ads_cycle_freq":
        order = ["per_file", "verify_12h", "verify_24h"]
        curr = runtime_config.get_ads_frequency()
        nxt = order[(order.index(curr) + 1) % len(order)] if curr in order else "per_file"
        await runtime_config.update_runtime_config({"ads_frequency": nxt})
        await query.answer(f"Mode: {nxt}")
        text, kb = _build_ads_view()
        await _edit_or_send(query, text, kb)
        return

    if data == "adm:ads_reset_passes":
        await runtime_config.clear_all_verify_passes()
        await query.answer("All 12h/24h verify passes cleared ✅", show_alert=True)
        text, kb = _build_ads_view()
        await _edit_or_send(query, text, kb)
        return

    if data.startswith("adm:ads_set_t:"):
        new_val = max(0, min(30, int(data.split(":")[-1])))
        await runtime_config.update_runtime_config({"ads_timer_seconds": new_val})
        await query.answer("Timer: 0s (Instant)" if new_val == 0 else f"Timer: {new_val}s")
        text, kb = _build_ads_view()
        await _edit_or_send(query, text, kb)
        return

    if data == "adm:stream":
        await query.answer()
        text, kb = _build_stream_view()
        await _edit_or_send(query, text, kb)
        return

    if data.startswith(("adm:stream_set:", "adm:ads_stream_set:")):
        raw_mode = data.split(":")[-1].strip().lower()
        mode = raw_mode if raw_mode in ("webapp", "external", "both") else "both"
        await runtime_config.update_runtime_config({
            "stream_player_mode": mode,
            "miniapp_player_enabled": mode in ("webapp", "both"),
        })
        _, short_label, _ = _stream_mode_meta(mode)
        await query.answer(f"Stream Option: {short_label}")
        if data.startswith("adm:ads_stream_set:"):
            text, kb = _build_ads_view()
        else:
            text, kb = _build_stream_view()
        await _edit_or_send(query, text, kb)
        return

    if data == "adm:stats":
        await query.answer()
        text, kb = await _build_stats_view()
        await _edit_or_send(query, text, kb)
        return

    # Legacy callbacks kept safe (redirect to simplified /admin home)
    await query.answer()
    text, kb = _build_home_view()
    await _edit_or_send(query, text, kb)
    return


async def handle_pending_admin_message(
    client: Client,
    message: Message,
    *,
    bot_role: str = "secondary",
    extra_admins: Any = None,
) -> bool:
    """Process follow-up admin text input if an /admin prompt is active.

    Returns True if the message was consumed so normal search handlers ignore it.
    """
    user = getattr(message, "from_user", None)
    chat = getattr(message, "chat", None)
    if not user or not chat or not is_admin_user(user.id, extra_admins):
        return False

    pending = runtime_config.get_pending_admin_input(bot_role, user.id)
    if not pending:
        return False

    raw_text = (getattr(message, "text", None) or "").strip()
    if not raw_text:
        return False

    if raw_text.lower() in ("/cancel", "cancel"):
        runtime_config.clear_pending_admin_input(bot_role, user.id)
        text, kb = _build_home_view()
        await message.reply_text("❌ Cancelled.\n\n" + text, reply_markup=kb, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        return True

    action = pending.get("action")
    extra = pending.get("extra") or {}

    if action == "fsub_add":
        target_bot = extra.get("target_bot", "primary")
        parsed = _parse_channel_and_invite(raw_text)
        if not parsed:
            await message.reply_text("❌ Invalid format. Example: <code>-1001234567890 https://t.me/+Hash</code>", parse_mode=ParseMode.HTML)
            return True
        ch_target, ch_url = parsed

        # Best-effort metadata & auto invite link check if bot is already in channel
        chat_title = ""
        bot_is_admin = None
        ref: int | str = int(ch_target) if ch_target.lstrip("-").isdigit() else ch_target
        try:
            chat_obj = await client.get_chat(ref)
            chat_title = (getattr(chat_obj, "title", "") or "").strip()
            if not ch_url:
                ch_url = (getattr(chat_obj, "invite_link", "") or "").strip()
                if not ch_url and getattr(chat_obj, "username", None):
                    ch_url = f"https://t.me/{chat_obj.username}"
            try:
                member = await client.get_chat_member(ref, "me")
                from pyrogram.enums import ChatMemberStatus
                bot_is_admin = getattr(member, "status", None) in (
                    ChatMemberStatus.ADMINISTRATOR,
                    ChatMemberStatus.OWNER,
                )
            except Exception:
                pass
        except Exception:
            pass

        channels, _ = _get_effective_channels(target_bot)
        # Replace if target already exists, else append
        replaced = False
        for item in channels:
            if item["target"] == ch_target:
                item["url"] = ch_url
                replaced = True
                break
        if not replaced:
            channels.append({"target": ch_target, "url": ch_url})

        key = "primary_auth_channels" if target_bot == "primary" else "secondary_auth_channels"
        await runtime_config.update_runtime_config({key: channels})
        runtime_config.clear_pending_admin_input(bot_role, user.id)

        note = f"✅ Saved <code>{_html.escape(ch_target)}</code>"
        if chat_title:
            note += f" (<b>{_html.escape(chat_title)}</b>)"
        if bot_is_admin is False:
            note += "\n⚠️ Bot is not Admin in this channel yet — make the bot Admin to verify members & Join Requests!"
        text, kb = _build_fsub_view(target_bot)
        await message.reply_text(f"{note}\n\n{text}", reply_markup=kb, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        return True

    if action == "fsub_link":
        target_bot = extra.get("target_bot", "primary")
        idx = int(extra.get("index", -1))
        channels, _ = _get_effective_channels(target_bot)
        runtime_config.clear_pending_admin_input(bot_role, user.id)
        if 0 <= idx < len(channels):
            new_url = "" if raw_text.lower() == "clear" else raw_text.strip()
            channels[idx]["url"] = new_url
            key = "primary_auth_channels" if target_bot == "primary" else "secondary_auth_channels"
            await runtime_config.update_runtime_config({key: channels})
            text, kb = _build_fsub_view(target_bot)
            await message.reply_text(f"✅ Invite link updated.\n\n{text}", reply_markup=kb, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        else:
            await message.reply_text("❌ Channel slot no longer exists.")
        return True

    return False
