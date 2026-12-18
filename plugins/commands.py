import os
import logging
import random
import asyncio
from Script import script
from pyrogram import Client, filters, enums
from pyrogram.errors import ChatAdminRequired, FloodWait
from pyrogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo
from database.ia_filterdb import Media, get_file_details, unpack_new_file_id
from database.users_chats_db import db
from info import *
from utils import get_settings, get_size, is_subscribed, has_auth_channels, save_group_settings, temp, format_file_caption
from database.connections_mdb import active_connection
import pytz
import datetime
from utils import get_seconds, get_tutorial, get_shortlink
from util import ad_gate, runtime_config, stream_helper
from database.users_chats_db import db 
from pyrogram.errors.exceptions.bad_request_400 import MessageTooLong
import re
import json
import base64
logger = logging.getLogger(__name__)

BATCH_FILES = {}

DAILY_MOVIE_UPDATES_URL = os.getenv("DAILY_MOVIE_UPDATES_URL", "https://t.me/+1nliFdyUlnc1NmVl").strip() or "https://t.me/+1nliFdyUlnc1NmVl"
DAILY_MOVIE_UPDATES_LABEL = "🎬 Daily Movie Updates"


def _build_file_updates_markup(extra_rows: list | None = None) -> InlineKeyboardMarkup:
    rows = list(extra_rows or [])
    rows.append([InlineKeyboardButton(DAILY_MOVIE_UPDATES_LABEL, url=DAILY_MOVIE_UPDATES_URL)])
    return InlineKeyboardMarkup(rows)


def _schedule_single_file_cleanup(lazy_file, warn_msg, file_id: str) -> None:
    btnl = [[InlineKeyboardButton("❗ ɢᴇᴛ ꜰɪʟᴇ ᴀɢᴀɪɴ ❗", callback_data=f'delfile#{file_id}')]]

    async def _auto_cleanup():
        await asyncio.sleep(stream_helper.FILE_AUTO_DELETE_SECONDS)
        try:
            await lazy_file.delete()
            await warn_msg.edit_text(
                "<b>ʏᴏᴜʀ ᴠɪᴅᴇᴏ / ꜰɪʟᴇ ɪꜱ ꜱᴜᴄᴄᴇꜱꜱꜰᴜʟʟʏ ᴅᴇʟᴇᴛᴇᴅ !!\n\nᴄʟɪᴄᴋ ʙᴇʟᴏᴡ ʙᴜᴛᴛᴏɴ ᴛᴏ ɢᴇᴛ ʏᴏᴜʀ ᴅᴇʟᴇᴛᴇᴅ ᴠɪᴅᴇᴏ / ꜰɪʟᴇ 👇</b>",
                reply_markup=InlineKeyboardMarkup(btnl),
            )
        except Exception:
            pass

    stream_helper.schedule_background_task(_auto_cleanup())


async def _send_single_media_to_user(client, user_id: int, file_id: str, protect: bool = False):
    files_ = await get_file_details(file_id)
    if not files_:
        return False


async def complete_verify_and_advance(
    client,
    user_id: int,
    mention: str,
    target_type: str,
    target_id: str,
    *,
    protect: bool = False,
) -> None:
    """Grant 12h verification pass, delete the prompt card, and advance to OnlineMP4 Gate 2 or file delivery."""
    await runtime_config.grant_verify_pass(user_id)
    await ad_gate.pop_and_delete_verify_prompt(client, user_id)
    hrs = runtime_config.get_verify_pass_hours()
    next_gate = await ad_gate.get_gate_requirement_for_request(user_id, admin_ids=ADMINS)
    if next_gate == "file" and target_type != "test":
        await client.send_message(
            chat_id=user_id,
            text=(
                f"✅ <b>Verification Complete!</b>\n\n"
                f"No more verification will be asked for the next <b>{hrs} hours</b>.\n\n"
                "<i>Now tap below once to get your movie file link:</i>"
            ),
            parse_mode=enums.ParseMode.HTML,
        )
        await send_ad_gate_prompt(
            client,
            user_id,
            mention,
            target_type,
            target_id,
            protect=protect,
            gate_mode="file",
        )
        return
    await client.send_message(
        chat_id=user_id,
        text=f"✅ <b>Verification Complete!</b>\n\nNo more verification will be asked for the next <b>{hrs} hours</b>. Delivering your file now...",
        parse_mode=enums.ParseMode.HTML,
    )
    await deliver_unlocked_token_payload(
        client,
        int(user_id),
        {"target_type": target_type, "target_id": target_id, "protect": protect},
    )
    files = files_[0]
    title = files.file_name
    size = get_size(files.file_size)
    f_caption = format_file_caption(title, size, files.caption)
    lazy_file = await client.send_cached_media(
        chat_id=user_id,
        file_id=file_id,
        caption=f_caption,
        protect_content=protect,
        reply_markup=_build_file_updates_markup(),
    )
    lzzz = await client.send_message(
        chat_id=user_id,
        text="<b>⚠ <u>warning ⚠</u> </b>\n\n<b>ᴛʜɪꜱ ᴠɪᴅᴇᴏ / ꜰɪʟᴇ ᴡɪʟʟ ʙᴇ ᴅᴇʟᴇᴛᴇᴅ ɪɴ</b> <b><u>15 ᴍɪɴᴜᴛᴇꜱ</u> </b><b>(ᴅᴜᴇ ᴛᴏ ᴄᴏᴘʏʀɪɢʜᴛ ɪꜱꜱᴜᴇꜱ).</b>\n\n<b><i>📌 ᴘʟᴇᴀꜱᴇ ꜰᴏʀᴡᴀʀᴅ ᴛʜɪꜱ ᴠɪᴅᴇᴏ / ꜰɪʟᴇ ᴛᴏ ꜱᴏᴍᴇᴡʜᴇʀᴇ ᴇʟꜱᴇ ᴀɴᴅ ꜱᴛᴀʀᴛ ᴅᴏᴡɴʟᴏᴀᴅɪɴɢ ᴛʜᴇʀᴇ.</i></b>",
    )
    _schedule_single_file_cleanup(lazy_file, lzzz, file_id)
    await runtime_config.consume_fresh_grace_use(user_id)

    await stream_helper.send_stream_post_for_file(
        client,
        user_id,
        file_id,
        requester_user_id=user_id,
        file_name=title,
        file_size=files.file_size,
        reply_to_message_id=getattr(lazy_file, "id", None),
        allow_webapp=True,
    )
    return True


async def _send_all_files_to_user(client, user_id: int, files, protect: bool = False):
    filesarr = []
    sent_stream_items = []
    bot_uname = str(temp.U_NAME or "").strip().lstrip("@")
    for file in files:
        fid = file.file_id
        files_ = await get_file_details(fid)
        if not files_:
            continue
        files1 = files_[0]
        title = ' '.join(filter(lambda x: not x.startswith('[') and not x.startswith('@'), files1.file_name.split()))
        size = get_size(files1.file_size)
        f_caption = format_file_caption(title, size, files1.caption)
        msg = await client.send_cached_media(
            chat_id=user_id,
            file_id=fid,
            caption=f_caption,
            protect_content=protect,
            reply_markup=_build_file_updates_markup([
                [InlineKeyboardButton('↗️ Share File', url=f'https://t.me/share/url?url=https%3A%2F%2Ft.me%2F{bot_uname}%3Fstart%3Dfiles_{fid}&text=Download%20File')],
            ]),
        )
        filesarr.append(msg)
        sent_stream_items.append({
            "file_id": fid,
            "file_name": files1.file_name,
            "file_size": files1.file_size,
        })
    k = await client.send_message(
        chat_id=user_id,
        text="<b>❗️ <u>ɪᴍᴘᴏʀᴛᴀɴᴛ</u> ❗️</b>\n\n<b>ᴛʜᴇꜱᴇ ᴠɪᴅᴇᴏꜱ / ꜰɪʟᴇꜱ ᴡɪʟʟ ʙᴇ ᴅᴇʟᴇᴛᴇᴅ ɪɴ</b> <b><u>10 ᴍɪɴᴜᴛᴇꜱ</u> </b><b>(ᴅᴜᴇ ᴛᴏ ᴄᴏᴘʏʀɪɢʜᴛ ɪꜱꜱᴜᴇꜱ).</b>\n\n<b><i>📌 ᴘʟᴇᴀꜱᴇ ꜰᴏʀᴡᴀʀᴅ ᴛʜᴇꜱᴇ ᴠɪᴅᴇᴏꜱ / ꜰɪʟᴇꜱ ᴛᴏ ꜱᴏᴍᴇᴡʜᴇʀᴇ ᴇʟꜱᴇ ᴀɴᴅ ꜱᴛᴀʀᴛ ᴅᴏᴡɴʟᴏᴀᴅɪɴɢ ᴛʜᴇʀᴇ.</i></b>",
    )

    async def _auto_cleanup_all():
        await asyncio.sleep(600)
        for x in filesarr:
            try:
                await x.delete()
            except Exception:
                pass
        try:
            await k.edit_text("<b>ʏᴏᴜʀ ᴠɪᴅᴇᴏꜱ / ꜰɪʟᴇꜱ ᴀʀᴇ ᴅᴇʟᴇᴛᴇᴅ ꜱᴜᴄᴄᴇꜱꜱꜰᴜʟʟʏ !\nᴋɪɴᴅʟʏ ꜱᴇᴀʀᴄʜ ᴀɢᴀɪɴ.</b>")
        except Exception:
            pass

    stream_helper.schedule_background_task(_auto_cleanup_all())
    await runtime_config.consume_fresh_grace_use(user_id)

    if sent_stream_items:
        await stream_helper.send_stream_post_for_files(
            client,
            user_id,
            sent_stream_items,
            requester_user_id=user_id,
            allow_webapp=True,
        )


async def _deliver_batch(client, message_or_query, user_id: int, batch_id: str):
    reply_fn = (
        (lambda txt: client.send_message(user_id, txt))
        if isinstance(message_or_query, int)
        else (message_or_query.message.reply_text if isinstance(message_or_query, CallbackQuery) else message_or_query.reply)
    )
    sts = await reply_fn("Please wait")
    msgs = BATCH_FILES.get(batch_id)
    if not msgs:
        file = await client.download_media(batch_id)
        try:
            with open(file) as file_data:
                msgs = json.loads(file_data.read())
        except Exception:
            await sts.edit("FAILED")
            return await client.send_message(LOG_CHANNEL, "UNABLE TO OPEN FILE.")
        os.remove(file)
        BATCH_FILES[batch_id] = msgs
    for msg in msgs:
        title = msg.get("title")
        size = get_size(int(msg.get("size", 0)))
        f_caption = format_file_caption(title, size, msg.get("caption", ""), template=BATCH_FILE_CAPTION)
        try:
            await client.send_cached_media(
                chat_id=user_id,
                file_id=msg.get("file_id"),
                caption=f_caption,
                protect_content=msg.get('protect', False),
                reply_markup=_build_file_updates_markup(),
            )
        except FloodWait as e:
            await asyncio.sleep(e.x)
            logger.warning(f"Floodwait of {e.x} sec.")
            await client.send_cached_media(
                chat_id=user_id,
                file_id=msg.get("file_id"),
                caption=f_caption,
                protect_content=msg.get('protect', False),
                reply_markup=_build_file_updates_markup([
                    [InlineKeyboardButton('▶ Stream Online', callback_data=f"generate_stream_link:{msg.get('file_id')}")],
                ]),
            )
        except Exception as e:
            logger.warning(e, exc_info=True)
            continue
        await asyncio.sleep(1)
    await sts.delete()
    await runtime_config.consume_fresh_grace_use(user_id)


async def _deliver_dstore(client, message_or_query, chat_id: int, b_string: str):
    reply_fn = (
        (lambda txt: client.send_message(chat_id, txt))
        if isinstance(message_or_query, int)
        else (message_or_query.message.reply_text if isinstance(message_or_query, CallbackQuery) else message_or_query.reply)
    )
    sts = await reply_fn("Please wait")
    decoded = (base64.urlsafe_b64decode(b_string + "=" * (-len(b_string) % 4))).decode("ascii")
    try:
        f_msg_id, l_msg_id, f_chat_id, protect = decoded.split("_", 3)
    except Exception:
        f_msg_id, l_msg_id, f_chat_id = decoded.split("_", 2)
        protect = "/pbatch" if PROTECT_CONTENT else "batch"
    async for msg in client.iter_messages(int(f_chat_id), int(l_msg_id), int(f_msg_id)):
        if msg.media:
            media = getattr(msg, msg.media.value)
            file_name = getattr(media, 'file_name', '')
            file_size = get_size(getattr(media, 'file_size', 0) or 0)
            f_caption = format_file_caption(
                file_name,
                file_size,
                getattr(msg, 'caption', ''),
                template=BATCH_FILE_CAPTION,
            )
            try:
                await msg.copy(chat_id, caption=f_caption, protect_content=(protect == "/pbatch"))
            except FloodWait as e:
                await asyncio.sleep(e.x)
                await msg.copy(chat_id, caption=f_caption, protect_content=(protect == "/pbatch"))
            except Exception as e:
                logger.exception(e)
                continue
        elif msg.empty:
            continue
        else:
            try:
                await msg.copy(chat_id, protect_content=(protect == "/pbatch"))
            except FloodWait as e:
                await asyncio.sleep(e.x)
                await msg.copy(chat_id, protect_content=(protect == "/pbatch"))
            except Exception as e:
                logger.exception(e)
                continue
        await asyncio.sleep(1)
    await sts.delete()


async def send_ad_gate_prompt(
    client,
    user_id: int,
    mention: str,
    target_type: str,
    target_id: str,
    protect: bool = False,
    *,
    gate_mode: str = "file",
):
    bot_uname = str(temp.U_NAME or "").strip().lstrip("@")
    details_line = ""
    if target_type in ("file", "files"):
        try:
            files_ = await get_file_details(target_id)
            if files_:
                fobj = files_[0]
                details_line = (
                    f"\n🎁 <b>File:</b> <code>{fobj.file_name}</code>"
                    f"\n📦 <b>Size:</b> <code>{get_size(fobj.file_size)}</code>\n"
                )
        except Exception:
            pass

    if gate_mode == "verify":
        v_hours = runtime_config.get_verify_pass_hours()
        verify_url = ad_gate.build_verify_url(
            target_type,
            target_id,
            file_bot_username=bot_uname,
            user_id=user_id,
            protect=protect,
        )
        text = (
            f"🔐 <b>Verification Required ({v_hours} Hours)</b>\n"
            f"{details_line}\n"
            f"Tap below to verify — it unlocks automatically and we will <b>not ask again for the next {v_hours} hours</b>.\n"
            "❤️ <i>To keep this bot free forever we require your support.</i>\n\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            f"🔐 <b>वेरिफिकेशन ज़रूरी ({v_hours} घंटे के लिए)</b>\n"
            "नीचे दिए गए बटन को खोलें — पूरा होते ही अपने-आप अनलॉक हो जाएगा।\n"
            f"✅ अगले <b>{v_hours} घंटे</b> तक आपसे दोबारा वेरिफिकेशन नहीं मांगा जाएगा।\n"
            "❤️ <i>बॉट को हमेशा फ्री रखने के लिए आपका सहयोग ज़रूरी है!</i>"
        )
        verify_btn = (
            InlineKeyboardButton(f"🔓 Verify Now ({v_hours}h)", web_app=WebAppInfo(url=verify_url))
            if verify_url.startswith("https://")
            else InlineKeyboardButton(f"🔓 Verify Now ({v_hours}h)", url=verify_url)
        )
        kb = InlineKeyboardMarkup([
            [verify_btn],
        ])
        verify_banner = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "assets",
            "verification_banner.jpg",
        )
        sent_prompt = None
        if os.path.exists(verify_banner):
            try:
                sent_prompt = await client.send_photo(
                    chat_id=user_id,
                    photo=verify_banner,
                    caption=text,
                    reply_markup=kb,
                    parse_mode=enums.ParseMode.HTML,
                )
            except Exception as exc:
                logger.debug("Verification banner send failed, using text fallback: %s", exc)
        if sent_prompt is None:
            sent_prompt = await client.send_message(
                chat_id=user_id,
                text=text,
                reply_markup=kb,
                parse_mode=enums.ParseMode.HTML,
                disable_web_page_preview=True,
            )
        if sent_prompt is not None and getattr(sent_prompt, "id", None):
            ad_gate.set_verify_prompt_msg(user_id, getattr(sent_prompt.chat, "id", user_id), sent_prompt.id)
        return

    gate_url = ad_gate.build_gate_url(
        target_type,
        target_id,
        file_bot_username=bot_uname,
        user_id=user_id,
        protect=protect,
        purpose="file",
    )
    timer_s = runtime_config.get_ads_timer_seconds()
    wait_tag = f" ({timer_s}s)" if timer_s > 0 else ""
    text = (
        f"👋 <b>Hey {mention}!</b>\n"
        f"{details_line}\n"
        f"📂 <b>Your File Link Ready{wait_tag}:</b>\n"
        "Tap the button below to open the link page &amp; get your file directly in the bot.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"📂 <b>आपका मूवी लिंक तैयार है{wait_tag}:</b>\n"
        "नीचे दिए गए बटन पर क्लिक करें और तुरंत अपनी मूवी फाइल पाएं!"
    )
    btn_label = f"📂 Your File Link Here ({timer_s}s)" if timer_s > 0 else "📂 Your File Link Here"
    await client.send_message(
        chat_id=user_id,
        text=text,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton(btn_label, url=gate_url)],
            [InlineKeyboardButton("👑 Join Premium (No Ads)", callback_data="prem:home")],
        ]),
        parse_mode=enums.ParseMode.HTML,
        disable_web_page_preview=True,
    )


async def deliver_unlocked_token_payload(client, message_or_query, tok: dict) -> bool:
    """Deliver the file/bundle represented by a redeemed `go_<unlock_id>` or `gv_<unlock_id>` token."""
    user_id = int(message_or_query) if isinstance(message_or_query, int) else int(message_or_query.from_user.id)
    target_type = str(tok.get("target_type") or "file")
    target_id = str(tok.get("target_id") or "")
    protect = bool(tok.get("protect"))

    if target_type == "test":
        await client.send_message(
            chat_id=user_id,
            text=(
                "✅ <b>1-Page Ad Gate Test Verified!</b>\n\n"
                "Your verification deep link worked smoothly and delivered back to the bot."
            ),
            parse_mode=enums.ParseMode.HTML,
        )
        if target_id and target_id != "demo":
            await _send_single_media_to_user(client, user_id, target_id, protect=protect)
        return True

    if target_type in ("file", "files"):
        delivered = await _send_single_media_to_user(client, user_id, target_id, protect=protect)
        if not delivered:
            await client.send_message(chat_id=user_id, text="❌ Requested file was not found in database.")
        return delivered

    if target_type == "allfiles":
        files = temp.GETALL.get(target_id)
        if not files:
            await client.send_message(chat_id=user_id, text="<b><i>ɴᴏ ꜱᴜᴄʜ ꜰɪʟᴇ ᴇxɪꜱᴛꜱ !</i></b>", parse_mode=enums.ParseMode.HTML)
            return False
        await _send_all_files_to_user(client, user_id, files, protect=protect)
        return True

    if target_type == "batch":
        await _deliver_batch(client, message_or_query, user_id, target_id)
        return True

    if target_type == "dstore":
        await _deliver_dstore(client, message_or_query, user_id, target_id)
        return True

    return False


async def complete_verify_and_advance(
    client,
    user_id: int,
    mention: str,
    target_type: str,
    target_id: str,
    *,
    protect: bool = False,
) -> None:
    """Grant 12h verification pass, delete the prompt card, and advance to OnlineMP4 Gate 2 or file delivery."""
    await runtime_config.grant_verify_pass(user_id)
    await ad_gate.pop_and_delete_verify_prompt(client, user_id)
    hrs = runtime_config.get_verify_pass_hours()
    next_gate = await ad_gate.get_gate_requirement_for_request(user_id, admin_ids=ADMINS)
    if next_gate == "file" and target_type != "test":
        await client.send_message(
            chat_id=user_id,
            text=(
                f"✅ <b>Verification Complete!</b>\n\n"
                f"No more verification will be asked for the next <b>{hrs} hours</b>.\n\n"
                "<i>Now tap below once to get your movie file link:</i>"
            ),
            parse_mode=enums.ParseMode.HTML,
        )
        await send_ad_gate_prompt(
            client,
            user_id,
            mention,
            target_type,
            target_id,
            protect=protect,
            gate_mode="file",
        )
        return
    await client.send_message(
        chat_id=user_id,
        text=f"✅ <b>Verification Complete!</b>\n\nNo more verification will be asked for the next <b>{hrs} hours</b>. Delivering your file now...",
        parse_mode=enums.ParseMode.HTML,
    )
    await deliver_unlocked_token_payload(
        client,
        int(user_id),
        {"target_type": target_type, "target_id": target_id, "protect": protect},
    )

@Client.on_message(filters.command("start") & filters.incoming)
async def start(client, message):
    if message.chat.type in [enums.ChatType.GROUP, enums.ChatType.SUPERGROUP]:
        buttons = [[
            InlineKeyboardButton('➕↖️ Add Me To Your Groups ↗️➕', url=f'http://t.me/{temp.U_NAME}?startgroup=true')
        ],
            [
                InlineKeyboardButton('⚠️Join Group', url=f'http://t.me/{MOVIE_GROUP_USERNAME}')
            ],
            [
                InlineKeyboardButton('🔔 Updates Channel 🤖', url='https://t.me/imoviesmagic')
            ],
            [
                InlineKeyboardButton('🙆🏻 Help 🦾', callback_data='help'),
                InlineKeyboardButton('♥️ About ♥️', callback_data='about')
            ]]
        reply_markup = InlineKeyboardMarkup(buttons)
        await message.reply(script.START_TXT.format(message.from_user.mention if message.from_user else message.chat.title, temp.U_NAME, temp.B_NAME), reply_markup=reply_markup)
        await asyncio.sleep(2)
        if not await db.get_chat(message.chat.id):
            try:
                if LOG_CHANNEL:
                    total = await client.get_chat_members_count(message.chat.id)
                    await client.send_message(LOG_CHANNEL, script.LOG_TEXT_G.format(message.chat.title, message.chat.id, total, "Unknown"))
            except Exception as exc:
                logger.warning("Error logging group join to LOG_CHANNEL: %s", exc)
            await db.add_chat(message.chat.id, message.chat.title)
        return

    try:
        was_existing = await db.is_user_exist(message.from_user.id)
        await runtime_config.register_new_user_grace(message.from_user.id, is_new_user=not was_existing)
        if not was_existing:
            await db.add_user(message.from_user.id, message.from_user.first_name)
            if LOG_CHANNEL:
                try:
                    await client.send_message(LOG_CHANNEL, script.LOG_TEXT_P.format(message.from_user.id, message.from_user.mention))
                except Exception as exc:
                    logger.warning("Error logging PM user to LOG_CHANNEL: %s", exc)
    except Exception as exc:
        logger.warning("Error in user registration: %s", exc)

    if len(message.command) == 2 and message.command[1].strip().lower() in ("premium", "vip", "plan", "plans"):
        from util.premium_service import open_premium_menu
        await open_premium_menu(client, message)
        return

    # If plain /start (or /start help/subscribe/error/okay), directly display start text & menu without gating
    if len(message.command) != 2 or message.command[1] in ["subscribe", "error", "okay", "help"]:
        buttons = [[
            InlineKeyboardButton('➕↖️ Add Me To Your Groups ↗️➕', url=f'http://t.me/{temp.U_NAME}?startgroup=true')
        ],
            [
                InlineKeyboardButton('⚠️Join Backup', url=f'http://t.me/{MOVIE_GROUP_USERNAME}')
            ],
            [
                InlineKeyboardButton('🔔 Updates Channel 🤖', url='https://t.me/imoviesmagic')
            ],
            [
                InlineKeyboardButton('🙆🏻 Help 🦾', callback_data='help'),
                InlineKeyboardButton('♥️ About ♥️', callback_data='about')
            ]]
        reply_markup = InlineKeyboardMarkup(buttons)
        await message.reply_photo(
            photo=random.choice(PICS),
            caption=script.START_TXT.format(message.from_user.mention, temp.U_NAME, temp.B_NAME),
            reply_markup=reply_markup,
            parse_mode=enums.ParseMode.HTML
        )
        return

    # Force-Subscription Check: Only gates file delivery deep links (e.g. /start file_..., /start BATCH-..., /start go_...)
    if has_auth_channels() and not await is_subscribed(client, message):
        from utils import get_missing_auth_channels, build_auth_channels_markup
        missing = await get_missing_auth_channels(client, message.from_user.id)
        if missing:
            retry_p = message.command[1] if len(message.command) > 1 else "subscribe"
            reply_markup = await build_auth_channels_markup(
                client,
                missing,
                retry_payload=retry_p
            )
            if len(missing) == 1:
                intro = (
                    "⚠️ **Please Join Our Official Updates Channel to get your files!**\n"
                    "*If you sent a join request, click 🔄 Try Again to get your files.*\n\n"
                    "━━━━━━━━━━━━━━━━━━━━━\n"
                    "⚠️ **फाइल पाने के लिए कृपया हमारे ऑफिशियल चैनल को जॉइन करें!**\n"
                    "*अगर आपने जॉइन रिक्वेस्ट भेज दी है, तो 🔄 Try Again पर क्लिक करें।*"
                )
            else:
                intro = (
                    f"⚠️ **Please join all {len(missing)} channels below to get your files!**\n"
                    "*If you sent a join request, click 🔄 Try Again.*\n\n"
                    "━━━━━━━━━━━━━━━━━━━━━\n"
                    f"⚠️ **फाइल पाने के लिए कृपया नीचे दिए गए सभी {len(missing)} चैनलों को जॉइन करें!**\n"
                    "*जॉइन करने के बाद 🔄 Try Again पर क्लिक करें।*"
                )
            await client.send_message(
                chat_id=message.from_user.id,
                text=intro,
                reply_markup=reply_markup,
                parse_mode=enums.ParseMode.MARKDOWN
            )
            return
    data = message.command[1]
    try:
        pre, file_id = data.split('_', 1)
    except:
        file_id = data
        pre = ""

    # Unlocked via 1-Page Gate (/start go_<unlock_id> or 12h verification /start gv_<unlock_id>)
    if pre in ("go", "gv"):
        status, tok = await ad_gate.consume_unlock_token(file_id, message.from_user.id)
        if status != "ok" or not tok:
            err_msg = (
                "⚠️ This unlock link belongs to another user. Please request your own link."
                if status == "mismatch"
                else "⏰ This unlock link has expired or was already used. Please open the file button again."
            )
            return await message.reply_text(err_msg)
        is_verify = pre == "gv" or tok.get("purpose") == "verify"
        if is_verify:
            await complete_verify_and_advance(
                client,
                message.from_user.id,
                message.from_user.mention,
                str(tok.get("target_type") or "file"),
                str(tok.get("target_id") or ""),
                protect=bool(tok.get("protect")),
            )
            return
        await deliver_unlocked_token_payload(client, message, tok)
        return

    user_id = message.from_user.id
    gate_mode = await ad_gate.get_gate_requirement_for_request(user_id, admin_ids=ADMINS)
    needs_ad_gate = gate_mode != "none"

    if data.split("-", 1)[0] == "BATCH":
        batch_id = data.split("-", 1)[1]
        if needs_ad_gate:
            return await send_ad_gate_prompt(client, user_id, message.from_user.mention, "batch", batch_id, gate_mode=gate_mode)
        await _deliver_batch(client, message, user_id, batch_id)
        return
    elif data.split("-", 1)[0] == "DSTORE":
        b_string = data.split("-", 1)[1]
        if needs_ad_gate:
            return await send_ad_gate_prompt(client, user_id, message.from_user.mention, "dstore", b_string, gate_mode=gate_mode)
        await _deliver_dstore(client, message, message.chat.id, b_string)
        return

    if data.startswith("sendfiles"):
        if needs_ad_gate:
            return await send_ad_gate_prompt(client, user_id, message.from_user.mention, "allfiles", file_id, protect=(pre == 'filep'), gate_mode=gate_mode)
        files = temp.GETALL.get(file_id)
        if not files:
            return await message.reply('<b><i>ɴᴏ ꜱᴜᴄʜ ꜰɪʟᴇ ᴇxɪꜱᴛꜱ !</b></i>')
        await _send_all_files_to_user(client, user_id, files, protect=(pre == 'filep'))
        return

    elif data.startswith("short"):
        if needs_ad_gate:
            return await send_ad_gate_prompt(client, user_id, message.from_user.mention, "file", file_id, gate_mode=gate_mode)
        if await _send_single_media_to_user(client, user_id, file_id, protect=False):
            return
        return await message.reply('No such file exist.')

    elif data.startswith("all"):
        if needs_ad_gate:
            return await send_ad_gate_prompt(client, user_id, message.from_user.mention, "allfiles", file_id, protect=(pre == 'filep'), gate_mode=gate_mode)
        files = temp.GETALL.get(file_id)
        if not files:
            return await message.reply('<b><i>ɴᴏ ꜱᴜᴄʜ ꜰɪʟᴇ ᴇxɪꜱᴛꜱ !</b></i>')
        await _send_all_files_to_user(client, user_id, files, protect=(pre == 'filep'))
        return

    elif data.startswith("files") or data.startswith("file"):
        if needs_ad_gate:
            return await send_ad_gate_prompt(
                client,
                user_id,
                message.from_user.mention,
                "file",
                file_id,
                protect=(pre in ('filep', 'filesp')),
                gate_mode=gate_mode,
            )
    else:
        if needs_ad_gate:
            return await send_ad_gate_prompt(client, user_id, message.from_user.mention, "file", file_id, gate_mode=gate_mode)

    files_ = await get_file_details(file_id)
    if not files_:
        try:
            pre, file_id = ((base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))).decode("ascii")).split("_", 1)
            if await _send_single_media_to_user(client, user_id, file_id, protect=(pre in ('filep', 'filesp'))):
                return
            msg = await client.send_cached_media(
                chat_id=message.from_user.id,
                file_id=file_id,
                protect_content=True if pre == 'filep' else False,
                reply_markup=_build_file_updates_markup(),
            )
            filetype = msg.media
            file = getattr(msg, filetype.value)
            title = file.file_name
            size = get_size(file.file_size)
            f_caption = format_file_caption(title, size, getattr(msg, 'caption', None))
            await msg.edit_caption(f_caption)
            lost = await client.send_message(
                chat_id=message.from_user.id,
                text="<b>⚠ <u>warning ⚠</u> </b>\n\n<b>ᴛʜɪꜱ ᴠɪᴅᴇᴏ / ꜰɪʟᴇ ᴡɪʟʟ ʙᴇ ᴅᴇʟᴇᴛᴇᴅ ɪɴ</b> <b><u>15 ᴍɪɴᴜᴛᴇꜱ</u> </b><b>(ᴅᴜᴇ ᴛᴏ ᴄᴏᴘʏʀɪɢʜᴛ ɪꜱꜱᴜᴇꜱ).</b>\n\n<b><i>📌 ᴘʟᴇᴀꜱᴇ ꜰᴏʀᴡᴀʀᴅ ᴛʜɪꜱ ᴠɪᴅᴇᴏ / ꜰɪʟᴇ ᴛᴏ ꜱᴏᴍᴇᴡʜᴇʀᴇ ᴇʟꜱᴇ ᴀɴᴅ ꜱᴛᴀʀᴛ ᴅᴏᴡɴʟᴏᴀᴅɪɴɢ ᴛʜᴇʀᴇ.</i></b>",
            )
            _schedule_single_file_cleanup(msg, lost, file_id)
            await stream_helper.send_stream_post_for_file(
                client,
                user_id,
                file_id,
                requester_user_id=user_id,
                file_name=title,
                file_size=getattr(file, "file_size", 0),
                reply_to_message_id=getattr(msg, "id", None),
                allow_webapp=True,
            )
            return
        except Exception:
            pass
        return await message.reply('No such file exist.')

    await _send_single_media_to_user(client, user_id, file_id, protect=(pre in ('filep', 'filesp')))


@Client.on_message(filters.command('channels') & filters.user(ADMINS))
async def channel_info(bot, message):
           
    """Send basic information of channel"""
    if isinstance(CHANNELS, (int, str)):
        channels = [CHANNELS]
    elif isinstance(CHANNELS, list):
        channels = CHANNELS
    else:
        raise ValueError("Bhkk!! Unexpected type of CHANNELS")

    text = '📑 **Indexed channels/groups**\n'
    for channel in channels:
        chat = await bot.get_chat(channel)
        if chat.username:
            text += '\n@' + chat.username
        else:
            text += '\n' + chat.title or chat.first_name

    text += f'\n\n**Total:** {len(CHANNELS)}'

    if len(text) < 4096:
        await message.reply(text)
    else:
        file = 'Indexed channels.txt'
        with open(file, 'w') as f:
            f.write(text)
        await message.reply_document(file)
        os.remove(file)
 
@Client.on_message(filters.command('logs') & filters.user(ADMINS))
async def log_file(bot, message):
    """Send log file"""
    try:
        await message.reply_document('TelegramBot.log')
    except Exception as e:
        await message.reply(str(e))

@Client.on_message(filters.command('delete') & filters.user(ADMINS))
async def delete(bot, message):
    """Delete file from database"""
    reply = message.reply_to_message
    if reply and reply.media:
        msg = await message.reply("Processing...⏳", quote=True)
    else:
        await message.reply('Reply to file with /delete which you want to delete', quote=True)
        return

    for file_type in ("document", "video", "audio"):
        media = getattr(reply, file_type, None)
        if media is not None:
            break
    else:
        await msg.edit('This is not supported file format')
        return
    
    file_id, file_ref = unpack_new_file_id(media.file_id)

    result = await Media.collection.delete_one({
        '_id': file_id,
    })
    if result.deleted_count:
        await msg.edit('File is successfully deleted from database')
    else:
        file_name = re.sub(r"(_|\-|\.|\+)", " ", str(media.file_name))
        result = await Media.collection.delete_many({
            'file_name': file_name,
            'file_size': media.file_size,
            'mime_type': media.mime_type
            })
        if result.deleted_count:
            await msg.edit('File is successfully deleted from database')
        else:
            # files indexed before https://github.com/imoviesmagic/lazyPrincess/commit/f3d2a1bcb155faf44178e5d7a685a1b533e714bf#diff-86b613edf1748372103e94cacff3b578b36b698ef9c16817bb98fe9ef22fb669R39 
            # have original file name.
            result = await Media.collection.delete_many({
                'file_name': media.file_name,
                'file_size': media.file_size,
                'mime_type': media.mime_type
            })
            if result.deleted_count:
                await msg.edit('File is successfully deleted from database')
            else:
                await msg.edit('File not found in database')

@Client.on_message(filters.command('deleteall') & filters.user(ADMINS))
async def delete_all_index(bot, message):
    await message.reply_text(
        'This will delete all indexed files.\nDo you want to continue??',
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        text="YES", callback_data="autofilter_delete"
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="CANCEL", callback_data="close_data"
                    )
                ],
            ]
        ),
        quote=True,
    )

@Client.on_callback_query(filters.regex(r'^autofilter_delete'))
async def delete_all_index_confirm(bot, message):
    await Media.collection.drop()
    await message.answer('♥️ Thank You LazyDeveloper ♥️')
    await message.message.edit('Succesfully Deleted All The Indexed Files.')

@Client.on_message(filters.command('settings'))
async def settings(client, message):
    userid = message.from_user.id if message.from_user else None
    if not userid:
        return await message.reply(f"You are anonymous admin. Use /connect {message.chat.id} in PM")
    chat_type = message.chat.type

    if chat_type == enums.ChatType.PRIVATE:
        grpid = await active_connection(str(userid))
        if grpid is not None:
            grp_id = grpid
            try:
                chat = await client.get_chat(grpid)
                title = chat.title
            except:
                await message.reply_text("Make sure I'm present in your group!!", quote=True)
                return
        else:
            await message.reply_text("I'm not connected to any groups!", quote=True)
            return

    elif chat_type in [enums.ChatType.GROUP, enums.ChatType.SUPERGROUP]:
        grp_id = message.chat.id
        title = message.chat.title

    else:
        return

    st = await client.get_chat_member(grp_id, userid)
    if (
            st.status != enums.ChatMemberStatus.ADMINISTRATOR
            and st.status != enums.ChatMemberStatus.OWNER
            and str(userid) not in ADMINS
    ):
        return

    settings = await get_settings(grp_id)
    
    if 'url_mode' not in settings.keys():
        await save_group_settings(grp_id, 'url_mode', False)
    else:
        pass
    if settings is not None:
        buttons = [
            [
                InlineKeyboardButton('URL Mode',
                                     callback_data=f'setgs#url_mode#{settings["url_mode"]}#{str(grp_id)}'),
                InlineKeyboardButton('✅ Yes' if settings["url_mode"] else '❌ No',
                                         callback_data=f'setgs#url_mode#{settings["url_mode"]}#{str(grp_id)}')
            ],[
                InlineKeyboardButton(
                    'Filter Button',
                    callback_data=f'setgs#button#{settings["button"]}#{grp_id}',
                ),
                InlineKeyboardButton(
                    'Single' if settings["button"] else 'Double',
                    callback_data=f'setgs#button#{settings["button"]}#{grp_id}',
                ),
            ],
            [
                InlineKeyboardButton(
                    'Bot PM',
                    callback_data=f'setgs#botpm#{settings["botpm"]}#{grp_id}',
                ),
                InlineKeyboardButton(
                    '✅ Yes' if settings["botpm"] else '❌ No',
                    callback_data=f'setgs#botpm#{settings["botpm"]}#{grp_id}',
                ),
            ],
            [
                InlineKeyboardButton(
                    'File Secure',
                    callback_data=f'setgs#file_secure#{settings["file_secure"]}#{grp_id}',
                ),
                InlineKeyboardButton(
                    '✅ Yes' if settings["file_secure"] else '❌ No',
                    callback_data=f'setgs#file_secure#{settings["file_secure"]}#{grp_id}',
                ),
            ],
            [
                InlineKeyboardButton(
                    'IMDB',
                    callback_data=f'setgs#imdb#{settings["imdb"]}#{grp_id}',
                ),
                InlineKeyboardButton(
                    '✅ Yes' if settings["imdb"] else '❌ No',
                    callback_data=f'setgs#imdb#{settings["imdb"]}#{grp_id}',
                ),
            ],
            [
                InlineKeyboardButton(
                    'Spell Check',
                    callback_data=f'setgs#spell_check#{settings["spell_check"]}#{grp_id}',
                ),
                InlineKeyboardButton(
                    '✅ Yes' if settings["spell_check"] else '❌ No',
                    callback_data=f'setgs#spell_check#{settings["spell_check"]}#{grp_id}',
                ),
            ],
            [
                InlineKeyboardButton(
                    'Welcome',
                    callback_data=f'setgs#welcome#{settings["welcome"]}#{grp_id}',
                ),
                InlineKeyboardButton(
                    '✅ Yes' if settings["welcome"] else '❌ No',
                    callback_data=f'setgs#welcome#{settings["welcome"]}#{grp_id}',
                ),
            ],
        ]

        reply_markup = InlineKeyboardMarkup(buttons)

        await message.reply_text(
            text=f"<b>Change Your Settings for {title} As Your Wish ⚙</b>",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
            parse_mode=enums.ParseMode.HTML,
            reply_to_message_id=message.id
        )

@Client.on_message(filters.command('set_template'))
async def save_template(client, message):
    sts = await message.reply("Checking template")
    userid = message.from_user.id if message.from_user else None
    if not userid:
        return await message.reply(f"You are anonymous admin. Use /connect {message.chat.id} in PM")
    chat_type = message.chat.type

    if chat_type == enums.ChatType.PRIVATE:
        grpid = await active_connection(str(userid))
        if grpid is not None:
            grp_id = grpid
            try:
                chat = await client.get_chat(grpid)
                title = chat.title
            except:
                await message.reply_text("Make sure I'm present in your group!!", quote=True)
                return
        else:
            await message.reply_text("I'm not connected to any groups!", quote=True)
            return

    elif chat_type in [enums.ChatType.GROUP, enums.ChatType.SUPERGROUP]:
        grp_id = message.chat.id
        title = message.chat.title

    else:
        return

    st = await client.get_chat_member(grp_id, userid)
    if (
            st.status != enums.ChatMemberStatus.ADMINISTRATOR
            and st.status != enums.ChatMemberStatus.OWNER
            and str(userid) not in ADMINS
    ):
        return

    if len(message.command) < 2:
        return await sts.edit("No Input!!")
    template = message.text.split(" ", 1)[1]
    await save_group_settings(grp_id, 'template', template)
    await sts.edit(f"Successfully changed template for {title} to\n\n{template}")

@Client.on_message(filters.command("add_prime") & filters.user(ADMINS))
async def add_prime_status(client, message):
    try:
        if len(message.command) == 4:
            time_zone = datetime.datetime.now(pytz.timezone("Asia/Kolkata"))
            current_time = time_zone.strftime("%d-%m-%Y\n⏱️ Joining time : %I:%M:%S %p") 
            user_id = int(message.command[1])  # Convert the user_id to integer
            user = await client.get_users(user_id)
            time = message.command[2]+" "+message.command[3]
            seconds = await get_seconds(time)
            if seconds > 0:
                expiry_time = datetime.datetime.now() + datetime.timedelta(seconds=seconds)
                user_data = {"id": user_id, "expiry_time": expiry_time}  # Using "id" instead of "user_id"  
                await db.update_user(user_data)  # Use the update_user method to update or insert user data
                data = await db.get_user(user_id)
                expiry = data.get("expiry_time")   
                expiry_str_in_ist = expiry.astimezone(pytz.timezone("Asia/Kolkata")).strftime("%d-%m-%Y\n⏱️ ᴇxᴘɪʀʏ ᴛɪᴍᴇ : %I:%M:%S %p")         
                await message.reply_text(f"{user.mention} Added to Prime list ✅\n\n👤 Name : {user.mention}\n⚡ ID : <code>{user_id}</code>\n⏰ Limit : <code>{time}</code>\n\n⏳ Joining Date : {current_time}\n\n⌛️ Exp Date : {expiry_str_in_ist}", disable_web_page_preview=True)
                await client.send_message(
                    chat_id=user_id,
                    text=f"👋 ʜᴇʏ {user.mention},\nThank you for purchasing prime membership.\n\n⏰ LIMIT : <code>{time}</code>\n⏳ Joining Date : {current_time}\n\n⌛️ Exp Date : {expiry_str_in_ist}", disable_web_page_preview=True              
                )
                await client.send_message(PRIME_MEMBERS_LOGS, text=f"#New Prime member \n\n👤 Name : {user.mention}\n⚡ ID : <code>{user_id}</code>\n⏰ LIMIT : <code>{time}</code>\n\n⏳ Joining Date : {current_time}\n\n⌛️ Exp Date : {expiry_str_in_ist}", disable_web_page_preview=True)

            else:
                await message.reply_text("Invalid time format. Please use '1 day for days', '1 hour for hours', or '1 min for minutes', or '1 month for months' or '1 year for year'")
        else:
            await message.reply_text("Usage : /add_prime user_id time (e.g., '1 day for days', '1 hour for hours', or '1 min for minutes', or '1 month for months' or '1 year for year')")
    except Exception as e:
        print(e)
        
@Client.on_message(filters.command("remove_prime") & filters.user(ADMINS))
async def remove_prime(client, message):
    if len(message.command) == 2:
        user_id = int(message.command[1])  # Convert the user_id to integer
        user = await client.get_users(user_id)
        if await db.remove_prime_status(user_id):
            await message.reply_text("User removed  successfully! ✔")
            await client.send_message(
                chat_id=user_id,
                text=f"<b>ʜᴇʏ {user.mention},\n\nʏᴏᴜʀ ᴘʀɪᴍᴇ ᴀᴄᴄᴇss ʜᴀs ʙᴇᴇɴ ʀᴇᴍᴏᴠᴇᴅ.\nᴛʜᴀɴᴋ ʏᴏᴜ ꜰᴏʀ ᴜsɪɴɢ ᴏᴜʀ sᴇʀᴠɪᴄᴇ 😊\nᴄʟɪᴄᴋ ᴏɴ /plan ᴛᴏ ᴄʜᴇᴄᴋ ᴏᴜᴛ ᴏᴛʜᴇʀ ᴘʟᴀɴꜱ.</b>"
            )
        else:
            await message.reply_text("ᴜɴᴀʙʟᴇ ᴛᴏ ʀᴇᴍᴏᴠᴇ ᴜꜱᴇʀ !\nᴀʀᴇ ʏᴏᴜ ꜱᴜʀᴇ, ɪᴛ ᴡᴀꜱ ᴀ ᴘʀɪᴍᴇ ᴜꜱᴇʀ ɪᴅ ?")
    else:
        await message.reply_text("ᴜꜱᴀɢᴇ : /remove_prime user_id") 

@Client.on_message(filters.command("get_prime") & filters.user(ADMINS))
async def get_prime_status(client, message):
    if len(message.command) == 2:
        user_id = int(message.command[1])
        user = await client.get_users(user_id)
        data = await db.get_user(user_id)  # Convert the user_id to integer
        if data and data.get("expiry_time"):
            #expiry_time = datetime.datetime.now() + datetime.timedelta(seconds=data)
            expiry = data.get("expiry_time") 
            expiry_ist = expiry.astimezone(pytz.timezone("Asia/Kolkata"))
            expiry_str_in_ist = expiry.astimezone(pytz.timezone("Asia/Kolkata")).strftime("%d-%m-%Y\n⏱️ ᴇxᴘɪʀʏ ᴛɪᴍᴇ : %I:%M:%S %p")            
            # Calculate time difference
            current_time = datetime.datetime.now(pytz.timezone("Asia/Kolkata"))
            time_left = expiry_ist - current_time
            
            # Calculate days, hours, and minutes
            days = time_left.days
            hours, remainder = divmod(time_left.seconds, 3600)
            minutes, seconds = divmod(remainder, 60)
            
            # Format time left as a string
            time_left_str = f"{days} days, {hours} hours, {minutes} minutes"
            await message.reply_text(f"⚜️ ᴘʀɪᴍᴇ ᴜꜱᴇʀ ᴅᴀᴛᴀ :\n\n👤 ᴜꜱᴇʀ : {user.mention}\n⚡ ᴜꜱᴇʀ ɪᴅ : <code>{user_id}</code>\n⏰ ᴛɪᴍᴇ ʟᴇꜰᴛ : {time_left_str}\n⌛️ ᴇxᴘɪʀʏ ᴅᴀᴛᴇ : {expiry_str_in_ist}")
        else:
            await message.reply_text("ɴᴏ ᴀɴʏ ᴘʀɪᴍᴇ ᴅᴀᴛᴀ ᴡᴀꜱ ꜰᴏᴜɴᴅ ɪɴ ᴅᴀᴛᴀʙᴀꜱᴇ !")
    else:
        await message.reply_text("ᴜꜱᴀɢᴇ : /get_prime user_id")

@Client.on_message(filters.command("prime_users") & filters.user(ADMINS))
async def prime_user(client, message):
    aa = await message.reply_text("<i>Please wait...</i>")
    new = f"⚜️ ᴘʀɪᴍᴇ ᴜꜱᴇʀꜱ ʟɪꜱᴛ :\n\n"
    user_count = 1

    try:
        users = await db.get_all_users()
        logging.debug(f"Fetched {len(users)} users")
    except Exception as e:
        logging.error(f"Error fetching users: {e}")
        await aa.edit_text("Failed to fetch users.")
        return

    async for user in users:
        try:
            data = await db.get_user(user['id'])
            logging.debug(f"Fetched data for user {user['id']}: {data}")
            
            if data and data.get("expiry_time"):
                expiry = data.get("expiry_time")
                expiry_ist = expiry.astimezone(pytz.timezone("Asia/Kolkata"))
                expiry_str_in_ist = expiry.astimezone(pytz.timezone("Asia/Kolkata")).strftime("%d-%m-%Y\n⏱️ ᴇxᴘɪʀʏ ᴛɪᴍᴇ : %I:%M:%S %p")
                current_time = datetime.datetime.now(pytz.timezone("Asia/Kolkata"))
                time_left = expiry_ist - current_time
                days = time_left.days
                hours, remainder = divmod(time_left.seconds, 3600)
                minutes, seconds = divmod(remainder, 60)
                time_left_str = f"{days} days, {hours} hours, {minutes} minutes"
                
                new += f"{user_count}. {(await client.get_users(user['id'])).mention}\n👤 ᴜꜱᴇʀ ɪᴅ : {user['id']}\n⏳ ᴇxᴘɪʀʏ ᴅᴀᴛᴇ : {expiry_str_in_ist}\n⏰ ᴛɪᴍᴇ ʟᴇꜰᴛ : {time_left_str}\n"
                user_count += 1
        except Exception as e:
            logging.error(f"Error processing user {user['id']}: {e}")
            continue

    try:
        await aa.edit_text(new)
    except MessageTooLong:
        with open('usersplan.txt', 'w+') as outfile:
            outfile.write(new)
        await message.reply_document('usersplan.txt', caption="Paid Users:")
    except Exception as e:
        logging.error(f"Error editing message: {e}")
        await aa.edit_text("Failed to send the user list.")

# Legacy /myplan & /plan removed here — handled cleanly by plugins/admin_plugin.py -> util/premium_service.py

@Client.on_message(filters.command("shortlink"))
async def shortlink(bot, message):
    userid = message.from_user.id if message.from_user else None
    if not userid:
        return await message.reply(f"ʏᴏᴜ'ʀᴇ ᴀɴᴏɴʏᴍᴏᴜꜱ ᴀᴅᴍɪɴ, ᴛᴜʀɴ ᴏꜰꜰ ᴀɴᴏɴʏᴍᴏᴜꜱ ᴀᴅᴍɪɴ ᴀɴᴅ ᴛʀʏ ᴛʜɪꜱ ᴀɢᴀɪɴ ᴄᴏᴍᴍᴀɴᴅ.")
    chat_type = message.chat.type
    if chat_type == enums.ChatType.PRIVATE:
        return await message.reply_text(f"<b>ʜᴇʏ {message.from_user.mention}, ᴛʜɪꜱ ᴄᴏᴍᴍᴀɴᴅ ᴏɴʟʏ ᴡᴏʀᴋꜱ ɪɴ ɢʀᴏᴜᴘꜱ !")
    elif chat_type in [enums.ChatType.GROUP, enums.ChatType.SUPERGROUP]:
        grpid = message.chat.id
        title = message.chat.title
    else:
        return
    data = message.text
    userid = message.from_user.id
    user = await bot.get_chat_member(grpid, userid)
    if user.status != enums.ChatMemberStatus.ADMINISTRATOR and user.status != enums.ChatMemberStatus.OWNER and str(userid) not in ADMINS:
        return await message.reply_text("<b>ʏᴏᴜ ᴅᴏɴ'ᴛ ʜᴀᴠᴇ ᴀᴄᴄᴇꜱꜱ ᴛᴏ ᴛʜɪꜱ ᴄᴏᴍᴍᴀɴᴅ !\nᴛʜɪꜱ ᴄᴏᴍᴍᴀɴᴅ ᴏɴʟʏ ᴡᴏʀᴋꜱ ꜰᴏʀ ɢʀᴏᴜᴘ ᴀᴅᴍɪɴꜱ.</b>")
    else:
        pass
    try:
        command, shortlink_url, api = data.split(" ")
    except:
        return await message.reply_text("<b>ᴄᴏᴍᴍᴀɴᴅ ɪɴᴄᴏᴍᴘʟᴇᴛᴇ !\nɢɪᴠᴇ ᴍᴇ ᴄᴏᴍᴍᴀɴᴅ ᴀʟᴏɴɢ ᴡɪᴛʜ ꜱʜᴏʀᴛɴᴇʀ ᴡᴇʙꜱɪᴛᴇ ᴀɴᴅ ᴀᴘɪ.\n\nꜰᴏʀᴍᴀᴛ : <code>/shortlink krishnalink.com c8dacdff6e91a8e4b4f093fdb4d8ae31bc273c1a</code>")
    reply = await message.reply_text("<b>ᴘʟᴇᴀꜱᴇ ᴡᴀɪᴛ...</b>")
    shortlink_url = re.sub(r"https?://?", "", shortlink_url)
    shortlink_url = re.sub(r"[:/]", "", shortlink_url)
    await save_group_settings(grpid, 'shortlink', shortlink_url)
    await save_group_settings(grpid, 'shortlink_api', api)
    await save_group_settings(grpid, 'url_mode', True)
    await reply.edit_text(f"<b>✅ ꜱᴜᴄᴄᴇꜱꜱꜰᴜʟʟʏ ᴀᴅᴅᴇᴅ ꜱʜᴏʀᴛʟɪɴᴋ ꜰᴏʀ <code>{title}</code>.\n\nꜱʜᴏʀᴛʟɪɴᴋ ᴡᴇʙꜱɪᴛᴇ : <code>{shortlink_url}</code>\nꜱʜᴏʀᴛʟɪɴᴋ ᴀᴘɪ : <code>{api}</code></b>")

@Client.on_message(filters.command("setshortlinkoff") & filters.user(ADMINS))
async def offshortlink(bot, message):
    chat_type = message.chat.type
    if chat_type == enums.ChatType.PRIVATE:
        return await message.reply_text("ᴛʜɪꜱ ᴄᴏᴍᴍᴀɴᴅ ᴡᴏʀᴋꜱ ᴏɴʟʏ ɪɴ ɢʀᴏᴜᴘꜱ !")
    elif chat_type in [enums.ChatType.GROUP, enums.ChatType.SUPERGROUP]:
        grpid = message.chat.id
        title = message.chat.title
    else:
        return
    await save_group_settings(grpid, 'url_mode', False)
    ENABLE_SHORTLINK = False
    return await message.reply_text("ꜱʜᴏʀᴛʟɪɴᴋ ꜱᴜᴄᴄᴇꜱꜱꜰᴜʟʟʏ ᴅɪꜱᴀʙʟᴇᴅ.")
    
@Client.on_message(filters.command("setshortlinkon") & filters.user(ADMINS))
async def onshortlink(bot, message):
    chat_type = message.chat.type
    if chat_type == enums.ChatType.PRIVATE:
        return await message.reply_text("ᴛʜɪꜱ ᴄᴏᴍᴍᴀɴᴅ ᴡᴏʀᴋꜱ ᴏɴʟʏ ɪɴ ɢʀᴏᴜᴘꜱ !")
    elif chat_type in [enums.ChatType.GROUP, enums.ChatType.SUPERGROUP]:
        grpid = message.chat.id
        title = message.chat.title
    else:
        return
    await save_group_settings(grpid, 'url_mode', True)
    ENABLE_SHORTLINK = True
    return await message.reply_text("ꜱʜᴏʀᴛʟɪɴᴋ ꜱᴜᴄᴄᴇꜱꜱꜰᴜʟʟʏ ᴇɴᴀʙʟᴇᴅ.")

@Client.on_message(filters.command("shortlink_info"))
async def ginfo(bot, message):
    chat_type = message.chat.type
    if chat_type == enums.ChatType.PRIVATE:
        return await message.reply_text(f"<b>{message.from_user.mention},\n\nᴜꜱᴇ ᴛʜɪꜱ ᴄᴏᴍᴍᴀɴᴅ ɪɴ ʏᴏᴜʀ ɢʀᴏᴜᴘ.</b>")
    elif chat_type in [enums.ChatType.GROUP, enums.ChatType.SUPERGROUP]:
        grpid = message.chat.id
        title = message.chat.title
    else:
        return
    chat_id=message.chat.id
    userid = message.from_user.id
    user = await bot.get_chat_member(grpid, userid)
 
    if user.status != enums.ChatMemberStatus.ADMINISTRATOR and user.status != enums.ChatMemberStatus.OWNER and str(userid) not in ADMINS:
        return await message.reply_text("<b>ᴏɴʟʏ ɢʀᴏᴜᴘ ᴏᴡɴᴇʀ ᴏʀ ᴀᴅᴍɪɴ ᴄᴀɴ ᴜꜱᴇ ᴛʜɪꜱ ᴄᴏᴍᴍᴀɴᴅ !</b>")
    else:
        settings = await get_settings(chat_id) #fetching settings for group
        if 'shortlink' in settings.keys() and 'tutorial' in settings.keys():
            su = settings['shortlink']
            sa = settings['shortlink_api']
            st = settings['tutorial']
            return await message.reply_text(f"<b><u>ᴄᴜʀʀᴇɴᴛ  ꜱᴛᴀᴛᴜꜱ<u> 📊\n\nᴡᴇʙꜱɪᴛᴇ : <code>{su}</code>\n\nᴀᴘɪ : <code>{sa}</code>\n\nᴛᴜᴛᴏʀɪᴀʟ : {st}</b>", disable_web_page_preview=True)
        elif 'shortlink' in settings.keys() and 'tutorial' not in settings.keys():
            su = settings['shortlink']
            sa = settings['shortlink_api']
            return await message.reply_text(f"<b><u>ᴄᴜʀʀᴇɴᴛ  ꜱᴛᴀᴛᴜꜱ<u> 📊\n\nᴡᴇʙꜱɪᴛᴇ : <code>{su}</code>\n\nᴀᴘɪ : <code>{sa}</code>\n\nᴜꜱᴇ /set_tutorial ᴄᴏᴍᴍᴀɴᴅ ᴛᴏ ꜱᴇᴛ ʏᴏᴜʀ ᴛᴜᴛᴏʀɪᴀʟ.")
        elif 'shortlink' not in settings.keys() and 'tutorial' in settings.keys():
            st = settings['tutorial']
            return await message.reply_text(f"<b>ᴛᴜᴛᴏʀɪᴀʟ : <code>{st}</code>\n\nᴜꜱᴇ  /shortlink  ᴄᴏᴍᴍᴀɴᴅ  ᴛᴏ  ᴄᴏɴɴᴇᴄᴛ  ʏᴏᴜʀ  ꜱʜᴏʀᴛɴᴇʀ</b>")
        else:
            return await message.reply_text("ꜱʜᴏʀᴛɴᴇʀ ᴀɴᴅ ᴛᴜᴛᴏʀɪᴀʟ ᴀʀᴇ ɴᴏᴛ ᴄᴏɴɴᴇᴄᴛᴇᴅ.\n\nᴄʜᴇᴄᴋ /set_tutorial  ᴀɴᴅ  /shortlink  ᴄᴏᴍᴍᴀɴᴅ.")


@Client.on_message(filters.command("set_tutorial"))
async def settutorial(bot, message):
    userid = message.from_user.id if message.from_user else None
    if not userid:
        return await message.reply(f"I did'nt recognise you as an admin. Try again ")
    chat_type = message.chat.type
    if chat_type == enums.ChatType.PRIVATE:
        return await message.reply_text("This command works only in group")
    elif chat_type in [enums.ChatType.GROUP, enums.ChatType.SUPERGROUP]:
        grpid = message.chat.id
        title = message.chat.title
    else:
        return
    userid = message.from_user.id
    user = await bot.get_chat_member(grpid, userid)
    if user.status != enums.ChatMemberStatus.ADMINISTRATOR and user.status != enums.ChatMemberStatus.OWNER and str(userid) not in ADMINS:
        return
    else:
        pass
    if len(message.command) == 1:
        return await message.reply("<b>ɢɪᴠᴇ ᴍᴇ ᴀ ᴛᴜᴛᴏʀɪᴀʟ ʟɪɴᴋ ᴀʟᴏɴɢ ᴡɪᴛʜ ᴛʜɪꜱ ᴄᴏᴍᴍᴀɴᴅ.\n\nᴜꜱᴀɢᴇ : /set_tutorial <code>https://t.me/LazyTutorialLink/23</code></b>")
    elif len(message.command) == 2:
        reply = await message.reply_text("<b>ᴘʟᴇᴀꜱᴇ ᴡᴀɪᴛ...</b>")
        tutorial = message.command[1]
        await save_group_settings(grpid, 'tutorial', tutorial)
        await save_group_settings(grpid, 'is_tutorial', True)
        await reply.edit_text(f"<b>Tutorial added successfully ✔\n\nʏᴏᴜʀ ɢʀᴏᴜᴘ : {title}\n\nʏᴏᴜʀ ᴛᴜᴛᴏʀɪᴀʟ : <code>{tutorial}</code></b>")
    else:
        return await message.reply("<b>ʏᴏᴜ ᴇɴᴛᴇʀᴇᴅ ɪɴᴄᴏʀʀᴇᴄᴛ ꜰᴏʀᴍᴀᴛ !\nᴄᴏʀʀᴇᴄᴛ ꜰᴏʀᴍᴀᴛ : /set_tutorial <code>https://t.me/LazyTutorialLink/23</code></b>")

@Client.on_message(filters.command("remove_tutorial"))
async def removetutorial(bot, message):
    userid = message.from_user.id if message.from_user else None
    if not userid:
        return await message.reply(f"I did'nt recognise you as an admin. Please Try Again")
    chat_type = message.chat.type
    if chat_type == enums.ChatType.PRIVATE:
        return await message.reply_text("This command only works in group !")
    elif chat_type in [enums.ChatType.GROUP, enums.ChatType.SUPERGROUP]:
        grpid = message.chat.id
        title = message.chat.title
    else:
        return
    userid = message.from_user.id
    user = await bot.get_chat_member(grpid, userid)
    if user.status != enums.ChatMemberStatus.ADMINISTRATOR and user.status != enums.ChatMemberStatus.OWNER and str(userid) not in ADMINS:
        return
    else:
        pass
    reply = await message.reply_text("<b>ᴘʟᴇᴀꜱᴇ ᴡᴀɪᴛ...</b>")
    await save_group_settings(grpid, 'is_tutorial', False)
    await reply.edit_text(f"<b>Tutorial link removed ✔</b>")


@Client.on_message(filters.command(["new", "releases", "today", "daily"]) & filters.incoming)
async def new_releases_secondary(bot, message):
    from utils import temp
    primary_username = (
        getattr(temp, "PRIMARY_BOT_USERNAME", None)
        or os.getenv("PRIMARY_BOT_USERNAME", "")
    ).strip().lstrip("@")
    if not primary_username:
        return
    btn = [[InlineKeyboardButton("🎬 Browse Releases on Primary Bot", url=f"https://t.me/{primary_username}?start=new")]]
    await message.reply_text(
        "⚡️ **Browse Hot OTT & Theatrical Releases:**\n\n"
        "New release cards, TMDB posters & trailer exploration are powered by our **Primary AutoFilter Bot**!\n\n"
        "👇 Click below to open releases with filters & trailer previews:",
        reply_markup=InlineKeyboardMarkup(btn),
    )


@Client.on_message(filters.command(["check_auth", "auth_status"]) & filters.user(ADMINS))
async def check_auth_status(bot, message):
    from utils import get_auth_targets
    await runtime_config.load_runtime_config()
    targets = get_auth_targets()
    if not targets:
        return await message.reply_text("⚠️ No Secondary Force-Sub channels active.")

    adm_chk = runtime_config.get_force_sub_check_admins(FORCE_SUB_CHECK_ADMINS)
    report = ["🔍 **Force-Sub Authentication Status:**\n"]
    report.append(f"👤 **Testing Account ID:** `{message.from_user.id}` (@{message.from_user.username or 'None'})")
    report.append(f"👑 **Admin Bypass Active:** `{'Yes (Admins skip force-sub)' if not adm_chk else 'No (Enforced on Admins too)'}`\n")

    for t in targets:
        ref = t.get("ref")
        url = t.get("url")
        report.append(f"📢 **Channel Target:** `{ref}`")
        report.append(f"🔗 **Invite URL:** {url or 'Not set'}")

        # Check bot admin status in target channel
        chat_title = "Unknown"
        bot_is_admin = False
        try:
            chat = await bot.get_chat(ref)
            chat_title = chat.title or "Unknown"
            bot_member = await bot.get_chat_member(ref, "me")
            bot_is_admin = bot_member.status in (enums.ChatMemberStatus.ADMINISTRATOR, enums.ChatMemberStatus.OWNER)
            report.append(f"• **Channel Title:** `{chat_title}`")
            report.append(f"• **Bot Admin Rights:** `{'✅ Admin' if bot_is_admin else '❌ Not Admin (Please promote Bot to Admin!)'}`")
        except Exception as exc:
            report.append(f"• **Bot Admin Check:** `❌ {exc}`")

        # Check user membership
        try:
            user_member = await bot.get_chat_member(ref, message.from_user.id)
            report.append(f"• **Your Channel Status:** `{user_member.status.name}`")
        except Exception as exc:
            report.append(f"• **Your Channel Status:** `❌ {exc}`")

        # Check DB/memory join request
        chat_id = ref if isinstance(ref, int) else None
        if chat_id:
            from utils import has_secondary_join_req
            has_mem_req = has_secondary_join_req(message.from_user.id, chat_id)
            has_db_req = await db.find_join_req(message.from_user.id, chat_id)
            report.append(
                f"• **Pending Join Request:** `{'✅ Active (RAM/DB)' if (has_mem_req or has_db_req) else '❌ Not recorded'}`"
            )

        report.append("")

    report.append("💡 *Tip: Test with a non-admin Telegram account that has left the channel to verify the prompt!*")
    await message.reply_text("\n".join(report))
