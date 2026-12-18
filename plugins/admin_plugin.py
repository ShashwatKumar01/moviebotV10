"""Secondary Bot /admin, /premium, Payment Proof & Telegram Stars plugin."""

from __future__ import annotations

from pyrogram import Client, StopPropagation, filters
from pyrogram.types import CallbackQuery, Message

from info import ADMINS
from util.admin_panel import (
    handle_admin_callback,
    handle_pending_admin_message,
    open_admin_panel,
)
from util.premium_service import (
    handle_pre_checkout_query,
    handle_premium_callback,
    handle_premium_proof_message,
    handle_successful_payment,
    open_premium_menu,
)


@Client.on_message(filters.command("admin") & filters.private)
async def secondary_admin_cmd(client: Client, message: Message) -> None:
    await open_admin_panel(client, message, extra_admins=ADMINS)


@Client.on_message(filters.command(["premium", "plan", "plans", "myplan"]) & filters.private)
async def secondary_premium_cmd(client: Client, message: Message) -> None:
    await open_premium_menu(client, message)


@Client.on_callback_query(filters.regex(r"^adm:"))
async def secondary_admin_cb(client: Client, query: CallbackQuery) -> None:
    await handle_admin_callback(client, query, bot_role="secondary", extra_admins=ADMINS)


@Client.on_callback_query(filters.regex(r"^prem:"))
async def secondary_premium_cb(client: Client, query: CallbackQuery) -> None:
    await handle_premium_callback(client, query, bot_role="secondary", extra_admins=ADMINS)


if hasattr(Client, "on_pre_checkout_query"):
    @Client.on_pre_checkout_query()
    async def secondary_pre_checkout(client: Client, query) -> None:
        await handle_pre_checkout_query(client, query)


if hasattr(filters, "successful_payment"):
    @Client.on_message(filters.successful_payment & filters.private)
    async def secondary_stars_success(client: Client, message: Message) -> None:
        await handle_successful_payment(client, message)


@Client.on_message(filters.private & (filters.photo | filters.document | filters.text), group=-2)
async def secondary_proof_pending_input(client: Client, message: Message) -> None:
    if await handle_premium_proof_message(client, message, bot_role="secondary", extra_admins=ADMINS):
        raise StopPropagation


@Client.on_message(
    filters.private & filters.text & ~filters.command(["admin", "start", "help", "premium", "plan", "plans", "myplan"]),
    group=-1,
)
async def secondary_admin_pending_input(client: Client, message: Message) -> None:
    handled = await handle_pending_admin_message(
        client, message, bot_role="secondary", extra_admins=ADMINS
    )
    if handled:
        raise StopPropagation
