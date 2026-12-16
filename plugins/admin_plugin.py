"""Secondary Bot /admin control panel plugin and pending-input interceptor."""

from __future__ import annotations

from pyrogram import Client, StopPropagation, filters
from pyrogram.types import CallbackQuery, Message

from info import ADMINS
from util.admin_panel import (
    handle_admin_callback,
    handle_pending_admin_message,
    open_admin_panel,
)


@Client.on_message(filters.command("admin") & filters.private)
async def secondary_admin_cmd(client: Client, message: Message) -> None:
    await open_admin_panel(client, message, extra_admins=ADMINS)


@Client.on_callback_query(filters.regex(r"^adm:"))
async def secondary_admin_cb(client: Client, query: CallbackQuery) -> None:
    await handle_admin_callback(client, query, bot_role="secondary", extra_admins=ADMINS)


@Client.on_message(
    filters.private & filters.text & ~filters.command(["admin", "start", "help"]),
    group=-1,
)
async def secondary_admin_pending_input(client: Client, message: Message) -> None:
    handled = await handle_pending_admin_message(
        client, message, bot_role="secondary", extra_admins=ADMINS
    )
    if handled:
        raise StopPropagation
