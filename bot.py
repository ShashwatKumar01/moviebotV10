import logging
import logging.config
# Credit @LazyDeveloper.
# Please Don't remove credit.
# Born to make history @LazyDeveloper !
# Thank you LazyDeveloper for helping us in this Journey
# 🥰  Thank you for giving me credit @LazyDeveloperr  🥰
# for any error please contact me -> telegram@LazyDeveloperr or insta @LazyDeveloperr 
# rip paid developers 🤣 - >> No need to buy paid source code while @LazyDeveloperr is here 😍😍
# Get logging configurations
logging.config.fileConfig('logging.conf')
logging.getLogger().setLevel(logging.INFO)
logging.getLogger("pyrogram").setLevel(logging.ERROR)
logging.getLogger("imdbpy").setLevel(logging.ERROR)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logging.getLogger("aiohttp").setLevel(logging.ERROR)
logging.getLogger("aiohttp.web").setLevel(logging.ERROR)
logging.getLogger("pyrogram").setLevel(logging.WARNING)

import os
from pyrogram import Client, __version__
from pyrogram.raw.all import layer
from database.ia_filterdb import Media
from database.users_chats_db import db
from info import *
from utils import temp
from typing import Union, Optional, AsyncGenerator
from pyrogram import types
from aiohttp import web
from plugins import web_server

import asyncio
from pyrogram import idle
from lazybot import LazyPrincessBot

from util.keepalive import ping_server
from util.session_health import session_watchdog_loop
from lazybot.clients import initialize_clients
from autofilter_bot.config import load_primary_config
from autofilter_bot.runner import start_primary_bot, stop_primary_bot


PORT = "8080"


async def Lazy_start():
    print('\n')
    print(' Initalizing Telegram Bot ')
    if not os.path.isdir(DOWNLOAD_LOCATION):
        os.makedirs(DOWNLOAD_LOCATION)
    await LazyPrincessBot.start()
    bot_info = await LazyPrincessBot.get_me()
    LazyPrincessBot.username = bot_info.username
    await initialize_clients()
    if ON_HEROKU or (URL and "0.0.0.0" not in URL):
        asyncio.create_task(ping_server())
    b_users, b_chats , lz_verified = await db.get_banned()
    temp.BANNED_USERS = b_users
    temp.BANNED_CHATS = b_chats
    temp.LAZY_VERIFIED_CHATS = lz_verified
    await Media.ensure_indexes()
    try:
        from util import runtime_config
        runtime_config.set_runtime_db(db.db)
        await runtime_config.load_runtime_config(force=True)
    except Exception as exc:
        logging.warning("Error loading runtime config: %s", exc)
    try:
        await db.req.delete_many({"created_at": {"$exists": False}})
        logging.info("Purged un-timestamped legacy join requests.")
    except Exception as exc:
        logging.warning("Error cleaning stale join requests: %s", exc)

    # One-time migration: fold any legacy CHANNELS env ids into the mongo
    # registry, then load the live set from mongo. From here on, new
    # channels are added at runtime via /addchannel - see channels_admin.py.
    for legacy_id in CHANNELS:
        if isinstance(legacy_id, int) and legacy_id and not await db.is_channel_registered(legacy_id):
            await db.add_channel(legacy_id, title=None, added_by=None)
    temp.CHANNELS = set(await db.get_all_channel_ids())
    logging.info(f"Live-indexing {len(temp.CHANNELS)} library channel(s): {temp.CHANNELS}")
    me = await LazyPrincessBot.get_me()
    temp.ME = me.id
    temp.U_NAME = me.username
    temp.B_NAME = me.first_name
    LazyPrincessBot.username = '@' + me.username
    app = web.AppRunner(await web_server())
    await app.setup()
    bind_address = "0.0.0.0" if ON_HEROKU else BIND_ADRESS
    await web.TCPSite(app, bind_address, PORT).start()
    logging.info(f"{me.first_name} with for Pyrogram v{__version__} (Layer {layer}) started on {me.username}.")
    logging.info(LOG_STR)
    primary_app = None
    primary_scheduler = None
    try:
        primary_config = load_primary_config(file_bot_username=me.username)
        if primary_config:
            primary_app, primary_scheduler, _ = await start_primary_bot(primary_config, file_bot_username=me.username)
            if primary_app:
                temp.PRIMARY_APP = primary_app
                p_me = getattr(primary_app, "me", None) or await primary_app.get_me()
                primary_app.me = p_me
                temp.PRIMARY_BOT_USERNAME = p_me.username
                logging.info(f"Registered Primary Bot username via get_me(): @{temp.PRIMARY_BOT_USERNAME}")
    except Exception as exc:
        logging.error("Failed to start Primary AutoFilter Bot: %s", exc, exc_info=True)

    try:
        from util import premium_service, stream_helper
        stream_helper.schedule_background_task(
            premium_service.sync_recent_pending_razorpay_payments(LazyPrincessBot, bot_role="secondary")
        )
        if primary_app:
            stream_helper.schedule_background_task(
                premium_service.sync_recent_pending_razorpay_payments(primary_app, bot_role="primary")
            )
    except Exception as exc:
        logging.debug("Pending payment startup sync note: %s", exc)

    watchdog_task = asyncio.create_task(
        session_watchdog_loop(
            lambda: [
                ("SecondaryBot", LazyPrincessBot),
                ("PrimaryBot", getattr(temp, "PRIMARY_APP", None) or primary_app),
            ],
            interval_seconds=45,
        )
    )

    try:
        await idle()
    finally:
        watchdog_task.cancel()
        try:
            await watchdog_task
        except asyncio.CancelledError:
            pass
        await stop_primary_bot(primary_app, primary_scheduler)
        try:
            await LazyPrincessBot.stop()
        except Exception:
            pass

if __name__ == '__main__':
    try:
        loop = asyncio.get_event_loop()
        loop.run_until_complete(Lazy_start())
        logging.info('-----------------------🧐 Service running in Lazy Mode 😴-----------------------')
    except KeyboardInterrupt:
        logging.info('-----------------------😜 Service Stopped Sweetheart 😝-----------------------')
