"""Shared Telegram /admin control panel for Primary Bot and Secondary Bot.

Lets admins manage live via inline buttons without touching Railway/Koyeb env vars:
- Primary & Secondary Bot Force-Sub Channel IDs & Invite Links
- Ads Master ON/OFF, Test Mode (Admin Only vs All Users), Frequency (Per-File / 12h / 24h), Timer
- Gate Domain (e.g. https://onlinemp4.com) & Adsterra/Monetag Script Slots
- Instant 1-Page Gate & Stream Ad Test Links + Live Bot Usage Stats
"""

from __future__ import annotations

import html as _html
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.errors import RPCError
from pyrogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from util import ad_gate, runtime_config

logger = logging.getLogger(__name__)

_CHANNEL_INPUT_SPLIT_RE = re.compile(r"[\s|,]+")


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


def _format_slot_badge(val: str) -> str:
    return f"✅ ({len(val)}ch)" if val else "❌ Empty"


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
    m_zone = runtime_config.get_monetag_zone_id()
    text = (
        "📺 <b>Stream Player Display Mode</b>\n\n"
        f"• <b>Active Option:</b> {short_label}\n"
        f"• <b>Behavior:</b> <i>{desc}</i>\n"
        f"• <b>Mini App Monetag Zone:</b> <code>{_html.escape(m_zone or 'Not Set')}</code>\n\n"
        "<i>Neeche se simple option chunein — jab bhi bot movie file ya Stream Post bhejega, "
        "user ko sirf chune hue button(s) hi dikhenge:</i>"
    )
    kb = InlineKeyboardMarkup([
        _stream_mode_row("adm:stream_set", mode),
        [InlineKeyboardButton("💰 Open Ads & Mode Controls", callback_data="adm:ads")],
        [InlineKeyboardButton("🔙 Back to /admin", callback_data="adm:home")],
    ])
    return text, kb


def _build_home_view() -> tuple[str, InlineKeyboardMarkup]:
    snap = runtime_config.get_snapshot()
    snippets = runtime_config.get_ad_snippets()

    pri_list, pri_ovr = _get_effective_channels("primary")
    sec_list, sec_ovr = _get_effective_channels("secondary")

    ads_on = bool(snap.get("ads_enabled"))
    admin_only = bool(snap.get("ads_admin_only"))
    if not ads_on:
        ads_status = "❌ OFF (No ads anywhere)"
    elif admin_only:
        ads_status = "🧪 ON — Admin Test Only (Users Safe)"
    else:
        ads_status = "🌍 ON — LIVE for All Free Users"

    freq_map = {
        "per_file": "Per File Link",
        "verify_12h": "12-Hour Verify Pass",
        "verify_24h": "24-Hour Verify Pass",
    }
    freq_label = freq_map.get(str(snap.get("ads_frequency")), "Per File Link")
    timer_s = runtime_config.get_ads_timer_seconds()
    gate_url = runtime_config.get_gate_base_url() or "Not Set (Fallback Env)"
    web_ads = "✅ ON" if snap.get("web_ads_enabled") else "❌ OFF"
    _, stream_short, _ = _stream_mode_meta()
    fsub_admins = "✅ Checked" if runtime_config.get_force_sub_check_admins(True) else "⏭ Bypassed"

    pri_tag = "Live DB" if pri_ovr else "Env"
    sec_tag = "Live DB" if sec_ovr else "Env"

    text = (
        "🛠 <b>iMovies Admin Control Center</b>\n\n"
        f"📢 <b>Primary Force-Sub:</b> <code>{len(pri_list)}</code> ch ({pri_tag})\n"
        f"📢 <b>Secondary Force-Sub:</b> <code>{len(sec_list)}</code> ch ({sec_tag})\n"
        f"👮 <b>Force-Sub on Admins:</b> {fsub_admins}\n\n"
        f"💰 <b>Ads Status:</b> {ads_status}\n"
        f"🔁 <b>Gate Mode:</b> {freq_label} | ⏱ <b>Timer:</b> <code>{timer_s}s</code>\n"
        f"📺 <b>Stream Player:</b> {stream_short} | <b>Web Ads:</b> {web_ads}\n"
        f"🌐 <b>Gate Domain:</b> <code>{_html.escape(gate_url)}</code>\n\n"
        f"🧩 <b>Ad Slots:</b> Head {_format_slot_badge(snippets['ad_head_script'])} • "
        f"Social {_format_slot_badge(snippets['ad_social_script'])}\n"
        f"• Top {_format_slot_badge(snippets['ad_top_html'])} • "
        f"Mid {_format_slot_badge(snippets['ad_mid_html'])} • "
        f"Bottom {_format_slot_badge(snippets['ad_bottom_html'])}\n"
        f"• DirectLink {_format_slot_badge(snippets['ad_direct_link'])}"
    )

    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📢 Primary Force-Sub", callback_data="adm:fsub:primary"),
            InlineKeyboardButton("📢 Secondary Force-Sub", callback_data="adm:fsub:secondary"),
        ],
        [
            InlineKeyboardButton("💰 Ads & Mode Controls", callback_data="adm:ads"),
            InlineKeyboardButton("🌐 Domain & Ad Codes", callback_data="adm:codes"),
        ],
        [
            InlineKeyboardButton(f"📺 Stream: {stream_short}", callback_data="adm:stream"),
            InlineKeyboardButton("🧪 Test 1-Page Gate", callback_data="adm:test"),
        ],
        [
            InlineKeyboardButton("📊 Live Bot Stats", callback_data="adm:stats"),
        ],
        [
            InlineKeyboardButton("🔄 Refresh", callback_data="adm:home"),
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


def _build_ads_view() -> tuple[str, InlineKeyboardMarkup]:
    snap = runtime_config.get_snapshot()
    ads_on = bool(snap.get("ads_enabled"))
    admin_only = bool(snap.get("ads_admin_only"))
    freq = runtime_config.get_ads_frequency()
    timer_s = runtime_config.get_ads_timer_seconds()
    timer_label = "Instant (0s — No Wait)" if timer_s <= 0 else f"{timer_s} seconds"
    web_ads = bool(snap.get("web_ads_enabled"))
    stream_mode, stream_short, stream_desc = _stream_mode_meta()
    monetag_zone = runtime_config.get_monetag_zone_id()

    freq_desc = {
        "per_file": "Per File Link (Har deep bot file link 1-page gate se jaayega)",
        "verify_12h": "12-Hour Verify Pass (12h mein 1 baar 1-page verify)",
        "verify_24h": "24-Hour Verify Pass (24h mein 1 baar 1-page verify)",
    }.get(freq, "Per File Link")

    text = (
        "💰 <b>Ads & Gate Behavior Controls</b>\n\n"
        f"• <b>Master Ads Switch:</b> {'✅ ON' if ads_on else '❌ OFF'}\n"
        f"• <b>Audience Mode:</b> {'🧪 Admin Test Only (Regular users unaffected)' if admin_only else '🌍 All Users (LIVE)'}\n"
        f"• <b>Frequency:</b> {freq_desc}\n"
        f"• <b>1-Page Countdown Timer:</b> <code>{timer_label}</code>\n"
        f"• <b>Web Stream & Download Ads (req/dl):</b> {'✅ ON' if web_ads else '❌ OFF'}\n"
        f"• <b>Stream Buttons:</b> {stream_short} — <i>{stream_desc}</i>\n"
        f"• <b>Mini App Monetag Zone:</b> <code>{_html.escape(monetag_zone or 'Not Set')}</code>\n\n"
        "<i>Recommended flow: Pehle 'Admin Test Only' mein go.onlinemp4.com par ads test karein, "
        "sab ok lage tab 'All Users (LIVE)' switch karein.</i>"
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
                f"Mode: {freq.upper().replace('_', ' ')}",
                callback_data="adm:ads_cycle_freq",
            ),
            InlineKeyboardButton(
                f"Web Stream Ads: {'✅ ON' if web_ads else '❌ OFF'}",
                callback_data="adm:ads_toggle_web",
            ),
        ],
        _stream_mode_row("adm:ads_stream_set", stream_mode),
        [
            InlineKeyboardButton("➖ -2s", callback_data="adm:ads_timer:-2"),
            InlineKeyboardButton(f"⏱ {timer_s}s" if timer_s > 0 else "⏱ 0s (Instant)", callback_data="adm:noop"),
            InlineKeyboardButton("➕ +2s", callback_data="adm:ads_timer:+2"),
        ],
        [
            InlineKeyboardButton("⚡ 0s (No Wait)", callback_data="adm:ads_set_t:0"),
            InlineKeyboardButton("⚡ 5s", callback_data="adm:ads_set_t:5"),
            InlineKeyboardButton("⚡ 8s", callback_data="adm:ads_set_t:8"),
            InlineKeyboardButton("⚡ 10s", callback_data="adm:ads_set_t:10"),
        ],
        [
            InlineKeyboardButton("🔄 Reset 12h/24h Verify Passes", callback_data="adm:ads_reset_passes"),
        ],
        [
            InlineKeyboardButton("🧪 Get Test Gate Link", callback_data="adm:test"),
            InlineKeyboardButton("🔙 Back to /admin", callback_data="adm:home"),
        ],
    ])
    return text, kb


def _build_codes_view() -> tuple[str, InlineKeyboardMarkup]:
    snippets = runtime_config.get_ad_snippets()
    gate_url = runtime_config.get_gate_base_url() or "Not Set"
    m_zone = runtime_config.get_monetag_zone_id()
    m_fn = runtime_config.get_monetag_sdk_fn()

    text = (
        "🌐 <b>Gate Domain & Adsterra/Monetag Script Slots</b>\n\n"
        f"• <b>Gate Domain URL:</b> <code>{_html.escape(gate_url)}</code>\n"
        f"• <b>Monetag Mini App Zone:</b> <code>{_html.escape(m_zone or 'Not Set')}</code> "
        f"(<code>{_html.escape(m_fn or '-')}</code>)\n"
        f"• <b>Head / Popunder Script:</b> {_format_slot_badge(snippets['ad_head_script'])}\n"
        f"• <b>Social Bar Script:</b> {_format_slot_badge(snippets['ad_social_script'])}\n"
        f"• <b>Top Banner HTML:</b> {_format_slot_badge(snippets['ad_top_html'])}\n"
        f"• <b>Mid Native Banner HTML:</b> {_format_slot_badge(snippets['ad_mid_html'])}\n"
        f"• <b>Bottom / Rail Banner HTML:</b> {_format_slot_badge(snippets['ad_bottom_html'])}\n"
        f"• <b>Direct / Smartlink URL:</b> {_format_slot_badge(snippets['ad_direct_link'])}\n\n"
        "<i>Kisi bhi slot ko update karne ke liye button tap karein aur script/URL reply karein "
        "(hatane ke liye <code>clear</code> bhejein).</i>"
    )

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🌐 Set Gate Domain (e.g. go.onlinemp4.com)", callback_data="adm:set_code:gate_base_url")],
        [InlineKeyboardButton("📱 Set Monetag Mini App SDK / Zone", callback_data="adm:set_code:monetag_zone_id")],
        [
            InlineKeyboardButton("🔥 Head / Popunder", callback_data="adm:set_code:ad_head_script"),
            InlineKeyboardButton("💬 Social Bar", callback_data="adm:set_code:ad_social_script"),
        ],
        [
            InlineKeyboardButton("🖼 Top Banner", callback_data="adm:set_code:ad_top_html"),
            InlineKeyboardButton("📦 Mid Native", callback_data="adm:set_code:ad_mid_html"),
        ],
        [
            InlineKeyboardButton("⬇️ Bottom / Rail Banner", callback_data="adm:set_code:ad_bottom_html"),
            InlineKeyboardButton("🔗 Direct Link URL", callback_data="adm:set_code:ad_direct_link"),
        ],
        [
            InlineKeyboardButton("🗑 Clear All Ad Scripts", callback_data="adm:clear_all_codes_ask"),
            InlineKeyboardButton("🔙 Back to /admin", callback_data="adm:home"),
        ],
    ])
    return text, kb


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


async def _build_test_view(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    snap = runtime_config.get_snapshot()
    gate_base = runtime_config.get_gate_base_url()
    file_bot = ""
    try:
        from utils import temp
        file_bot = str(getattr(temp, "U_NAME", "") or "").strip().lstrip("@")
    except Exception:
        pass
    if not file_bot:
        try:
            from autofilter_bot.config import load_primary_config
            cfg = load_primary_config()
            if cfg:
                file_bot = cfg.file_bot_username
        except Exception:
            pass
    file_bot = file_bot or "iMoviesMagic_Bot"

    sample_fid = None
    sample_name = "Test Sample File (Demo)"
    db = runtime_config.get_runtime_db()
    if db is not None:
        try:
            coll_name = "Telegram_files"
            try:
                from info import COLLECTION_NAME
                coll_name = COLLECTION_NAME or "Telegram_files"
            except Exception:
                pass
            doc = await db[coll_name].find_one({}, {"_id": 1, "file_name": 1})
            if doc and doc.get("_id"):
                sample_fid = str(doc["_id"])
                sample_name = str(doc.get("file_name") or sample_name)
        except Exception:
            pass

    target_type = "file" if sample_fid else "test"
    target_val = sample_fid or "demo"
    test_gate_url = ad_gate.build_gate_url(
        target_type,
        target_val,
        file_bot_username=file_bot,
        user_id=user_id,
        preview=True,
    )
    home_preview_url = f"{gate_base}/?adp={ad_gate.create_home_ad_token()}" if gate_base else ""

    rows: list[list[InlineKeyboardButton]] = []
    if gate_base and test_gate_url.startswith(("http://", "https://")):
        rows.append([InlineKeyboardButton("🚀 Open 1-Page Ad Gate Test", url=test_gate_url)])
    if home_preview_url:
        rows.append([InlineKeyboardButton("🌐 Preview Homepage With Ads", url=home_preview_url)])
    rows.append([InlineKeyboardButton("🔙 Back to /admin", callback_data="adm:home")])

    domain_note = (
        f"<code>{_html.escape(gate_base)}</code>"
        if gate_base
        else "❌ <i>Not set! Domain & Ad Codes mein जाकर https://onlinemp4.com set karein.</i>"
    )
    text = (
        "🧪 <b>Admin Test & Preview</b>\n\n"
        f"• <b>Gate Domain:</b> {domain_note}\n"
        f"• <b>Sample Target:</b> <code>{_html.escape(sample_name[:60])}</code>\n"
        f"• <b>Ads Master:</b> {'✅ ON' if snap.get('ads_enabled') else '❌ OFF'} | "
        f"<b>Audience:</b> {'🧪 Admin Only' if snap.get('ads_admin_only') else '🌍 All Users'}\n\n"
        "<i>Neeche button par click karke apna 1-page gate + Adsterra codes live test karein. "
        "Bot mein kisi movie ko search karke file button click karne par bhi aapko yahi gate dikhega!</i>"
    )
    return text, InlineKeyboardMarkup(rows)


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

    # Ads & mode menus
    if data == "adm:ads":
        await query.answer()
        text, kb = _build_ads_view()
        await _edit_or_send(query, text, kb)
        return

    if data == "adm:ads_toggle_master":
        curr = runtime_config.is_ads_enabled()
        await runtime_config.update_runtime_config({"ads_enabled": not curr})
        await query.answer(f"Ads Master: {'ON ✅' if not curr else 'OFF ❌'}")
        text, kb = _build_ads_view()
        await _edit_or_send(query, text, kb)
        return

    if data == "adm:ads_toggle_aud":
        curr = runtime_config.is_ads_admin_only()
        await runtime_config.update_runtime_config({"ads_admin_only": not curr})
        await query.answer("Audience: Admin Test Only 🧪" if not curr else "Audience: All Users LIVE 🌍")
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

    if data == "adm:ads_toggle_web":
        curr = runtime_config.is_web_ads_enabled()
        await runtime_config.update_runtime_config({"web_ads_enabled": not curr})
        await query.answer(f"Web Stream Ads: {'ON ✅' if not curr else 'OFF ❌'}")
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

    if data == "adm:ads_toggle_miniapp":
        order = ["both", "webapp", "external"]
        curr = runtime_config.get_stream_player_mode()
        nxt = order[(order.index(curr) + 1) % len(order)] if curr in order else "both"
        await runtime_config.update_runtime_config({
            "stream_player_mode": nxt,
            "miniapp_player_enabled": nxt in ("webapp", "both"),
        })
        _, short_label, _ = _stream_mode_meta(nxt)
        await query.answer(f"Stream Option: {short_label}")
        text, kb = _build_ads_view()
        await _edit_or_send(query, text, kb)
        return

    if data.startswith("adm:ads_timer:"):
        delta = int(data.split(":")[-1])
        new_val = max(0, min(30, runtime_config.get_ads_timer_seconds() + delta))
        await runtime_config.update_runtime_config({"ads_timer_seconds": new_val})
        await query.answer("Timer: Instant (0s)" if new_val == 0 else f"Timer: {new_val}s")
        text, kb = _build_ads_view()
        await _edit_or_send(query, text, kb)
        return

    if data.startswith("adm:ads_set_t:"):
        new_val = max(0, min(30, int(data.split(":")[-1])))
        await runtime_config.update_runtime_config({"ads_timer_seconds": new_val})
        await query.answer("Timer set to Instant (0s)" if new_val == 0 else f"Timer set to {new_val}s")
        text, kb = _build_ads_view()
        await _edit_or_send(query, text, kb)
        return

    if data == "adm:ads_reset_passes":
        await runtime_config.clear_all_verify_passes()
        await query.answer("All 12h/24h verify passes cleared ✅", show_alert=True)
        text, kb = _build_ads_view()
        await _edit_or_send(query, text, kb)
        return

    # Domain & Ad script codes
    if data == "adm:codes":
        runtime_config.clear_pending_admin_input(bot_role, user.id)
        await query.answer()
        text, kb = _build_codes_view()
        await _edit_or_send(query, text, kb)
        return

    if data.startswith("adm:set_code:"):
        field = data.split(":", 2)[2]
        labels = {
            "gate_base_url": ("🌐 Gate Domain URL", "Send your domain URL, e.g. <code>https://go.onlinemp4.com</code> (or <code>clear</code>):"),
            "monetag_zone_id": ("📱 Monetag Telegram Mini App Zone", "Paste your Monetag Zone ID (e.g. <code>12508981</code>) OR paste the full <code>&lt;script data-zone='...' data-sdk='...'&gt;</code> tag (or send <code>clear</code>):"),
            "ad_head_script": ("🔥 Head / Popunder Script", "Paste the <code>&lt;script&gt;...&lt;/script&gt;</code> code for Head / Popunder (or send <code>clear</code>):"),
            "ad_social_script": ("💬 Social Bar Script", "Paste the Adsterra Social Bar <code>&lt;script&gt;...&lt;/script&gt;</code> code (or send <code>clear</code>):"),
            "ad_top_html": ("🖼 Top Banner HTML", "Paste your Top Banner HTML/script snippet (or send <code>clear</code>):"),
            "ad_mid_html": ("📦 Mid Native Banner HTML", "Paste your Native / Mid Banner HTML/script snippet (or send <code>clear</code>):"),
            "ad_bottom_html": ("⬇️ Bottom / Rail Banner HTML", "Paste your Bottom/Rail Banner HTML/script snippet (or send <code>clear</code>):"),
            "ad_direct_link": ("🔗 Direct / Smartlink URL", "Paste your Direct Link URL (<code>https://...</code>) or send <code>clear</code>:"),
        }
        if field not in labels:
            await query.answer("Invalid field.", show_alert=True)
            return
        title, instruction = labels[field]
        runtime_config.set_pending_admin_input(bot_role, user.id, "set_code", {"field": field})
        await query.answer()
        await _edit_or_send(
            query,
            f"<b>{title}</b>\n\n{instruction}\n\n<i>Send /cancel or tap Cancel below to abort.</i>",
            InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="adm:codes")]]),
        )
        return

    if data == "adm:clear_all_codes_ask":
        await query.answer()
        await _edit_or_send(
            query,
            "⚠️ <b>Clear ALL saved Ad Scripts?</b>\n\n"
            "This clears Head/Popunder, Social Bar, Top/Mid/Bottom Banners, and Direct Link URL "
            "(your Gate Domain URL will stay saved).",
            InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("✅ Yes, Clear Scripts", callback_data="adm:clear_all_codes_do"),
                    InlineKeyboardButton("❌ Cancel", callback_data="adm:codes"),
                ]
            ]),
        )
        return

    if data == "adm:clear_all_codes_do":
        await runtime_config.update_runtime_config({
            "ad_head_script": "",
            "ad_social_script": "",
            "ad_top_html": "",
            "ad_mid_html": "",
            "ad_bottom_html": "",
            "ad_direct_link": "",
        })
        await query.answer("Cleared all ad scripts ✅")
        text, kb = _build_codes_view()
        await _edit_or_send(query, text, kb)
        return

    if data == "adm:stats":
        await query.answer()
        text, kb = await _build_stats_view()
        await _edit_or_send(query, text, kb)
        return

    if data == "adm:test":
        await query.answer()
        text, kb = await _build_test_view(user.id)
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

    if action == "set_code":
        field = extra.get("field", "")
        runtime_config.clear_pending_admin_input(bot_role, user.id)
        val = "" if raw_text.lower() == "clear" else raw_text.strip()
        if field == "gate_base_url" and val:
            if not val.startswith(("http://", "https://")):
                val = f"https://{val}"
            val = val.rstrip("/")
        if field == "ad_direct_link" and val and not val.startswith(("http://", "https://")):
            await message.reply_text("❌ Direct Link must start with `https://` or `http://`. Try again from /admin.")
            return True

        if field == "monetag_zone_id":
            if not val:
                await runtime_config.update_runtime_config({"monetag_zone_id": "", "monetag_sdk_fn": ""})
            else:
                z_match = re.search(r"data-zone=['\"]?(\d+)['\"]?", val)
                s_match = re.search(r"data-sdk=['\"]?([A-Za-z0-9_]+)['\"]?", val)
                zone_val = z_match.group(1) if z_match else val.strip()
                sdk_val = s_match.group(1) if s_match else (f"show_{zone_val}" if zone_val.isdigit() else "")
                await runtime_config.update_runtime_config({"monetag_zone_id": zone_val, "monetag_sdk_fn": sdk_val})
            text, kb = _build_codes_view()
            await message.reply_text(
                f"✅ Updated Monetag Mini App SDK!\n\n{text}",
                reply_markup=kb,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            return True

        await runtime_config.update_runtime_config({field: val})
        text, kb = _build_codes_view()
        await message.reply_text(
            f"✅ Updated <code>{_html.escape(field)}</code>!\n\n{text}",
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return True

    return False
