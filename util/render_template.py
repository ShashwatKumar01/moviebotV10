"""Modern Stream, Download, Homepage & 1-Page Ad Gate Template Renderer for iMovies."""

from __future__ import annotations

import html as _html
import json
import logging
import urllib.parse

from util.human_readable import humanbytes
from util import ad_gate, runtime_config

logger = logging.getLogger(__name__)


def inject_ad_slots(html_text: str, *, include_ads: bool) -> str:
    """Replace `{{AD_*}}` placeholders with live Adsterra/Monetag snippets or empty strings."""
    if include_ads:
        snippets = runtime_config.get_ad_snippets()
        if not runtime_config.is_popunder_enabled():
            snippets["ad_head_script"] = ""
    else:
        snippets = {
            "ad_head_script": "",
            "ad_social_script": "",
            "ad_top_html": "",
            "ad_mid_html": "",
            "ad_bottom_html": "",
        }
    html_text = html_text.replace("{{AD_HEAD_SCRIPT}}", snippets.get("ad_head_script", ""))
    html_text = html_text.replace("{{AD_SOCIAL_SCRIPT}}", snippets.get("ad_social_script", ""))
    html_text = html_text.replace("{{AD_TOP_HTML}}", snippets.get("ad_top_html", ""))
    html_text = html_text.replace("{{AD_MID_HTML}}", snippets.get("ad_mid_html", ""))
    html_text = html_text.replace("{{AD_BOTTOM_HTML}}", snippets.get("ad_bottom_html", ""))
    return html_text


def _resolve_base_url(request=None) -> str:
    """Resolve the public base URL matching the incoming request protocol/host."""
    if request is not None:
        proto = (
            request.headers.get("X-Forwarded-Proto")
            or getattr(request, "scheme", None)
            or "https"
        ).split(",")[0].strip()
        host = (
            request.headers.get("X-Forwarded-Host")
            or request.headers.get("Host")
            or getattr(request, "host", None)
            or ""
        ).split(",")[0].strip()
        if host:
            return f"{proto}://{host}/"
    from info import URL
    return URL


def _resolve_entitlement_flags(msg_id: int | None, request=None) -> tuple[bool, bool]:
    """Return `(is_vip, is_fresh_grace)` verified via HMAC query tokens."""
    if request is None or msg_id is None:
        return False, False
    q = request.rel_url.query
    noad_tok = (q.get("noad") or "").strip()
    grace_tok = (q.get("grace") or "").strip()
    is_vip = ad_gate.verify_stream_privilege_token(msg_id, "noad", noad_tok)
    is_grace = (not is_vip) and ad_gate.verify_stream_privilege_token(msg_id, "grace", grace_tok)
    return is_vip, is_grace


def _resolve_file_bot_username() -> str:
    try:
        from utils import temp
        u = str(getattr(temp, "U_NAME", "") or "").strip().lstrip("@")
        if u:
            return u
    except Exception:
        pass
    import os
    return (os.environ.get("FILE_BOT_USERNAME") or "iMoviesMagic_Bot").strip().lstrip("@")


async def _should_show_web_ads(msg_id: int | None, request=None, *, is_vip: bool = False) -> bool:
    if is_vip:
        return False
    await runtime_config.load_runtime_config()
    if not runtime_config.is_ads_enabled() or not runtime_config.is_web_ads_enabled():
        return False
    if not runtime_config.is_ads_admin_only():
        return True
    if request is not None and msg_id is not None:
        adp = (request.rel_url.query.get("adp") or "").strip()
        if ad_gate.verify_stream_ad_token(msg_id, adp):
            return True
    return False


async def render_home_page(request=None) -> str:
    """Render clean OnlineMP4 homepage with optional live/preview ad slots."""
    await runtime_config.load_runtime_config()
    include_ads = False
    if runtime_config.is_ads_enabled():
        if not runtime_config.is_ads_admin_only():
            include_ads = True
        elif request is not None:
            adp = (request.rel_url.query.get("adp") or "").strip()
            include_ads = ad_gate.verify_home_ad_token(adp)

    with open("template/home.html", mode="r", encoding="utf-8") as f:
        html_text = f.read()
    return inject_ad_slots(html_text, include_ads=include_ads)


def render_legal_page(kind: str) -> str:
    """Render clean Privacy, Terms, or DMCA informational page for OnlineMP4."""
    pages = {
        "privacy": (
            "Privacy Policy",
            "<p>OnlineMP4 provides a browser HTML5 media player and stateless link utility. "
            "We do not sell personal data or require account registration.</p>"
            "<p>Standard server logs (IP address, browser user-agent, and request path) may be temporarily processed "
            "to prevent abuse and deliver requested pages. Third-party ad partners, when enabled, may use standard "
            "browser cookies or local storage subject to their respective privacy policies.</p>",
        ),
        "terms": (
            "Terms of Service",
            "<p>By accessing OnlineMP4, you agree to use browser playback tools and temporary transport links "
            "solely for lawful personal testing and authorized media playback.</p>"
            "<p>Automated scraping, bypassing rate limits, or hotlinking relay endpoints for third-party embeds is prohibited. "
            "Service availability is provided as-is without uptime guarantees.</p>",
        ),
        "dmca": (
            "DMCA / Copyright Notice",
            "<p>OnlineMP4 acts exclusively as a transient playback and link-relay utility and does not permanently "
            "store or archive third-party media files on web storage.</p>"
            "<p>If you are a copyright owner or authorized agent and believe a temporary link references protected material, "
            "please contact the administrator with the exact URL and authorization details for prompt review and blocking.</p>",
        ),
    }
    title, body = pages.get(kind, pages["terms"])
    safe_title = _html.escape(title)
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='UTF-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1.0'>"
        f"<title>{safe_title} | OnlineMP4</title>"
        "<style>body{font-family:system-ui,-apple-system,sans-serif;background:#0b0f19;color:#e2e8f0;"
        "margin:0;padding:2rem 1rem;line-height:1.7}main{max-width:740px;margin:0 auto;background:#141c2c;"
        "border:1px solid rgba(255,255,255,.08);border-radius:16px;padding:2rem}a{color:#60a5fa;text-decoration:none}"
        "h1{margin-top:0;font-size:1.6rem}</style></head><body><main>"
        f"<p><a href='/'>&larr; Back to OnlineMP4</a></p><h1>{safe_title}</h1>{body}"
        "</main></body></html>"
    )


async def render_gate_page(
    gate_token: str,
    gate_data: dict,
    *,
    file_name: str,
    file_size: str,
    file_bot_username: str,
    mode: str | None = None,
) -> str:
    """Render the single-page Gate (`/f/<token>` quick gate OR `/verify/<token>` 12h verification)."""
    await runtime_config.load_runtime_config()
    ads_on = runtime_config.is_ads_enabled()
    admin_only = runtime_config.is_ads_admin_only()
    is_preview = bool(gate_data.get("x"))
    caller_uid = int(gate_data.get("u") or 0)
    gate_mode = "verify" if ((mode or gate_data.get("m") or "").strip().lower() == "verify") else "file"

    is_admin_caller = False
    is_prime_caller = False
    is_grace_caller = False
    if caller_uid:
        try:
            from util.admin_panel import is_admin_user
            is_admin_caller = is_admin_user(caller_uid)
        except Exception:
            is_admin_caller = False
        is_prime_caller = await ad_gate.check_user_prime_safe(caller_uid)
        if not is_prime_caller:
            is_grace_caller = await runtime_config.is_fresh_grace_user(caller_uid)

    # Decide if ad scripts should render on this gate load
    if not ads_on or is_prime_caller:
        include_ads = False
    elif admin_only:
        include_ads = bool(is_preview or is_admin_caller)
    else:
        include_ads = not is_grace_caller

    timer_s = 0 if gate_mode == "verify" else runtime_config.get_ads_timer_seconds()
    verify_hours = runtime_config.get_verify_pass_hours()
    snippets = runtime_config.get_ad_snippets()
    direct_link = snippets.get("ad_direct_link", "") if (include_ads and gate_mode == "file") else ""

    safe_bot = (file_bot_username or _resolve_file_bot_username() or "iMoviesMagic_Bot").strip().lstrip("@")
    instant_bot_url = ""
    challenge_token = ""
    if not include_ads:
        # Ads disabled or user is VIP/Fresh-Grace/non-admin in test mode -> instant unlock
        unlock_id = await ad_gate.mint_unlock_token(gate_data)
        prefix = "gv_" if gate_mode == "verify" else "go_"
        instant_bot_url = f"https://t.me/{safe_bot}?start={prefix}{unlock_id}"
    else:
        # Monetag Verify unlocks automatically after SDK completes (0s server wait);
        # OnlineMP4 File Gate enforces configured ads_timer_seconds.
        challenge_token = ad_gate.create_render_challenge(gate_token, timer_s)

    test_badge = (
        '<span class="pill test"><i class="fa-solid fa-flask"></i> Admin Test Preview</span>'
        if (include_ads and admin_only)
        else ""
    )

    template_path = "template/verify.html" if gate_mode == "verify" else "template/gate.html"
    with open(template_path, mode="r", encoding="utf-8") as f:
        html_text = f.read()

    safe_name = _html.escape(file_name or "Media File Package")
    safe_size = _html.escape(file_size or "Ready")

    if gate_mode == "verify":
        badge_txt = f"{verify_hours}h Verification"
        scroll_txt = "Verifying Access..."
        gen_txt = "Verify Now"
        unlock_txt = "Continue in Bot"
        notice_html = (
            f"We won't ask for verification again for the next "
            f"<strong>{verify_hours} hours</strong>. Your support keeps this bot free!"
        )
        timer_hint_html = '<i class="fa-solid fa-bolt"></i> Automatic verification'
    else:
        badge_txt = "Fast Direct Link"
        scroll_txt = "Scroll Down to Get File"
        gen_txt = "Tap to Generate File Link"
        unlock_txt = "Your File Link Here"
        notice_html = "2 quick steps &bull; Tap below and claim your movie file in Telegram."
        timer_hint_html = (
            '<i class="fa-solid fa-bolt"></i> <span class="sec">Instant unlock</span> right after tap'
            if timer_s <= 0
            else f'<i class="fa-regular fa-clock"></i> Unlocking in <span class="sec">{timer_s}s</span> after tap'
        )

    join_prem_url = f"https://t.me/{safe_bot}?start=premium"

    html_text = html_text.replace("{{PAGE_TITLE}}", safe_name)
    html_text = html_text.replace("{{FILE_NAME}}", safe_name)
    html_text = html_text.replace("{{FILE_SIZE}}", safe_size)
    html_text = html_text.replace("{{TEST_BADGE}}", test_badge)
    html_text = html_text.replace("{{GATE_BADGE_TEXT}}", badge_txt)
    html_text = html_text.replace("{{VERIFY_HOURS}}", str(verify_hours))
    html_text = html_text.replace("{{SCROLL_BTN_TEXT}}", scroll_txt)
    html_text = html_text.replace("{{GENERATE_BTN_TEXT}}", gen_txt)
    html_text = html_text.replace("{{UNLOCK_BTN_TEXT}}", unlock_txt)
    html_text = html_text.replace("{{GATE_NOTICE_HTML}}", notice_html)
    html_text = html_text.replace("{{TIMER_HINT_HTML}}", timer_hint_html)
    html_text = html_text.replace("{{JOIN_PREMIUM_URL}}", _html.escape(join_prem_url))
    html_text = html_text.replace("{{TIMER_SECONDS}}", str(timer_s))
    html_text = html_text.replace("{{CHALLENGE_JSON}}", json.dumps(challenge_token))
    html_text = html_text.replace("{{DIRECT_LINK_JSON}}", json.dumps(direct_link))
    html_text = html_text.replace("{{INSTANT_BOT_JSON}}", json.dumps(instant_bot_url))
    html_text = html_text.replace("{{SCROLL_STEP_STYLE}}", "display: none;" if instant_bot_url else "")
    html_text = html_text.replace("{{STEP_START_STYLE}}", "display: none;" if instant_bot_url else "")
    html_text = html_text.replace("{{UNLOCK_STYLE}}", "display: block;" if instant_bot_url else "display: none;")
    html_text = html_text.replace("{{INSTANT_BOT_HREF}}", _html.escape(instant_bot_url or "#"))

    if gate_mode == "verify":
        monetag_script = runtime_config.get_monetag_sdk_script() if include_ads else ""
        monetag_fn = runtime_config.get_monetag_sdk_fn() if monetag_script else ""
        html_text = html_text.replace("{{MONETAG_HEAD_SCRIPT}}", monetag_script)
        html_text = html_text.replace("{{MONETAG_SDK_FN_JSON}}", json.dumps(monetag_fn))
        html_text = html_text.replace("{{ADS_ON_JSON}}", json.dumps(bool(include_ads)))
        return html_text

    return inject_ad_slots(html_text, include_ads=include_ads)


async def render_page(id: int | str, secure_hash: str, request=None) -> str:
    """Render modern cinema stream player (req.html) or fast download page (dl.html)."""
    from info import LOG_CHANNEL
    from lazybot import LazyPrincessBot
    from util.file_properties import get_file_ids
    from server.exceptions import InvalidHash

    file_data = await get_file_ids(LazyPrincessBot, int(LOG_CHANNEL), int(id))
    if not file_data or file_data.unique_id[:6] != secure_hash:
        logger.debug("Invalid hash %s for message ID %s", secure_hash, id)
        raise InvalidHash

    base_url = _resolve_base_url(request)
    src = urllib.parse.urljoin(base_url, f"{secure_hash}{str(id)}")
    mime = (getattr(file_data, "mime_type", "") or "").lower()
    tag = mime.split("/")[0].strip() if "/" in mime else "video"
    if tag not in ("video", "audio"):
        tag = "file"

    file_name = getattr(file_data, "file_name", None) or "Media File"
    raw_size = getattr(file_data, "file_size", 0) or 0
    file_size = humanbytes(raw_size) if raw_size > 0 else "Unknown"

    if tag in ("video", "audio"):
        template_path = "template/req.html"
        heading = f"{'Watch' if tag == 'video' else 'Listen'} {file_name}"
    else:
        template_path = "template/dl.html"
        heading = f"Download {file_name}"

    with open(template_path, mode="r", encoding="utf-8") as r:
        html = r.read()

    # Omit explicit type="video/x-matroska" because Chrome/WebView rejects MKV MIME up front
    # even when the container holds playable H.264/AAC streams.
    resolved_mime = mime if mime else ("video/mp4" if tag == "video" else "audio/mp3")
    if resolved_mime in ("video/x-matroska", "application/octet-stream"):
        type_attr = ""
    else:
        type_attr = f'type="{resolved_mime}"'

    # Fill template placeholders (HTML-escape dynamic file metadata cleanly)
    file_token = f"{secure_hash}{str(id)}"
    encoded_name = urllib.parse.quote_plus(file_name or "Media_File")
    attachment_dl_url = urllib.parse.urljoin(base_url, f"{str(id)}/{encoded_name}?hash={secure_hash}")

    is_vip, is_grace = _resolve_entitlement_flags(int(id), request)
    show_web_ads = await _should_show_web_ads(int(id), request=request, is_vip=is_vip)
    is_webapp = bool(
        request
        and (request.rel_url.query.get("webapp") or "").strip().lower() in ("1", "true", "yes")
    )

    dl_qs_parts = [f"hash={secure_hash}"]
    if request:
        adp_val = (request.rel_url.query.get("adp") or "").strip()
        if adp_val and not is_vip:
            dl_qs_parts.append(f"adp={urllib.parse.quote_plus(adp_val)}")
    if is_vip:
        dl_qs_parts.append(f"noad={ad_gate.create_stream_privilege_token(id, 'noad')}")
    elif is_grace:
        dl_qs_parts.append(f"grace={ad_gate.create_stream_privilege_token(id, 'grace')}")

    dl_page_url = (
        urllib.parse.urljoin(base_url, f"dl/{str(id)}/{encoded_name}?{'&'.join(dl_qs_parts)}")
        if (runtime_config.is_dl_page_enabled() and not is_vip and show_web_ads)
        else ""
    )
    bot_uname = _resolve_file_bot_username()
    join_prem_url = f"https://t.me/{bot_uname}?start=premium"

    monetag_script = ""
    monetag_fn = ""
    if is_webapp and show_web_ads and not is_vip and not is_grace:
        monetag_script = runtime_config.get_monetag_sdk_script()
        if monetag_script:
            monetag_fn = runtime_config.get_monetag_sdk_fn()

    html = html.replace("{{HEADING}}", _html.escape(heading))
    html = html.replace("{{FILE_NAME}}", _html.escape(file_name))
    html = html.replace("{{SRC}}", src)
    html = html.replace("{{DL_URL}}", attachment_dl_url)
    html = html.replace("{{DL_PAGE_URL_JSON}}", json.dumps(dl_page_url))
    html = html.replace("{{JOIN_PREMIUM_URL}}", _html.escape(join_prem_url))
    html = html.replace("{{JOIN_PREMIUM_URL_JSON}}", json.dumps(join_prem_url))
    html = html.replace("{{JOIN_PREMIUM_STYLE}}", "display: none;" if is_vip else "")
    html = html.replace("{{VIP_BADGE_STYLE}}", "display: inline-flex;" if is_vip else "display: none;")
    html = html.replace("{{IS_VIP_JSON}}", json.dumps(is_vip))
    html = html.replace("{{IS_GRACE_JSON}}", json.dumps(is_grace))
    html = html.replace("{{PLAYER_TIMED_AD_JSON}}", json.dumps(bool(runtime_config.is_player_timed_ad_enabled() and not is_vip and not is_grace and show_web_ads)))
    html = html.replace("{{PLAYER_FIRST_AD_SEC}}", str(runtime_config.get_player_first_ad_seconds()))
    html = html.replace("{{PLAYER_REPEAT_AD_SEC}}", str(runtime_config.get_player_repeat_ad_seconds()))
    html = html.replace("{{PLAYER_FS_AD_JSON}}", json.dumps(bool(runtime_config.is_player_fullscreen_ad_enabled() and not is_vip and not is_grace and show_web_ads)))
    html = html.replace("{{PLAYER_DL_AD_JSON}}", json.dumps(bool(runtime_config.is_player_download_ad_enabled() and not is_vip and not is_grace and show_web_ads)))
    html = html.replace("{{FILE_TOKEN}}", file_token)
    html = html.replace("{{FILE_SIZE}}", _html.escape(file_size))
    html = html.replace("{{MIME_TYPE}}", _html.escape(resolved_mime))
    html = html.replace("{{TYPE_ATTR}}", type_attr)
    html = html.replace("{{TAG}}", tag)
    html = html.replace("<tag", f"<{tag}").replace("</tag>", f"</{tag}>")

    html = html.replace("{{MONETAG_HEAD_SCRIPT}}", monetag_script)
    html = html.replace("{{MONETAG_SDK_FN_JSON}}", json.dumps(monetag_fn))
    html = html.replace("{{IS_WEBAPP_JSON}}", json.dumps(is_webapp))

    # Inside Telegram Mini App with Monetag SDK active, keep webview crisp without conflicting web popunders
    include_web_ads = bool(show_web_ads and not is_vip and not (is_webapp and monetag_script))
    return inject_ad_slots(html, include_ads=include_web_ads)


async def render_dl_page(id: int | str, secure_hash: str, request=None) -> str:
    """Render Adsterra-monetized OnlineMP4 download landing page (`/dl/<id>/<name>`) with real attachment CTA."""
    from info import LOG_CHANNEL
    from lazybot import LazyPrincessBot
    from util.file_properties import get_file_ids
    from server.exceptions import InvalidHash

    file_data = await get_file_ids(LazyPrincessBot, int(LOG_CHANNEL), int(id))
    if not file_data or file_data.unique_id[:6] != secure_hash:
        raise InvalidHash

    base_url = _resolve_base_url(request)
    file_name = getattr(file_data, "file_name", None) or "Media File"
    raw_size = getattr(file_data, "file_size", 0) or 0
    file_size = humanbytes(raw_size) if raw_size > 0 else "Ready"
    encoded_name = urllib.parse.quote_plus(file_name)
    attachment_url = urllib.parse.urljoin(base_url, f"{str(id)}/{encoded_name}?hash={secure_hash}")

    is_vip, _ = _resolve_entitlement_flags(int(id), request)
    show_web_ads = await _should_show_web_ads(int(id), request=request, is_vip=is_vip)
    bot_uname = _resolve_file_bot_username()
    join_prem_url = f"https://t.me/{bot_uname}?start=premium"

    with open("template/dl.html", mode="r", encoding="utf-8") as r:
        html = r.read()

    html = html.replace("{{HEADING}}", _html.escape(f"Download {file_name}"))
    html = html.replace("{{FILE_NAME}}", _html.escape(file_name))
    html = html.replace("{{FILE_SIZE}}", _html.escape(file_size))
    html = html.replace("{{SRC}}", attachment_url)
    html = html.replace("{{JOIN_PREMIUM_URL}}", _html.escape(join_prem_url))
    html = html.replace("{{JOIN_PREMIUM_STYLE}}", "display: none;" if is_vip else "")
    return inject_ad_slots(html, include_ads=show_web_ads)
