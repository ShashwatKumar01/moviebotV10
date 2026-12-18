"""Force Sub Engine for Primary AutoFilter Bot.

Supports:
- Multiple Public & Private Auth Channels
- Immediate authorization on Chat Join Request (exact logic from TeraDl/main.py)
- In-memory fast cache backed by persistent MongoDB collection
- Seamless 'Try Again' callback to resume user's query/download
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from urllib.parse import urlparse
from typing import Any
from pyrogram import Client, filters
from pyrogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    CallbackQuery,
    ChatJoinRequest,
)
from pyrogram.enums import ChatMemberStatus, ChatType
from pyrogram.errors import (
    UserNotParticipant,
    ChatAdminRequired,
    RPCError,
)

from ..config import Config
from ..core.database import Database
from ..core.tmdb import create_http_session

logger = logging.getLogger(__name__)

# user_id -> {chat_id: timestamp}
_join_requests: dict[int, dict[int, float]] = {}
_force_sub_id_cache: dict[str, int] = {}
_force_sub_title_cache: dict[str, str] = {}
_force_sub_url_cache: dict[str, str] = {}


def _now_ts() -> float:
    return time.time()


def get_force_sub_request_ttl_seconds() -> int:
    """How long pending join requests stay valid (0 = never expire, matching DiskwalaDl)."""
    try:
        hours = float(os.getenv("FORCE_SUB_REQUEST_TTL_HOURS", "0") or "0")
    except ValueError:
        hours = 0.0
    return max(0, int(hours * 3600))


def record_join_request(user_id: int, chat_id: int, db: Database | None = None) -> None:
    """Record that a user requested to join a private chat (in-memory, shared cache, and DB)."""
    uid = int(user_id)
    cid = int(chat_id)
    now = _now_ts()
    _join_requests.setdefault(uid, {})[cid] = now
    try:
        from utils import _SECONDARY_JOIN_REQUESTS
        _SECONDARY_JOIN_REQUESTS.setdefault(uid, {})[cid] = now
    except Exception:
        pass
    if db:
        try:
            asyncio.create_task(db.save_join_request(uid, cid))
        except Exception:
            pass


async def has_join_request(
    user_id: int,
    chat_id: int,
    db: Database | None = None,
    max_age_seconds: int | None = None,
) -> bool:
    """Check if a still-valid join request exists in Primary or Secondary caches/collections."""
    uid = int(user_id)
    cid = int(chat_id)
    ttl = get_force_sub_request_ttl_seconds() if max_age_seconds is None else int(max_age_seconds)
    now = _now_ts()

    ts = _join_requests.get(uid, {}).get(cid)
    if ts is not None:
        if ttl <= 0 or (now - ts) <= ttl:
            return True
        _join_requests.get(uid, {}).pop(cid, None)

    if db:
        found = await db.has_join_request(uid, cid, max_age_seconds=ttl)
        if found:
            _join_requests.setdefault(uid, {})[cid] = now
            return True

    # Cross-bot fallback: check Secondary Bot cache + collection in case only Secondary received the update
    try:
        from utils import has_secondary_join_req
        if has_secondary_join_req(uid, cid, max_age_seconds=ttl):
            _join_requests.setdefault(uid, {})[cid] = now
            return True
    except Exception:
        pass

    try:
        from database.users_chats_db import db as legacy_db
        if legacy_db and await legacy_db.find_join_req(uid, cid, max_age_seconds=ttl):
            _join_requests.setdefault(uid, {})[cid] = now
            return True
    except Exception:
        pass

    return False


def _force_sub_join_url_for(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return ""
    if raw.startswith(("http://", "https://")):
        return raw
    if raw.startswith("@"):
        return f"https://t.me/{raw.lstrip('@')}"
    if raw.startswith("-100"):
        return ""
    return f"https://t.me/{raw}"


def _force_sub_chat_ref_for(raw: str) -> str | int | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    if raw.startswith("-100") and raw[1:].isdigit():
        return int(raw)
    if raw.startswith("@"):
        return raw
    if raw.startswith(("http://", "https://")):
        parsed = urlparse(raw)
        path = (parsed.path or "").strip("/")
        if not path or path.startswith("+"):
            return None
        return f"@{path.split('/')[0]}"
    if raw.startswith("+"):
        return None
    return f"@{raw}"


def get_force_sub_targets(config: Config) -> list[dict[str, Any]]:
    """Build structured targets from runtime DB override or env config."""
    from util import runtime_config
    override = runtime_config.get_primary_auth_override()
    if override is not None:
        raw_channels = [item.get("target", "") for item in override]
        invites = [item.get("url", "") for item in override]
    else:
        raw_channels = list(getattr(config, "auth_channels", ()) or ())
        invites = list(getattr(config, "auth_channel_invite_urls", ()) or ())

    targets: list[dict[str, Any]] = []
    for idx, raw_val in enumerate(raw_channels):
        raw_str = str(raw_val).strip()
        if not raw_str:
            continue
        invite = str(invites[idx] if idx < len(invites) else "").strip()
        ref = _force_sub_chat_ref_for(raw_str)
        url = invite or _force_sub_join_url_for(raw_str)
        targets.append({
            "index": idx,
            "raw": raw_str,
            "ref": ref,
            "url": url,
        })
    return targets


async def get_chat_id_for_target(client: Client, target: dict[str, Any]) -> int | None:
    ref = target.get("ref")
    if ref is None:
        return None
    if isinstance(ref, int):
        return ref
    raw = target["raw"]
    cached = _force_sub_id_cache.get(raw)
    if cached is not None:
        return cached
    try:
        chat = await client.get_chat(ref)
        cid = int(getattr(chat, "id", 0) or 0)
        if cid:
            _force_sub_id_cache[raw] = cid
            return cid
    except Exception:
        pass
    try:
        from lazybot import LazyPrincessBot
        if LazyPrincessBot and getattr(LazyPrincessBot, "is_connected", False):
            chat = await LazyPrincessBot.get_chat(ref)
            cid = int(getattr(chat, "id", 0) or 0)
            if cid:
                _force_sub_id_cache[raw] = cid
                return cid
    except Exception:
        pass
    return None


async def _bot_api_check_member(bot_token: str, chat_ref: int | str, user_id: int) -> str | None:
    """Fallback membership check via Telegram Bot API HTTP (works even with empty Pyrogram peer cache).
    Returns 'active', 'banned', 'left', or None if unavailable.
    """
    if not bot_token:
        return None
    try:
        async with create_http_session() as session:
            url = f"https://api.telegram.org/bot{bot_token}/getChatMember"
            async with session.get(url, params={"chat_id": str(chat_ref), "user_id": int(user_id)}) as resp:
                data = await resp.json(content_type=None)
                if not data.get("ok"):
                    desc = str(data.get("description") or "").lower()
                    if "user not found" in desc or "participant" in desc:
                        return "left"
                    return None
                status = str((data.get("result") or {}).get("status") or "").lower()
                if status in ("creator", "administrator", "member", "restricted"):
                    return "active"
                if status == "kicked":
                    return "banned"
                if status == "left":
                    return "left"
    except Exception:
        pass
    return None


async def purge_join_request_records(user_id: int, chat_id: int, db: Database | None = None) -> None:
    """Clear join request entries from both bots' in-memory caches and MongoDB collections."""
    uid_int = int(user_id)
    cid_int = int(chat_id)
    _join_requests.get(uid_int, {}).pop(cid_int, None)
    try:
        from utils import _SECONDARY_JOIN_REQUESTS
        _SECONDARY_JOIN_REQUESTS.get(uid_int, {}).pop(cid_int, None)
    except Exception:
        pass
    query_filter = {"$or": [{"user_id": uid_int, "chat_id": cid_int}, {"id": uid_int, "chat_id": cid_int}]}
    if db:
        try:
            await db.join_reqs.delete_many(query_filter)
        except Exception:
            pass
    try:
        from database.users_chats_db import db as legacy_db
        if legacy_db and getattr(legacy_db, "req", None):
            await legacy_db.req.delete_many(query_filter)
        join_reqs_col = getattr(getattr(legacy_db, "db", None), "join_requests", None)
        if join_reqs_col:
            await join_reqs_col.delete_many(query_filter)
    except Exception:
        pass


async def is_subscribed_to_target(
    client: Client,
    user_id: int,
    target: dict[str, Any],
    db: Database | None = None,
) -> bool:
    """Verify membership for a single target channel (matching DiskwalaDl logic).

    Active subscribers and users with an unapproved pending join request in private
    channels both pass. Banned users are always rejected and purged.
    """
    chat_ref = target.get("ref")
    if chat_ref is None:
        return True

    cid = await get_chat_id_for_target(client, target)
    cid_int = int(cid) if cid else None
    uid_int = int(user_id)

    async def _purge_consumed_req() -> None:
        if cid_int:
            await purge_join_request_records(uid_int, cid_int, db)

    pyrogram_error = False
    try:
        m = await client.get_chat_member(chat_ref, user_id)
        if m.status not in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
            await _purge_consumed_req()
            return True
        if m.status == ChatMemberStatus.BANNED:
            # Banned users must never regain access through a stale join request.
            await _purge_consumed_req()
            return False
        # Status is LEFT -> do NOT purge; check pending join request below.
    except UserNotParticipant:
        pass
    except Exception as exc:
        pyrogram_error = True
        logger.warning("Primary Bot get_chat_member fallback for %s (%s): %s", chat_ref, user_id, exc)
        try:
            from lazybot import LazyPrincessBot
            if LazyPrincessBot and getattr(LazyPrincessBot, "is_connected", False):
                m = await LazyPrincessBot.get_chat_member(chat_ref, user_id)
                if m.status not in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
                    await _purge_consumed_req()
                    return True
                if m.status == ChatMemberStatus.BANNED:
                    await _purge_consumed_req()
                    return False
                pyrogram_error = False
        except UserNotParticipant:
            pyrogram_error = False
        except Exception:
            pass

    if pyrogram_error:
        tokens = [
            getattr(client, "bot_token", "") or os.getenv("PRIMARY_BOT_TOKEN", ""),
            os.getenv("BOT_TOKEN", ""),
        ]
        for tok in tokens:
            res = await _bot_api_check_member(str(tok).strip(), chat_ref, uid_int)
            if res == "active":
                await _purge_consumed_req()
                return True
            if res == "banned":
                await _purge_consumed_req()
                return False
            if res == "left":
                break

    # Not a full member yet: pending join request in private channels counts as authorized
    if cid_int and await has_join_request(uid_int, cid_int, db):
        return True

    return False


async def get_missing_force_sub(
    client: Client,
    user_id: int,
    config: Config,
    db: Database | None = None,
) -> list[dict[str, Any]]:
    """Return all channels the user has NOT joined or sent a request to."""
    from util import runtime_config
    await runtime_config.load_runtime_config()
    try:
        from info import FORCE_SUB_CHECK_ADMINS as _ENV_ADM
    except Exception:
        _ENV_ADM = True
    if not runtime_config.get_force_sub_check_admins(_ENV_ADM):
        if user_id and int(user_id) in set(getattr(config, "admin_ids", ()) or ()):
            return []

    if runtime_config.is_fsub_bypass_premium() and user_id:
        from util.ad_gate import check_user_prime_safe
        if await check_user_prime_safe(int(user_id)):
            return []

    targets = get_force_sub_targets(config)
    if not targets:
        return []

    checks = await asyncio.gather(
        *[is_subscribed_to_target(client, user_id, t, db) for t in targets],
        return_exceptions=True,
    )
    return [t for t, ok in zip(targets, checks) if ok is not True]


async def is_user_authorized(
    client: Client,
    user_id: int,
    config: Config,
    db: Database | None = None,
) -> bool:
    """Check if user has satisfied all Auth Channels (matching DiskwalaDl)."""
    missing = await get_missing_force_sub(client, user_id, config, db)
    return len(missing) == 0


async def get_target_title(client: Client, target: dict[str, Any]) -> str:
    raw = target["raw"]
    cached = _force_sub_title_cache.get(raw)
    if cached:
        return cached

    title = ""
    ref = target.get("ref")
    if ref is not None:
        try:
            chat = await client.get_chat(ref)
            title = (getattr(chat, "title", "") or "").strip()
        except Exception:
            title = ""

    if not title:
        title = raw if raw.startswith("@") else f"Channel {target['index'] + 1}"

    _force_sub_title_cache[raw] = title
    return title


async def get_target_url(client: Client, target: dict[str, Any]) -> str:
    url = (target.get("url") or "").strip()
    if url.startswith(("http://", "https://")):
        return url

    raw = target["raw"]
    cached = _force_sub_url_cache.get(raw)
    if cached:
        return cached

    ref = target.get("ref")
    if ref is None:
        return ""

    link = ""
    try:
        chat = await client.get_chat(ref)
        link = (getattr(chat, "invite_link", "") or "").strip()
        if not link and getattr(chat, "username", None):
            link = f"https://t.me/{chat.username}"
    except Exception:
        link = ""

    if not link:
        try:
            link = (await client.export_chat_invite_link(ref) or "").strip()
        except Exception:
            link = ""

    if not link:
        try:
            from lazybot import LazyPrincessBot
            if LazyPrincessBot and getattr(LazyPrincessBot, "is_connected", False):
                chat = await LazyPrincessBot.get_chat(ref)
                link = (getattr(chat, "invite_link", "") or "").strip()
                if not link and getattr(chat, "username", None):
                    link = f"https://t.me/{chat.username}"
                if not link:
                    link = (await LazyPrincessBot.export_chat_invite_link(ref) or "").strip()
        except Exception:
            pass

    if link:
        _force_sub_url_cache[raw] = link
    return link


async def build_force_sub_keyboard(
    client: Client,
    missing: list[dict[str, Any]],
    retry_payload: str = "",
    back_payload: str = "",
) -> InlineKeyboardMarkup:
    """Create join buttons for all missing channels + Refresh / Try Again callback."""
    rows: list[list[InlineKeyboardButton]] = []
    is_multi = len(missing) > 1

    for idx, t in enumerate(missing, start=1):
        url = await get_target_url(client, t)
        if not url or not url.strip().startswith(("http://", "https://", "tg://")) or " " in url.strip():
            continue
        btn_label = f"📢 Join Channel {idx}" if is_multi else "📢 Join Channel"
        rows.append([InlineKeyboardButton(btn_label, url=url.strip())])

    clean_payload = (retry_payload or "").strip()
    cb_data = f"fsub_try:{clean_payload}" if clean_payload else "fsub_try:home"
    rows.append([InlineKeyboardButton("🔄 Refresh / Try Again", callback_data=cb_data)])

    if back_payload:
        rows.append([InlineKeyboardButton("🔙 Back to Titles", callback_data=back_payload)])

    return InlineKeyboardMarkup(rows)


async def send_force_sub_prompt(
    client: Client,
    message: Message,
    config: Config,
    db: Database,
    retry_payload: str = "",
) -> None:
    """Send bilingual force-sub alert message when user is not authorized."""
    user = message.from_user
    name = user.first_name if user else "Friend"
    missing = await get_missing_force_sub(client, user.id, config, db)

    keyboard = await build_force_sub_keyboard(client, missing, retry_payload=retry_payload)

    text = (
        f"👋 **Hello {name}!**\n\n"
        "⚠️ **You must join our updates channel to use this bot!**\n"
        "Please click the button below to join or send a join request, "
        "then click **🔄 Refresh / Try Again** to continue.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "⚠️ **इस बॉट का उपयोग करने के लिए हमारे चैनल को जॉइन करना आवश्यक है!**\n"
        "कृपया नीचे दिए गए बटन से चैनल जॉइन करें या रिक्वेस्ट भेजें, "
        "फिर आगे बढ़ने के लिए **🔄 Refresh / Try Again** पर क्लिक करें।"
    )

    photo = config.default_thumbnail_path
    try:
        import os
        if photo and os.path.exists(photo):
            await message.reply_photo(photo=photo, caption=text, reply_markup=keyboard)
        else:
            await message.reply_text(text=text, reply_markup=keyboard)
    except RPCError as exc:
        logger.warning("Error sending force sub prompt: %s", exc)


async def send_force_sub_prompt_callback(
    client: Client,
    query: CallbackQuery,
    config: Config,
    db: Database,
    retry_payload: str = "",
) -> None:
    """Send attractive force-sub alert for callback query (e.g. user selected title)."""
    try:
        await query.answer()
    except RPCError:
        pass

    user = query.from_user
    name = user.first_name if user else "Friend"
    missing = await get_missing_force_sub(client, user.id, config, db)
    if not missing:
        return

    keyboard = await build_force_sub_keyboard(client, missing, retry_payload=retry_payload)
    text = (
        f"👋 **Hello {name}!**\n\n"
        "⚠️ **Access Restricted — Channel Join Required!**\n"
        "To view details and download files for this movie / series, "
        "please join or send a join request to our channel(s) below, then tap **🔄 Refresh / Try Again**!\n\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "⚠️ **फाइल्स डाउनलोड करने के लिए चैनल जॉइन करना अनिवार्य है!**\n"
        "डाउनलोड लिंक पाने के लिए कृपया नीचे दिए गए चैनल को जॉइन करें या जॉइन रिक्वेस्ट भेजें, "
        "फिर **🔄 Refresh / Try Again** पर क्लिक करें!"
    )

    try:
        await query.message.edit_text(text, reply_markup=keyboard)
    except RPCError:
        try:
            await query.message.reply_text(text, reply_markup=keyboard)
        except RPCError:
            pass


def register_force_sub_handlers(app: Client, config: Config, db: Database) -> None:
    """Register live ChatJoinRequest listener, member updates, and Try Again callback."""

    @app.on_chat_join_request()
    async def cb_chat_join_request(client: Client, join_request: ChatJoinRequest) -> None:
        """Immediate authentication on chat join request (matches TeraDl/main.py)."""
        try:
            user = getattr(join_request, "from_user", None)
            chat = getattr(join_request, "chat", None)
            if user is None or chat is None:
                return
            record_join_request(user.id, chat.id, db)
            logger.info("Recorded join request for user %s in chat %s", user.id, chat.id)
        except Exception as exc:
            logger.warning("Error in force_sub_join_request: %s", exc)

    @app.on_chat_member_updated()
    async def cb_chat_member_updated(client: Client, update) -> None:
        """Purge join request when user is approved, banned, or leaves after having joined."""
        try:
            user = getattr(update, "from_user", None)
            new_member = getattr(update, "new_chat_member", None)
            old_member = getattr(update, "old_chat_member", None)
            new_status = getattr(new_member, "status", None)
            old_status = getattr(old_member, "status", None)
            should_purge = (
                new_status == ChatMemberStatus.BANNED
                or new_status not in (None, ChatMemberStatus.LEFT, ChatMemberStatus.BANNED)
                or (
                    old_status not in (None, ChatMemberStatus.LEFT, ChatMemberStatus.BANNED)
                    and new_status == ChatMemberStatus.LEFT
                )
            )
            if not should_purge:
                return
            user_id = getattr(getattr(new_member, "user", None), "id", None) or getattr(user, "id", None)
            chat = getattr(update, "chat", None)
            if not user_id or not chat:
                return
            await purge_join_request_records(int(user_id), int(chat.id), db)
            logger.info("Cleared join request for %s in chat %s on member update (%s)",
                        user_id, chat.id, new_status or "unknown")
        except Exception as exc:
            logger.warning("Error in cb_chat_member_updated: %s", exc)

    @app.on_callback_query(filters.regex(r"^(fsub_try:|check_join)"))
    async def cb_fsub_try(client: Client, query: CallbackQuery) -> None:
        user = query.from_user
        if not user:
            return

        missing = await get_missing_force_sub(client, user.id, config, db)
        if missing:
            names = ", ".join([await get_target_title(client, t) for t in missing])
            try:
                await query.answer(
                    f"❌ You have not joined yet!\nकृपया पहले हमारे चैनल को जॉइन करें: {names}",
                    show_alert=True
                )
            except Exception:
                pass
            try:
                raw_payload = query.data.split(":", 1)[1] if ":" in query.data else ""
                kb = await build_force_sub_keyboard(client, missing, retry_payload=raw_payload)
                await query.edit_message_reply_markup(reply_markup=kb)
            except Exception:
                pass
            return

        # User is verified!
        try:
            await query.answer("✅ Verified! Loading results...\nवेरिफाई हो गया! फाइल्स लोड हो रही हैं...", show_alert=False)
        except Exception:
            pass
        payload = query.data.split(":", 1)[1].strip() if ":" in query.data else "home"

        if payload.startswith("sel_t:"):
            from .autofilter import render_selected_title
            parts = payload.split(":")
            query_key = parts[1]
            group_idx = int(parts[2])
            await render_selected_title(client, query, query_key, group_idx, config, db)
            return

        if payload and payload != "home":
            # Resume search query
            from .autofilter import process_search_query
            await process_search_query(client, query.message, payload, config, db)
        else:
            try:
                await query.message.edit_text(
                    "🎉 **Welcome! You are now verified.**\nSend any movie or web series name to search!\n\n"
                    "━━━━━━━━━━━━━━━━━━━━━\n"
                    "🎉 **बधाई हो! आप वेरिफाई हो चुके हैं।**\nअब आप किसी भी मूवी या वेब सीरीज का नाम भेजकर सर्च कर सकते हैं!"
                )
            except Exception:
                pass
