"""Channel posting engine for Screenshot 1 & Screenshot 2 templates."""

from __future__ import annotations

import logging
import os
from pyrogram import Client
from pyrogram.errors import RPCError

from ..config import Config
from ..core.tmdb import MediaMeta, create_http_session, format_screenshot_1_caption, format_screenshot_2_caption
from .keyboards import build_screenshot_1_keyboard, build_screenshot_2_keyboard

logger = logging.getLogger(__name__)


def _markup_to_botapi_dict(keyboard) -> dict:
    rows = []
    for row in getattr(keyboard, "inline_keyboard", []) or []:
        btn_row = []
        for btn in row:
            item = {"text": btn.text}
            if getattr(btn, "url", None):
                item["url"] = btn.url
            elif getattr(btn, "callback_data", None):
                item["callback_data"] = btn.callback_data
            btn_row.append(item)
        if btn_row:
            rows.append(btn_row)
    return {"inline_keyboard": rows}


async def _bot_api_post(
    bot_token: str,
    chat_id: int | str,
    caption: str,
    keyboard,
    photo: str | None = None,
) -> tuple[bool, str]:
    """Fallback to Telegram Bot API HTTP if Pyrogram fails with PeerIdInvalid or media fetch error."""
    if not bot_token:
        return False, "Missing bot token"
    reply_markup = _markup_to_botapi_dict(keyboard)
    base = f"https://api.telegram.org/bot{bot_token}"
    try:
        async with create_http_session() as session:
            if photo and photo.startswith("http"):
                payload = {
                    "chat_id": chat_id,
                    "photo": photo,
                    "caption": caption[:1024],
                    "reply_markup": reply_markup,
                }
                async with session.post(f"{base}/sendPhoto", json=payload) as resp:
                    data = await resp.json(content_type=None)
                    if data.get("ok"):
                        return True, ""
                    err = str(data.get("description") or f"HTTP {resp.status}")
                    logger.warning("Bot API sendPhoto failed for %s: %s", chat_id, err)
            payload_msg = {
                "chat_id": chat_id,
                "text": caption[:4096],
                "reply_markup": reply_markup,
            }
            async with session.post(f"{base}/sendMessage", json=payload_msg) as resp:
                data = await resp.json(content_type=None)
                if data.get("ok"):
                    return True, ""
                return False, str(data.get("description") or f"HTTP {resp.status}")
    except Exception as exc:
        return False, str(exc)


async def _send_channel_post(
    client: Client,
    config: Config,
    target: int | str,
    caption: str,
    keyboard,
    photo: str | None,
    channel_label: str,
) -> bool:
    clients_to_try: list[Client] = [client]
    try:
        from lazybot import LazyPrincessBot
        if LazyPrincessBot and getattr(LazyPrincessBot, "is_connected", False) and LazyPrincessBot is not client:
            clients_to_try.append(LazyPrincessBot)
    except Exception:
        pass

    has_photo = bool(photo and (photo.startswith("http") or os.path.exists(photo)))
    last_err = ""

    for sender in clients_to_try:
        if has_photo:
            try:
                await sender.send_photo(target, photo=photo, caption=caption[:1024], reply_markup=keyboard)
                return True
            except RPCError as exc:
                last_err = str(exc)
                logger.warning("send_photo failed for %s (%s): %s", channel_label, target, exc)
        try:
            await sender.send_message(target, text=caption[:4096], reply_markup=keyboard, disable_web_page_preview=True)
            return True
        except RPCError as exc:
            last_err = str(exc)
            logger.warning("send_message failed for %s (%s): %s", channel_label, target, exc)

    ok, api_err = await _bot_api_post(config.bot_token, target, caption, keyboard, photo=photo if has_photo else None)
    if ok:
        return True
    logger.error("Failed to post to %s (%s): %s | BotAPI: %s", channel_label, target, last_err, api_err)
    return False


def resolve_updates_channel_join_url(config: Config) -> str:
    """Resolve the 'Join Channel' button URL for Updates Channel posts.

    Prefers PRIMARY_AUTH_CHANNEL_INVITE_URLS (a distinct channel to promote) rather than
    repeating updates_channel_invite_link (the same Updates Channel the user is already viewing).
    """
    same_channel_url = (getattr(config, "updates_channel_invite_link", "") or "").strip()
    auth_urls = [
        str(u).strip()
        for u in (getattr(config, "auth_channel_invite_urls", ()) or ())
        if str(u).strip()
    ]
    for url in auth_urls:
        if url != same_channel_url:
            return url
    fallback_link = (getattr(config, "updates_channel_link", "") or "").strip()
    if fallback_link and fallback_link != same_channel_url:
        return fallback_link
    if auth_urls:
        return auth_urls[0]
    return fallback_link or same_channel_url


async def post_to_updates_channel(client: Client, config: Config, meta: MediaMeta) -> bool:
    """Post to Updates Channel using Screenshot 1 Template:

    Photo: Poster
    Caption: Screenshot 1 Template
    Buttons: [📩 Click to get Files 📩] / [Join Channel] [Join Group] / [Watch Trailer]
    """
    if not config.update_channel:
        logger.warning("UPDATE_CHANNEL is not configured.")
        return False

    bot_info = getattr(client, "me", None)
    if not bot_info or not getattr(bot_info, "username", None):
        try:
            bot_info = await client.get_me()
            client.me = bot_info
        except Exception:
            pass
    bot_username = getattr(bot_info, "username", None) or ""
    caption = format_screenshot_1_caption(meta)
    keyboard = build_screenshot_1_keyboard(
        bot_username=bot_username,
        query=meta.title,
        updates_channel_link=resolve_updates_channel_join_url(config),
        group_1_url=config.movie_group_1_url,
        group_2_url=config.movie_group_2_url,
        season_number=meta.season_number,
        trailer_url=meta.trailer_url,
        year=meta.year,
    )

    photo = meta.poster_url or config.default_thumbnail_path
    ok = await _send_channel_post(
        client,
        config,
        config.update_channel,
        caption,
        keyboard,
        photo,
        "Updates Channel",
    )
    if ok:
        logger.info("Successfully posted %r to Updates Channel (%s)", meta.title, config.update_channel)
    return ok


async def post_to_public_channel(client: Client, config: Config, meta: MediaMeta) -> bool:
    """Post to Public Channel using Screenshot 2 Template:

    Photo: Poster
    Caption: Screenshot 2 Template (Full storyline, cast, monospace year, disclaimer)
    Buttons: [📩 Click to get Files 📩] / [Movie Group] [Watch Trailer] / [🔔 Join Updates Channel]
    """
    target = config.public_channel or config.update_channel
    if not target:
        logger.warning("PUBLIC_CHANNEL is not configured.")
        return False

    bot_info = getattr(client, "me", None)
    if not bot_info or not getattr(bot_info, "username", None):
        try:
            bot_info = await client.get_me()
            client.me = bot_info
        except Exception:
            pass
    bot_username = getattr(bot_info, "username", None) or ""
    caption = format_screenshot_2_caption(meta)
    keyboard = build_screenshot_2_keyboard(
        bot_username=bot_username,
        query=meta.title,
        updates_channel_link=getattr(config, "updates_channel_invite_link", None) or "https://t.me/+cQxPLyBRxm0wNzM9",
        group_1_url=config.movie_group_1_url,
        group_2_url=config.movie_group_2_url,
        season_number=meta.season_number,
        trailer_url=meta.trailer_url,
    )

    photo = meta.poster_url or config.default_thumbnail_path
    ok = await _send_channel_post(
        client,
        config,
        target,
        caption,
        keyboard,
        photo,
        "Public Channel",
    )
    if ok:
        logger.info("Successfully posted %r to Public Channel (%s)", meta.title, target)
    return ok

