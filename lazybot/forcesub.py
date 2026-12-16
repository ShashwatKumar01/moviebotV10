# with Love @LazyDeveloperr 💘
# Subscribe YT @LazyDeveloperr - to learn more about this for free...

import asyncio
from pyrogram import Client
from pyrogram.errors import FloodWait, UserNotParticipant
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton
from info import AUTH_CHANNEL
from pyrogram import enums

async def handle_force_subscribe(bot, message):
    """Verify membership or pending private-channel join request using shared auth checks."""
    user = getattr(message, "from_user", None)
    if not user:
        return 400
    try:
        from utils import get_missing_auth_channels, build_auth_channels_markup, has_auth_channels
        if not has_auth_channels():
            return None
        missing = await get_missing_auth_channels(bot, user.id)
        if not missing:
            return None
        markup = await build_auth_channels_markup(bot, missing, retry_payload="subscribe")
        await bot.send_message(
            chat_id=user.id,
            text=(
                "⚠️ **Please join (or send a join request to) our Update Channel to use this feature!**\n"
                "After joining or requesting, tap **✅ Check Joined**."
            ),
            reply_markup=markup,
            parse_mode=enums.ParseMode.MARKDOWN,
            disable_web_page_preview=True,
        )
        return 400
    except Exception:
        return None


