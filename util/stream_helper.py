"""Stream link generation, /admin display-mode button builder, and timed auto-delete helpers."""

from __future__ import annotations

import asyncio
import html as _html
import logging
from typing import Any
from urllib.parse import quote_plus

from pyrogram import enums
from pyrogram.errors import FloodWait
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from util import ad_gate, runtime_config
from util.human_readable import humanbytes

logger = logging.getLogger(__name__)

FILE_AUTO_DELETE_SECONDS = 15 * 60      # 15 minutes
STREAM_POST_DELETE_SECONDS = 6 * 3600   # 6 hours

# Hold strong references so asyncio tasks aren't GC'd during long 15m / 6h waits
_BACKGROUND_TASKS: set[asyncio.Task] = set()


def schedule_background_task(coro) -> asyncio.Task:
    """Create and retain an asyncio background task until completion."""
    task = asyncio.create_task(coro)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


def schedule_message_auto_delete(msg: Any, delay_seconds: int = STREAM_POST_DELETE_SECONDS) -> asyncio.Task | None:
    """Delete a Telegram message silently after `delay_seconds` without blocking callers."""
    if msg is None:
        return None
    wait_s = max(0, int(delay_seconds))

    async def _delete_later() -> None:
        await asyncio.sleep(wait_s)
        try:
            await msg.delete()
        except Exception:
            pass

    return schedule_background_task(_delete_later())


def _resolve_runtime_defaults(
    *,
    log_channel: int | None = None,
    base_url: str | None = None,
    bot_username: str | None = None,
    admin_ids: Any = None,
) -> tuple[int, str, str, set[int]]:
    info_log = 0
    info_url = ""
    info_admins: Any = ()
    try:
        from info import ADMINS as INFO_ADMINS, LOG_CHANNEL as INFO_LOG, URL as INFO_URL
        info_log = int(INFO_LOG or 0)
        info_url = str(INFO_URL or "")
        info_admins = INFO_ADMINS
    except Exception:
        pass

    eff_log = int(log_channel) if log_channel is not None else info_log
    eff_url = str(base_url if base_url is not None else info_url)

    eff_bot = str(bot_username or "").strip().lstrip("@")
    if not eff_bot:
        try:
            from utils import temp
            eff_bot = str(getattr(temp, "U_NAME", "") or "").strip().lstrip("@")
        except Exception:
            pass

    eff_admins: set[int] = set()
    for src in (admin_ids if admin_ids is not None else info_admins,):
        if src:
            for item in src:
                try:
                    eff_admins.add(int(item))
                except (TypeError, ValueError):
                    pass
    return eff_log, eff_url, eff_bot, eff_admins


async def _send_cached_to_log(client, log_channel: int, file_id: str, caption: str | None = None):
    kwargs = {"chat_id": int(log_channel), "file_id": file_id}
    if caption:
        kwargs["caption"] = caption
    try:
        return await client.send_cached_media(**kwargs)
    except FloodWait as exc:
        wait_s = int(getattr(exc, "value", None) or getattr(exc, "x", 5) or 5)
        await asyncio.sleep(min(wait_s, 60))
        return await client.send_cached_media(**kwargs)


def build_stream_urls(
    log_msg_id: int,
    file_hash: str,
    raw_name: str,
    *,
    fallback_base_url: str = "",
    requester_user_id: int | None = None,
    admin_ids: Any = None,
    is_prime: bool = False,
    is_grace: bool = False,
) -> tuple[str, str]:
    """Build `(browser_url, miniapp_url)` respecting configured domain, VIP zero-ad & Admin Test tokens."""
    resolved_base = runtime_config.get_gate_base_url(fallback_base_url) or fallback_base_url
    base = resolved_base if resolved_base.endswith("/") else f"{resolved_base}/"
    encoded_name = quote_plus(raw_name or "Media_File")
    browser_url = f"{base}watch/{int(log_msg_id)}/{encoded_name}?hash={file_hash}"

    admin_set = set()
    if admin_ids:
        for item in admin_ids:
            try:
                admin_set.add(int(item))
            except (TypeError, ValueError):
                pass

    if is_prime:
        browser_url += f"&noad={ad_gate.create_stream_privilege_token(log_msg_id, 'noad')}"
    elif is_grace:
        browser_url += f"&grace={ad_gate.create_stream_privilege_token(log_msg_id, 'grace')}"
    elif (
        runtime_config.is_ads_enabled()
        and runtime_config.is_web_ads_enabled()
        and runtime_config.is_ads_admin_only()
        and requester_user_id is not None
        and int(requester_user_id) in admin_set
    ):
        browser_url += f"&adp={ad_gate.create_stream_ad_token(log_msg_id)}"

    miniapp_url = f"{browser_url}&webapp=1"
    return browser_url, miniapp_url


def build_stream_post_markup(
    browser_url: str,
    miniapp_url: str,
    *,
    share_file_url: str = "",
    mode: str | None = None,
    allow_webapp: bool = True,
) -> InlineKeyboardMarkup:
    """Build single-file Stream Post inline keyboard controlled by `/admin` stream mode."""
    eff_mode = (mode or runtime_config.get_stream_player_mode()).lower()
    can_webapp = bool(allow_webapp and miniapp_url.startswith("https://"))

    rows: list[list[InlineKeyboardButton]] = []
    if eff_mode == "webapp":
        if can_webapp:
            rows.append([InlineKeyboardButton("🎬 Watch in Mini App", web_app=WebAppInfo(url=miniapp_url))])
        else:
            rows.append([InlineKeyboardButton("▶ Stream Online", url=browser_url)])
        if share_file_url:
            rows.append([InlineKeyboardButton("↗️ Share File", url=share_file_url)])
    elif eff_mode == "external":
        rows.append([InlineKeyboardButton("🌐 Stream in Browser", url=browser_url)])
        if share_file_url:
            rows.append([InlineKeyboardButton("↗️ Share File", url=share_file_url)])
    else:
        if can_webapp:
            rows.append([InlineKeyboardButton("🎬 Watch in Mini App", web_app=WebAppInfo(url=miniapp_url))])
            row2 = [InlineKeyboardButton("🌐 Browser Player", url=browser_url)]
            if share_file_url:
                row2.append(InlineKeyboardButton("↗️ Share File", url=share_file_url))
            rows.append(row2)
        else:
            rows.append([InlineKeyboardButton("▶ Stream Online", url=browser_url)])
            if share_file_url:
                rows.append([InlineKeyboardButton("↗️ Share File", url=share_file_url)])

    return InlineKeyboardMarkup(rows)


def _extract_log_media_info(log_msg: Any, fallback_name: str | None = None, fallback_size: int | None = None) -> tuple[str, str, int]:
    """Extract `(raw_name, short_hash, size_bytes)` from a Telegram message safely."""
    raw_name = fallback_name or ""
    short_hash = ""
    size_bytes = int(fallback_size or 0)
    try:
        from util.file_properties import get_hash, get_media_file_size, get_name
        raw_name = raw_name or get_name(log_msg) or ""
        short_hash = get_hash(log_msg) or ""
        if not size_bytes:
            size_bytes = int(get_media_file_size(log_msg) or 0)
    except Exception:
        for attr in ("document", "video", "audio", "animation"):
            media = getattr(log_msg, attr, None)
            if media is not None:
                raw_name = raw_name or getattr(media, "file_name", "") or ""
                short_hash = getattr(media, "file_unique_id", "")[:6]
                if not size_bytes:
                    size_bytes = int(getattr(media, "file_size", 0) or 0)
                break
    return raw_name or "Media_File", short_hash, size_bytes


def _stream_hint_line(mode: str, can_webapp: bool) -> str:
    if mode == "webapp" and can_webapp:
        return "📱 <i>Tap <b>Watch in Mini App</b> below to stream inside Telegram.</i>\n"
    if mode == "external" or not can_webapp:
        return "🌐 <i>Tap <b>Stream in Browser</b> below to open the fast web player.</i>\n"
    return "🎬 <i>Watch inside Telegram Mini App or open in your Browser below.</i>\n"


async def create_stream_entry(
    client,
    file_id: str,
    *,
    requester_user_id: int | None = None,
    file_name: str | None = None,
    file_size: int | None = None,
    log_channel: int | None = None,
    base_url: str | None = None,
    bot_username: str | None = None,
    admin_ids: Any = None,
) -> dict[str, Any] | None:
    """Copy media reference to LOG_CHANNEL and return generated stream URLs & metadata."""
    eff_log, eff_url, eff_bot, eff_admins = _resolve_runtime_defaults(
        log_channel=log_channel,
        base_url=base_url,
        bot_username=bot_username,
        admin_ids=admin_ids,
    )
    if not eff_log:
        logger.debug("LOG_CHANNEL is not configured; skipping stream post for %s", file_id)
        return None

    await runtime_config.load_runtime_config()
    safe_label = (file_name or "Media_File")[:180]
    log_caption = f"🎬 Stream Link | User: {requester_user_id or 'Unknown'}\n📁 {safe_label}"
    log_msg = await _send_cached_to_log(client, eff_log, file_id, caption=log_caption)
    if not log_msg:
        return None

    raw_name, file_hash, size_bytes = _extract_log_media_info(
        log_msg,
        fallback_name=file_name,
        fallback_size=file_size,
    )
    if not file_hash:
        return None

    is_prime_user = False
    is_grace_user = False
    if requester_user_id is not None:
        is_prime_user = await ad_gate.check_user_prime_safe(requester_user_id)
        if not is_prime_user:
            is_grace_user = await runtime_config.is_fresh_grace_user(requester_user_id)
            if is_grace_user:
                await runtime_config.consume_fresh_grace_use(requester_user_id)

    browser_url, miniapp_url = build_stream_urls(
        log_msg.id,
        file_hash,
        raw_name,
        fallback_base_url=eff_url,
        requester_user_id=requester_user_id,
        admin_ids=eff_admins,
        is_prime=is_prime_user,
        is_grace=is_grace_user,
    )

    share_url = (
        f"https://t.me/share/url?url=https://t.me/{eff_bot}?start=files_{file_id}&text=Download%20File"
        if eff_bot
        else ""
    )
    return {
        "file_id": file_id,
        "log_msg": log_msg,
        "file_name": raw_name,
        "file_size": int(size_bytes or 0),
        "browser_url": browser_url,
        "miniapp_url": miniapp_url,
        "share_url": share_url,
        "is_prime": is_prime_user,
    }


async def send_stream_post_for_file(
    client,
    chat_id: int,
    file_id: str,
    *,
    requester_user_id: int | None = None,
    file_name: str | None = None,
    file_size: int | None = None,
    reply_to_message_id: int | None = None,
    allow_webapp: bool = True,
    delete_after_seconds: int = STREAM_POST_DELETE_SECONDS,
    log_channel: int | None = None,
    base_url: str | None = None,
    bot_username: str | None = None,
    admin_ids: Any = None,
):
    """Generate stream URLs, send Stream Post per /admin mode, and auto-delete after 6 hours."""
    try:
        entry = await create_stream_entry(
            client,
            file_id,
            requester_user_id=requester_user_id if requester_user_id is not None else chat_id,
            file_name=file_name,
            file_size=file_size,
            log_channel=log_channel,
            base_url=base_url,
            bot_username=bot_username,
            admin_ids=admin_ids,
        )
        if not entry:
            return None

        mode = runtime_config.get_stream_player_mode()
        can_webapp = bool(allow_webapp and entry["miniapp_url"].startswith("https://"))
        markup = build_stream_post_markup(
            entry["browser_url"],
            entry["miniapp_url"],
            share_file_url=entry["share_url"],
            mode=mode,
            allow_webapp=allow_webapp,
        )

        disp_name = _html.escape(entry["file_name"])
        sz_str = humanbytes(entry["file_size"]) if entry["file_size"] > 0 else ""
        size_line = f"📦 <b>Size:</b> <code>{_html.escape(sz_str)}</code>\n" if sz_str else ""
        hours = max(1, round(delete_after_seconds / 3600))
        prem_footer = (
            "\n👑 <i>Ad-free stream &amp; direct download:</i> Explore 👉 /premium Membership"
            if (not entry.get("is_prime") and runtime_config.is_premium_sales_enabled())
            else ""
        )
        text = (
            "🎬 <b>Stream Online Ready!</b>\n\n"
            f"📁 <b>File:</b> <code>{disp_name}</code>\n"
            f"{size_line}\n"
            f"{_stream_hint_line(mode, can_webapp)}"
            f"⏳ <i>This stream post will auto-delete in {hours} hours.</i>"
            f"{prem_footer}"
        )

        send_kwargs: dict[str, Any] = {
            "chat_id": int(chat_id),
            "text": text,
            "reply_markup": markup,
            "parse_mode": enums.ParseMode.HTML,
            "disable_web_page_preview": True,
        }
        if reply_to_message_id:
            send_kwargs["reply_to_message_id"] = reply_to_message_id

        stream_msg = await client.send_message(**send_kwargs)
        if delete_after_seconds > 0:
            schedule_message_auto_delete(stream_msg, delete_after_seconds)
        return stream_msg
    except Exception as exc:
        logger.warning("Failed to send stream post for %s: %s", file_id, exc)
        return None


def _short_btn_label(name: str, limit: int = 24) -> str:
    clean = " ".join(str(name or "File").split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


async def send_stream_post_for_files(
    client,
    chat_id: int,
    files_meta: list[dict[str, Any]],
    *,
    requester_user_id: int | None = None,
    allow_webapp: bool = True,
    delete_after_seconds: int = STREAM_POST_DELETE_SECONDS,
    log_channel: int | None = None,
    base_url: str | None = None,
    bot_username: str | None = None,
    admin_ids: Any = None,
) -> list[Any]:
    """Send 1 single Stream Post (or chunked list for Send All) auto-deleting in 6 hours."""
    if not files_meta:
        return []
    if len(files_meta) == 1:
        item = files_meta[0]
        msg = await send_stream_post_for_file(
            client,
            chat_id,
            item["file_id"],
            requester_user_id=requester_user_id,
            file_name=item.get("file_name"),
            file_size=item.get("file_size"),
            allow_webapp=allow_webapp,
            delete_after_seconds=delete_after_seconds,
            log_channel=log_channel,
            base_url=base_url,
            bot_username=bot_username,
            admin_ids=admin_ids,
        )
        return [msg] if msg else []

    entries: list[dict[str, Any]] = []
    for item in files_meta:
        try:
            entry = await create_stream_entry(
                client,
                item["file_id"],
                requester_user_id=requester_user_id if requester_user_id is not None else chat_id,
                file_name=item.get("file_name"),
                file_size=item.get("file_size"),
                log_channel=log_channel,
                base_url=base_url,
                bot_username=bot_username,
                admin_ids=admin_ids,
            )
            if entry:
                entries.append(entry)
        except Exception as exc:
            logger.debug("Skipped stream generation for %s: %s", item.get("file_id"), exc)

    if not entries:
        return []

    mode = runtime_config.get_stream_player_mode()
    hours = max(1, round(delete_after_seconds / 3600))
    sent_msgs: list[Any] = []
    chunk_size = 8

    for start in range(0, len(entries), chunk_size):
        chunk = entries[start : start + chunk_size]
        lines = [f"🎬 <b>Stream Links Ready ({start + 1}–{start + len(chunk)}):</b>\n"]
        rows: list[list[InlineKeyboardButton]] = []

        for offset, ent in enumerate(chunk):
            idx = start + offset + 1
            sz = humanbytes(ent["file_size"]) if ent["file_size"] > 0 else ""
            sz_tag = f" ({_html.escape(sz)})" if sz else ""
            lines.append(f"<b>{idx}.</b> <code>{_html.escape(ent['file_name'][:80])}</code>{sz_tag}")

            can_webapp = bool(allow_webapp and ent["miniapp_url"].startswith("https://"))
            short_lbl = _short_btn_label(ent["file_name"])
            if mode == "webapp" and can_webapp:
                rows.append([
                    InlineKeyboardButton(f"🎬 {idx}. {short_lbl}", web_app=WebAppInfo(url=ent["miniapp_url"]))
                ])
            elif mode == "external" or not can_webapp:
                rows.append([
                    InlineKeyboardButton(f"🌐 {idx}. {short_lbl}", url=ent["browser_url"])
                ])
            else:
                rows.append([
                    InlineKeyboardButton(f"🎬 {idx}. Mini App — {_short_btn_label(ent['file_name'], 14)}", web_app=WebAppInfo(url=ent["miniapp_url"])),
                    InlineKeyboardButton("🌐 Browser", url=ent["browser_url"]),
                ])

        lines.append(f"\n⏳ <i>This stream post will auto-delete in {hours} hours.</i>")
        if not any(ent.get("is_prime") for ent in entries) and runtime_config.is_premium_sales_enabled():
            lines.append("👑 <i>Ad-free stream &amp; direct download:</i> Explore 👉 /premium Membership")
        try:
            msg = await client.send_message(
                chat_id=int(chat_id),
                text="\n".join(lines),
                reply_markup=InlineKeyboardMarkup(rows),
                parse_mode=enums.ParseMode.HTML,
                disable_web_page_preview=True,
            )
            if delete_after_seconds > 0:
                schedule_message_auto_delete(msg, delete_after_seconds)
            sent_msgs.append(msg)
        except Exception as exc:
            logger.warning("Failed to send consolidated stream post: %s", exc)

    return sent_msgs
