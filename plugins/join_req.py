import logging
from pyrogram import Client, filters, enums
from pyrogram.types import ChatJoinRequest
from database.users_chats_db import db
from info import ADMINS
from utils import record_secondary_join_req

logger = logging.getLogger(__name__)

@Client.on_chat_join_request()
async def join_reqs(client, message: ChatJoinRequest):
    try:
        user = getattr(message, "from_user", None)
        chat = getattr(message, "chat", None)
        if not user or not chat:
            return
        record_secondary_join_req(user.id, chat.id)
        await db.add_join_req(user.id, chat.id)
        logger.info("Recorded secondary join request for user %s in chat %s", user.id, chat.id)
    except Exception as exc:
        logger.warning("Error in secondary join_reqs: %s", exc)

@Client.on_chat_member_updated()
async def member_update_handler(client, update):
    """Purge join request only when user is approved, banned, or leaves after having joined."""
    try:
        user = getattr(update, "from_user", None)
        new_member = getattr(update, "new_chat_member", None)
        old_member = getattr(update, "old_chat_member", None)
        new_status = getattr(new_member, "status", None)
        old_status = getattr(old_member, "status", None)
        should_purge = (
            new_status == enums.ChatMemberStatus.BANNED
            or new_status not in (None, enums.ChatMemberStatus.LEFT, enums.ChatMemberStatus.BANNED)
            or (
                old_status not in (None, enums.ChatMemberStatus.LEFT, enums.ChatMemberStatus.BANNED)
                and new_status == enums.ChatMemberStatus.LEFT
            )
        )
        if not should_purge:
            return
        user_id = getattr(getattr(new_member, "user", None), "id", None) or getattr(user, "id", None)
        chat = getattr(update, "chat", None)
        if not user_id or not chat:
            return
        from autofilter_bot.bot.force_sub import purge_join_request_records
        await purge_join_request_records(int(user_id), int(chat.id))
        logger.info("Cleared join request for user %s in chat %s due to membership update (%s)",
                    user_id, chat.id, new_status or "unknown")
    except Exception as exc:
        logger.warning("Error in member_update_handler: %s", exc)

@Client.on_message(filters.command("delreq") & filters.private & filters.user(ADMINS))
async def del_requests(client, message):
    from utils import _SECONDARY_JOIN_REQUESTS
    _SECONDARY_JOIN_REQUESTS.clear()
    try:
        from autofilter_bot.bot.force_sub import _join_requests
        _join_requests.clear()
    except Exception:
        pass
    await db.del_join_req()
    try:
        join_reqs_col = getattr(getattr(db, "db", None), "join_requests", None)
        if join_reqs_col:
            await join_reqs_col.drop()
    except Exception:
        pass
    await message.reply("<b>⚙ ꜱᴜᴄᴄᴇꜱꜱғᴜʟʟʏ ᴄʜᴀɴɴᴇʟ ʟᴇғᴛ ᴜꜱᴇʀꜱ ᴅᴇʟᴇᴛᴇᴅ</b>")
