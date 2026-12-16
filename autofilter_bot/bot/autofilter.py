"""AutoFilter Engine: Two-step search flow in Groups and PM.
Step 1: Displays clean buttons for distinct movie/series titles sorted by Year descending (e.g. 2026, 2025...).
Step 2: When user clicks a title, fetches TMDB poster & metadata, lists quality download buttons pointing
to the secondary file delivery bot, with a [🔙 Back to Titles] button.
"""

from __future__ import annotations

import asyncio
import difflib
import logging
import math
import os
import re
import urllib.parse
from typing import Any
from pyrogram import Client, filters
from pyrogram.types import Message, CallbackQuery
from pyrogram.enums import ChatType
from pyrogram.errors import RPCError

from ..config import Config
from ..core.database import Database
from ..core.release_parse import parse_release
from ..core.tmdb import (
    MediaMeta,
    fetch_media_meta,
    format_autofilter_caption,
)
from .keyboards import (
    build_title_selection_keyboard,
    build_autofilter_keyboard,
    build_season_picker_keyboard,
    build_quality_picker_keyboard,
    collect_available_seasons,
    collect_available_qualities,
    filter_autofilter_files,
)
from .channel_poster import post_to_updates_channel, post_to_public_channel
from .force_sub import (
    get_force_sub_targets,
    is_user_authorized,
    send_force_sub_prompt,
    send_force_sub_prompt_callback,
)
from util import ad_gate
from util.search_ui import (
    SearchLoader,
    format_primary_not_found_text,
    format_primary_results_text,
)

logger = logging.getLogger(__name__)

# Active session cache:
# {query_key: {"grouped": [...], "query": str, "title_page": int, "active_idx": int}}
AUTOFILTER_RESULTS: dict[str, dict[str, Any]] = {}


def _extract_reply_owner_id(message: Message | None) -> int | None:
    """Return the user ID of the original query message if this message is a reply."""
    if not message:
        return None
    reply_msg = getattr(message, "reply_to_message", None)
    reply_user = getattr(reply_msg, "from_user", None)
    uid = getattr(reply_user, "id", None)
    return int(uid) if uid is not None else None


async def _check_group_requester(query: CallbackQuery, query_key: str) -> bool:
    """In groups/supergroups, restrict result interactions to the user who sent the query."""
    message = getattr(query, "message", None)
    chat = getattr(message, "chat", None)
    if not chat or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return True

    data = AUTOFILTER_RESULTS.get(query_key)
    owner_id = data.get("user_id") if data else None
    if owner_id is None:
        owner_id = _extract_reply_owner_id(message)
        if owner_id is not None and data is not None:
            data["user_id"] = owner_id

    clicker = getattr(query, "from_user", None)
    if owner_id is not None and clicker and int(clicker.id) != int(owner_id):
        try:
            await query.answer("This is not your request. Send your own.", show_alert=True)
        except RPCError:
            pass
        return False
    return True


async def _auto_delete_message(client: Client, chat_id: int | str, message_id: int, delay_seconds: int) -> None:
    """Safely delete search response in groups after delay to prevent chat clutter."""
    if delay_seconds <= 0:
        return
    await asyncio.sleep(delay_seconds)
    try:
        await client.delete_messages(chat_id, message_id)
    except RPCError:
        pass


_QUERY_CLEAN_RE = re.compile(
    r"\b(pl(i|e)*?(s|z+|ease|se|ese)|((send|snd|giv(e)?|gib)(\sme)?)|movie(s)?|new|latest|bro|bruh|broh|helo|hello|that|find|dubbed|link|film|all\.episodes|full|print|file)\b",
    re.IGNORECASE,
)


def clean_query_text(text: str) -> str:
    cleaned = _QUERY_CLEAN_RE.sub(" ", text)
    cleaned = re.sub(r"[\._\+\-]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or text.strip()


async def process_search_query(
    client: Client,
    message: Message,
    raw_query: str,
    config: Config,
    db: Database,
    *,
    allow_subtitle_fallback: bool = False,
    target_year: str | None = None,
) -> None:
    """Core search execution engine used by PM text, group queries, and /start getfile- links."""
    user = message.from_user
    if user:
        await db.save_user(user.id, user.username, user.first_name)

    # Completely ignore channels, anonymous channel senders, and bots
    if message.chat.type == ChatType.CHANNEL or not user or user.is_bot or getattr(message, "sender_chat", None):
        return

    # Ignore chat if it looks like a logging channel/group or matches configured channels
    chat_title = (getattr(message.chat, "title", "") or "").lower()
    if any(keyword in chat_title for keyword in ("log", "dump", "backup", "trash", "bin")):
        return

    # Ignore configured admin/log/broadcast/library channels
    ignored_chats = {
        str(c) for c in (
            config.log_channel,
            config.update_channel,
            config.public_channel,
            *config.library_channels,
            *[t.get("ref") for t in get_force_sub_targets(config)],
        ) if c is not None
    }
    if str(message.chat.id) in ignored_chats:
        return

    query_text = clean_query_text(raw_query)
    if len(query_text) < 2 or query_text.startswith(("/", "!", ".", "#", "-")):
        return

    # Ignore log bot texts, bot formatting, user IDs, hashtags and join requests
    lower_raw = raw_query.lower()
    if (
        "#" in raw_query
        or "user id" in lower_raw
        or "content name" in lower_raw
        or any(tag in lower_raw for tag in ("requested_content", "newuser", "join request", "joined", "subscriber"))
    ):
        return

    is_group = message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)

    # Immediate animated search feedback while query runs concurrently
    loader = SearchLoader(client, message, query_text)
    await loader.start()

    # 1. Search MongoDB files (exact match first; subtitle trimming enabled only for deep-links or explicit ':'/'-')
    files, matched_query = await db.search_files_with_fallback(
        query_text,
        raw_query=raw_query.strip(),
        max_results=200,
        allow_subtitle_fallback=allow_subtitle_fallback,
        target_year=target_year,
    )

    if not files:
        if is_group:
            await loader.cleanup()
        else:
            await loader.finish_with_text(format_primary_not_found_text(query_text))
        return

    grouped_list = group_files_by_title(files, matched_query)

    # Generate unique session key
    query_key = f"{message.chat.id}_{message.id}_{abs(hash(matched_query)) % 100000}"
    AUTOFILTER_RESULTS[query_key] = {
        "grouped": grouped_list,
        "query": matched_query,
        "title_page": 1,
        "active_idx": None,
        "user_id": int(user.id) if user else None,
        "reply_to_id": int(message.id),
    }

    # 4. Build Step 1: Clean Title Selection List (No TMDB info)
    bot_username = getattr(getattr(client, "me", None), "username", None) or config.file_bot_username
    keyboard = build_title_selection_keyboard(
        grouped_titles=grouped_list,
        query_key=query_key,
        page=1,
        page_size=8,
        bot_username=bot_username,
        query_text=matched_query,
    )

    match_count = len(grouped_list)
    total_matched_files = sum(item["file_count"] for item in grouped_list)
    text = format_primary_results_text(
        matched_query=matched_query,
        original_query=query_text,
        match_count=match_count,
        total_files=total_matched_files,
    )

    try:
        sent = await loader.finish_with_text(text, reply_markup=keyboard)

        # Auto-delete search results after configured seconds (default 30 mins)
        if sent and config.auto_delete_seconds > 0:
            asyncio.create_task(
                _auto_delete_message(client, sent.chat.id, sent.id, config.auto_delete_seconds)
            )
    except RPCError as exc:
        logger.warning("Error replying to search: %s", exc)


def group_files_by_title(files: list[dict[str, Any]], query_text: str) -> list[dict[str, Any]]:
    """Group and sort files by distinct Title, Season (for TV), Year, and Media Type."""
    query_words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", query_text)]

    grouped_map: dict[tuple[str, int | None, str | None, bool], dict[str, Any]] = {}
    for f in files:
        fname = f.get("file_name", "")
        parsed = parse_release(fname)
        actual_title = parsed.title.strip() if parsed.title else fname[:30].strip()
        season_val = parsed.season if parsed.is_tv else None

        # Double check: actual title + parsed season must contain query words (e.g. "Panchayat S05")
        match_surface = actual_title.lower()
        if season_val is not None:
            match_surface += f" s{season_val:02d} s{season_val} season {season_val}"
        if query_words and not all(w in match_surface for w in query_words):
            continue

        key = (actual_title.lower(), season_val, parsed.year, parsed.is_tv)
        if key not in grouped_map:
            grouped_map[key] = {
                "title": actual_title,
                "year": parsed.year,
                "season": season_val,
                "is_tv": parsed.is_tv,
                "files": [],
            }
        grouped_map[key]["files"].append(f)

    # Fallback if strict title matching yielded no results
    if not grouped_map:
        for f in files:
            fname = f.get("file_name", "")
            parsed = parse_release(fname)
            actual_title = parsed.title.strip() if parsed.title else fname[:30].strip()
            season_val = parsed.season if parsed.is_tv else None
            key = (actual_title.lower(), season_val, parsed.year, parsed.is_tv)
            if key not in grouped_map:
                grouped_map[key] = {
                    "title": actual_title,
                    "year": parsed.year,
                    "season": season_val,
                    "is_tv": parsed.is_tv,
                    "files": [],
                }
            grouped_map[key]["files"].append(f)

    grouped_list: list[dict[str, Any]] = []
    for grp in grouped_map.values():
        grouped_list.append({
            "title": grp["title"],
            "year": grp["year"],
            "season": grp.get("season"),
            "is_tv": grp["is_tv"],
            "file_count": len(grp["files"]),
            "files": grp["files"],
        })

    # Sort by relevance to query + Year Descending + Season
    clean_q = query_text.lower().strip()

    def get_relevance(title: str) -> int:
        t = title.lower().strip()
        if t == clean_q:
            return 100
        if t.startswith(clean_q):
            return 80
        if clean_q in t:
            return 60
        return 40

    def sort_key(item: dict[str, Any]) -> tuple[int, int, int]:
        rel = get_relevance(item["title"])
        raw_y = item.get("year")
        y = int(raw_y) if raw_y and str(raw_y).isdigit() else 0
        s = item.get("season") or 0
        return (rel, y, s)

    grouped_list.sort(key=sort_key, reverse=True)

    for idx, item in enumerate(grouped_list):
        item["index"] = idx

    return grouped_list


async def render_selected_title(
    client: Client,
    query: CallbackQuery,
    query_key: str,
    group_idx: int,
    config: Config,
    db: Database,
) -> None:
    """Render Step 2: TMDB poster, movie metadata, and quality download buttons."""
    user = query.from_user
    if user:
        await db.save_user(user.id, user.username, user.first_name)

    if not await _check_group_requester(query, query_key):
        return

    data = AUTOFILTER_RESULTS.get(query_key)
    if not data:
        # Auto-recover from message text/caption
        msg_text = (query.message.text or query.message.caption or "")
        match = re.search(
            r"Search Results for:\*{0,2}\s*`?([^`\n]+?)`?(?:\n|$)",
            msg_text,
            re.IGNORECASE,
        )
        query_text = match.group(1).strip() if match else ""
        if query_text:
            files, matched_query = await db.search_files_with_fallback(query_text)
            if files:
                grouped_list = group_files_by_title(files, matched_query)
                reply_msg = getattr(query.message, "reply_to_message", None)
                data = {
                    "grouped": grouped_list,
                    "query": matched_query,
                    "title_page": 1,
                    "active_idx": None,
                    "user_id": _extract_reply_owner_id(query.message),
                    "reply_to_id": getattr(reply_msg, "id", None) or getattr(query.message, "reply_to_message_id", None),
                }
                AUTOFILTER_RESULTS[query_key] = data

    if not data:
        return await query.answer("Session expired. Please search again.", show_alert=True)

    grouped_list = data["grouped"]
    if group_idx >= len(grouped_list):
        return await query.answer("Invalid selection.", show_alert=True)

    selected = grouped_list[group_idx]
    data["active_idx"] = group_idx
    files = selected["files"]

    try:
        await query.answer()
    except RPCError:
        pass

    # Fetch TMDB metadata for this specific selected title
    meta: MediaMeta | None = selected.get("meta")
    if not meta:
        meta = await fetch_media_meta(
            config.tmdb_api_key,
            title=selected["title"],
            year=selected["year"],
            is_tv=selected["is_tv"],
        )
        if not meta:
            meta = MediaMeta(
                title=selected["title"],
                year=selected["year"],
                overview="",
                poster_url=None,
                media_type="tv" if selected["is_tv"] else "movie",
            )
        selected["meta"] = meta

    is_admin = bool(user and user.id in config.admin_ids)
    file_bot = (config.file_bot_username or "iMoviesMagic_Bot").strip().lstrip("@") or "iMoviesMagic_Bot"
    primary_bot = (getattr(getattr(client, "me", None), "username", None) or "IMDBReview_bot").strip().lstrip("@")
    clean_slug = re.sub(r"[^a-zA-Z0-9]+", "-", selected["title"]).strip("-") or "movie"
    target_link = f"https://t.me/{primary_bot}?start=getfile-{clean_slug}"
    share_text = f"Watch {selected['title']} on iMovies"
    share_url = f"https://t.me/share/url?url={urllib.parse.quote(target_link, safe='')}&text={urllib.parse.quote(share_text)}"

    # Force-sub check in PM: Check when movie banner with details appears
    is_auth = True
    if query.message.chat.type == ChatType.PRIVATE and get_force_sub_targets(config) and user:
        is_auth = await is_user_authorized(client, user.id, config, db)

    if not is_auth:
        caption = format_autofilter_caption(meta, file_count=len(files), is_admin=is_admin)
        from .force_sub import get_missing_force_sub, build_force_sub_keyboard
        missing = await get_missing_force_sub(client, user.id, config, db)
        keyboard = await build_force_sub_keyboard(
            client,
            missing,
            retry_payload=f"sel_t:{query_key}:{group_idx}",
            back_payload=f"back_t:{query_key}:{data.get('title_page', 1)}"
        )
        fsub_notice = (
            "\n\n⚠️ **Please join our channel below to get download links!**\n"
            "⚠️ **डाउनलोड लिंक पाने के लिए नीचे दिए गए चैनल को जॉइन करें!**\n"
            "👉 *Tap* **🔄 Refresh / Try Again** *after joining.*"
        )
        full_caption = caption + fsub_notice
        photo_caption = full_caption if len(full_caption) <= 1020 else (full_caption[:1017] + "...")
    else:
        url_builder = await ad_gate.get_file_url_builder_for_user(
            file_bot,
            user.id if user else None,
            admin_ids=config.admin_ids,
        )
        photo_caption, keyboard = _build_step2_caption_and_keyboard(
            client=client,
            config=config,
            data=data,
            query_key=query_key,
            page=1,
            is_admin=is_admin,
            share_url=share_url,
            file_url_builder=url_builder,
        )

    poster_http_url = meta.poster_url.strip() if (meta and meta.poster_url and meta.poster_url.startswith(("http://", "https://"))) else ""

    # Update the original query message in-place (both Group & PM) instead of deleting & sending a new message at bottom
    if getattr(query.message, "photo", None):
        try:
            await query.message.edit_caption(caption=photo_caption, reply_markup=keyboard)
            return
        except RPCError:
            pass

    step2_text = f"[\u2060]({poster_http_url}){photo_caption}" if poster_http_url else photo_caption
    if len(step2_text) > 4090:
        step2_text = step2_text[:4087] + "..."

    try:
        await query.message.edit_text(
            text=step2_text,
            reply_markup=keyboard,
            disable_web_page_preview=not bool(poster_http_url),
        )
        return
    except RPCError as exc:
        if "MESSAGE_NOT_MODIFIED" in str(exc).upper():
            return
        logger.warning("In-place edit_text failed for Step 2, falling back to send_message: %s", exc)

    reply_to_id = data.get("reply_to_id") or getattr(query.message, "reply_to_message_id", None)
    chat_id = query.message.chat.id
    try:
        try:
            sent = await client.send_message(
                chat_id,
                text=step2_text,
                reply_markup=keyboard,
                disable_web_page_preview=not bool(poster_http_url),
                reply_to_message_id=reply_to_id,
            )
        except RPCError:
            sent = await client.send_message(
                chat_id,
                text=step2_text,
                reply_markup=keyboard,
                disable_web_page_preview=not bool(poster_http_url),
            )
        if config.auto_delete_seconds > 0:
            asyncio.create_task(
                _auto_delete_message(client, sent.chat.id, sent.id, config.auto_delete_seconds)
            )
    except Exception as exc:
        logger.error("Failed to render Step 2 even with fallback send_message: %s", exc)


def _build_step2_caption_and_keyboard(
    client: Client,
    config: Config,
    data: dict[str, Any],
    query_key: str,
    page: int = 1,
    is_admin: bool = False,
    share_url: str | None = None,
    page_size: int = 8,
    file_url_builder=None,
):
    """Build Step 2 numbered file caption + keyboard from in-memory filtered files."""
    active_idx = data.get("active_idx") or 0
    selected = data["grouped"][active_idx]
    all_files = selected["files"]
    meta: MediaMeta = selected.get("meta") or MediaMeta(
        id=0,
        title=selected["title"],
        year=str(selected["year"]) if selected.get("year") else None,
        overview="",
        poster_url=None,
        media_type="tv" if selected.get("is_tv") else "movie",
    )

    season_filter = selected.get("season_filter")
    quality_filter = selected.get("quality_filter")
    filtered = filter_autofilter_files(all_files, season=season_filter, quality=quality_filter)
    if not filtered:
        # Clear conflicting filter automatically if intersection is empty
        filtered = filter_autofilter_files(all_files, season=season_filter, quality=None)
        if filtered:
            quality_filter = None
            selected["quality_filter"] = None
        else:
            season_filter = None
            quality_filter = None
            selected["season_filter"] = None
            selected["quality_filter"] = None
            filtered = all_files

    total_pages = max(1, math.ceil(len(filtered) / page_size))
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * page_size
    page_files = filtered[start_idx : start_idx + page_size]

    if share_url is None:
        safe_bot = (getattr(getattr(client, "me", None), "username", None) or config.file_bot_username).strip().lstrip("@")
        clean_slug = re.sub(r"[^a-zA-Z0-9]+", "-", selected["title"]).strip("-") or "movie"
        target_link = f"https://t.me/{safe_bot}?start=getfile-{clean_slug}"
        share_text = f"Watch {selected['title']} on iMovies"
        share_url = f"https://t.me/share/url?url={urllib.parse.quote(target_link, safe='')}&text={urllib.parse.quote(share_text)}"

    caption = format_autofilter_caption(
        meta,
        file_count=len(filtered),
        is_admin=is_admin,
        page_files=page_files,
        start_idx=start_idx,
        active_season=season_filter,
        active_quality=quality_filter,
    )
    poster_http_url = meta.poster_url.strip() if (meta and meta.poster_url and meta.poster_url.startswith(("http://", "https://"))) else ""
    photo_caption = caption if len(caption) <= 1020 else (caption[:1017] + "...")

    file_bot = (config.file_bot_username or "iMoviesMagic_Bot").strip().lstrip("@") or "iMoviesMagic_Bot"
    keyboard = build_autofilter_keyboard(
        files=filtered,
        file_bot_username=file_bot,
        page=page,
        page_size=page_size,
        query_key=query_key,
        title_page=data.get("title_page", 1),
        trailer_url=meta.trailer_url if meta else None,
        is_admin=is_admin,
        share_url=share_url,
        all_files=all_files,
        season_filter=season_filter,
        quality_filter=quality_filter,
        show_numbers=True,
        file_url_builder=file_url_builder,
    )
    return photo_caption, keyboard


async def _edit_step2_message(query: CallbackQuery, caption: str, keyboard, data: dict[str, Any] | None = None) -> None:
    poster_url = ""
    if data:
        idx = data.get("active_idx")
        if idx is not None and 0 <= idx < len(data.get("grouped") or []):
            meta = data["grouped"][idx].get("meta")
            raw_poster = getattr(meta, "poster_url", None) if meta else None
            if raw_poster and str(raw_poster).startswith(("http://", "https://")):
                poster_url = str(raw_poster).strip()
    try:
        if getattr(query.message, "photo", None):
            await query.message.edit_caption(caption=caption, reply_markup=keyboard)
        else:
            step2_text = f"[\u2060]({poster_url}){caption}" if poster_url else caption
            await query.message.edit_text(
                text=step2_text,
                reply_markup=keyboard,
                disable_web_page_preview=not bool(poster_url),
            )
    except RPCError:
        pass


def register_autofilter(app: Client, config: Config, db: Database) -> None:

    @app.on_message(
        (filters.private | filters.group)
        & filters.text
        & ~filters.bot
        & ~filters.command(["start", "help", "new", "today", "search", "stats", "channels", "digest", "broadcast", "check_releases"])
    )
    async def handle_search_query(client: Client, message: Message) -> None:
        if not message.from_user or message.from_user.is_bot or getattr(message, "sender_chat", None):
            return
        query_text = (message.text or "").strip()
        if len(query_text) < 2 or query_text.startswith(("/", "!", ".", "#", "-")):
            return
        await process_search_query(client, message, query_text, config, db)

    # -------------------------------------------------------------
    # Step 1: Title Pagination (page_t:{page}:{query_key})
    # -------------------------------------------------------------
    @app.on_callback_query(filters.regex(r"^page_t:"))
    async def handle_title_pagination(client: Client, query: CallbackQuery) -> None:
        parts = query.data.split(":")
        page = int(parts[1])
        query_key = parts[2]

        if not await _check_group_requester(query, query_key):
            return

        user = query.from_user
        if user:
            await db.save_user(user.id, user.username, user.first_name)

        data = AUTOFILTER_RESULTS.get(query_key)
        if not data:
            return await query.answer("Session expired. Please search again.", show_alert=True)

        data["title_page"] = page
        grouped_list = data["grouped"]
        query_text = data.get("query", "")
        bot_username = getattr(getattr(client, "me", None), "username", None) or config.file_bot_username

        keyboard = build_title_selection_keyboard(
            grouped_titles=grouped_list,
            query_key=query_key,
            page=page,
            page_size=8,
            bot_username=bot_username,
            query_text=query_text,
        )

        try:
            await query.edit_message_reply_markup(reply_markup=keyboard)
            await query.answer()
        except RPCError:
            pass

    # -------------------------------------------------------------
    # Step 2: User Selects Title (sel_t:{query_key}:{group_idx})
    # -------------------------------------------------------------
    @app.on_callback_query(filters.regex(r"^sel_t:"))
    async def handle_title_selection(client: Client, query: CallbackQuery) -> None:
        try:
            user = query.from_user
            if user:
                await db.save_user(user.id, user.username, user.first_name)

            parts = query.data.split(":")
            query_key = parts[1]
            group_idx = int(parts[2])

            await render_selected_title(client, query, query_key, group_idx, config, db)
        except Exception as exc:
            logger.error("Error in handle_title_selection: %s", exc, exc_info=True)
            try:
                await query.answer("An error occurred. Please try again.", show_alert=True)
            except Exception:
                pass

    # -------------------------------------------------------------
    # Step 2 -> Step 1: Back to Titles (back_t:{query_key}:{title_page})
    # -------------------------------------------------------------
    @app.on_callback_query(filters.regex(r"^back_t:"))
    async def handle_back_to_titles(client: Client, query: CallbackQuery) -> None:
        parts = query.data.split(":")
        query_key = parts[1]
        title_page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1

        if not await _check_group_requester(query, query_key):
            return

        user = query.from_user
        if user:
            await db.save_user(user.id, user.username, user.first_name)

        data = AUTOFILTER_RESULTS.get(query_key)
        if not data:
            # Auto-recovery: recover query text from caption/text or message
            msg_text = (query.message.caption or query.message.text or "")
            match = re.search(r"\*\*(.+?)\*\*", msg_text)
            extracted_title = match.group(1).strip() if match else ""
            if extracted_title:
                files, matched_title = await db.search_files_with_fallback(
                    extracted_title,
                    allow_subtitle_fallback=True,
                )
                if files:
                    grouped_list = group_files_by_title(files, matched_title)
                    reply_msg = getattr(query.message, "reply_to_message", None)
                    data = {
                        "grouped": grouped_list,
                        "query": matched_title,
                        "title_page": title_page,
                        "active_idx": None,
                        "user_id": _extract_reply_owner_id(query.message),
                        "reply_to_id": getattr(reply_msg, "id", None) or getattr(query.message, "reply_to_message_id", None),
                    }
                    AUTOFILTER_RESULTS[query_key] = data

        if not data:
            return await query.answer("Session expired. Please search again.", show_alert=True)

        data["title_page"] = title_page
        data["active_idx"] = None
        grouped_list = data["grouped"]
        query_text = data.get("query", "")
        reply_to_id = data.get("reply_to_id") or getattr(query.message, "reply_to_message_id", None)

        bot_username = getattr(getattr(client, "me", None), "username", None) or config.file_bot_username
        keyboard = build_title_selection_keyboard(
            grouped_titles=grouped_list,
            query_key=query_key,
            page=title_page,
            page_size=8,
            bot_username=bot_username,
            query_text=query_text,
        )

        match_count = len(grouped_list)
        total_matched_files = sum(item["file_count"] for item in grouped_list)
        text = format_primary_results_text(
            matched_query=query_text,
            original_query=query_text,
            match_count=match_count,
            total_files=total_matched_files,
        )

        chat_id = query.message.chat.id

        try:
            await query.answer()
        except RPCError:
            pass

        try:
            if query.message.photo:
                try:
                    await query.message.delete()
                except RPCError:
                    pass
                try:
                    sent = await client.send_message(
                        chat_id,
                        text=text,
                        reply_markup=keyboard,
                        reply_to_message_id=reply_to_id,
                    )
                except RPCError:
                    sent = await client.send_message(chat_id, text=text, reply_markup=keyboard)
                if config.auto_delete_seconds > 0:
                    asyncio.create_task(
                        _auto_delete_message(client, sent.chat.id, sent.id, config.auto_delete_seconds)
                    )
            else:
                await query.message.edit_text(
                    text=text,
                    reply_markup=keyboard,
                    disable_web_page_preview=True,
                )
        except RPCError as exc:
            logger.warning("Error in back to titles: %s", exc)

    # -------------------------------------------------------------
    # Step 2: File Pagination (page_f:{page}:{query_key})
    # -------------------------------------------------------------
    @app.on_callback_query(filters.regex(r"^page_f:"))
    async def handle_file_pagination(client: Client, query: CallbackQuery) -> None:
        parts = query.data.split(":")
        page = int(parts[1])
        query_key = parts[2]

        if not await _check_group_requester(query, query_key):
            return

        data = AUTOFILTER_RESULTS.get(query_key)
        if not data:
            return await query.answer("Session expired. Please search again.", show_alert=True)

        active_idx = data.get("active_idx")
        if active_idx is None or active_idx >= len(data["grouped"]):
            return await query.answer("Invalid selection.", show_alert=True)

        user = query.from_user
        is_admin = bool(user and user.id in config.admin_ids)
        file_bot = (config.file_bot_username or "iMoviesMagic_Bot").strip().lstrip("@") or "iMoviesMagic_Bot"
        url_builder = await ad_gate.get_file_url_builder_for_user(
            file_bot,
            user.id if user else None,
            admin_ids=config.admin_ids,
        )
        photo_caption, keyboard = _build_step2_caption_and_keyboard(
            client=client,
            config=config,
            data=data,
            query_key=query_key,
            page=page,
            is_admin=is_admin,
            file_url_builder=url_builder,
        )
        await _edit_step2_message(query, photo_caption, keyboard, data=data)
        try:
            await query.answer()
        except RPCError:
            pass

    # -------------------------------------------------------------
    # Step 2: Fast In-Memory Season & Quality Filter Callbacks
    # -------------------------------------------------------------
    @app.on_callback_query(filters.regex(r"^af_pick_(s|q):"))
    async def cb_af_open_picker(client: Client, query: CallbackQuery) -> None:
        parts = query.data.split(":")
        mode = parts[0].split("_")[-1]  # 's' or 'q'
        query_key = parts[1]

        if not await _check_group_requester(query, query_key):
            return

        data = AUTOFILTER_RESULTS.get(query_key)
        if not data:
            return await query.answer("Session expired. Please search again.", show_alert=True)

        active_idx = data.get("active_idx")
        if active_idx is None or active_idx >= len(data["grouped"]):
            return await query.answer("Invalid selection.", show_alert=True)

        selected = data["grouped"][active_idx]
        if mode == "s":
            seasons = collect_available_seasons(selected["files"])
            if not seasons:
                return await query.answer("No season tags found in these files.", show_alert=True)
            kb = build_season_picker_keyboard(seasons, query_key, active_season=selected.get("season_filter"))
        else:
            pool = filter_autofilter_files(selected["files"], season=selected.get("season_filter")) or selected["files"]
            quals = collect_available_qualities(pool)
            if not quals:
                return await query.answer("No quality tags found in these files.", show_alert=True)
            kb = build_quality_picker_keyboard(quals, query_key, active_quality=selected.get("quality_filter"))

        try:
            await query.edit_message_reply_markup(reply_markup=kb)
        except RPCError:
            pass
        try:
            await query.answer()
        except RPCError:
            pass

    @app.on_callback_query(filters.regex(r"^af_set_(s|q):"))
    async def cb_af_apply_filter(client: Client, query: CallbackQuery) -> None:
        parts = query.data.split(":")
        mode = parts[0].split("_")[-1]  # 's' or 'q'
        val = parts[1]
        query_key = parts[2]

        if not await _check_group_requester(query, query_key):
            return

        data = AUTOFILTER_RESULTS.get(query_key)
        if not data:
            return await query.answer("Session expired. Please search again.", show_alert=True)

        active_idx = data.get("active_idx")
        if active_idx is None or active_idx >= len(data["grouped"]):
            return await query.answer("Invalid selection.", show_alert=True)

        selected = data["grouped"][active_idx]
        if mode == "s":
            selected["season_filter"] = None if val == "all" else (int(val) if val.isdigit() else None)
        else:
            selected["quality_filter"] = None if val == "all" else val.upper()

        user = query.from_user
        is_admin = bool(user and user.id in config.admin_ids)
        file_bot = (config.file_bot_username or "iMoviesMagic_Bot").strip().lstrip("@") or "iMoviesMagic_Bot"
        url_builder = await ad_gate.get_file_url_builder_for_user(
            file_bot,
            user.id if user else None,
            admin_ids=config.admin_ids,
        )
        photo_caption, keyboard = _build_step2_caption_and_keyboard(
            client=client,
            config=config,
            data=data,
            query_key=query_key,
            page=1,
            is_admin=is_admin,
            file_url_builder=url_builder,
        )
        await _edit_step2_message(query, photo_caption, keyboard, data=data)
        try:
            await query.answer()
        except RPCError:
            pass

    @app.on_callback_query(filters.regex(r"^af_rst:"))
    async def cb_af_reset_filters(client: Client, query: CallbackQuery) -> None:
        query_key = query.data.split(":")[1]
        if not await _check_group_requester(query, query_key):
            return

        data = AUTOFILTER_RESULTS.get(query_key)
        if not data:
            return await query.answer("Session expired. Please search again.", show_alert=True)

        active_idx = data.get("active_idx")
        if active_idx is None or active_idx >= len(data["grouped"]):
            return await query.answer("Invalid selection.", show_alert=True)

        selected = data["grouped"][active_idx]
        selected["season_filter"] = None
        selected["quality_filter"] = None

        user = query.from_user
        is_admin = bool(user and user.id in config.admin_ids)
        file_bot = (config.file_bot_username or "iMoviesMagic_Bot").strip().lstrip("@") or "iMoviesMagic_Bot"
        url_builder = await ad_gate.get_file_url_builder_for_user(
            file_bot,
            user.id if user else None,
            admin_ids=config.admin_ids,
        )
        photo_caption, keyboard = _build_step2_caption_and_keyboard(
            client=client,
            config=config,
            data=data,
            query_key=query_key,
            page=1,
            is_admin=is_admin,
            file_url_builder=url_builder,
        )
        await _edit_step2_message(query, photo_caption, keyboard, data=data)
        try:
            await query.answer()
        except RPCError:
            pass

    # -------------------------------------------------------------
    # Step 2 Admin Actions: Post to Updates / Public Channels
    # -------------------------------------------------------------
    @app.on_callback_query(filters.regex(r"^af_post_up:"))
    async def cb_af_post_updates(client: Client, query: CallbackQuery) -> None:
        user = query.from_user
        if not user or user.id not in config.admin_ids:
            return await query.answer("⚠️ Admin only feature!", show_alert=True)

        query_key = query.data.split(":")[1]
        data = AUTOFILTER_RESULTS.get(query_key)
        if not data:
            return await query.answer("⚠️ Session expired, please search again.", show_alert=True)

        active_idx = data.get("active_idx")
        if active_idx is None or active_idx >= len(data["grouped"]):
            return await query.answer("⚠️ Invalid title selection.", show_alert=True)

        selected = data["grouped"][active_idx]
        meta = selected.get("meta")
        if not meta:
            return await query.answer("⚠️ No metadata found.", show_alert=True)

        ok = await post_to_updates_channel(client, config, meta)
        if ok:
            await query.answer("🚀 Successfully posted to Updates Channel!", show_alert=True)
        else:
            await query.answer("❌ Failed to post. Check channel ID & bot admin permissions.", show_alert=True)

    @app.on_callback_query(filters.regex(r"^af_post_pub:"))
    async def cb_af_post_public(client: Client, query: CallbackQuery) -> None:
        user = query.from_user
        if not user or user.id not in config.admin_ids:
            return await query.answer("⚠️ Admin only feature!", show_alert=True)

        query_key = query.data.split(":")[1]
        data = AUTOFILTER_RESULTS.get(query_key)
        if not data:
            return await query.answer("⚠️ Session expired, please search again.", show_alert=True)

        active_idx = data.get("active_idx")
        if active_idx is None or active_idx >= len(data["grouped"]):
            return await query.answer("⚠️ Invalid title selection.", show_alert=True)

        selected = data["grouped"][active_idx]
        meta = selected.get("meta")
        if not meta:
            return await query.answer("⚠️ No metadata found.", show_alert=True)

        ok = await post_to_public_channel(client, config, meta)
        if ok:
            await query.answer("📢 Successfully posted to Public Channel!", show_alert=True)
        else:
            await query.answer("❌ Failed to post. Check channel ID & bot admin permissions.", show_alert=True)
