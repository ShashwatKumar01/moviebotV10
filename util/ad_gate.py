"""Signed 1-Page Ad Gate token encoder/verifier and Telegram deep-link unlock manager."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from typing import Any

from util import runtime_config

logger = logging.getLogger(__name__)

_UNLOCK_COLLECTION = "ad_unlock_tokens"
_UNLOCK_MEM_CACHE: dict[str, dict[str, Any]] = {}
_VERIFY_PROMPT_MSGS: dict[int, tuple[int, int]] = {}
_INDEX_ENSURED: bool = False


def _get_signing_secret() -> bytes:
    explicit = (os.getenv("AD_GATE_SECRET") or "").strip()
    if explicit:
        return explicit.encode("utf-8")
    parts = [
        os.getenv("BOT_TOKEN", ""),
        os.getenv("PRIMARY_BOT_TOKEN", ""),
        os.getenv("API_HASH", ""),
        "imovies_gate_v1",
    ]
    seed = "|".join(parts).encode("utf-8")
    return hashlib.sha256(seed).digest()


def _b64_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64_decode(txt: str) -> bytes:
    pad = "=" * (-len(txt) % 4)
    return base64.urlsafe_b64decode(txt + pad)


def _sign(data_str: str, digest_bytes: int = 12) -> str:
    sig = hmac.new(_get_signing_secret(), data_str.encode("utf-8"), hashlib.sha256).digest()
    return _b64_encode(sig[:digest_bytes])


def _verify_sig(data_str: str, sig_str: str, digest_bytes: int = 12) -> bool:
    expected = _sign(data_str, digest_bytes=digest_bytes)
    return hmac.compare_digest(expected, (sig_str or "").strip())


def build_direct_bot_start_param(
    target_type: str,
    target_id: str,
    *,
    protect: bool = False,
) -> str:
    t = (target_type or "file").strip().lower()
    tid = str(target_id or "").strip()
    if t == "file":
        return f"{'filep' if protect else 'file'}_{tid}"
    if t == "files":
        return f"{'filesp' if protect else 'files'}_{tid}"
    if t == "allfiles":
        return f"allfiles_{tid}"
    if t == "batch":
        return f"BATCH-{tid}"
    if t == "dstore":
        return f"DSTORE-{tid}"
    return f"file_{tid}"


def build_direct_bot_file_url(
    bot_username: str,
    target_type: str,
    target_id: str,
    *,
    protect: bool = False,
) -> str:
    safe_bot = (bot_username or "iMoviesMagic_Bot").strip().lstrip("@") or "iMoviesMagic_Bot"
    param = build_direct_bot_start_param(target_type, target_id, protect=protect)
    return f"https://t.me/{safe_bot}?start={param}"


def build_gate_url(
    target_type: str,
    target_id: str,
    *,
    file_bot_username: str = "",
    user_id: int | None = 0,
    protect: bool = False,
    preview: bool = False,
    base_url: str = "",
    purpose: str = "file",
) -> str:
    """Create signed 1-Page Gate URL (`/f/<tok>` or `/verify/<tok>`).

    Falls back to direct Telegram deep link if no public gate domain is configured.
    """
    resolved_base = runtime_config.get_gate_base_url(base_url)
    if not resolved_base:
        return build_direct_bot_file_url(
            file_bot_username, target_type, target_id, protect=protect
        )

    purpose_clean = "verify" if (purpose or "").strip().lower() == "verify" else "file"
    payload: dict[str, Any] = {
        "k": str(target_type or "file"),
        "v": str(target_id or ""),
        "u": int(user_id or 0),
        "p": 1 if protect else 0,
        "t": int(time.time()),
    }
    if purpose_clean == "verify":
        payload["m"] = "verify"
    if preview:
        payload["x"] = 1

    raw_json = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = _b64_encode(raw_json)
    sig = _sign(b64, digest_bytes=12)
    route_seg = "verify" if purpose_clean == "verify" else "f"
    return f"{resolved_base}/{route_seg}/{b64}.{sig}"


def build_verify_url(
    target_type: str,
    target_id: str,
    *,
    file_bot_username: str = "",
    user_id: int | None = 0,
    protect: bool = False,
    preview: bool = False,
    base_url: str = "",
) -> str:
    """Convenience wrapper for Step-1 12-hour Account Verification gate URL (`/verify/...`)."""
    return build_gate_url(
        target_type,
        target_id,
        file_bot_username=file_bot_username,
        user_id=user_id,
        protect=protect,
        preview=preview,
        base_url=base_url,
        purpose="verify",
    )


def decode_gate_token(token: str, max_age_seconds: int = 86400) -> dict[str, Any] | None:
    """Verify HMAC signature and expiry of a `/f/<token>` payload."""
    clean = (token or "").strip()
    if "." not in clean:
        return None
    b64, sig = clean.rsplit(".", 1)
    if not b64 or not sig or not _verify_sig(b64, sig, digest_bytes=12):
        return None
    try:
        data = json.loads(_b64_decode(b64).decode("utf-8"))
        if not isinstance(data, dict):
            return None
        issued_at = int(data.get("t", 0) or 0)
        if max_age_seconds > 0 and (time.time() - issued_at) > max_age_seconds:
            return None
        return data
    except Exception:
        return None


def create_render_challenge(gate_token: str, wait_seconds: int) -> str:
    """Create a signed page-render challenge enforcing configured timer wait before minting unlock ID."""
    payload = {
        "g": (gate_token or "").strip(),
        "w": max(0, int(wait_seconds)),
        "r": int(time.time()),
        "n": secrets.token_hex(4),
    }
    b64 = _b64_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = _sign(f"ch:{b64}", digest_bytes=12)
    return f"{b64}.{sig}"


def verify_render_challenge(
    challenge_token: str,
    *,
    max_age_seconds: int = 1800,
    now_ts: float | None = None,
) -> tuple[bool, dict[str, Any] | None, int]:
    """Validate challenge signature & check elapsed timer wait.

    Returns `(ok, decoded_gate_data, wait_remaining_seconds)`.
    """
    clean = (challenge_token or "").strip()
    if "." not in clean:
        return False, None, 0
    b64, sig = clean.rsplit(".", 1)
    if not b64 or not sig or not _verify_sig(f"ch:{b64}", sig, digest_bytes=12):
        return False, None, 0
    try:
        ch = json.loads(_b64_decode(b64).decode("utf-8"))
        rendered_at = float(ch.get("r", 0) or 0)
        raw_w = ch.get("w", 8)
        required_wait = max(0, int(8 if raw_w is None else raw_w))
        gate_token = str(ch.get("g") or "")
    except Exception:
        return False, None, 0

    now = time.time() if now_ts is None else float(now_ts)
    elapsed = now - rendered_at
    if elapsed < -5 or elapsed > max_age_seconds:
        return False, None, 0

    # Allow 1s network/JS jitter tolerance; 0s quick-gate unlocks immediately after click
    if required_wait > 0:
        min_required = max(1, required_wait - 1)
        if elapsed < min_required:
            remaining = int(max(1, round(min_required - elapsed)))
            return False, None, remaining

    gate_data = decode_gate_token(gate_token, max_age_seconds=86400)
    if not gate_data:
        return False, None, 0
    return True, gate_data, 0


async def _ensure_unlock_indexes(db: Any) -> None:
    global _INDEX_ENSURED
    if _INDEX_ENSURED or db is None:
        return
    try:
        await db[_UNLOCK_COLLECTION].create_index("expires_ts", expireAfterSeconds=0, background=True)
        _INDEX_ENSURED = True
    except Exception:
        pass


async def mint_unlock_token(gate_data: dict[str, Any], ttl_seconds: int = 1800) -> str:
    """Create a short <=16-char unlock ID safe for Telegram `/start go_<id>` deep links."""
    unlock_id = secrets.token_urlsafe(12)[:16]
    now = time.time()
    doc = {
        "_id": unlock_id,
        "target_type": str(gate_data.get("k") or "file"),
        "target_id": str(gate_data.get("v") or ""),
        "purpose": "verify" if str(gate_data.get("m") or "") == "verify" else "file",
        "user_id": int(gate_data.get("u") or 0),
        "protect": bool(gate_data.get("p")),
        "preview": bool(gate_data.get("x")),
        "created_at": now,
        "expires_at": now + int(ttl_seconds),
        "redeemed_at": None,
        "redeemed_by": None,
    }
    _cleanup_mem_unlock_cache(now)
    _UNLOCK_MEM_CACHE[unlock_id] = doc

    db = runtime_config.get_runtime_db()
    if db is not None:
        try:
            from datetime import datetime, timezone
            await _ensure_unlock_indexes(db)
            mongo_doc = {
                **doc,
                "expires_ts": datetime.fromtimestamp(doc["expires_at"], tz=timezone.utc),
            }
            await db[_UNLOCK_COLLECTION].insert_one(mongo_doc)
        except Exception as exc:
            logger.warning("Failed to persist unlock token in MongoDB: %s", exc)
    return unlock_id


def _cleanup_mem_unlock_cache(now_ts: float) -> None:
    if len(_UNLOCK_MEM_CACHE) < 200:
        return
    expired = [k for k, v in _UNLOCK_MEM_CACHE.items() if float(v.get("expires_at", 0)) <= now_ts]
    for k in expired:
        _UNLOCK_MEM_CACHE.pop(k, None)


async def peek_unlock_token(unlock_id: str, user_id: int | None = None) -> tuple[str, dict[str, Any] | None]:
    """Inspect unlock token without consuming it. Returns `(status, doc)` where status is
    `'ok'`, `'expired'`, `'mismatch'`, `'used'`, or `'invalid'`.
    """
    uid_clean = (unlock_id or "").strip()
    if not uid_clean:
        return "invalid", None

    doc = _UNLOCK_MEM_CACHE.get(uid_clean)
    if doc is None:
        db = runtime_config.get_runtime_db()
        if db is not None:
            try:
                doc = await db[_UNLOCK_COLLECTION].find_one({"_id": uid_clean})
                if doc:
                    _UNLOCK_MEM_CACHE[uid_clean] = doc
            except Exception as exc:
                logger.warning("Failed to fetch unlock token %s: %s", uid_clean, exc)

    if not doc:
        return "invalid", None

    now = time.time()
    if now > float(doc.get("expires_at", 0) or 0):
        return "expired", None

    locked_uid = int(doc.get("user_id") or 0)
    caller_uid = int(user_id or 0)
    if locked_uid and caller_uid and locked_uid != caller_uid:
        return "mismatch", None

    redeemed_at = doc.get("redeemed_at")
    redeemed_by = doc.get("redeemed_by")
    if redeemed_at is not None:
        # Allow a short 120s retry window for the exact same user who already redeemed it
        if caller_uid and redeemed_by == caller_uid and (now - float(redeemed_at)) <= 120:
            return "ok", doc
        return "used", None

    return "ok", doc


async def consume_unlock_token(unlock_id: str, user_id: int) -> tuple[str, dict[str, Any] | None]:
    """Validate and consume unlock token for `user_id` after Force-Sub passes."""
    status, doc = await peek_unlock_token(unlock_id, user_id=user_id)
    if status != "ok" or not doc:
        return status, None

    now = time.time()
    caller_uid = int(user_id or 0)
    if doc.get("redeemed_at") is None:
        doc["redeemed_at"] = now
        doc["redeemed_by"] = caller_uid
        _UNLOCK_MEM_CACHE[unlock_id] = doc
        db = runtime_config.get_runtime_db()
        if db is not None:
            try:
                await db[_UNLOCK_COLLECTION].update_one(
                    {"_id": unlock_id},
                    {"$set": {"redeemed_at": now, "redeemed_by": caller_uid}},
                )
            except Exception as exc:
                logger.warning("Failed to update unlock token redemption %s: %s", unlock_id, exc)
    return "ok", doc


# =========================
# Stream Ad-Preview Token (Test Mode on /watch and /download)
# =========================

def create_stream_ad_token(msg_id: int | str) -> str:
    return _sign(f"adp:{int(msg_id)}", digest_bytes=8)


def verify_stream_ad_token(msg_id: int | str, token: str | None) -> bool:
    if not token:
        return False
    return _verify_sig(f"adp:{int(msg_id)}", token, digest_bytes=8)


def create_home_ad_token() -> str:
    return _sign("adp:home", digest_bytes=8)


def verify_home_ad_token(token: str | None) -> bool:
    if not token:
        return False
    return _verify_sig("adp:home", token, digest_bytes=8)


def create_stream_privilege_token(msg_id: int | str, kind: str) -> str:
    """Mint signed entitlement token (`noad` for VIP, `grace` for new-user Monetag skip)."""
    safe_kind = "noad" if kind == "noad" else "grace"
    return _sign(f"priv:{safe_kind}:{int(msg_id)}", digest_bytes=8)


def verify_stream_privilege_token(msg_id: int | str, kind: str, token: str | None) -> bool:
    if not token:
        return False
    safe_kind = "noad" if kind == "noad" else "grace"
    return _verify_sig(f"priv:{safe_kind}:{int(msg_id)}", token, digest_bytes=8)


async def check_user_prime_safe(user_id: int | None) -> bool:
    """Safely check Prime status across bots without crashing if legacy DB is disconnected."""
    if not user_id:
        return False
    try:
        from database.users_chats_db import db as legacy_db
        if legacy_db is not None and getattr(legacy_db, "users", None) is not None:
            return bool(await legacy_db.has_prime_status(int(user_id)))
    except Exception:
        pass
    return False


async def get_gate_requirement_for_request(
    user_id: int | None,
    *,
    admin_ids: Any = None,
    precomputed_is_prime: bool | None = None,
    ignore_verify_pass: bool = False,
) -> str:
    is_prime = (
        bool(precomputed_is_prime)
        if precomputed_is_prime is not None
        else await check_user_prime_safe(user_id)
    )
    return await runtime_config.get_user_gate_requirement(
        user_id,
        admin_ids=admin_ids,
        is_prime=is_prime,
        ignore_verify_pass=ignore_verify_pass,
    )


async def should_gate_request(
    user_id: int | None,
    *,
    admin_ids: Any = None,
    precomputed_is_prime: bool | None = None,
) -> bool:
    is_prime = (
        bool(precomputed_is_prime)
        if precomputed_is_prime is not None
        else await check_user_prime_safe(user_id)
    )
    return await runtime_config.should_gate_user_with_ads(
        user_id,
        admin_ids=admin_ids,
        is_prime=is_prime,
    )


async def resolve_file_button_url(
    target_type: str,
    target_id: str,
    *,
    file_bot_username: str,
    user_id: int | None,
    admin_ids: Any = None,
    protect: bool = False,
    precomputed_is_prime: bool | None = None,
) -> str:
    """Return either 1-Page Ad Gate URL or direct Telegram deep link for this user."""
    if await should_gate_request(
        user_id,
        admin_ids=admin_ids,
        precomputed_is_prime=precomputed_is_prime,
    ):
        return build_gate_url(
            target_type,
            target_id,
            file_bot_username=file_bot_username,
            user_id=user_id,
            protect=protect,
        )
    return build_direct_bot_file_url(
        file_bot_username,
        target_type,
        target_id,
        protect=protect,
    )


async def get_file_url_builder_for_user(
    file_bot_username: str,
    user_id: int | None,
    *,
    admin_ids: Any = None,
    protect: bool = False,
):
    """Precompute gating decision once per search view and return fast button URL builder."""
    use_gate = await should_gate_request(user_id, admin_ids=admin_ids)

    def _builder(file_doc: dict[str, Any]) -> str:
        fid = str(file_doc.get("_id") or file_doc.get("file_id") or "").strip()
        if use_gate:
            return build_gate_url(
                "file",
                fid,
                file_bot_username=file_bot_username,
                user_id=user_id,
                protect=protect,
            )
        return build_direct_bot_file_url(
            file_bot_username,
            "file",
            fid,
            protect=protect,
        )

    return _builder


def set_verify_prompt_msg(user_id: int, chat_id: int, message_id: int) -> None:
    """Remember the Gate-1 verification prompt message so Mini App completion can clean it up."""
    if user_id and chat_id and message_id:
        _VERIFY_PROMPT_MSGS[int(user_id)] = (int(chat_id), int(message_id))


async def pop_and_delete_verify_prompt(client: Any, user_id: int) -> None:
    """Delete any tracked Gate-1 verification prompt message silently."""
    item = _VERIFY_PROMPT_MSGS.pop(int(user_id), None)
    if not item or client is None:
        return
    chat_id, msg_id = item
    try:
        await client.delete_messages(chat_id, msg_id)
    except Exception:
        pass


def reset_ad_gate_state_for_tests() -> None:
    global _INDEX_ENSURED
    _UNLOCK_MEM_CACHE.clear()
    _VERIFY_PROMPT_MSGS.clear()
    _INDEX_ENSURED = False
