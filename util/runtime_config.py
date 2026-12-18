"""Shared MongoDB-backed runtime configuration for Primary Bot, Secondary Bot, and Web Server.

Allows admins to configure Force-Sub channels & invite links, Ad Gate toggles,
Adsterra/Monetag ad code snippets, gate domain, and countdown timer live via /admin
without redeploying or editing hosting environment variables.
"""

from __future__ import annotations

import copy
import logging
import os
import time
from typing import Any

logger = logging.getLogger(__name__)

_RUNTIME_DOC_ID = "global_config"
_COLLECTION_NAME = "runtime_settings"
_USER_GRACE_COLLECTION = "user_ad_state"


def default_premium_plans() -> list[dict[str, Any]]:
    """Default subscription tiers anchored around Rs. 30 / month (editable live in /admin)."""
    return [
        {"plan_id": "1m", "label": "1 Month VIP", "days": 30, "price_inr": 30, "stars": 25, "price_usd": 0.50, "enabled": True},
        {"plan_id": "3m", "label": "3 Months VIP", "days": 90, "price_inr": 85, "stars": 70, "price_usd": 1.10, "enabled": True},
        {"plan_id": "6m", "label": "6 Months VIP", "days": 180, "price_inr": 160, "stars": 130, "price_usd": 2.00, "enabled": True},
        {"plan_id": "1y", "label": "1 Year VIP", "days": 365, "price_inr": 299, "stars": 240, "price_usd": 3.60, "enabled": True},
    ]


def default_pay_methods() -> dict[str, bool]:
    return {
        "razorpay_qr": True,
        "razorpay_link": True,
        "stars": True,
        "paypal": True,
        "crypto": True,
        "manual_upi": True,
    }


_DEFAULT_STATE: dict[str, Any] = {
    "primary_auth_channels": None,    # None = fallback to env; list[{"target", "url"}] = override
    "secondary_auth_channels": None,  # None = fallback to env; list[{"target", "url"}] = override
    "force_sub_check_admins": None,   # None = fallback to FORCE_SUB_CHECK_ADMINS env
    "ads_enabled": True,              # Master switch: False disables ads everywhere
    "ads_admin_only": True,           # True = Test Mode (only admins see ads/gate)
    "popunder_enabled": True,         # True = include ad_head_script (Popunder), False = banners only
    "ads_frequency": "per_file",      # "per_file" | "verify_12h" | "verify_24h"
    "ads_timer_seconds": 4,           # 0 = instant unlock (after Scroll/Tap), 1..30 = countdown seconds
    "verify_gate_enabled": True,      # Step 1: 12-hour Account Verification Unlock gate
    "verify_timer_seconds": 15,       # Verification countdown seconds (default 15s)
    "verify_pass_hours": 12,          # How many hours one verification stays valid (default 12h)
    "file_gate_enabled": True,        # Step 2: Quick per-file gate (uses ads_timer_seconds)
    "new_user_grace_enabled": True,   # Skip Verify + Monetag for brand-new users in grace window
    "new_user_free_files": 3,         # Free files/watches for brand-new users before ads start
    "new_user_grace_hours": 24,       # Max grace window in hours for brand-new users
    "web_ads_enabled": True,          # Ad slots on req.html / dl.html
    "miniapp_player_enabled": True,   # Legacy mirror of stream_player_mode ("webapp" / "both")
    "stream_player_mode": "both",     # "webapp" (Mini App only) | "external" (Browser only) | "both"
    "player_timed_ad_enabled": True,  # Monetag timed interstitial while streaming in Mini App
    "player_first_ad_seconds": 300,   # First stream ad after 5 minutes (300s) active playback
    "player_repeat_ad_seconds": 900,  # Repeat stream ad every 15 minutes (900s) active playback
    "player_fullscreen_ad_enabled": False,  # Optional Monetag ad on fullscreen/rotate click
    "player_download_ad_enabled": True,     # Monetag click ad when user taps Direct Download
    "dl_page_enabled": True,          # Route Direct Download via OnlineMP4 Adsterra DL page (/dl/...)
    "monetag_zone_id": "12508981",    # Monetag Telegram Mini App zone id (e.g. "12508981", or "off")
    "monetag_sdk_fn": "show_12508981",  # Monetag SDK callback (e.g. "show_12508981")
    "gate_base_url": "",              # e.g. "https://go.onlinemp4.com" (blank = fallback env/request)
    "auto_delete_seconds": None,      # None = fallback to env AUTO_DELETE_SECONDS
    "ad_head_script": "",             # <head> script (e.g. Popunder / Monetag MultiTag)
    "ad_social_script": "",           # Footer script (e.g. Social Bar / In-Page Push)
    "ad_top_html": "",                # Top banner HTML
    "ad_mid_html": "",                # Mid card / Native banner HTML
    "ad_bottom_html": "",             # Bottom banner HTML
    "ad_direct_link": "",             # Optional Direct / Smartlink URL on Step-1 tap
    "ad_verify_epoch": 0,             # Bumping this invalidates existing 12h/24h verify passes
    "fsub_bypass_premium": True,      # Automatically skip Force-Sub for active Premium VIP users
    "premium_sales_enabled": True,    # Master toggle for /premium plans & checkout
    "premium_plans": default_premium_plans(),
    "pay_methods": default_pay_methods(),
    "support_username": "",
    "manual_upi_id": "",
    "manual_upi_name": "",
    "crypto_usdt_bep20": "",
    "crypto_ton_address": "",
}

_STATE: dict[str, Any] = copy.deepcopy(_DEFAULT_STATE)
_DB: Any = None
_LOADED_AT: float = 0.0
_CACHE_TTL_SECONDS: float = 15.0

# In-memory verification passes & fresh-user grace cache
_VERIFY_PASS_CACHE: dict[int, float] = {}
_USER_GRACE_CACHE: dict[int, dict[str, Any]] = {}

# Pending interactive /admin input state: (bot_role, user_id) -> {"action": str, "extra": Any, "expires_at": float}
_PENDING_ADMIN_INPUTS: dict[tuple[str, int], dict[str, Any]] = {}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on", "y", "enable")


def _init_env_defaults() -> None:
    """Seed initial in-memory defaults from optional environment variables if never set in DB."""
    if os.getenv("ADS_ENABLED") is not None:
        _STATE["ads_enabled"] = _env_bool("ADS_ENABLED", True)
    if os.getenv("ADS_ADMIN_ONLY") is not None:
        _STATE["ads_admin_only"] = _env_bool("ADS_ADMIN_ONLY", True)
    freq = (os.getenv("ADS_FREQUENCY") or "").strip().lower()
    if freq in ("per_file", "verify_12h", "verify_24h"):
        _STATE["ads_frequency"] = freq
    timer_raw = os.getenv("ADS_TIMER_SECONDS")
    if timer_raw and timer_raw.strip().isdigit():
        _STATE["ads_timer_seconds"] = max(0, min(30, int(timer_raw.strip())))
    gate_url = (os.getenv("GATE_BASE_URL") or "").strip()
    if gate_url:
        _STATE["gate_base_url"] = gate_url.rstrip("/")
    spm = (os.getenv("STREAM_PLAYER_MODE") or "").strip().lower()
    if spm in ("webapp", "external", "both"):
        _STATE["stream_player_mode"] = spm
        _STATE["miniapp_player_enabled"] = spm in ("webapp", "both")
    mz = (os.getenv("MONETAG_ZONE_ID") or "").strip()
    if mz:
        _STATE["monetag_zone_id"] = mz
    ms = (os.getenv("MONETAG_SDK_FN") or "").strip()
    if ms:
        _STATE["monetag_sdk_fn"] = ms


_init_env_defaults()


def set_runtime_db(motor_db: Any) -> None:
    """Attach the shared Motor AsyncIOMotorDatabase handle."""
    global _DB
    _DB = motor_db


def get_runtime_db() -> Any:
    if _DB is not None:
        return _DB
    try:
        from database.users_chats_db import db as legacy_db
        if getattr(legacy_db, "db", None) is not None:
            return legacy_db.db
    except Exception:
        pass
    return None


def _clean_channel_list(items: Any) -> list[dict[str, str]] | None:
    if items is None:
        return None
    cleaned: list[dict[str, str]] = []
    if not isinstance(items, list):
        return None
    for entry in items:
        if isinstance(entry, dict):
            target = str(entry.get("target") or "").strip()
            url = str(entry.get("url") or "").strip()
        elif isinstance(entry, str):
            target = entry.strip()
            url = ""
        else:
            continue
        if target:
            cleaned.append({"target": target, "url": url})
    return cleaned


def _clean_plans_list(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return default_premium_plans()
    cleaned: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        pid = str(entry.get("plan_id") or "").strip()[:16]
        if not pid or pid in seen_ids:
            continue
        seen_ids.add(pid)
        try:
            days = max(1, min(3650, int(entry.get("days", 30))))
        except (TypeError, ValueError):
            days = 30
        try:
            price_inr = max(1, int(round(float(entry.get("price_inr", 30)))))
        except (TypeError, ValueError):
            price_inr = 30
        try:
            stars = max(1, int(entry.get("stars", max(1, int(price_inr * 0.8)))))
        except (TypeError, ValueError):
            stars = max(1, int(price_inr * 0.8))
        try:
            price_usd = max(0.10, round(float(entry.get("price_usd", round(price_inr / 80.0, 2))), 2))
        except (TypeError, ValueError):
            price_usd = max(0.10, round(price_inr / 80.0, 2))
        label = str(entry.get("label") or f"{days} Days VIP").strip()[:40]
        cleaned.append({
            "plan_id": pid,
            "label": label,
            "days": days,
            "price_inr": price_inr,
            "stars": stars,
            "price_usd": price_usd,
            "enabled": bool(entry.get("enabled", True)),
        })
    return cleaned if cleaned else default_premium_plans()


def _clean_pay_methods(raw: Any) -> dict[str, bool]:
    base = default_pay_methods()
    if isinstance(raw, dict):
        for k in base:
            if k in raw and raw[k] is not None:
                base[k] = bool(raw[k])
    return base


_BOOL_KEYS = frozenset({
    "ads_enabled",
    "ads_admin_only",
    "web_ads_enabled",
    "popunder_enabled",
    "verify_gate_enabled",
    "file_gate_enabled",
    "new_user_grace_enabled",
    "player_timed_ad_enabled",
    "player_fullscreen_ad_enabled",
    "player_download_ad_enabled",
    "dl_page_enabled",
    "fsub_bypass_premium",
    "premium_sales_enabled",
})

_INT_BOUNDS: dict[str, tuple[int, int]] = {
    "ads_timer_seconds": (0, 60),
    "verify_timer_seconds": (3, 120),
    "verify_pass_hours": (1, 168),
    "new_user_free_files": (0, 50),
    "new_user_grace_hours": (0, 720),
    "player_first_ad_seconds": (10, 3600),
    "player_repeat_ad_seconds": (30, 7200),
}


def _apply_doc(doc: dict[str, Any] | None) -> None:
    if not doc:
        return
    for key, default_val in _DEFAULT_STATE.items():
        if key not in doc:
            continue
        val = doc[key]
        if key in ("primary_auth_channels", "secondary_auth_channels"):
            _STATE[key] = _clean_channel_list(val)
        elif key in _BOOL_KEYS:
            if val is not None:
                _STATE[key] = bool(val)
        elif key in _INT_BOUNDS:
            lo, hi = _INT_BOUNDS[key]
            try:
                _STATE[key] = max(lo, min(hi, int(val)))
            except (TypeError, ValueError):
                _STATE[key] = default_val
        elif key == "miniapp_player_enabled":
            if val is not None:
                enabled = bool(val)
                _STATE[key] = enabled
                if "stream_player_mode" not in doc:
                    if enabled and _STATE.get("stream_player_mode") == "external":
                        _STATE["stream_player_mode"] = "both"
                    elif not enabled:
                        _STATE["stream_player_mode"] = "external"
        elif key == "stream_player_mode":
            mode = str(val or "").strip().lower()
            if mode in ("webapp", "external", "both"):
                _STATE[key] = mode
                _STATE["miniapp_player_enabled"] = mode in ("webapp", "both")
            else:
                _STATE[key] = default_val
                _STATE["miniapp_player_enabled"] = default_val in ("webapp", "both")
        elif key == "force_sub_check_admins":
            _STATE[key] = None if val is None else bool(val)
        elif key == "ads_frequency":
            _STATE[key] = val if val in ("per_file", "verify_12h", "verify_24h") else default_val
        elif key == "auto_delete_seconds":
            if val is None:
                _STATE[key] = None
            else:
                try:
                    _STATE[key] = max(0, int(val))
                except (TypeError, ValueError):
                    _STATE[key] = None
        elif key == "ad_verify_epoch":
            try:
                _STATE[key] = int(val or 0)
            except (TypeError, ValueError):
                _STATE[key] = 0
        elif key == "premium_plans":
            _STATE[key] = _clean_plans_list(val)
        elif key == "pay_methods":
            _STATE[key] = _clean_pay_methods(val)
        elif key in ("monetag_zone_id", "monetag_sdk_fn"):
            raw_m = str(val or "").strip()
            if raw_m.lower() in ("off", "none", "disabled"):
                _STATE[key] = "off"
            elif raw_m:
                _STATE[key] = raw_m
            else:
                _STATE[key] = default_val
        else:
            _STATE[key] = str(val or "").strip()


async def load_runtime_config(force: bool = False) -> dict[str, Any]:
    """Load persisted runtime configuration from MongoDB into memory."""
    global _LOADED_AT
    now = time.monotonic()
    if not force and _LOADED_AT and (now - _LOADED_AT) < _CACHE_TTL_SECONDS:
        return copy.deepcopy(_STATE)

    db = get_runtime_db()
    if db is None:
        return copy.deepcopy(_STATE)

    try:
        doc = await db[_COLLECTION_NAME].find_one({"_id": _RUNTIME_DOC_ID})
        if doc:
            _apply_doc(doc)
        _LOADED_AT = now
    except Exception as exc:
        logger.warning("Failed to load runtime config from MongoDB: %s", exc)
    return copy.deepcopy(_STATE)


async def update_runtime_config(updates: dict[str, Any]) -> dict[str, Any]:
    """Update one or more runtime fields in memory and persist to MongoDB."""
    global _LOADED_AT
    clean_updates: dict[str, Any] = {}
    for k, v in updates.items():
        if k in _DEFAULT_STATE:
            clean_updates[k] = v

    if clean_updates:
        _apply_doc(clean_updates)
        _LOADED_AT = time.monotonic()

    # Invalidate Force-Sub lookup caches whenever Force-Sub targets change
    if any(k in clean_updates for k in ("primary_auth_channels", "secondary_auth_channels", "force_sub_check_admins")):
        invalidate_force_sub_caches()

    db = get_runtime_db()
    if db is not None and clean_updates:
        try:
            await db[_COLLECTION_NAME].update_one(
                {"_id": _RUNTIME_DOC_ID},
                {
                    "$set": {
                        **{k: _STATE[k] for k in clean_updates},
                        "updated_at": time.time(),
                    }
                },
                upsert=True,
            )
        except Exception as exc:
            logger.warning("Failed to persist runtime config to MongoDB: %s", exc)
    return copy.deepcopy(_STATE)


def invalidate_force_sub_caches() -> None:
    """Clear in-memory Force-Sub ID/title/URL resolution caches for both bots."""
    try:
        from autofilter_bot.bot import force_sub as fs_primary
        fs_primary._force_sub_id_cache.clear()
        fs_primary._force_sub_title_cache.clear()
        fs_primary._force_sub_url_cache.clear()
    except Exception:
        pass
    try:
        import utils as sec_utils
        sec_utils._SECONDARY_ID_CACHE.clear()
    except Exception:
        pass


def get_snapshot() -> dict[str, Any]:
    """Return synchronous snapshot of current in-memory runtime config."""
    return copy.deepcopy(_STATE)


def reset_runtime_state_for_tests() -> None:
    """Reset module state (primarily for deterministic unit tests)."""
    global _LOADED_AT
    _STATE.clear()
    _STATE.update(copy.deepcopy(_DEFAULT_STATE))
    _init_env_defaults()
    _LOADED_AT = 0.0
    _VERIFY_PASS_CACHE.clear()
    _USER_GRACE_CACHE.clear()
    _PENDING_ADMIN_INPUTS.clear()


# =========================
# Typed Getters
# =========================

def get_primary_auth_override() -> list[dict[str, str]] | None:
    val = _STATE.get("primary_auth_channels")
    return copy.deepcopy(val) if val is not None else None


def get_secondary_auth_override() -> list[dict[str, str]] | None:
    val = _STATE.get("secondary_auth_channels")
    return copy.deepcopy(val) if val is not None else None


def get_force_sub_check_admins(default: bool = True) -> bool:
    val = _STATE.get("force_sub_check_admins")
    if val is None:
        return default
    return bool(val)


def is_ads_enabled() -> bool:
    return bool(_STATE.get("ads_enabled", False))


def is_ads_admin_only() -> bool:
    return bool(_STATE.get("ads_admin_only", True))


def is_popunder_enabled() -> bool:
    return bool(_STATE.get("popunder_enabled", True))


def get_ads_frequency() -> str:
    val = _STATE.get("ads_frequency", "per_file")
    return val if val in ("per_file", "verify_12h", "verify_24h") else "per_file"


def get_ads_timer_seconds() -> int:
    try:
        return max(0, min(60, int(_STATE.get("ads_timer_seconds", 4))))
    except (TypeError, ValueError):
        return 4


def is_verify_gate_enabled() -> bool:
    return bool(_STATE.get("verify_gate_enabled", True))


def get_verify_timer_seconds() -> int:
    try:
        return max(3, min(120, int(_STATE.get("verify_timer_seconds", 15))))
    except (TypeError, ValueError):
        return 15


def get_verify_pass_hours() -> int:
    try:
        return max(1, min(168, int(_STATE.get("verify_pass_hours", 12))))
    except (TypeError, ValueError):
        return 12


def is_file_gate_enabled() -> bool:
    return bool(_STATE.get("file_gate_enabled", True))


def is_new_user_grace_enabled() -> bool:
    return bool(_STATE.get("new_user_grace_enabled", True))


def get_new_user_free_files() -> int:
    try:
        return max(0, min(50, int(_STATE.get("new_user_free_files", 3))))
    except (TypeError, ValueError):
        return 3


def get_new_user_grace_hours() -> int:
    try:
        return max(0, min(720, int(_STATE.get("new_user_grace_hours", 24))))
    except (TypeError, ValueError):
        return 24


def is_player_timed_ad_enabled() -> bool:
    return bool(_STATE.get("player_timed_ad_enabled", True))


def get_player_first_ad_seconds() -> int:
    try:
        return max(10, min(3600, int(_STATE.get("player_first_ad_seconds", 300))))
    except (TypeError, ValueError):
        return 300


def get_player_repeat_ad_seconds() -> int:
    try:
        return max(30, min(7200, int(_STATE.get("player_repeat_ad_seconds", 900))))
    except (TypeError, ValueError):
        return 900


def is_player_fullscreen_ad_enabled() -> bool:
    return bool(_STATE.get("player_fullscreen_ad_enabled", False))


def is_player_download_ad_enabled() -> bool:
    return bool(_STATE.get("player_download_ad_enabled", True))


def is_dl_page_enabled() -> bool:
    return bool(_STATE.get("dl_page_enabled", True))


def is_fsub_bypass_premium() -> bool:
    return bool(_STATE.get("fsub_bypass_premium", True))


def is_premium_sales_enabled() -> bool:
    return bool(_STATE.get("premium_sales_enabled", True))


def get_premium_plans(*, enabled_only: bool = False) -> list[dict[str, Any]]:
    plans = copy.deepcopy(_STATE.get("premium_plans") or default_premium_plans())
    if enabled_only:
        return [p for p in plans if p.get("enabled", True)]
    return plans


def get_pay_methods() -> dict[str, bool]:
    return copy.deepcopy(_STATE.get("pay_methods") or default_pay_methods())


def get_payment_contact(key: str, default: str = "") -> str:
    env_map = {
        "support_username": ("SUPPORT_USERNAME", "ADMIN_USRNM"),
        "manual_upi_id": ("MANUAL_UPI_ID", "UPI_ID"),
        "manual_upi_name": ("MANUAL_UPI_NAME",),
        "crypto_usdt_bep20": ("CRYPTO_USDT_BEP20",),
        "crypto_ton_address": ("CRYPTO_TON_ADDRESS",),
    }
    val = str(_STATE.get(key) or "").strip()
    if not val:
        for ek in env_map.get(key, ()):
            v = str(os.getenv(ek) or "").strip()
            if v:
                val = v
                break
    return val or default


def is_web_ads_enabled() -> bool:
    return bool(_STATE.get("web_ads_enabled", True))


def get_stream_player_mode() -> str:
    """Return which stream buttons users see: 'webapp', 'external', or 'both'."""
    mode = str(_STATE.get("stream_player_mode") or "").strip().lower()
    if mode in ("webapp", "external", "both"):
        if mode == "both" and not bool(_STATE.get("miniapp_player_enabled", True)):
            return "external"
        return mode
    return "both" if bool(_STATE.get("miniapp_player_enabled", True)) else "external"


def is_miniapp_player_enabled() -> bool:
    return get_stream_player_mode() in ("webapp", "both")


def get_monetag_zone_id() -> str:
    val = str(_STATE.get("monetag_zone_id") or "").strip()
    if val.lower() in ("off", "none", "disabled"):
        return ""
    if not val:
        val = str(os.getenv("MONETAG_ZONE_ID") or "").strip()
    return val or "12508981"


def get_monetag_sdk_fn() -> str:
    zone = get_monetag_zone_id()
    if not zone:
        return ""
    val = str(_STATE.get("monetag_sdk_fn") or "").strip()
    if val.lower() in ("off", "none", "disabled") or not val:
        val = str(os.getenv("MONETAG_SDK_FN") or "").strip()
    if not val and zone.isdigit():
        return f"show_{zone}"
    return val


def get_monetag_sdk_script() -> str:
    zone = get_monetag_zone_id()
    fn = get_monetag_sdk_fn()
    if not zone:
        return ""
    if fn:
        return f"<script src='https://libtl.com/sdk.js' data-zone='{zone}' data-sdk='{fn}'></script>"
    return f"<script src='https://libtl.com/sdk.js' data-zone='{zone}'></script>"


def get_gate_base_url(fallback_request_base: str = "") -> str:
    """Resolve public domain for 1-page gate URLs (runtime setting -> env -> fallback)."""
    raw = str(_STATE.get("gate_base_url") or "").strip()
    if not raw:
        raw = str(os.getenv("GATE_BASE_URL") or "").strip()
    if not raw:
        try:
            from info import URL as INFO_URL
            raw = str(INFO_URL or "").strip()
        except Exception:
            raw = ""
    if not raw and fallback_request_base:
        raw = fallback_request_base.strip()
    if not raw:
        return ""
    if not raw.startswith(("http://", "https://")):
        raw = f"https://{raw}"
    return raw.rstrip("/")


def get_ad_snippets() -> dict[str, str]:
    """Return all configured Adsterra/Monetag snippets (runtime DB -> env fallback)."""
    env_map = {
        "ad_head_script": "AD_HEAD_SCRIPT",
        "ad_social_script": "AD_SOCIAL_SCRIPT",
        "ad_top_html": "AD_TOP_HTML",
        "ad_mid_html": "AD_MID_HTML",
        "ad_bottom_html": "AD_BOTTOM_HTML",
        "ad_direct_link": "AD_DIRECT_LINK",
    }
    out: dict[str, str] = {}
    for key, env_key in env_map.items():
        val = str(_STATE.get(key) or "").strip()
        if not val:
            val = str(os.getenv(env_key) or "").strip()
        out[key] = val
    return out


# =========================
# Ad Verification Pass Helpers (12h / 24h mode)
# =========================

def _get_verify_ttl_seconds() -> int:
    if is_verify_gate_enabled():
        return get_verify_pass_hours() * 3600
    return 0


async def _fetch_user_grace_doc(user_id: int) -> dict[str, Any] | None:
    uid = int(user_id)
    cached = _USER_GRACE_CACHE.get(uid)
    if cached is not None:
        return cached
    db = get_runtime_db()
    if db is None:
        return None
    try:
        doc = await db[_USER_GRACE_COLLECTION].find_one({"_id": uid})
        if doc:
            _USER_GRACE_CACHE[uid] = doc
        return doc
    except Exception:
        return None


async def register_new_user_grace(user_id: int | None, *, is_new_user: bool) -> None:
    """Record first-seen timestamp for brand-new users so they enjoy grace without back-filling old users."""
    if not user_id:
        return
    uid = int(user_id)
    if uid in _USER_GRACE_CACHE:
        return
    now = time.time()
    base_doc = {
        "_id": uid,
        "grace_eligible": bool(is_new_user),
        "first_seen_at": now,
        "free_uses": 0,
    }
    _USER_GRACE_CACHE[uid] = dict(base_doc)
    db = get_runtime_db()
    if db is not None:
        try:
            await db[_USER_GRACE_COLLECTION].update_one(
                {"_id": uid},
                {"$setOnInsert": base_doc},
                upsert=True,
            )
            doc = await db[_USER_GRACE_COLLECTION].find_one({"_id": uid})
            if doc:
                _USER_GRACE_CACHE[uid] = doc
        except Exception as exc:
            logger.debug("register_new_user_grace skipped for %s: %s", uid, exc)


async def is_fresh_grace_user(user_id: int | None) -> bool:
    """Return True if user is a newly joined user still inside configured free grace window & quota."""
    if not user_id or not is_new_user_grace_enabled():
        return False
    doc = await _fetch_user_grace_doc(int(user_id))
    if not doc or not doc.get("grace_eligible"):
        return False
    free_limit = get_new_user_free_files()
    grace_hours = get_new_user_grace_hours()
    first_seen = float(doc.get("first_seen_at", 0) or 0)
    uses = int(doc.get("free_uses", 0) or 0)
    within_hours = grace_hours > 0 and (time.time() - first_seen) <= (grace_hours * 3600)
    within_files = free_limit > 0 and uses < free_limit
    return bool(within_hours and within_files)


async def consume_fresh_grace_use(user_id: int | None) -> int:
    """Increment grace usage counter for a fresh user after delivering a free file or stream."""
    if not user_id:
        return 0
    uid = int(user_id)
    doc = await _fetch_user_grace_doc(uid)
    if not doc or not doc.get("grace_eligible"):
        return 0
    doc["free_uses"] = int(doc.get("free_uses", 0) or 0) + 1
    _USER_GRACE_CACHE[uid] = doc
    db = get_runtime_db()
    if db is not None:
        try:
            await db[_USER_GRACE_COLLECTION].update_one(
                {"_id": uid},
                {"$inc": {"free_uses": 1}, "$set": {"last_used_at": time.time()}},
            )
        except Exception as exc:
            logger.debug("consume_fresh_grace_use error for %s: %s", uid, exc)
    return int(doc["free_uses"])


async def has_active_verify_pass(user_id: int) -> bool:
    """Return True if ads_frequency is 12h/24h and user holds a non-expired verification pass."""
    ttl = _get_verify_ttl_seconds()
    if ttl <= 0 or not user_id:
        return False

    uid = int(user_id)
    now = time.time()
    cached_exp = _VERIFY_PASS_CACHE.get(uid)
    if cached_exp and cached_exp > now:
        return True

    db = get_runtime_db()
    if db is None:
        return False

    epoch = int(_STATE.get("ad_verify_epoch", 0) or 0)
    try:
        doc = await db["ad_verify_passes"].find_one({"_id": uid})
        if not doc:
            return False
        if int(doc.get("epoch", 0) or 0) != epoch:
            return False
        exp = float(doc.get("expires_at", 0) or 0)
        if exp > now:
            _VERIFY_PASS_CACHE[uid] = exp
            return True
    except Exception as exc:
        logger.debug("Verify pass lookup error: %s", exc)
    return False


async def grant_verify_pass(user_id: int, duration_seconds: int | None = None) -> float:
    """Grant a timed ad verification pass for user_id and return expiration timestamp."""
    if not user_id:
        return 0.0
    ttl = duration_seconds if duration_seconds is not None else _get_verify_ttl_seconds()
    if ttl <= 0:
        return 0.0

    uid = int(user_id)
    exp = time.time() + int(ttl)
    _VERIFY_PASS_CACHE[uid] = exp

    db = get_runtime_db()
    epoch = int(_STATE.get("ad_verify_epoch", 0) or 0)
    if db is not None:
        try:
            await db["ad_verify_passes"].update_one(
                {"_id": uid},
                {"$set": {"expires_at": exp, "epoch": epoch, "updated_at": time.time()}},
                upsert=True,
            )
        except Exception as exc:
            logger.warning("Failed to save verify pass for %s: %s", uid, exc)
    return exp


async def clear_all_verify_passes() -> None:
    """Invalidate all active 12h/24h verify passes (handy during testing)."""
    _VERIFY_PASS_CACHE.clear()
    new_epoch = int(_STATE.get("ad_verify_epoch", 0) or 0) + 1
    await update_runtime_config({"ad_verify_epoch": new_epoch})


# =========================
# User Eligibility Logic
# =========================

def _is_admin_id(user_id: int | None, admin_ids: Any = None) -> bool:
    if not user_id:
        return False
    uid = int(user_id)
    if admin_ids:
        try:
            if uid in {int(x) for x in admin_ids if str(x).lstrip("-").isdigit()}:
                return True
        except Exception:
            pass
    try:
        from info import ADMINS
        if uid in {int(x) for x in ADMINS if str(x).lstrip("-").isdigit()}:
            return True
    except Exception:
        pass
    return False


async def get_user_gate_requirement(
    user_id: int | None,
    *,
    admin_ids: Any = None,
    is_prime: bool = False,
    ignore_verify_pass: bool = False,
) -> str:
    """Determine gate requirement for user: `'none'`, `'verify'` (12h unlock), or `'file'` (quick gate)."""
    await load_runtime_config()
    if not is_ads_enabled():
        return "none"

    is_adm = _is_admin_id(user_id, admin_ids)
    if is_ads_admin_only():
        if not is_adm:
            return "none"
    else:
        if is_adm or is_prime:
            return "none"
        if user_id and await is_fresh_grace_user(int(user_id)):
            return "none"

    if not ignore_verify_pass and user_id and is_verify_gate_enabled():
        if not await has_active_verify_pass(int(user_id)):
            return "verify"

    # OnlineMP4 Adsterra Gate (Gate 2) is strictly per-file, never bypassed by 12h/24h verify passes
    return "file" if is_file_gate_enabled() else "none"


async def should_gate_user_with_ads(
    user_id: int | None,
    *,
    admin_ids: Any = None,
    is_prime: bool = False,
    ignore_verify_pass: bool = False,
) -> bool:
    """Determine whether file deep links for `user_id` require any ad gate (verification or per-file)."""
    mode = await get_user_gate_requirement(
        user_id,
        admin_ids=admin_ids,
        is_prime=is_prime,
        ignore_verify_pass=ignore_verify_pass,
    )
    return mode != "none"


def should_gate_user_with_ads_sync(
    user_id: int | None,
    *,
    admin_ids: Any = None,
    is_prime: bool = False,
) -> bool:
    """Synchronous variant using cached runtime snapshot + in-memory verify cache."""
    if not is_ads_enabled():
        return False
    is_adm = _is_admin_id(user_id, admin_ids)
    if is_ads_admin_only():
        if not is_adm:
            return False
    else:
        if is_adm or is_prime:
            return False

    if user_id and get_ads_frequency() in ("verify_12h", "verify_24h"):
        exp = _VERIFY_PASS_CACHE.get(int(user_id))
        if exp and exp > time.time():
            return False
    return True


# =========================
# Pending /admin Input State
# =========================

def set_pending_admin_input(bot_role: str, user_id: int, action: str, extra: Any = None, ttl_seconds: int = 300) -> None:
    _PENDING_ADMIN_INPUTS[(bot_role, int(user_id))] = {
        "action": action,
        "extra": extra,
        "expires_at": time.time() + ttl_seconds,
    }


def get_pending_admin_input(bot_role: str, user_id: int) -> dict[str, Any] | None:
    key = (bot_role, int(user_id))
    entry = _PENDING_ADMIN_INPUTS.get(key)
    if not entry:
        return None
    if time.time() > float(entry.get("expires_at", 0)):
        _PENDING_ADMIN_INPUTS.pop(key, None)
        return None
    return entry


def clear_pending_admin_input(bot_role: str, user_id: int) -> None:
    _PENDING_ADMIN_INPUTS.pop((bot_role, int(user_id)), None)
