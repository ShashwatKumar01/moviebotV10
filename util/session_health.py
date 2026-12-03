"""Session health check and auto-recovery for Pyrogram 2.0.x clients.

Fixes Pyrogram 2.0.106 getting permanently stuck on `OSError: [Errno 32] Broken pipe`
when a long-lived container loses its TCP socket or Session.restart() deadlocks.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Callable, Iterable

from pyrogram import Client, raw

logger = logging.getLogger(__name__)

_RECOVER_LOCKS: dict[int, asyncio.Lock] = {}


def _get_recover_lock(client: Client) -> asyncio.Lock:
    key = id(client)
    lock = _RECOVER_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _RECOVER_LOCKS[key] = lock
    return lock


def is_session_healthy(client: Client | None) -> bool:
    """Return True if client has an active session with running worker tasks."""
    if client is None or not getattr(client, "is_connected", False):
        return False
    sess = getattr(client, "session", None)
    if sess is None or getattr(sess, "connection", None) is None:
        return False
    ping_task = getattr(sess, "ping_task", None)
    recv_task = getattr(sess, "recv_task", None)
    if ping_task is not None and ping_task.done():
        return False
    if recv_task is not None and recv_task.done():
        return False
    return True


async def recover_client_session(client: Client, label: str = "bot") -> bool:
    """Force-reset a broken/dead Pyrogram Session and verify with Ping."""
    if client is None:
        return False

    async with _get_recover_lock(client):
        sess = getattr(client, "session", None)
        logger.warning("[%s] Recovering Pyrogram session after disconnect/Broken pipe...", label)

        if sess is not None:
            for task_attr in ("ping_task", "recv_task"):
                task = getattr(sess, task_attr, None)
                if task is not None and not task.done():
                    task.cancel()
                    try:
                        await asyncio.wait_for(task, timeout=2)
                    except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                        pass

            conn = getattr(sess, "connection", None)
            if conn is not None:
                try:
                    await asyncio.wait_for(conn.close(), timeout=4)
                except Exception:
                    pass

            if hasattr(sess, "is_started") and isinstance(sess.is_started, asyncio.Event):
                sess.is_started.clear()

            try:
                from pyrogram.session.session import SessionState
                sess._state = SessionState.STOPPED
            except Exception:
                pass

            try:
                await asyncio.wait_for(sess.start(), timeout=20)
                await asyncio.wait_for(
                    client.invoke(raw.functions.Ping(ping_id=0)),
                    timeout=10,
                )
                logger.info("[%s] Pyrogram session recovered successfully!", label)
                return True
            except Exception as exc:
                logger.warning("[%s] Direct session.start() failed (%s); restarting client...", label, exc)

        # Full client stop/start fallback
        try:
            await asyncio.wait_for(client.stop(), timeout=10)
        except Exception:
            pass
        try:
            await asyncio.wait_for(client.start(), timeout=25)
            await asyncio.wait_for(
                client.invoke(raw.functions.Ping(ping_id=0)),
                timeout=10,
            )
            logger.info("[%s] Full client restart succeeded!", label)
            return True
        except Exception as exc:
            logger.error("[%s] Client restart failed: %s", label, exc)
            return False


async def session_watchdog_loop(
    get_clients_fn: Callable[[], Iterable[tuple[str, Client | None]]],
    interval_seconds: int = 45,
) -> None:
    """Periodically ping active Pyrogram clients and recover any broken socket."""
    while True:
        await asyncio.sleep(interval_seconds)
        for label, client in get_clients_fn():
            if client is None:
                continue
            try:
                if not is_session_healthy(client):
                    await recover_client_session(client, label=label)
                    continue
                await asyncio.wait_for(
                    client.invoke(raw.functions.Ping(ping_id=0)),
                    timeout=15,
                )
            except (OSError, ConnectionError, TimeoutError, asyncio.TimeoutError) as exc:
                logger.warning("[%s] Watchdog ping failed (%s); triggering recovery", label, exc)
                await recover_client_session(client, label=label)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("[%s] Watchdog unexpected error: %s", label, exc)
