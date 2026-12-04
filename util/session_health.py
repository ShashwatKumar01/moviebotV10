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
    """Return True if client has an active session and running worker/watchdog tasks."""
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
    u_task = getattr(client, "updates_watchdog_task", None)
    if u_task is not None and u_task.done():
        return False
    dispatcher = getattr(client, "dispatcher", None)
    worker_tasks = getattr(dispatcher, "handler_worker_tasks", None) if dispatcher else None
    if isinstance(worker_tasks, list) and worker_tasks and all(t.done() for t in worker_tasks):
        return False
    return True


async def _ensure_updates_pipeline(client: Client, label: str = "bot") -> None:
    """Ensure dispatcher workers, updates subscription (GetState), and updates_watchdog are live."""
    try:
        await asyncio.wait_for(client.invoke(raw.functions.updates.GetState()), timeout=10)
    except Exception as exc:
        logger.warning("[%s] updates.GetState failed during recovery: %s", label, exc)

    if callable(getattr(client, "recover_gaps", None)):
        try:
            await asyncio.wait_for(client.recover_gaps(), timeout=10)
        except Exception:
            pass

    u_task = getattr(client, "updates_watchdog_task", None)
    if (u_task is None or u_task.done()) and callable(getattr(client, "updates_watchdog", None)):
        try:
            ev = getattr(client, "updates_watchdog_event", None)
            if ev is not None:
                ev.clear()
            loop = getattr(client, "loop", None) or asyncio.get_running_loop()
            client.updates_watchdog_task = loop.create_task(client.updates_watchdog())
            logger.info("[%s] Restarted updates_watchdog_task.", label)
        except Exception as exc:
            logger.warning("[%s] Failed to restart updates_watchdog_task: %s", label, exc)


async def recover_client_session(client: Client, label: str = "bot") -> bool:
    """Force-reset a broken/dead Pyrogram Session while preserving manual handlers."""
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
                await _ensure_updates_pipeline(client, label=label)
                logger.info("[%s] Pyrogram session recovered successfully!", label)
                return True
            except Exception as exc:
                logger.warning("[%s] Direct session.start() failed (%s); restarting client...", label, exc)

        # Full client stop/start fallback — MUST set clear_handlers=False so manual handlers
        # (like PrimaryBot register_autofilter) are NEVER wiped by dispatcher.stop().
        try:
            await asyncio.wait_for(client.stop(clear_handlers=False), timeout=10)
        except Exception:
            pass
        dispatcher = getattr(client, "dispatcher", None)
        if dispatcher is not None:
            if isinstance(getattr(dispatcher, "handler_worker_tasks", None), list):
                dispatcher.handler_worker_tasks.clear()
            if isinstance(getattr(dispatcher, "locks_list", None), list):
                dispatcher.locks_list.clear()
        try:
            await asyncio.wait_for(client.start(), timeout=25)
            await asyncio.wait_for(
                client.invoke(raw.functions.Ping(ping_id=0)),
                timeout=10,
            )
            logger.info("[%s] Full client restart succeeded (handlers preserved)!", label)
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
