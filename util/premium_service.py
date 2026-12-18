"""Unified VIP Premium Subscription & Multi-Gateway Payment Service for iMovies Magic.

Ported cleanly from CourseSellBot for Pyrogram + Motor MongoDB across both bots:
- Razorpay Auto UPI QR (clean Pillow QR crop + 10s background auto-poller + 15m expiry)
- Razorpay Hosted Payment Link
- Telegram Stars (XTR) native invoice checkout
- PayPal REST v2 Checkout (USD)
- Crypto (USDT BEP-20 / TON) & Direct Manual UPI with Screenshot / UTR Proof Review
- Customizable Plans (INR / Stars / USD / Days / ON-OFF) managed live in /admin
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt_mod
import html as _html
import io
import json
import logging
import os
import time
import uuid
from typing import Any

import aiohttp
from pyrogram import Client, filters
from pyrogram import types as pyrogram_types
from pyrogram.enums import ParseMode
from pyrogram.errors import RPCError
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

LabeledPrice = getattr(pyrogram_types, "LabeledPrice", None)

from util import ad_gate, runtime_config, stream_helper

logger = logging.getLogger(__name__)

_PAYMENTS_COLLECTION = "premium_payments"
_PAYMENT_SESSION_TTL = 15 * 60
_IST_TZ = dt_mod.timezone(dt_mod.timedelta(hours=5, minutes=30))

_MEM_PAYMENTS: dict[str, dict[str, Any]] = {}
_PENDING_PROOF_INPUTS: dict[tuple[str, int], dict[str, Any]] = {}
_PENDING_REJECT_REASON: dict[tuple[str, int], dict[str, Any]] = {}
_IN_FLIGHT_VERIFICATIONS: set[str] = set()
_USER_LOCKS: dict[int, asyncio.Lock] = {}
_PAYPAL_TOKEN_CACHE: dict[str, Any] = {"token": "", "expires_at": 0.0}


def _get_user_lock(user_id: int) -> asyncio.Lock:
    uid = int(user_id)
    lock = _USER_LOCKS.get(uid)
    if lock is None:
        lock = asyncio.Lock()
        _USER_LOCKS[uid] = lock
    return lock


def _resolve_admin_ids(extra_admins: Any = None) -> set[int]:
    try:
        from util.admin_panel import _resolve_admin_ids as _panel_admins
        return _panel_admins(extra_admins)
    except Exception:
        out: set[int] = set()
        if extra_admins:
            for item in extra_admins:
                try:
                    out.add(int(item))
                except (TypeError, ValueError):
                    pass
        return out


def _env_str(key: str, default: str = "") -> str:
    return (os.getenv(key) or default).strip()


def _env_bool(key: str, default: bool = True) -> bool:
    raw = os.getenv(key)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on", "y", "enable")


def is_gateway_configured(gateway_key: str) -> bool:
    """Return True if gateway is enabled in /admin AND required credentials/details exist."""
    methods = runtime_config.get_pay_methods()
    if not methods.get(gateway_key, True):
        return False
    if gateway_key in ("razorpay_qr", "razorpay_link"):
        return bool(_env_str("RAZORPAY_KEY_ID") and _env_str("RAZORPAY_KEY_SECRET"))
    if gateway_key == "paypal":
        return bool(_env_str("PAYPAL_CLIENT_ID") and _env_str("PAYPAL_CLIENT_SECRET"))
    if gateway_key == "crypto":
        return bool(
            runtime_config.get_payment_contact("crypto_usdt_bep20")
            or runtime_config.get_payment_contact("crypto_ton_address")
        )
    if gateway_key == "manual_upi":
        return bool(runtime_config.get_payment_contact("manual_upi_id"))
    if gateway_key == "stars":
        return bool(LabeledPrice is not None and hasattr(Client, "send_invoice"))
    return False


# =========================
# Payment DB Repository Helpers
# =========================

async def _create_payment_record(
    *,
    pay_ref: str,
    user_id: int,
    plan_id: str,
    plan_label: str,
    days: int,
    amount: float,
    currency: str,
    gateway: str,
    bot_role: str,
    order_id: str = "",
    username: str = "",
    full_name: str = "",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = time.time()
    doc: dict[str, Any] = {
        "_id": pay_ref,
        "pay_ref": pay_ref,
        "user_id": int(user_id),
        "username": username or "",
        "full_name": full_name or "",
        "plan_id": plan_id,
        "plan_label": plan_label,
        "days": int(days),
        "amount": float(amount),
        "currency": currency,
        "gateway": gateway,
        "bot_role": bot_role,
        "order_id": order_id,
        "payment_id": "",
        "status": "pending",
        "metadata": dict(metadata or {}),
        "created_at": now,
        "updated_at": now,
    }
    _MEM_PAYMENTS[pay_ref] = dict(doc)
    db = runtime_config.get_runtime_db()
    if db is not None:
        try:
            await db[_PAYMENTS_COLLECTION].insert_one(doc)
        except Exception as exc:
            logger.warning("Failed to insert payment record %s: %s", pay_ref, exc)
    return doc


async def get_payment_by_ref(pay_ref: str) -> dict[str, Any] | None:
    db = runtime_config.get_runtime_db()
    if db is not None:
        try:
            doc = await db[_PAYMENTS_COLLECTION].find_one({"pay_ref": pay_ref})
            if doc:
                _MEM_PAYMENTS[pay_ref] = doc
                return doc
        except Exception as exc:
            logger.debug("Payment fetch error (%s): %s", pay_ref, exc)
    return _MEM_PAYMENTS.get(pay_ref)


async def _update_payment_metadata(pay_ref: str, meta_updates: dict[str, Any]) -> None:
    rec = _MEM_PAYMENTS.get(pay_ref)
    if rec is not None:
        rec.setdefault("metadata", {}).update(meta_updates)
        rec["updated_at"] = time.time()
    db = runtime_config.get_runtime_db()
    if db is not None and meta_updates:
        try:
            await db[_PAYMENTS_COLLECTION].update_one(
                {"pay_ref": pay_ref},
                {
                    "$set": {
                        **{f"metadata.{k}": v for k, v in meta_updates.items()},
                        "updated_at": time.time(),
                    }
                },
            )
        except Exception as exc:
            logger.debug("Failed to update payment metadata %s: %s", pay_ref, exc)


async def is_payment_id_already_fulfilled(payment_id: str, exclude_pay_ref: str = "") -> bool:
    if not payment_id:
        return False
    for ref, doc in _MEM_PAYMENTS.items():
        if ref != exclude_pay_ref and doc.get("payment_id") == payment_id and doc.get("status") == "paid":
            return True
    db = runtime_config.get_runtime_db()
    if db is not None:
        try:
            existing = await db[_PAYMENTS_COLLECTION].find_one({
                "payment_id": payment_id,
                "status": "paid",
                "pay_ref": {"$ne": exclude_pay_ref},
            })
            return bool(existing)
        except Exception:
            pass
    return False


async def claim_payment_session(
    *,
    pay_ref: str,
    payment_id: str,
    gateway: str,
    metadata_update: dict[str, Any] | None = None,
) -> bool:
    """Atomically transition pending payment -> paid so concurrent pollers/clicks never double-grant."""
    now = time.time()
    db = runtime_config.get_runtime_db()
    if db is not None:
        try:
            set_fields: dict[str, Any] = {
                "status": "paid",
                "payment_id": payment_id,
                "gateway": gateway,
                "paid_at": now,
                "updated_at": now,
            }
            if metadata_update:
                for k, v in metadata_update.items():
                    set_fields[f"metadata.{k}"] = v
            res = await db[_PAYMENTS_COLLECTION].update_one(
                {"pay_ref": pay_ref, "status": "pending"},
                {"$set": set_fields},
            )
            if res.modified_count == 0:
                return False
            rec = _MEM_PAYMENTS.get(pay_ref)
            if rec is not None:
                rec.update({"status": "paid", "payment_id": payment_id, "gateway": gateway, "paid_at": now})
                if metadata_update:
                    rec.setdefault("metadata", {}).update(metadata_update)
            return True
        except Exception as exc:
            logger.warning("claim_payment_session DB error (%s): %s", pay_ref, exc)

    rec = _MEM_PAYMENTS.get(pay_ref)
    if not rec or rec.get("status") != "pending":
        return False
    rec.update({"status": "paid", "payment_id": payment_id, "gateway": gateway, "paid_at": now, "updated_at": now})
    if metadata_update:
        rec.setdefault("metadata", {}).update(metadata_update)
    return True


async def _mark_payment_status(pay_ref: str, new_status: str, reason: str = "") -> None:
    now = time.time()
    rec = _MEM_PAYMENTS.get(pay_ref)
    if rec is not None and rec.get("status") == "pending":
        rec.update({"status": new_status, "updated_at": now})
        if reason:
            rec.setdefault("metadata", {})["status_reason"] = reason
    db = runtime_config.get_runtime_db()
    if db is not None:
        try:
            updates: dict[str, Any] = {"status": new_status, "updated_at": now}
            if reason:
                updates["metadata.reject_reason" if new_status == "rejected" else "metadata.status_reason"] = reason
            await db[_PAYMENTS_COLLECTION].update_one(
                {"pay_ref": pay_ref, "status": "pending"},
                {"$set": updates},
            )
        except Exception:
            pass


async def _mark_payment_rejected(pay_ref: str, reason: str = "") -> None:
    await _mark_payment_status(pay_ref, "rejected", reason=reason)


# =========================
# Premium Activation (Users Collection)
# =========================

async def get_user_expiry(user_id: int) -> dt_mod.datetime | None:
    uid = int(user_id)
    try:
        from database.users_chats_db import db as legacy_db
        if legacy_db is not None and getattr(legacy_db, "users", None) is not None:
            doc = await legacy_db.get_user(uid)
            if doc and isinstance(doc.get("expiry_time"), dt_mod.datetime):
                return doc["expiry_time"]
    except Exception:
        pass
    db = runtime_config.get_runtime_db()
    if db is not None:
        try:
            doc = await db["users"].find_one({"id": uid})
            if doc and isinstance(doc.get("expiry_time"), dt_mod.datetime):
                return doc["expiry_time"]
        except Exception:
            pass
    return None


async def grant_vip_days(
    user_id: int,
    days: int,
    *,
    plan_label: str = "VIP",
    pay_ref: str = "",
) -> dt_mod.datetime:
    """Grant or extend VIP membership using naive datetime (matching users_chats_db.has_prime_status)."""
    uid = int(user_id)
    now_naive = dt_mod.datetime.now()
    current_exp = await get_user_expiry(uid)
    base_dt = current_exp if (current_exp and current_exp > now_naive) else now_naive
    new_exp = base_dt + dt_mod.timedelta(days=max(1, int(days or 30)))

    payload = {
        "id": uid,
        "expiry_time": new_exp,
        "premium_plan": plan_label,
        "last_pay_ref": pay_ref,
    }
    try:
        from database.users_chats_db import db as legacy_db
        if legacy_db is not None and getattr(legacy_db, "users", None) is not None:
            await legacy_db.update_user(payload)
    except Exception:
        pass

    db = runtime_config.get_runtime_db()
    if db is not None:
        try:
            await db["users"].update_one({"id": uid}, {"$set": payload}, upsert=True)
        except Exception as exc:
            logger.warning("Failed to update users expiry_time for %s: %s", uid, exc)
    return new_exp


async def activate_premium_subscription(
    client: Client | None,
    *,
    user_id: int,
    plan_label: str,
    days: int,
    amount: float,
    currency: str,
    gateway: str,
    pay_ref: str,
    username: str = "",
    full_name: str = "",
) -> dt_mod.datetime:
    new_exp = await grant_vip_days(user_id, days, plan_label=plan_label, pay_ref=pay_ref)
    try:
        exp_ist = new_exp.astimezone(_IST_TZ) if new_exp.tzinfo else new_exp.replace(tzinfo=dt_mod.timezone.utc).astimezone(_IST_TZ)
        exp_str = exp_ist.strftime("%d %b %Y, %I:%M %p IST")
    except Exception:
        exp_str = new_exp.strftime("%d %b %Y, %H:%M")

    if client is not None:
        try:
            await client.send_message(
                chat_id=int(user_id),
                text=(
                    "👑 <b>PREMIUM VIP ACTIVATED!</b>\n\n"
                    f"📦 <b>Plan:</b> {_html.escape(plan_label)} ({int(days)} Days)\n"
                    f"💳 <b>Method:</b> {_html.escape(gateway)}\n"
                    f"💰 <b>Paid:</b> <code>{amount} {_html.escape(currency)}</code>\n"
                    f"⌛ <b>Valid Till:</b> <code>{exp_str}</code>\n\n"
                    "🎉 <b>Enjoy 100% Zero Ads:</b>\n"
                    "• No Verification &amp; No Ad Gates\n"
                    "• No Force-Sub Channel Prompts\n"
                    "• Instant Direct Device Download &amp; Uninterrupted 4K Mini App\n\n"
                    "<i>Search any movie again or tap Direct Download to experience VIP speed!</i>"
                ),
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except Exception as exc:
            logger.debug("Could not send VIP confirmation DM to %s: %s", user_id, exc)

        log_targets: set[int | str] = set()
        try:
            from info import PRIME_MEMBERS_LOGS, LOG_CHANNEL
            if PRIME_MEMBERS_LOGS:
                log_targets.add(int(PRIME_MEMBERS_LOGS))
            elif LOG_CHANNEL:
                log_targets.add(int(LOG_CHANNEL))
        except Exception:
            pass
        if not log_targets:
            for aid in list(_resolve_admin_ids())[:1]:
                log_targets.add(aid)

        u_lbl = _html.escape(full_name or username or str(user_id))
        if username:
            u_lbl += f" (@{_html.escape(username.lstrip('@'))})"
        for target in log_targets:
            try:
                await client.send_message(
                    chat_id=target,
                    text=(
                        "💰 <b>#NewPremiumVIP</b>\n\n"
                        f"👤 <b>User:</b> {u_lbl} (<code>{user_id}</code>)\n"
                        f"📦 <b>Plan:</b> {_html.escape(plan_label)} ({days}d)\n"
                        f"💳 <b>Gateway:</b> {_html.escape(gateway)}\n"
                        f"💵 <b>Amount:</b> <code>{amount} {currency}</code>\n"
                        f"🔑 <b>Ref:</b> <code>{pay_ref}</code>\n"
                        f"⌛ <b>Expires:</b> <code>{exp_str}</code>"
                    ),
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
            except Exception:
                pass
    return new_exp


# =========================
# Gateway API Calls (Razorpay & PayPal & QR Crop)
# =========================

def _aiohttp_session(timeout_seconds: float = 20.0) -> aiohttp.ClientSession:
    """Create a resilient aiohttp session (uses ThreadedResolver so Windows & Linux both work)."""
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    try:
        connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())
        return aiohttp.ClientSession(connector=connector, timeout=timeout)
    except Exception:
        return aiohttp.ClientSession(timeout=timeout)


def _razorpay_headers() -> dict[str, str]:
    kid = _env_str("RAZORPAY_KEY_ID")
    sec = _env_str("RAZORPAY_KEY_SECRET")
    if not kid or not sec:
        raise RuntimeError("RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET not configured.")
    tok = base64.b64encode(f"{kid}:{sec}".encode()).decode()
    return {"Authorization": f"Basic {tok}", "Content-Type": "application/json"}


async def _rzp_create_upi_qr(user_id: int, amount_inr: float, pay_ref: str, plan_label: str) -> dict[str, Any]:
    close_at = int(time.time() + _PAYMENT_SESSION_TTL)
    payload: dict[str, Any] = {
        "type": "upi_qr",
        "usage": "single_use",
        "fixed_amount": True,
        "payment_amount": int(round(float(amount_inr) * 100)),
        "close_by": close_at,
        "description": f"VIP #{pay_ref[:8]} ({plan_label[:24]})",
        "notes": {"user_id": str(user_id), "pay_ref": pay_ref, "plan": plan_label},
    }
    headers = _razorpay_headers()
    async with _aiohttp_session(20.0) as sess:
        async with sess.post("https://api.razorpay.com/v1/payments/qr_codes", headers=headers, json=payload) as resp:
            body = await resp.text()
            if resp.status < 400:
                return json.loads(body)
            if "close_by" in body.lower():
                payload.pop("close_by", None)
                async with sess.post("https://api.razorpay.com/v1/payments/qr_codes", headers=headers, json=payload) as retry:
                    r_body = await retry.text()
                    if retry.status < 400:
                        return json.loads(r_body)
                    raise RuntimeError(f"Razorpay QR error: {retry.status} {r_body[:250]}")
            raise RuntimeError(f"Razorpay QR error: {resp.status} {body[:250]}")


async def _rzp_create_payment_link(user_id: int, amount_inr: float, pay_ref: str, plan_label: str) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "amount": int(round(float(amount_inr) * 100)),
        "currency": "INR",
        "accept_partial": False,
        "description": f"iMovies VIP - {plan_label}",
        "reference_id": f"mv_{user_id}_{pay_ref[:10]}",
        "expire_by": int(time.time() + _PAYMENT_SESSION_TTL),
        "notify": {"sms": False, "email": False},
        "reminder_enable": False,
        "notes": {"user_id": str(user_id), "pay_ref": pay_ref, "plan": plan_label},
    }
    headers = _razorpay_headers()
    async with _aiohttp_session(20.0) as sess:
        async with sess.post("https://api.razorpay.com/v1/payment_links", headers=headers, json=payload) as resp:
            body = await resp.text()
            if resp.status < 400:
                return json.loads(body)
            if "expire_by" in body.lower():
                payload.pop("expire_by", None)
                async with sess.post("https://api.razorpay.com/v1/payment_links", headers=headers, json=payload) as retry:
                    r_body = await retry.text()
                    if retry.status < 400:
                        return json.loads(r_body)
                    raise RuntimeError(f"Razorpay Link error: {retry.status} {r_body[:250]}")
            raise RuntimeError(f"Razorpay Link error: {resp.status} {body[:250]}")


async def _rzp_get_qr(qr_id: str) -> dict[str, Any]:
    async with _aiohttp_session(15.0) as sess:
        async with sess.get(f"https://api.razorpay.com/v1/payments/qr_codes/{qr_id}", headers=_razorpay_headers()) as resp:
            body = await resp.text()
            if resp.status >= 400:
                raise RuntimeError(f"Razorpay QR check error: {resp.status}")
            return json.loads(body)


async def _rzp_get_payment_link(link_id: str) -> dict[str, Any]:
    async with _aiohttp_session(15.0) as sess:
        async with sess.get(f"https://api.razorpay.com/v1/payment_links/{link_id}", headers=_razorpay_headers()) as resp:
            body = await resp.text()
            if resp.status >= 400:
                raise RuntimeError(f"Razorpay Link check error: {resp.status}")
            return json.loads(body)


def _crop_clean_qr(raw_bytes: bytes) -> bytes:
    """Crop square UPI QR from Razorpay poster using Pillow (from CourseSellBot)."""
    from PIL import Image

    im = Image.open(io.BytesIO(raw_bytes))
    w, h = im.size
    gray = im.convert("L")
    px = gray.load()
    min_x, max_x, min_y, max_y = w, 0, h, 0
    for y in range(int(h * 0.20), int(h * 0.70), 2):
        for x in range(int(w * 0.08), int(w * 0.92), 2):
            if px[x, y] < 50:
                min_x, max_x = min(min_x, x), max(max_x, x)
                min_y, max_y = min(min_y, y), max(max_y, y)
    if min_x < max_x and min_y < max_y:
        side = max(max_x - min_x, max_y - min_y)
        cx, cy = (min_x + max_x) // 2, (min_y + max_y) // 2
        pad = 28
        box = (max(0, cx - side // 2 - pad), max(0, cy - side // 2 - pad), min(w, cx + side // 2 + pad), min(h, cy + side // 2 + pad))
    else:
        box = (int(w * 0.08), int(h * 0.22), int(w * 0.92), int(h * 0.68))
    buf = io.BytesIO()
    im.crop(box).save(buf, format="PNG")
    return buf.getvalue()


async def _download_clean_qr(image_url: str) -> io.BytesIO:
    async with _aiohttp_session(20.0) as sess:
        async with sess.get(image_url, headers={"User-Agent": "iMoviesMagic/1.0"}) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"QR download failed: {resp.status}")
            raw_bytes = await resp.read()
    cropped = raw_bytes
    if _env_bool("RAZORPAY_CLEAN_QR_ONLY", True):
        try:
            cropped = _crop_clean_qr(raw_bytes)
        except Exception as exc:
            logger.debug("Clean QR crop skipped: %s", exc)
            cropped = raw_bytes
    bio = io.BytesIO(cropped)
    bio.name = "upi_qr.png"
    bio.seek(0)
    return bio


def _paypal_base_url() -> str:
    return "https://api-m.sandbox.paypal.com" if _env_str("PAYPAL_MODE", "live").lower() == "sandbox" else "https://api-m.paypal.com"


async def _paypal_access_token() -> str:
    now = time.time()
    if _PAYPAL_TOKEN_CACHE["token"] and _PAYPAL_TOKEN_CACHE["expires_at"] > now + 60:
        return str(_PAYPAL_TOKEN_CACHE["token"])
    cid = _env_str("PAYPAL_CLIENT_ID")
    sec = _env_str("PAYPAL_CLIENT_SECRET")
    if not cid or not sec:
        raise RuntimeError("PAYPAL_CLIENT_ID / PAYPAL_CLIENT_SECRET not configured.")
    auth = base64.b64encode(f"{cid}:{sec}".encode()).decode()
    async with _aiohttp_session(20.0) as sess:
        async with sess.post(
            f"{_paypal_base_url()}/v1/oauth2/token",
            headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"},
            data={"grant_type": "client_credentials"},
        ) as resp:
            body = await resp.text()
            if resp.status >= 400:
                raise RuntimeError(f"PayPal auth error: {resp.status}")
            data = json.loads(body)
            _PAYPAL_TOKEN_CACHE["token"] = data["access_token"]
            _PAYPAL_TOKEN_CACHE["expires_at"] = now + int(data.get("expires_in", 3600))
            return str(data["access_token"])


async def _paypal_create_order(user_id: int, amount_usd: float, pay_ref: str, plan_label: str) -> dict[str, Any]:
    tok = await _paypal_access_token()
    payload = {
        "intent": "CAPTURE",
        "purchase_units": [{
            "reference_id": pay_ref,
            "custom_id": f"{user_id}:{pay_ref}",
            "description": f"iMovies VIP - {plan_label[:40]}",
            "amount": {"currency_code": "USD", "value": f"{amount_usd:.2f}"},
        }],
        "application_context": {"brand_name": "iMovies VIP", "landing_page": "NO_PREFERENCE", "user_action": "PAY_NOW"},
    }
    async with _aiohttp_session(20.0) as sess:
        async with sess.post(
            f"{_paypal_base_url()}/v2/checkout/orders",
            headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
            json=payload,
        ) as resp:
            body = await resp.text()
            if resp.status >= 400:
                raise RuntimeError(f"PayPal order error: {resp.status} {body[:200]}")
            return json.loads(body)


async def _paypal_get_or_capture(order_id: str) -> tuple[bool, str]:
    tok = await _paypal_access_token()
    hdrs = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}
    async with _aiohttp_session(20.0) as sess:
        async with sess.get(f"{_paypal_base_url()}/v2/checkout/orders/{order_id}", headers=hdrs) as resp:
            info = json.loads(await resp.text()) if resp.status < 400 else {}
        status = (info.get("status") or "").upper()
        if status == "APPROVED":
            async with sess.post(f"{_paypal_base_url()}/v2/checkout/orders/{order_id}/capture", headers=hdrs, json={}) as cap:
                if cap.status < 400:
                    info = json.loads(await cap.text())
                    status = (info.get("status") or "").upper()
        if status in ("COMPLETED", "APPROVED"):
            pu = (info.get("purchase_units") or [{}])[0]
            caps = (pu.get("payments") or {}).get("captures") or []
            cap_id = caps[0].get("id", "") if caps else order_id
            return True, cap_id
    return False, ""


async def _delete_payment_post_now(client: Client | None, pay_ref: str) -> None:
    if client is None:
        return
    rec = await get_payment_by_ref(pay_ref)
    if not rec:
        return
    meta = rec.get("metadata") or {}
    cid, mid = meta.get("post_chat_id"), meta.get("post_message_id")
    if cid and mid:
        try:
            await client.delete_messages(int(cid), int(mid))
        except Exception:
            pass


def _schedule_payment_post_cleanup(client: Client, chat_id: int, message_id: int, pay_ref: str) -> None:
    async def _runner() -> None:
        await asyncio.sleep(_PAYMENT_SESSION_TTL)
        rec = await get_payment_by_ref(pay_ref)
        if not rec or rec.get("status") == "paid":
            return
        try:
            await client.delete_messages(int(chat_id), int(message_id))
        except Exception:
            pass
        try:
            await client.send_message(
                chat_id=int(chat_id),
                text="⌛ <b>Payment session expired (15 min).</b>\n\nTap /premium to generate a fresh payment.",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass

    stream_helper.schedule_background_task(_runner())


async def _verify_and_fulfill_razorpay(client: Client | None, pay_ref: str, *, ignore_expiry: bool = False) -> str:
    if pay_ref in _IN_FLIGHT_VERIFICATIONS:
        return "in_flight"
    _IN_FLIGHT_VERIFICATIONS.add(pay_ref)
    try:
        rec = await get_payment_by_ref(pay_ref)
        if not rec:
            return "not_found"
        uid = int(rec["user_id"])
        async with _get_user_lock(uid):
            rec = await get_payment_by_ref(pay_ref)
            if not rec:
                return "not_found"
            if rec.get("status") == "paid":
                await _delete_payment_post_now(client, pay_ref)
                return "already_paid"
            if rec.get("status") in ("cancelled", "rejected"):
                return "cancelled"
            meta = rec.get("metadata") or {}
            qr_id = meta.get("qr_code_id", "")
            link_id = meta.get("payment_link_id", "")
            is_paid = False
            payment_id = ""
            try:
                if qr_id:
                    qd = await _rzp_get_qr(qr_id)
                    rcvd = int(qd.get("payments_amount_received") or 0)
                    cnt = int(qd.get("payments_count_received") or qd.get("payments_count") or 0)
                    exp_paise = int(round(float(rec["amount"]) * 100))
                    if rcvd >= exp_paise or (cnt > 0 and rcvd > 0):
                        is_paid = True
                        pays = qd.get("payments") or []
                        if pays:
                            payment_id = pays[0].get("id", "")
                elif link_id:
                    ld = await _rzp_get_payment_link(link_id)
                    if (ld.get("status") or "").lower() == "paid":
                        is_paid = True
                        payment_id = ld.get("payment_id", "")
            except Exception as exc:
                logger.warning("Razorpay check error (%s): %s", pay_ref, exc)

            if not is_paid:
                exp_at = float(meta.get("expires_at") or 0)
                if not ignore_expiry and exp_at and time.time() > exp_at:
                    await _delete_payment_post_now(client, pay_ref)
                    return "expired"
                return "not_paid"

            if qr_id and not payment_id:
                payment_id = f"rzp_qr_{qr_id}"
            if payment_id and await is_payment_id_already_fulfilled(payment_id, exclude_pay_ref=pay_ref):
                await _delete_payment_post_now(client, pay_ref)
                return "duplicate"

            claimed = await claim_payment_session(
                pay_ref=pay_ref,
                payment_id=payment_id or f"rzp_{uuid.uuid4().hex[:8]}",
                gateway=rec.get("gateway", "razorpay_qr"),
            )
            await _delete_payment_post_now(client, pay_ref)
            if not claimed:
                return "already_paid"

            await activate_premium_subscription(
                client,
                user_id=uid,
                plan_label=rec.get("plan_label", "VIP"),
                days=int(rec.get("days", 30)),
                amount=rec["amount"],
                currency=rec.get("currency", "INR"),
                gateway="Razorpay UPI",
                pay_ref=pay_ref,
                username=rec.get("username", ""),
                full_name=rec.get("full_name", ""),
            )
            return "paid"
    finally:
        _IN_FLIGHT_VERIFICATIONS.discard(pay_ref)


async def _verify_and_fulfill_paypal(client: Client | None, pay_ref: str, *, ignore_expiry: bool = False) -> str:
    if pay_ref in _IN_FLIGHT_VERIFICATIONS:
        return "in_flight"
    _IN_FLIGHT_VERIFICATIONS.add(pay_ref)
    try:
        rec = await get_payment_by_ref(pay_ref)
        if not rec:
            return "not_found"
        uid = int(rec["user_id"])
        async with _get_user_lock(uid):
            rec = await get_payment_by_ref(pay_ref)
            if not rec:
                return "not_found"
            if rec.get("status") == "paid":
                await _delete_payment_post_now(client, pay_ref)
                return "already_paid"
            if rec.get("status") in ("cancelled", "rejected"):
                return "cancelled"
            if rec.get("status") in ("cancelled", "rejected"):
                return "cancelled"
            meta = rec.get("metadata") or {}
            oid = meta.get("paypal_order_id", "") or rec.get("order_id", "")
            ok = False
            cap_id = ""
            if oid:
                try:
                    ok, cap_id = await _paypal_get_or_capture(oid)
                except Exception as exc:
                    logger.warning("PayPal check error (%s): %s", pay_ref, exc)

            if not ok:
                exp_at = float(meta.get("expires_at") or 0)
                if not ignore_expiry and exp_at and time.time() > exp_at:
                    await _delete_payment_post_now(client, pay_ref)
                    return "expired"
                return "not_paid"

            if cap_id and await is_payment_id_already_fulfilled(cap_id, exclude_pay_ref=pay_ref):
                await _delete_payment_post_now(client, pay_ref)
                return "duplicate"

            claimed = await claim_payment_session(
                pay_ref=pay_ref,
                payment_id=cap_id or oid or f"pp_{uuid.uuid4().hex[:8]}",
                gateway="paypal",
            )
            await _delete_payment_post_now(client, pay_ref)
            if not claimed:
                return "already_paid"

            await activate_premium_subscription(
                client,
                user_id=uid,
                plan_label=rec.get("plan_label", "VIP"),
                days=int(rec.get("days", 30)),
                amount=rec["amount"],
                currency="USD",
                gateway="PayPal",
                pay_ref=pay_ref,
                username=rec.get("username", ""),
                full_name=rec.get("full_name", ""),
            )
            return "paid"
    finally:
        _IN_FLIGHT_VERIFICATIONS.discard(pay_ref)


def _start_razorpay_poller(client: Client, pay_ref: str) -> None:
    async def _poll() -> None:
        for _ in range(93):
            await asyncio.sleep(10)
            rec = await get_payment_by_ref(pay_ref)
            if not rec or rec.get("status") != "pending":
                return
            st = await _verify_and_fulfill_razorpay(client, pay_ref, ignore_expiry=True)
            if st in ("paid", "already_paid", "duplicate", "cancelled", "not_found"):
                return

    stream_helper.schedule_background_task(_poll())


def _start_paypal_poller(client: Client, pay_ref: str) -> None:
    async def _poll() -> None:
        for _ in range(75):
            await asyncio.sleep(12)
            rec = await get_payment_by_ref(pay_ref)
            if not rec or rec.get("status") != "pending":
                return
            st = await _verify_and_fulfill_paypal(client, pay_ref, ignore_expiry=True)
            if st in ("paid", "already_paid", "duplicate", "cancelled", "not_found"):
                return

    stream_helper.schedule_background_task(_poll())


async def sync_recent_pending_razorpay_payments(
    client: Client | None,
    days_back: int = 7,
    *,
    bot_role: str | None = None,
) -> int:
    """Recover pending Razorpay QR/Link and PayPal orders on bot restart."""
    db = runtime_config.get_runtime_db()
    if db is None:
        return 0
    cutoff = time.time() - (days_back * 86400)
    query_filter: dict[str, Any] = {
        "gateway": {"$in": ["razorpay_qr", "razorpay_link", "paypal"]},
        "status": "pending",
        "created_at": {"$gte": cutoff},
    }
    if bot_role:
        query_filter["bot_role"] = bot_role
    try:
        docs = await db[_PAYMENTS_COLLECTION].find(query_filter).to_list(length=100)
    except Exception:
        return 0
    fulfilled = 0
    for d in docs:
        ref = d.get("pay_ref")
        gw = d.get("gateway", "")
        if not ref:
            continue
        if gw == "paypal":
            res = await _verify_and_fulfill_paypal(client, ref, ignore_expiry=True)
        else:
            res = await _verify_and_fulfill_razorpay(client, ref, ignore_expiry=True)
        if res == "paid":
            fulfilled += 1
    return fulfilled


sync_recent_pending_payments = sync_recent_pending_razorpay_payments


# =========================
# UI Renderers (/premium & Checkout)
# =========================

def _build_premium_home_caption(user_name: str, user_id: int, expiry_dt: dt_mod.datetime | None) -> str:
    now_n = dt_mod.datetime.now()
    if expiry_dt and expiry_dt > now_n:
        rem = expiry_dt - now_n
        days_l = rem.days
        hrs_l = rem.seconds // 3600
        status_block = (
            f"👑 <b>Status:</b> <code>ACTIVE VIP</code>\n"
            f"⏰ <b>Remaining:</b> <code>{days_l} Days, {hrs_l} Hours</code>\n"
            "<i>Buying any plan below extends your existing validity!</i>\n"
        )
    else:
        status_block = "🆓 <b>Status:</b> <code>Free User (Ads Active)</code>\n"

    return (
        f"👋 <b>Hey {_html.escape(user_name)}!</b>\n\n"
        f"{status_block}\n"
        "💎 <b>Free vs 👑 Premium VIP Comparison:</b>\n"
        "• 🚫 <b>100% Zero Ads:</b> No banners, popups, or video ad breaks\n"
        "• ⚡ <b>No Verification / No Wait:</b> 12h verification &amp; 15s gates bypassed\n"
        "• 🔓 <b>No Force-Sub:</b> Direct access without joining channels\n"
        "• 🚀 <b>1-Click Direct Download:</b> Instant file save without ad redirect page\n"
        "• 🎞️ <b>Uninterrupted Mini App &amp; 4K Player:</b> Zero 5m/15m breaks\n\n"
        "👇 <b>Choose a VIP Plan below to unlock instantly:</b>"
    )


def _build_premium_plans_kb(plans: list[dict[str, Any]], *, show_buy: bool = True) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if show_buy and runtime_config.is_premium_sales_enabled():
        cur_row: list[InlineKeyboardButton] = []
        for p in plans:
            lbl = p.get("label", "VIP")
            inr = p.get("price_inr", 30)
            cur_row.append(InlineKeyboardButton(f"👑 {lbl} — ₹{inr}", callback_data=f"prem:plan:{p['plan_id']}"))
            if len(cur_row) >= 2:
                rows.append(cur_row)
                cur_row = []
        if cur_row:
            rows.append(cur_row)
    rows.append([
        InlineKeyboardButton("🔄 My VIP Status", callback_data="prem:home"),
        InlineKeyboardButton("🗑 Close", callback_data="prem:close"),
    ])
    return InlineKeyboardMarkup(rows)


def _build_checkout_action_kb(
    pay_ref: str,
    *,
    action_button: InlineKeyboardButton | None = None,
    support_username: str = "",
) -> InlineKeyboardMarkup:
    """Build standard checkout keyboard (optional Pay URL, I Have Paid, Support + Cancel)."""
    rows: list[list[InlineKeyboardButton]] = []
    if action_button is not None:
        rows.append([action_button])
    rows.append([InlineKeyboardButton("✅ I Have Paid", callback_data=f"prem:chk:{pay_ref}")])
    footer: list[InlineKeyboardButton] = []
    sup = (support_username or "").strip().lstrip("@")
    if sup:
        footer.append(InlineKeyboardButton("💬 24/7 Support", url=f"https://t.me/{sup}"))
    footer.append(InlineKeyboardButton("❌ Cancel", callback_data=f"prem:cancel:{pay_ref}"))
    rows.append(footer)
    return InlineKeyboardMarkup(rows)


def _build_gateway_kb(plan: dict[str, Any]) -> InlineKeyboardMarkup:
    pid = plan["plan_id"]
    rows: list[list[InlineKeyboardButton]] = []
    if is_gateway_configured("razorpay_qr"):
        rows.append([InlineKeyboardButton(f"📱 Instant UPI QR (Scan & Pay ₹{plan['price_inr']})", callback_data=f"prem:pay:razorpay_qr:{pid}")])
    if is_gateway_configured("razorpay_link"):
        rows.append([InlineKeyboardButton(f"💳 Cards / GPay / NetBanking Link (₹{plan['price_inr']})", callback_data=f"prem:pay:razorpay_link:{pid}")])
    row_intl: list[InlineKeyboardButton] = []
    if is_gateway_configured("stars"):
        row_intl.append(InlineKeyboardButton(f"⭐ Telegram Stars ({plan['stars']} ⭐)", callback_data=f"prem:pay:stars:{pid}"))
    if is_gateway_configured("paypal"):
        row_intl.append(InlineKeyboardButton(f"🅿️ PayPal (${plan['price_usd']})", callback_data=f"prem:pay:paypal:{pid}"))
    if row_intl:
        rows.append(row_intl)
    row_man: list[InlineKeyboardButton] = []
    if is_gateway_configured("crypto"):
        row_man.append(InlineKeyboardButton(f"🪙 Crypto (USDT / TON)", callback_data=f"prem:pay:crypto:{pid}"))
    if is_gateway_configured("manual_upi"):
        row_man.append(InlineKeyboardButton(f"⚡ Direct Manual UPI", callback_data=f"prem:pay:manual_upi:{pid}"))
    if row_man:
        rows.append(row_man)
    support = runtime_config.get_payment_contact("support_username", "")
    nav_row = [InlineKeyboardButton("🔙 Back to Plans", callback_data="prem:home")]
    if support:
        nav_row.append(InlineKeyboardButton("💬 Support", url=f"https://t.me/{support.lstrip('@')}"))
    rows.append(nav_row)
    return InlineKeyboardMarkup(rows)


async def open_premium_menu(client: Client, target: Message | CallbackQuery) -> None:
    await runtime_config.load_runtime_config()
    user = getattr(target, "from_user", None)
    if not user:
        return
    uid = int(user.id)
    expiry_dt = await get_user_expiry(uid)
    plans = runtime_config.get_premium_plans(enabled_only=True)
    sales_on = runtime_config.is_premium_sales_enabled() and bool(plans)

    caption = _build_premium_home_caption(user.first_name or "Friend", uid, expiry_dt)
    if not sales_on:
        caption += "\n\n⚠️ <i>Premium checkout is currently paused by Admin.</i>"
    kb = _build_premium_plans_kb(plans, show_buy=sales_on)

    is_cb = hasattr(target, "data") and hasattr(target, "message")
    msg = target.message if is_cb else target
    promo_img = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "premium_promo.jpg")

    if is_cb:
        try:
            await target.answer()
        except RPCError:
            pass
        if getattr(msg, "photo", None):
            try:
                await msg.edit_caption(caption=caption, reply_markup=kb, parse_mode=ParseMode.HTML)
                return
            except RPCError:
                pass
        else:
            try:
                await msg.edit_text(caption, reply_markup=kb, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
                return
            except RPCError:
                pass

    if os.path.exists(promo_img):
        try:
            await msg.reply_photo(photo=promo_img, caption=caption, reply_markup=kb, parse_mode=ParseMode.HTML)
            return
        except Exception as exc:
            logger.debug("Could not send premium_promo photo: %s", exc)
    await msg.reply_text(caption, reply_markup=kb, parse_mode=ParseMode.HTML, disable_web_page_preview=True)


async def handle_premium_callback(
    client: Client,
    query: CallbackQuery,
    *,
    bot_role: str = "secondary",
    extra_admins: Any = None,
) -> None:
    await runtime_config.load_runtime_config()
    user = getattr(query, "from_user", None)
    if not user:
        return
    uid = int(user.id)
    data = query.data or ""

    if data == "prem:noop":
        await query.answer()
        return

    if data == "prem:close":
        try:
            await query.message.delete()
        except RPCError:
            pass
        return

    if data == "prem:home":
        await open_premium_menu(client, query)
        return

    if data.startswith("prem:plan:"):
        pid = data.split(":", 2)[2].strip()
        plans = runtime_config.get_premium_plans(enabled_only=True)
        plan = next((p for p in plans if p["plan_id"] == pid), None)
        if not plan or not runtime_config.is_premium_sales_enabled():
            await query.answer("⚠️ This plan is currently unavailable.", show_alert=True)
            return
        kb = _build_gateway_kb(plan)
        if len(kb.inline_keyboard) <= 1:
            await query.answer("⚠️ No payment gateway configured yet. Contact Admin.", show_alert=True)
            return
        txt = (
            f"👑 <b>Selected Plan: {_html.escape(plan['label'])}</b>\n\n"
            f"⏳ <b>Duration:</b> {plan['days']} Days VIP\n"
            f"💰 <b>Price:</b> <code>₹{plan['price_inr']}</code> / <code>{plan['stars']} ⭐</code> / <code>${plan['price_usd']}</code>\n\n"
            "👇 <b>Select your preferred Payment Method:</b>"
        )
        await query.answer()
        msg = query.message
        try:
            if getattr(msg, "photo", None):
                await msg.edit_caption(caption=txt, reply_markup=kb, parse_mode=ParseMode.HTML)
            else:
                await msg.edit_text(txt, reply_markup=kb, parse_mode=ParseMode.HTML)
        except RPCError:
            await msg.reply_text(txt, reply_markup=kb, parse_mode=ParseMode.HTML)
        return

    if data.startswith("prem:pay:"):
        _, _, gw, pid = data.split(":", 3)
        plans = runtime_config.get_premium_plans(enabled_only=True)
        plan = next((p for p in plans if p["plan_id"] == pid), None)
        if not plan or not runtime_config.is_premium_sales_enabled():
            await query.answer("⚠️ Plan unavailable.", show_alert=True)
            return
        if not is_gateway_configured(gw):
            await query.answer("⚠️ Payment method unavailable or unconfigured.", show_alert=True)
            return

        pay_ref = uuid.uuid4().hex[:14]
        support = runtime_config.get_payment_contact("support_username", "")
        sup_line = f"\n💬 <b>Support:</b> @{support.lstrip('@')}" if support else ""

        if gw == "razorpay_qr":
            await query.answer("⏳ Generating UPI QR...")
            wait_m = await query.message.reply_text("⏳ <i>Creating Instant UPI QR code...</i>", parse_mode=ParseMode.HTML)
            try:
                qr = await _rzp_create_upi_qr(uid, float(plan["price_inr"]), pay_ref, plan["label"])
                qr_id = qr["id"]
                img_url = qr.get("image_url", "")
                if not img_url:
                    raise RuntimeError("Missing Razorpay QR image URL.")
                qr_bio = await _download_clean_qr(img_url)
                await _create_payment_record(
                    pay_ref=pay_ref, user_id=uid, plan_id=pid, plan_label=plan["label"], days=int(plan["days"]),
                    amount=plan["price_inr"], currency="INR", gateway="razorpay_qr", bot_role=bot_role,
                    order_id=qr_id, username=user.username or "", full_name=user.first_name or "",
                    metadata={"qr_code_id": qr_id, "expires_at": time.time() + _PAYMENT_SESSION_TTL},
                )
                kb = _build_checkout_action_kb(pay_ref, support_username=support)
                cap = (
                    f"👑 <b>iMovies VIP — {_html.escape(plan['label'])} ({int(plan['days'])} Days)</b>\n"
                    f"💰 <b>Amount:</b> <code>₹{plan['price_inr']}</code>\n"
                    f"🔑 <b>Ref:</b> <code>{pay_ref}</code>\n\n"
                    "<b>➡️ Pay using UPI QR (Scan &amp; Pay)</b>\n"
                    "1. Save / Screenshot this QR code.\n"
                    "2. Open GPay / PhonePe / Paytm / BHIM &amp; pay exact "
                    f"<b>₹{plan['price_inr']}</b>.\n"
                    "3. VIP activates <b>automatically in ~10s</b> (or tap <b>✅ I Have Paid</b>).\n\n"
                    f"⏳ <i>Auto-expires in 15 minutes.</i>{sup_line}"
                )
                post = await query.message.reply_photo(photo=qr_bio, caption=cap, reply_markup=kb, parse_mode=ParseMode.HTML)
                await _update_payment_metadata(pay_ref, {"post_chat_id": post.chat.id, "post_message_id": post.id})
                _schedule_payment_post_cleanup(client, post.chat.id, post.id, pay_ref)
                _start_razorpay_poller(client, pay_ref)
                await wait_m.delete()
            except Exception as exc:
                logger.warning("Razorpay QR failed: %s", exc)
                await wait_m.edit_text(f"❌ Could not generate UPI QR: <code>{_html.escape(str(exc))}</code>", parse_mode=ParseMode.HTML)
            return

        if gw == "razorpay_link":
            await query.answer("⏳ Creating payment link...")
            wait_m = await query.message.reply_text("⏳ <i>Creating checkout link...</i>", parse_mode=ParseMode.HTML)
            try:
                lnk = await _rzp_create_payment_link(uid, float(plan["price_inr"]), pay_ref, plan["label"])
                short_url = lnk.get("short_url", "")
                link_id = lnk.get("id", "")
                if not short_url:
                    raise RuntimeError("Missing Razorpay short_url.")
                await _create_payment_record(
                    pay_ref=pay_ref, user_id=uid, plan_id=pid, plan_label=plan["label"], days=int(plan["days"]),
                    amount=plan["price_inr"], currency="INR", gateway="razorpay_link", bot_role=bot_role,
                    order_id=link_id, username=user.username or "", full_name=user.first_name or "",
                    metadata={"payment_link_id": link_id, "expires_at": time.time() + _PAYMENT_SESSION_TTL},
                )
                kb = _build_checkout_action_kb(
                    pay_ref,
                    action_button=InlineKeyboardButton("🔐 Open Payment Link", url=short_url),
                    support_username=support,
                )
                post = await query.message.reply_text(
                    f"💳 <b>Pay via Cards / UPI / NetBanking</b>\n\n"
                    f"👑 <b>Plan:</b> {_html.escape(plan['label'])} (<code>₹{plan['price_inr']}</code>)\n"
                    f"🔑 <b>Ref:</b> <code>{pay_ref}</code>\n\n"
                    "Tap <b>🔐 Open Payment Link</b> to pay, then tap <b>✅ I Have Paid</b> (auto-checks every 10s)."
                    f"\n\n⏳ <i>Valid for 15 minutes.</i>{sup_line}",
                    reply_markup=kb,
                    parse_mode=ParseMode.HTML,
                )
                await _update_payment_metadata(pay_ref, {"post_chat_id": post.chat.id, "post_message_id": post.id})
                _schedule_payment_post_cleanup(client, post.chat.id, post.id, pay_ref)
                _start_razorpay_poller(client, pay_ref)
                await wait_m.delete()
            except Exception as exc:
                logger.warning("Razorpay Link failed: %s", exc)
                await wait_m.edit_text(f"❌ Could not create payment link: <code>{_html.escape(str(exc))}</code>", parse_mode=ParseMode.HTML)
            return

        if gw == "stars":
            if LabeledPrice is None or not hasattr(client, "send_invoice"):
                await query.answer("⚠️ Telegram Stars checkout is unavailable on this client build.", show_alert=True)
                return
            stars_amt = int(plan["stars"])
            await _create_payment_record(
                pay_ref=pay_ref, user_id=uid, plan_id=pid, plan_label=plan["label"], days=int(plan["days"]),
                amount=stars_amt, currency="XTR", gateway="stars", bot_role=bot_role,
                username=user.username or "", full_name=user.first_name or "",
            )
            await client.send_invoice(
                chat_id=uid,
                title=f"iMovies VIP — {plan['label']}",
                description=f"{plan['days']} Days Ad-Free VIP • Zero Verification • Direct Download",
                payload=pay_ref,
                currency="XTR",
                prices=[LabeledPrice(label=f"{plan['label']}", amount=stars_amt)],
                provider_token="",
            )
            await query.answer("⭐ Stars invoice sent!")
            return

        if gw == "paypal":
            await query.answer("⏳ Creating PayPal checkout...")
            wait_m = await query.message.reply_text("⏳ <i>Generating PayPal checkout link... Please wait.</i>", parse_mode=ParseMode.HTML)
            try:
                order = await _paypal_create_order(uid, float(plan["price_usd"]), pay_ref, plan["label"])
                oid = order.get("id", "")
                approve_url = next((l["href"] for l in order.get("links", []) if l.get("rel") == "approve"), "")
                if not oid or not approve_url:
                    raise RuntimeError("Missing PayPal approval link.")
                await _create_payment_record(
                    pay_ref=pay_ref, user_id=uid, plan_id=pid, plan_label=plan["label"], days=int(plan["days"]),
                    amount=float(plan["price_usd"]), currency="USD", gateway="paypal", bot_role=bot_role,
                    order_id=oid, username=user.username or "", full_name=user.first_name or "",
                    metadata={"paypal_order_id": oid, "expires_at": time.time() + _PAYMENT_SESSION_TTL},
                )
                kb = _build_checkout_action_kb(
                    pay_ref,
                    action_button=InlineKeyboardButton("🅿️ Open PayPal to Pay", url=approve_url),
                    support_username=support,
                )
                post = await query.message.reply_text(
                    f"🅿️ <b>Pay with PayPal</b>\n\n"
                    f"👑 <b>Plan:</b> {_html.escape(plan['label'])} ({int(plan['days'])} Days)\n"
                    f"💵 <b>Amount:</b> <code>${plan['price_usd']} USD</code>\n"
                    f"🔑 <b>Ref:</b> <code>{pay_ref}</code>\n\n"
                    "1. Tap <b>🅿️ Open PayPal to Pay</b> and approve in browser.\n"
                    "2. VIP activates automatically or tap <b>✅ I Have Paid</b>.\n\n"
                    f"⏳ <i>Valid for 15 minutes.</i>{sup_line}",
                    reply_markup=kb,
                    parse_mode=ParseMode.HTML,
                )
                await _update_payment_metadata(pay_ref, {"post_chat_id": post.chat.id, "post_message_id": post.id})
                _schedule_payment_post_cleanup(client, post.chat.id, post.id, pay_ref)
                _start_paypal_poller(client, pay_ref)
                await wait_m.delete()
            except Exception as exc:
                logger.warning("PayPal checkout failed: %s", exc)
                await wait_m.edit_text(f"❌ PayPal error: <code>{_html.escape(str(exc))}</code>", parse_mode=ParseMode.HTML)
            return

        if gw in ("crypto", "manual_upi"):
            is_crypto = gw == "crypto"
            amt = float(plan["price_usd"]) if is_crypto else int(plan["price_inr"])
            curr = "USDT" if is_crypto else "INR"
            await _create_payment_record(
                pay_ref=pay_ref, user_id=uid, plan_id=pid, plan_label=plan["label"], days=int(plan["days"]),
                amount=amt, currency=curr, gateway=gw, bot_role=bot_role,
                username=user.username or "", full_name=user.first_name or "",
            )
            if is_crypto:
                usdt = runtime_config.get_payment_contact("crypto_usdt_bep20", "Not Set")
                ton = runtime_config.get_payment_contact("crypto_ton_address", "Not Set")
                body = (
                    f"🪙 <b>Pay via Crypto (USDT / TON)</b>\n\n"
                    f"👑 <b>Plan:</b> {_html.escape(plan['label'])}\n"
                    f"💵 <b>Amount:</b> <code>${amt} USDT</code>\n"
                    f"🔑 <b>Ref:</b> <code>{pay_ref}</code>\n\n"
                    f"<b>USDT (BEP-20):</b> <code>{_html.escape(usdt)}</code>\n"
                    f"<b>TON:</b> <code>{_html.escape(ton)}</code>\n\n"
                    f"Transfer exact amount, then tap <b>📸 I Have Paid (Submit Proof)</b> below.{sup_line}"
                )
            else:
                vpa = runtime_config.get_payment_contact("manual_upi_id", "Not Set")
                pname = runtime_config.get_payment_contact("manual_upi_name", "Admin")
                body = (
                    f"⚡ <b>Direct Manual UPI</b>\n\n"
                    f"👑 <b>Plan:</b> {_html.escape(plan['label'])}\n"
                    f"💰 <b>Amount:</b> <code>₹{int(amt)}</code>\n"
                    f"🔑 <b>Ref:</b> <code>{pay_ref}</code>\n\n"
                    f"<b>UPI ID:</b> <code>{_html.escape(vpa)}</code>\n"
                    f"<b>Name:</b> {_html.escape(pname)}\n\n"
                    f"Pay via any UPI app, then tap <b>📸 I Have Paid (Submit Proof)</b> to send screenshot/UTR.{sup_line}"
                )
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("📸 I Have Paid (Submit Proof)", callback_data=f"prem:proof:{pay_ref}")],
                [InlineKeyboardButton("🔙 Back", callback_data=f"prem:plan:{pid}")],
            ])
            await query.answer()
            post = await query.message.reply_text(body, reply_markup=kb, parse_mode=ParseMode.HTML)
            await _update_payment_metadata(pay_ref, {"post_chat_id": post.chat.id, "post_message_id": post.id})
            return

    if data.startswith("prem:cancel:"):
        pay_ref = data.split(":", 2)[2].strip()
        await _mark_payment_status(pay_ref, "cancelled", reason="Cancelled by user")
        await _delete_payment_post_now(client, pay_ref)
        try:
            await query.message.delete()
        except RPCError:
            pass
        try:
            await query.answer("Payment session cancelled.")
        except RPCError:
            pass
        return

    if data.startswith("prem:chk:"):
        pay_ref = data.split(":", 2)[2].strip()
        rec = await get_payment_by_ref(pay_ref)
        if not rec:
            await query.answer("Payment session not found.", show_alert=True)
            return
        if rec.get("status") == "paid":
            await query.answer("✅ Already verified & VIP active!", show_alert=True)
            return
        gw = rec.get("gateway", "")
        if gw in ("razorpay_qr", "razorpay_link", "paypal"):
            await query.answer("🔄 Checking payment...")
            if gw == "paypal":
                res = await _verify_and_fulfill_paypal(client, pay_ref)
                not_paid_msg = "❌ PayPal payment not approved yet. Complete payment in browser then tap <b>✅ I Have Paid</b> again."
            else:
                res = await _verify_and_fulfill_razorpay(client, pay_ref)
                not_paid_msg = "⏳ Payment not received yet. Complete UPI payment and wait 10s or tap <b>✅ I Have Paid</b> again."
            if res in ("paid", "already_paid"):
                return
            if res == "in_flight":
                await query.message.reply_text("⏳ Verification is already in progress, please wait a few seconds.")
            elif res == "duplicate":
                await query.message.reply_text("⚠️ This transaction was already fulfilled on another session.")
            elif res == "cancelled":
                await query.message.reply_text("🛑 This payment session was cancelled. Tap /premium to start a new one.")
            elif res == "expired":
                await query.message.reply_text("⌛ Session expired. Tap /premium to generate a new payment.")
            else:
                await query.message.reply_text(not_paid_msg, parse_mode=ParseMode.HTML)
            return

    if data.startswith("prem:proof:"):
        pay_ref = data.split(":", 2)[2].strip()
        rec = await get_payment_by_ref(pay_ref)
        if not rec or rec.get("status") == "paid":
            await query.answer("⚠️ Invalid or already approved session.", show_alert=True)
            return
        _PENDING_PROOF_INPUTS[(bot_role, uid)] = {"pay_ref": pay_ref, "expires_at": time.time() + 900}
        await query.answer()
        await query.message.reply_text(
            f"📸 <b>Submit Payment Proof</b>\n\nSend screenshot photo or 12-digit UTR / TX hash for Ref: <code>{pay_ref}</code>.\n\nSend /cancel to abort.",
            parse_mode=ParseMode.HTML,
        )
        return

    if data.startswith("prem:adm_appr:"):
        if uid not in _resolve_admin_ids(extra_admins):
            await query.answer("❌ Admins only.", show_alert=True)
            return
        pay_ref = data.split(":", 2)[2].strip()
        rec = await get_payment_by_ref(pay_ref)
        if not rec:
            await query.answer("Payment not found.", show_alert=True)
            return
        if rec.get("status") != "pending":
            await query.answer(f"Already {rec.get('status')}.", show_alert=True)
            return
        adm_tag = f"@{user.username}" if user.username else f"Admin {uid}"
        claimed = await claim_payment_session(
            pay_ref=pay_ref,
            payment_id=f"manual_{pay_ref}",
            gateway=f"Manual ({rec.get('gateway')})",
            metadata_update={"approved_by": adm_tag},
        )
        if not claimed:
            await query.answer("Already processed!", show_alert=True)
            return
        await activate_premium_subscription(
            client, user_id=int(rec["user_id"]), plan_label=rec["plan_label"],
            days=int(rec["days"]), amount=rec["amount"], currency=rec["currency"],
            gateway="Admin Approved", pay_ref=pay_ref, username=rec.get("username", ""), full_name=rec.get("full_name", ""),
        )
        done_kb = InlineKeyboardMarkup([[InlineKeyboardButton(f"✅ Approved by {adm_tag}", callback_data="prem:noop")]])
        try:
            if getattr(query.message, "photo", None) or getattr(query.message, "document", None):
                await query.message.edit_reply_markup(reply_markup=done_kb)
            else:
                await query.message.edit_reply_markup(reply_markup=done_kb)
        except RPCError:
            pass
        await query.answer("✅ Approved & VIP activated!", show_alert=True)
        return

    if data.startswith("prem:adm_rej:"):
        if uid not in _resolve_admin_ids(extra_admins):
            await query.answer("❌ Admins only.", show_alert=True)
            return
        pay_ref = data.split(":", 2)[2].strip()
        rec = await get_payment_by_ref(pay_ref)
        if not rec or rec.get("status") != "pending":
            await query.answer("Payment already processed or not found.", show_alert=True)
            return
        await _mark_payment_rejected(pay_ref, reason=f"Rejected by Admin {uid}")
        try:
            await client.send_message(
                chat_id=int(rec["user_id"]),
                text=f"❌ <b>Payment Proof Rejected</b>\n\nRef: <code>{pay_ref}</code> could not be verified.\nTap /premium to retry or contact Support.",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        done_kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Rejected", callback_data="prem:noop")]])
        try:
            await query.message.edit_reply_markup(reply_markup=done_kb)
        except RPCError:
            pass
        await query.answer("❌ Payment rejected.", show_alert=True)
        return


async def handle_premium_proof_message(
    client: Client,
    message: Message,
    *,
    bot_role: str = "secondary",
    extra_admins: Any = None,
) -> bool:
    user = getattr(message, "from_user", None)
    if not user:
        return False
    key = (bot_role, int(user.id))
    pending = _PENDING_PROOF_INPUTS.get(key)
    if not pending:
        return False
    if time.time() > float(pending.get("expires_at", 0)):
        _PENDING_PROOF_INPUTS.pop(key, None)
        return False

    txt = (getattr(message, "text", None) or "").strip()
    if txt.lower() in ("/cancel", "cancel"):
        _PENDING_PROOF_INPUTS.pop(key, None)
        await message.reply_text("🛑 Proof submission cancelled.")
        return True

    pay_ref = pending["pay_ref"]
    rec = await get_payment_by_ref(pay_ref)
    _PENDING_PROOF_INPUTS.pop(key, None)
    if not rec or rec.get("status") != "pending":
        await message.reply_text("❌ Payment session expired or already processed.")
        return True

    note = getattr(message, "caption", None) or txt or ""
    await _update_payment_metadata(pay_ref, {"proof_note": note})
    await message.reply_text(
        f"✅ <b>Proof Received!</b>\n\nSent to Admins for verification (Ref: <code>{pay_ref}</code>). You will get VIP confirmation here once approved.",
        parse_mode=ParseMode.HTML,
    )

    adm_cap = (
        "🚨 <b>VIP MANUAL / CRYPTO PAYMENT PROOF</b>\n\n"
        f"👤 <b>User:</b> {_html.escape(user.first_name or '')} (@{_html.escape(user.username or 'N/A')}) [<code>{user.id}</code>]\n"
        f"👑 <b>Plan:</b> {_html.escape(rec['plan_label'])} ({rec['days']}d)\n"
        f"💰 <b>Amount:</b> <code>{rec['amount']} {rec['currency']}</code> ({rec['gateway']})\n"
        f"🔑 <b>Ref:</b> <code>{pay_ref}</code>\n"
    )
    if note:
        adm_cap += f"📝 <b>Note / UTR:</b> <code>{_html.escape(note[:300])}</code>\n"
    adm_kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Approve VIP", callback_data=f"prem:adm_appr:{pay_ref}"),
        InlineKeyboardButton("❌ Reject", callback_data=f"prem:adm_rej:{pay_ref}"),
    ]])

    for aid in _resolve_admin_ids(extra_admins):
        try:
            if getattr(message, "photo", None):
                await client.send_photo(aid, message.photo.file_id, caption=adm_cap, reply_markup=adm_kb, parse_mode=ParseMode.HTML)
            elif getattr(message, "document", None):
                await client.send_document(aid, message.document.file_id, caption=adm_cap, reply_markup=adm_kb, parse_mode=ParseMode.HTML)
            else:
                await client.send_message(aid, adm_cap, reply_markup=adm_kb, parse_mode=ParseMode.HTML)
        except Exception:
            pass
    return True


async def handle_pre_checkout_query(client: Client, query) -> None:
    try:
        await query.answer(ok=True)
    except Exception as exc:
        logger.warning("Pre-checkout answer error: %s", exc)


async def handle_successful_payment(client: Client, message: Message) -> None:
    sp = getattr(message, "successful_payment", None)
    if not sp:
        return
    pay_ref = str(getattr(sp, "invoice_payload", "") or "").strip()
    charge_id = str(getattr(sp, "telegram_payment_charge_id", "") or "")
    rec = await get_payment_by_ref(pay_ref)
    if not rec or rec.get("status") == "paid":
        return
    if not await claim_payment_session(pay_ref=pay_ref, payment_id=charge_id or pay_ref, gateway="stars"):
        return
    user = message.from_user
    await activate_premium_subscription(
        client,
        user_id=int(user.id),
        plan_label=rec["plan_label"],
        days=int(rec["days"]),
        amount=sp.total_amount,
        currency="XTR",
        gateway="Telegram Stars",
        pay_ref=pay_ref,
        username=user.username or "",
        full_name=user.first_name or "",
    )


def register_premium_handlers(app: Client, *, bot_role: str = "primary", extra_admins: Any = None) -> None:
    """Attach /premium, Stars invoice checkout, proof capture & admin approve handlers to a Pyrogram Client."""

    @app.on_message(filters.command(["premium", "plan", "plans", "myplan"]) & filters.private)
    async def _premium_cmd(client: Client, message: Message) -> None:
        await open_premium_menu(client, message)

    @app.on_callback_query(filters.regex(r"^prem:"))
    async def _premium_cb(client: Client, query: CallbackQuery) -> None:
        await handle_premium_callback(client, query, bot_role=bot_role, extra_admins=extra_admins)

    if hasattr(app, "on_pre_checkout_query"):
        @app.on_pre_checkout_query()
        async def _stars_pre_checkout(client: Client, query) -> None:
            await handle_pre_checkout_query(client, query)

    if hasattr(filters, "successful_payment"):
        @app.on_message(filters.successful_payment & filters.private)
        async def _stars_success(client: Client, message: Message) -> None:
            await handle_successful_payment(client, message)

    @app.on_message(filters.private & (filters.photo | filters.document | filters.text), group=-2)
    async def _proof_capture(client: Client, message: Message) -> None:
        if await handle_premium_proof_message(client, message, bot_role=bot_role, extra_admins=extra_admins):
            from pyrogram import StopPropagation
            raise StopPropagation
