"""Shared animated search loader and styled result/empty-state formatters for both bots."""

from __future__ import annotations

import asyncio
import html
import logging
from typing import Any

from pyrogram import Client, enums
from pyrogram.errors import RPCError
from pyrogram.types import Message

logger = logging.getLogger(__name__)


def _extract_flood_wait_seconds(exc: Exception) -> int:
    val = getattr(exc, "value", None)
    if isinstance(val, (int, float)) and val > 0:
        return min(int(val), 12)
    msg = str(exc).upper()
    if "FLOOD_WAIT" in msg:
        digits = "".join(ch for ch in msg.split("FLOOD_WAIT")[-1][:12] if ch.isdigit())
        if digits:
            return min(max(1, int(digits)), 12)
    return 0

_SEARCH_STAGES: tuple[tuple[str, str, str], ...] = (
    ("🎬", "■■□□□□□□", "Scanning cinema vault..."),
    ("🍿", "■■■■□□□□", "Matching best prints & languages..."),
    ("⚡", "■■■■■■□□", "Checking HD & stream links..."),
    ("✨", "■■■■■■■■", "Almost ready, fetching files..."),
)


def format_search_frame(query: str, stage_idx: int = 0) -> str:
    """Build an HTML-safe animated search frame with emoji and progress bar."""
    icon, bar, subtitle = _SEARCH_STAGES[stage_idx % len(_SEARCH_STAGES)]
    clean_q = (query or "").strip()
    if len(clean_q) > 55:
        clean_q = clean_q[:52].rstrip() + "..."
    safe_q = html.escape(clean_q or "movie")
    return (
        f"{icon} <b>Searching Vault:</b> <code>{safe_q}</code>\n"
        f"🔎 <code>[{bar}]</code> <i>{subtitle}</i>"
    )


def format_primary_results_text(
    matched_query: str,
    original_query: str,
    match_count: int,
    total_files: int,
) -> str:
    """Format the Primary Bot Step 1 title selection card (preserving Search Results recovery line)."""
    plural_title = "title" if match_count == 1 else "titles"
    plural_file = "file" if total_files == 1 else "files"
    match_note = ""
    if original_query and matched_query.lower() != original_query.lower():
        match_note = f"\n*(Closest library match for `{original_query}`)*"

    return (
        f"🎬 **Search Results for:** `{matched_query}`{match_note}\n\n"
        f"✨ **{match_count} {plural_title}** • 📂 **{total_files} {plural_file}** Ready\n"
        f"🍿 **Tap a title below to pick quality & stream online 👇**"
    )


def format_primary_not_found_text(query_text: str) -> str:
    """Format a helpful, friendly empty-search message for Primary Bot PMs."""
    return (
        f"😔 **Oops! No files found for** `{query_text}`\n\n"
        f"💡 **Quick Tips to Find It Fast:**\n"
        f"• Check spelling or remove extra words (`hindi`, `full`, `movie`)\n"
        f"• Search with just the main title (e.g., `Akka` or `Chaar Yaar`)\n"
        f"• 🔥 Browse fresh OTT & Theatre drops: `/new` or `/today`"
    )


def format_secondary_results_caption(query_text: str, total_results: int | str) -> str:
    """Format a clean, engaging header caption for Secondary Bot file results."""
    clean_q = (query_text or "movie").strip()
    return (
        f"🎬 **Results for:** `{clean_q}`\n\n"
        f"✨ **{total_results} Files Ready** • ⚡ **Fast Stream & Direct Download**\n"
        f"👇 **Select your preferred file / quality below:**"
    )


def format_secondary_not_found_text(first_name: str, query_text: str) -> str:
    """Format an engaging not-found prompt above the language/Google tip buttons."""
    safe_name = (first_name or "Friend").replace("`", "")
    clean_q = (query_text or "").strip().replace("`", "")
    title_part = f"`{clean_q}`" if clean_q else "your request"
    return (
        f"😔 **Hey `{safe_name}`, couldn't find {title_part} in our vault!**\n\n"
        f"💡 *Check the quick language tips or Google spelling helper below 👇*"
    )


class SearchLoader:
    """Manages native typing chat-action, background frame animation, and smooth edit-in-place."""

    def __init__(
        self,
        client: Client,
        target_message: Message,
        query: str,
        *,
        step_interval: float = 0.85,
        max_updates: int = 4,
        send_typing: bool = True,
    ) -> None:
        self.client = client
        self.target_message = target_message
        self.query = query
        self.step_interval = step_interval
        self.max_updates = max_updates
        self.send_typing = send_typing
        self.message: Message | None = None
        self._anim_task: asyncio.Task[None] | None = None
        self._stopped = False

    async def start(self) -> Message | None:
        """Send typing action + initial searching card and start non-blocking frame animation."""
        chat = getattr(self.target_message, "chat", None)
        chat_id = getattr(chat, "id", None)
        if self.send_typing and chat_id is not None:
            try:
                typing_action = getattr(getattr(enums, "ChatAction", None), "TYPING", "typing")
                await self.client.send_chat_action(chat_id, typing_action)
            except Exception:
                pass

        html_mode = getattr(getattr(enums, "ParseMode", None), "HTML", None)
        kwargs: dict[str, Any] = {}
        if html_mode is not None:
            kwargs["parse_mode"] = html_mode
        try:
            self.message = await self.target_message.reply_text(
                format_search_frame(self.query, 0),
                **kwargs,
            )
        except RPCError:
            self.message = None
            return None

        if self.max_updates > 0:
            self._anim_task = asyncio.create_task(self._animate_loop())
        return self.message

    async def _animate_loop(self) -> None:
        html_mode = getattr(getattr(enums, "ParseMode", None), "HTML", None)
        kwargs: dict[str, Any] = {}
        if html_mode is not None:
            kwargs["parse_mode"] = html_mode

        for idx in range(1, self.max_updates + 1):
            await asyncio.sleep(self.step_interval)
            if self._stopped or not self.message:
                break
            try:
                await self.message.edit_text(format_search_frame(self.query, idx), **kwargs)
            except RPCError as exc:
                err_txt = str(exc).upper()
                if "FLOOD" in err_txt or "MESSAGE_ID_INVALID" in err_txt:
                    break
            except Exception:
                break

    async def stop_animation(self) -> None:
        """Stop background animation task cleanly before final edit or deletion."""
        self._stopped = True
        if self._anim_task and not self._anim_task.done():
            self._anim_task.cancel()
            try:
                await self._anim_task
            except (asyncio.CancelledError, Exception):
                pass
        self._anim_task = None

    async def finish_with_text(
        self,
        text: str,
        *,
        reply_markup: Any = None,
        parse_mode: Any = None,
        disable_web_page_preview: bool = True,
    ) -> Message | None:
        """Morph the active loader message into final results/notice, falling back to reply_text."""
        await self.stop_animation()

        kwargs: dict[str, Any] = {"disable_web_page_preview": disable_web_page_preview}
        if reply_markup is not None:
            kwargs["reply_markup"] = reply_markup
        if parse_mode is not None:
            kwargs["parse_mode"] = parse_mode

        if self.message is not None:
            try:
                edited = await self.message.edit_text(text=text, **kwargs)
                return edited or self.message
            except RPCError as exc:
                if "MESSAGE_NOT_MODIFIED" in str(exc).upper():
                    return self.message
                wait_s = _extract_flood_wait_seconds(exc)
                if wait_s > 0:
                    await asyncio.sleep(wait_s + 0.2)
                    try:
                        edited = await self.message.edit_text(text=text, **kwargs)
                        return edited or self.message
                    except RPCError:
                        pass
                await self.cleanup()

        try:
            return await self.target_message.reply_text(text=text, **kwargs)
        except RPCError as exc:
            wait_s = _extract_flood_wait_seconds(exc)
            if wait_s > 0:
                await asyncio.sleep(wait_s + 0.2)
                return await self.target_message.reply_text(text=text, **kwargs)
            raise

    async def cleanup(self) -> None:
        """Stop animation and delete temporary loader message if still present."""
        await self.stop_animation()
        msg = self.message
        self.message = None
        if msg is not None:
            try:
                await msg.delete()
            except Exception:
                pass
