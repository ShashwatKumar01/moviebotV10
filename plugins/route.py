# Taken from megadlbot_oss <https://github.com/eyaadh/megadlbot_oss/blob/master/mega/webserver/routes.py>
# Thanks to Eyaadh <https://github.com/eyaadh>
# Credit @LazyDeveloper.
# Please Don't remove credit.
# Born to make history @LazyDeveloper !
# Thank you LazyDeveloper for helping us in this Journey
# 🥰  Thank you for giving me credit @LazyDeveloperr  🥰
# for any error please contact me -> telegram@LazyDeveloperr or insta @LazyDeveloperr 


import asyncio
import logging
import mimetypes
import os
import re
import secrets
import time
import urllib.parse
from aiohttp import web
from aiohttp.http_exceptions import BadStatusLine
from lazybot import multi_clients, work_loads, LazyPrincessBot
from server.exceptions import FIleNotFound, InvalidHash
from zzint import StartTime, __version__
from util.custom_dl import ByteStreamer
from util.media_probe import (
    build_hls_playlist,
    build_hls_segment_cmd,
    build_subtitle_vtt_cmd,
    build_transcode_cmd,
    detect_mkv_audio_markers,
    extract_sibling_lookup_parts,
    get_ffmpeg_exe,
    parse_ffmpeg_probe_output,
    rank_sibling_quality_candidates,
)
from util.range_utils import calculate_range_chunks, select_chunk_size
from util.time_format import get_readable_time
from util.render_template import (
    _resolve_base_url,
    render_dl_page,
    render_gate_page,
    render_home_page,
    render_legal_page,
    render_page,
)
from util import ad_gate, stream_helper
from util.human_readable import humanbytes
from info import *


routes = web.RouteTableDef()
class_cache = {}
_PROBE_CACHE: dict[int, dict] = {}
_SUBTITLE_CACHE: dict[tuple[int, int], str] = {}
_HLS_SEGMENT_SECONDS = 10
# Limit live libx264 re-encoding to 1 worker so Koyeb Free (512MB RAM) never OOMs.
_VIDEO_TRANSCODE_SEM = asyncio.Semaphore(1)


def _parse_token_str(token: str) -> tuple[int, str]:
    match = re.search(r"^([a-zA-Z0-9_-]{6})(\d+)$", token or "")
    if not match:
        raise FIleNotFound
    return int(match.group(2)), match.group(1)


def _extract_id_and_hash(request: web.Request) -> tuple[int, str, bool]:
    """Parse (message_id, secure_hash, is_named_download) from path + query string.
    Raises FIleNotFound if the path does not match a valid file route.
    """
    path = request.match_info.get("path", "")
    match = re.search(r"^([a-zA-Z0-9_-]{6})(\d+)$", path)
    if match:
        return int(match.group(2)), match.group(1), False

    id_match = re.search(r"^(\d+)(?:/(.+))?$", path)
    if not id_match:
        raise FIleNotFound
    msg_id = int(id_match.group(1))
    secure_hash = (request.rel_url.query.get("hash") or "").strip()
    is_named_download = bool(id_match.group(2))
    return msg_id, secure_hash, is_named_download


def _safe_content_disposition(disposition: str, file_name: str) -> str:
    """Build an ASCII-safe + RFC 5987 UTF-8 Content-Disposition header value."""
    clean_name = re.sub(r'[\r\n"]+', "_", file_name or "file")
    ascii_name = clean_name.encode("ascii", "ignore").decode("ascii").strip() or "file"
    utf8_name = urllib.parse.quote(clean_name, safe="")
    return f'{disposition}; filename="{ascii_name}"; filename*=UTF-8\'\'{utf8_name}'


def _status_payload() -> dict:
    bot_uname = str(getattr(LazyPrincessBot, "username", "") or "").lstrip("@")
    return {
        "server_status": "running",
        "uptime": get_readable_time(time.time() - StartTime),
        "telegram_bot": f"@{bot_uname}" if bot_uname else "",
        "connected_bots": len(multi_clients),
        "loads": dict(
            ("bot" + str(c + 1), l)
            for c, (_, l) in enumerate(
                sorted(work_loads.items(), key=lambda x: x[1], reverse=True)
            )
        ),
        "version": __version__,
    }


def _resolve_file_bot_username() -> str:
    try:
        from utils import temp
        u = str(getattr(temp, "U_NAME", "") or "").strip().lstrip("@")
        if u:
            return u
    except Exception:
        pass
    bot_uname = str(getattr(LazyPrincessBot, "username", "") or "").strip().lstrip("@")
    if bot_uname:
        return bot_uname
    return (os.environ.get("FILE_BOT_USERNAME") or "iMoviesMagic_Bot").strip().lstrip("@")


@routes.get("/", allow_head=True)
async def root_route_handler(request: web.Request):
    if request.method == "HEAD":
        return web.Response(status=200, content_type="text/html")
    html_text = await render_home_page(request=request)
    return web.Response(
        text=html_text,
        content_type="text/html",
        headers={"Cache-Control": "no-store"},
    )


@routes.get("/health", allow_head=True)
@routes.get("/api/status", allow_head=True)
async def health_route_handler(request: web.Request):
    return web.json_response(_status_payload())


@routes.get("/privacy", allow_head=True)
async def privacy_route_handler(request: web.Request):
    return web.Response(text=render_legal_page("privacy"), content_type="text/html")


@routes.get("/terms", allow_head=True)
async def terms_route_handler(request: web.Request):
    return web.Response(text=render_legal_page("terms"), content_type="text/html")


@routes.get("/dmca", allow_head=True)
async def dmca_route_handler(request: web.Request):
    return web.Response(text=render_legal_page("dmca"), content_type="text/html")


async def _render_gate_route(request: web.Request, *, mode: str):
    token = (request.match_info.get("token") or "").strip()
    gate_data = ad_gate.decode_gate_token(token)
    if not gate_data:
        err_html = (
            "<!DOCTYPE html><html><head><meta charset='UTF-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Link Expired | OnlineMP4</title>"
            "<style>body{font-family:system-ui,sans-serif;background:#0b0f19;color:#e2e8f0;"
            "display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:1rem}"
            ".box{max-width:440px;background:#151e30;border:1px solid rgba(255,255,255,.08);"
            "border-radius:16px;padding:1.75rem;text-align:center}a{color:#60a5fa}</style></head>"
            "<body><div class='box'><h2>Link Expired or Invalid</h2>"
            "<p>Please return to the Telegram bot and tap the file button again to generate a fresh link.</p>"
            "</div></body></html>"
        )
        return web.Response(status=410, text=err_html, content_type="text/html")

    if request.method == "HEAD":
        return web.Response(status=200, content_type="text/html")

    target_type = str(gate_data.get("k") or "file")
    target_id = str(gate_data.get("v") or "")
    file_name = "Media File Package"
    file_size = "Ready"

    if target_type in ("file", "files") and target_id:
        try:
            from database.ia_filterdb import get_file_details
            files_ = await get_file_details(target_id)
            if files_:
                fobj = files_[0]
                file_name = getattr(fobj, "file_name", None) or file_name
                raw_sz = getattr(fobj, "file_size", 0) or 0
                if raw_sz > 0:
                    file_size = humanbytes(raw_sz)
        except Exception as exc:
            logging.debug("Gate metadata lookup skipped: %s", exc)
    elif target_type == "allfiles":
        file_name = "Complete File Bundle"
        file_size = "Multi-File"
    elif target_type in ("batch", "dstore"):
        file_name = "Batch Media Collection"
        file_size = "Multi-File"
    elif target_type == "test":
        file_name = "OnlineMP4 Test Verification Link"
        file_size = "Demo"

    html_text = await render_gate_page(
        token,
        gate_data,
        file_name=file_name,
        file_size=file_size,
        file_bot_username=_resolve_file_bot_username(),
        mode=mode,
    )
    return web.Response(
        text=html_text,
        content_type="text/html",
        headers={"Cache-Control": "no-store"},
    )


@routes.get(r"/f/{token}", allow_head=True)
async def gate_page_handler(request: web.Request):
    return await _render_gate_route(request, mode="file")


@routes.get(r"/verify/{token}", allow_head=True)
async def verify_page_handler(request: web.Request):
    return await _render_gate_route(request, mode="verify")


@routes.post("/api/gate-unlock")
async def gate_unlock_api_handler(request: web.Request):
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid JSON body."}, status=400)

    challenge = str((body or {}).get("challenge") or "").strip()
    ok, gate_data, wait_remaining = ad_gate.verify_render_challenge(challenge)
    if not ok:
        if wait_remaining > 0:
            return web.json_response(
                {
                    "ok": False,
                    "wait_seconds": wait_remaining,
                    "error": f"Please wait {wait_remaining} more second(s).",
                },
                status=429,
            )
        return web.json_response(
            {
                "ok": False,
                "error": "Session expired or invalid. Please click the file button again in Telegram.",
            },
            status=400,
        )

    unlock_id = await ad_gate.mint_unlock_token(gate_data)
    file_bot = _resolve_file_bot_username()
    is_verify = str(gate_data.get("m") or "") == "verify"
    prefix = "gv_" if is_verify else "go_"
    bot_url = f"https://t.me/{file_bot}?start={prefix}{unlock_id}"

    auto_dispatched = False
    uid = int(gate_data.get("u") or 0)
    if is_verify and uid > 0 and getattr(LazyPrincessBot, "is_connected", False) is True:
        status, tok = await ad_gate.consume_unlock_token(unlock_id, uid)
        if status == "ok" and tok:
            auto_dispatched = True

            async def _push_verified_step() -> None:
                try:
                    from plugins.commands import complete_verify_and_advance
                    await complete_verify_and_advance(
                        LazyPrincessBot,
                        uid,
                        "Friend",
                        str(tok.get("target_type") or "file"),
                        str(tok.get("target_id") or ""),
                        protect=bool(tok.get("protect")),
                    )
                except Exception as exc:
                    logging.warning("Background verify dispatch failed: %s", exc)

            stream_helper.schedule_background_task(_push_verified_step())

    return web.json_response(
        {"ok": True, "auto_dispatched": auto_dispatched, "bot_url": "" if auto_dispatched else bot_url},
        headers={"Cache-Control": "no-store"},
    )


@routes.get(r"/dl/{path:.+}", allow_head=True)
async def download_landing_handler(request: web.Request):
    try:
        id, secure_hash, _ = _extract_id_and_hash(request)
        if not secure_hash:
            raise InvalidHash
        if request.method == "HEAD":
            return web.Response(status=200, content_type="text/html")
        return web.Response(
            text=await render_dl_page(id, secure_hash, request=request),
            content_type="text/html",
            headers={"Cache-Control": "no-store"},
        )
    except InvalidHash as e:
        raise web.HTTPForbidden(text=e.message)
    except FIleNotFound as e:
        raise web.HTTPNotFound(text=e.message)
    except (AttributeError, BadStatusLine, ConnectionResetError):
        raise web.HTTPNotFound(text="Not Found")
    except Exception as e:
        logging.critical("download_landing_handler error: %s", e, exc_info=True)
        raise web.HTTPInternalServerError(text=str(e))


@routes.get(r"/watch/{path:.+}", allow_head=True)
async def watch_handler(request: web.Request):
    try:
        id, secure_hash, _ = _extract_id_and_hash(request)
        if not secure_hash:
            raise InvalidHash
        return web.Response(
            text=await render_page(id, secure_hash, request=request),
            content_type="text/html",
        )
    except InvalidHash as e:
        raise web.HTTPForbidden(text=e.message)
    except FIleNotFound as e:
        raise web.HTTPNotFound(text=e.message)
    except (AttributeError, BadStatusLine, ConnectionResetError):
        raise web.HTTPNotFound(text="Not Found")
    except Exception as e:
        logging.critical("watch_handler error: %s", e, exc_info=True)
        raise web.HTTPInternalServerError(text=str(e))


def _local_source_url(request: web.Request, secure_hash: str, msg_id: int) -> str:
    """Resolve the local loopback HTTP URL for internal FFmpeg reads without extra TLS hop."""
    port = os.environ.get("PORT", "8080")
    try:
        sockname = request.transport.get_extra_info("sockname") if request.transport else None
        if isinstance(sockname, (tuple, list)) and len(sockname) >= 2 and sockname[1]:
            port = str(sockname[1])
    except Exception:
        pass
    return f"http://127.0.0.1:{port}/{secure_hash}{msg_id}"


async def _get_verified_streamer(msg_id: int, secure_hash: str):
    """Select the least-loaded client, build ByteStreamer, and verify file hash."""
    if not work_loads or not multi_clients:
        raise web.HTTPServiceUnavailable(text="Stream clients are initializing, please retry.")

    index = min(work_loads, key=work_loads.get)
    faster_client = multi_clients[index]
    tg_connect = class_cache.get(faster_client)
    if tg_connect is None:
        tg_connect = ByteStreamer(faster_client)
        class_cache[faster_client] = tg_connect

    file_id = await tg_connect.get_file_properties(msg_id)
    if not file_id or file_id.unique_id[:6] != secure_hash:
        logging.debug(f"Invalid hash for message with ID {msg_id}")
        raise InvalidHash
    return index, tg_connect, file_id


async def _fetch_sibling_qualities(file_name: str, current_size: int = 0) -> list[dict]:
    """Query indexed DB siblings for the same title/year/episode across resolutions."""
    parts = extract_sibling_lookup_parts(file_name or "")
    q = parts.get("search_query") or ""
    if not q or len(q) < 2:
        return []
    try:
        from database.ia_filterdb import get_search_batch
        docs = await asyncio.wait_for(get_search_batch(q, max_results=25), timeout=2.0)
        ranked = rank_sibling_quality_candidates(file_name, docs or [], current_size=current_size)
        return [
            {
                "quality": item["quality"].upper(),
                "file_id": item["file_id"],
                "size": humanbytes(item["file_size"]) if item["file_size"] > 0 else "",
                "current": bool(item["current"]),
            }
            for item in ranked
        ]
    except Exception as exc:
        logging.debug("Sibling quality lookup skipped: %s", exc)
        return []


async def _probe_or_cached(
    request: web.Request,
    msg_id: int,
    secure_hash: str,
    index: int,
    tg_connect: ByteStreamer,
    file_id,
    *,
    include_qualities: bool = True,
) -> dict:
    """Return cached or freshly probed codec/track/duration metadata for msg_id."""
    ffmpeg_exe = get_ffmpeg_exe()
    f_name = getattr(file_id, "file_name", "") or ""
    f_size = int(getattr(file_id, "file_size", 0) or 0)

    cached = _PROBE_CACHE.get(msg_id)
    if cached is not None:
        if include_qualities and cached.get("qualities") is None:
            cached["qualities"] = await _fetch_sibling_qualities(f_name, current_size=f_size)
        return cached

    info: dict = {
        "duration": None,
        "video_codec": "",
        "audio_codecs": [],
        "needs_aac": False,
        "audio_tracks": [],
        "subtitle_tracks": [],
    }

    if ffmpeg_exe:
        source_url = _local_source_url(request, secure_hash, msg_id)
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                ffmpeg_exe,
                "-hide_banner",
                "-analyzeduration",
                "1000000",
                "-probesize",
                "524288",
                "-i",
                source_url,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=12.0)
            info = parse_ffmpeg_probe_output(stderr_bytes.decode("utf-8", errors="replace"))
        except Exception as exc:
            logging.debug("FFmpeg probe failed for %s: %s", msg_id, exc)
            if proc and proc.returncode is None:
                proc.kill()
                try:
                    await proc.wait()
                except Exception:
                    pass

    # Fallback: inspect MKV/EBML header directly if FFmpeg did not detect audio codecs
    if not info.get("audio_codecs"):
        header_buf = bytearray()
        body_gen = tg_connect.yield_file(file_id, index, 0, 0, 65536, 1, 65536, msg_id=msg_id)
        try:
            async for chunk in body_gen:
                header_buf.extend(chunk)
                if len(header_buf) >= 65536:
                    break
        except Exception as exc:
            logging.debug("Header fallback probe failed for %s: %s", msg_id, exc)
        finally:
            try:
                await body_gen.aclose()
            except Exception:
                pass

        if header_buf:
            fallback_info = detect_mkv_audio_markers(bytes(header_buf))
            if fallback_info.get("audio_codecs"):
                info["audio_codecs"] = fallback_info["audio_codecs"]
                info["needs_aac"] = fallback_info["needs_aac"]
                info["audio_tracks"] = fallback_info.get("audio_tracks", [])
            if not info.get("video_codec"):
                info["video_codec"] = fallback_info.get("video_codec", "")

    info["qualities"] = (
        await _fetch_sibling_qualities(f_name, current_size=f_size)
        if include_qualities
        else None
    )

    if len(_PROBE_CACHE) > 500:
        _PROBE_CACHE.clear()
    _PROBE_CACHE[msg_id] = info
    return info


@routes.get(r"/probe/{path:.+}")
async def probe_handler(request: web.Request):
    try:
        msg_id, secure_hash, _ = _extract_id_and_hash(request)
        if not secure_hash:
            raise InvalidHash

        index, tg_connect, file_id = await _get_verified_streamer(msg_id, secure_hash)
        can_transcode = bool(get_ffmpeg_exe())
        info = await _probe_or_cached(
            request, msg_id, secure_hash, index, tg_connect, file_id, include_qualities=True
        )
        return web.json_response({**info, "can_transcode": can_transcode})
    except InvalidHash as e:
        raise web.HTTPForbidden(text=e.message)
    except FIleNotFound as e:
        raise web.HTTPNotFound(text=e.message)
    except web.HTTPException:
        raise
    except Exception as e:
        logging.warning("probe_handler error: %s", e)
        return web.json_response({
            "duration": None,
            "video_codec": "",
            "audio_codecs": [],
            "needs_aac": False,
            "audio_tracks": [],
            "subtitle_tracks": [],
            "qualities": [],
            "can_transcode": False,
        })


def _parse_compat_query(request: web.Request, *, default_height: int = 480) -> tuple[float, int, str, int]:
    """Parse common compatibility streaming query params: (start_sec, audio_idx, v_mode, max_height)."""
    q = request.rel_url.query
    try:
        start_sec = max(0.0, float(q.get("t") or "0"))
    except ValueError:
        start_sec = 0.0
    try:
        audio_idx = max(0, min(15, int(q.get("a") or "0")))
    except ValueError:
        audio_idx = 0
    v_raw = (q.get("v") or "copy").strip().lower()
    video_codec_mode = "h264" if v_raw in ("h264", "x264") else "copy"
    raw_h = q.get("h")
    if raw_h:
        try:
            max_height = max(240, min(720, int(raw_h)))
        except ValueError:
            max_height = default_height
    else:
        max_height = 480 if video_codec_mode == "h264" and default_height == 0 else default_height
    return start_sec, audio_idx, video_codec_mode, max_height


async def _stream_ffmpeg_pipe(
    request: web.Request,
    cmd: list[str],
    headers: dict[str, str],
    *,
    error_text: str,
    acquire_sem: asyncio.Semaphore | None = None,
    sem_timeout: float = 3.0,
    busy_text: str = "Server busy with another transcode stream. Please retry.",
) -> web.StreamResponse:
    """Spawn FFmpeg stdout pipe and stream chunks safely with process & semaphore cleanup."""
    proc = None
    sem_acquired = False
    try:
        if acquire_sem is not None:
            try:
                await asyncio.wait_for(acquire_sem.acquire(), timeout=sem_timeout)
                sem_acquired = True
            except asyncio.TimeoutError:
                return web.Response(status=503, text=busy_text)

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        first_chunk = await asyncio.wait_for(proc.stdout.read(32768), timeout=25.0)
        if not first_chunk:
            err_msg = ""
            try:
                err_bytes = await asyncio.wait_for(proc.stderr.read(), timeout=2.0)
                err_msg = err_bytes.decode("utf-8", errors="replace").strip()
            except Exception:
                pass
            logging.error("%s: %s", error_text, err_msg)
            return web.Response(status=502, text=error_text)

        resp = web.StreamResponse(status=200, headers=headers)
        await resp.prepare(request)
        await resp.write(first_chunk)
        while True:
            chunk = await proc.stdout.read(65536)
            if not chunk:
                break
            await resp.write(chunk)
        await resp.write_eof()
        return resp
    except (BadStatusLine, ConnectionResetError, ConnectionError, asyncio.CancelledError):
        return web.Response(status=499)
    finally:
        if proc and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
        if sem_acquired and acquire_sem is not None:
            acquire_sem.release()


@routes.get(r"/transcode/{path:.+}", allow_head=True)
async def transcode_handler(request: web.Request):
    try:
        msg_id, secure_hash, _ = _extract_id_and_hash(request)
        if not secure_hash:
            raise InvalidHash

        index, tg_connect, file_id = await _get_verified_streamer(msg_id, secure_hash)
        ffmpeg_exe = get_ffmpeg_exe()
        if not ffmpeg_exe:
            return web.Response(status=501, text="FFmpeg is not installed on this server.")

        start_sec, audio_idx, video_codec_mode, max_height = _parse_compat_query(request, default_height=480)
        headers = {
            "Content-Type": "video/mp4",
            "Cache-Control": "no-store",
            "Access-Control-Allow-Origin": "*",
        }
        if request.method == "HEAD":
            return web.Response(status=200, headers=headers)

        info = await _probe_or_cached(
            request, msg_id, secure_hash, index, tg_connect, file_id, include_qualities=False
        )
        source_url = _local_source_url(request, secure_hash, msg_id)
        cmd = build_transcode_cmd(
            ffmpeg_exe,
            source_url,
            start_sec=start_sec,
            audio_index=audio_idx,
            video_codec_mode=video_codec_mode,
            max_height=max_height,
            source_video_codec=info.get("video_codec", ""),
        )
        return await _stream_ffmpeg_pipe(
            request,
            cmd,
            headers,
            error_text="Audio/video compatibility transcode failed.",
            acquire_sem=_VIDEO_TRANSCODE_SEM if video_codec_mode == "h264" else None,
            sem_timeout=3.0,
            busy_text="Server busy with another H.264 compatibility stream. Retry or use VLC/MX Player.",
        )
    except InvalidHash as e:
        raise web.HTTPForbidden(text=e.message)
    except FIleNotFound as e:
        raise web.HTTPNotFound(text=e.message)
    except web.HTTPException:
        raise
    except Exception as e:
        logging.critical("transcode_handler error: %s", e, exc_info=True)
        return web.Response(status=500, text=str(e))


@routes.get(r"/subtitle/{path:.+}", allow_head=True)
async def subtitle_handler(request: web.Request):
    proc = None
    try:
        msg_id, secure_hash, _ = _extract_id_and_hash(request)
        if not secure_hash:
            raise InvalidHash
        await _get_verified_streamer(msg_id, secure_hash)

        ffmpeg_exe = get_ffmpeg_exe()
        if not ffmpeg_exe:
            return web.Response(status=501, text="FFmpeg is not installed on this server.")

        try:
            sub_idx = max(0, min(30, int(request.rel_url.query.get("s") or "0")))
        except ValueError:
            sub_idx = 0

        headers = {
            "Content-Type": "text/vtt; charset=utf-8",
            "Access-Control-Allow-Origin": "*",
            "Cache-Control": "public, max-age=3600",
        }
        if request.method == "HEAD":
            return web.Response(status=200, headers=headers)

        cache_key = (msg_id, sub_idx)
        cached_vtt = _SUBTITLE_CACHE.get(cache_key)
        if cached_vtt:
            return web.Response(text=cached_vtt, headers=headers)

        source_url = _local_source_url(request, secure_hash, msg_id)
        cmd = build_subtitle_vtt_cmd(ffmpeg_exe, source_url, sub_index=sub_idx)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=90.0)
        vtt_text = (stdout_bytes or b"").decode("utf-8", errors="replace").strip()
        if "WEBVTT" not in vtt_text[:64]:
            err_msg = (stderr_bytes or b"").decode("utf-8", errors="replace").strip()
            logging.debug("Subtitle extraction failed for %s track %s: %s", msg_id, sub_idx, err_msg)
            return web.Response(status=404, text="Unable to extract text subtitle for this track.")

        if len(_SUBTITLE_CACHE) > 80:
            _SUBTITLE_CACHE.clear()
        _SUBTITLE_CACHE[cache_key] = vtt_text + "\n"
        return web.Response(text=_SUBTITLE_CACHE[cache_key], headers=headers)
    except InvalidHash as e:
        raise web.HTTPForbidden(text=e.message)
    except FIleNotFound as e:
        raise web.HTTPNotFound(text=e.message)
    except asyncio.TimeoutError:
        return web.Response(status=504, text="Subtitle extraction timed out for this large file.")
    except web.HTTPException:
        raise
    except Exception as e:
        logging.warning("subtitle_handler error: %s", e)
        return web.Response(status=500, text=str(e))
    finally:
        if proc and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
        if sem_acquired:
            _VIDEO_TRANSCODE_SEM.release()


@routes.post(r"/api/switch-quality/{path:.+}")
async def switch_quality_handler(request: web.Request):
    try:
        msg_id, secure_hash, _ = _extract_id_and_hash(request)
        if not secure_hash:
            raise InvalidHash
        await _get_verified_streamer(msg_id, secure_hash)

        body = await request.json()
        target_fid = str((body or {}).get("file_id") or "").strip()
        if not target_fid:
            return web.json_response({"ok": False, "error": "Missing file_id."}, status=400)

        from database.ia_filterdb import get_file_details
        from util.file_properties import get_hash, get_name
        files_ = await get_file_details(target_fid)
        if not files_:
            return web.json_response({"ok": False, "error": "Selected quality is no longer available."}, status=404)
        fobj = files_[0]

        log_msg = await stream_helper._send_cached_to_log(
            LazyPrincessBot,
            int(LOG_CHANNEL),
            target_fid,
            caption=f"🎚 Quality Switch | {getattr(fobj, 'file_name', '')[:160]}",
        )
        if not log_msg:
            return web.json_response({"ok": False, "error": "Unable to prepare stream source."}, status=502)

        new_hash = get_hash(log_msg)
        new_name = getattr(fobj, "file_name", None) or get_name(log_msg) or "Media File"
        raw_sz = int(getattr(fobj, "file_size", 0) or 0)
        sz_str = humanbytes(raw_sz) if raw_sz > 0 else "Unknown"
        new_token = f"{new_hash}{log_msg.id}"
        base_url = _resolve_base_url(request)
        src = urllib.parse.urljoin(base_url, new_token)

        encoded_name = urllib.parse.quote_plus(new_name)
        is_webapp = bool((body or {}).get("webapp"))
        adp = str((body or {}).get("adp") or "").strip()
        watch_qs = f"hash={new_hash}"
        if adp and ad_gate.verify_stream_ad_token(msg_id, adp):
            watch_qs += f"&adp={ad_gate.create_stream_ad_token(log_msg.id)}"
        if bool((body or {}).get("is_vip")):
            watch_qs += f"&noad={ad_gate.create_stream_privilege_token(log_msg.id, 'noad')}"
        elif bool((body or {}).get("is_grace")):
            watch_qs += f"&grace={ad_gate.create_stream_privilege_token(log_msg.id, 'grace')}"
        if is_webapp:
            watch_qs += "&webapp=1"
        watch_url = urllib.parse.urljoin(base_url, f"watch/{log_msg.id}/{encoded_name}?{watch_qs}")
        dl_attachment = urllib.parse.urljoin(base_url, f"{log_msg.id}/{encoded_name}?hash={new_hash}")
        dl_page_url = urllib.parse.urljoin(base_url, f"dl/{log_msg.id}/{encoded_name}?{watch_qs}")

        return web.json_response({
            "ok": True,
            "file_token": new_token,
            "src": src,
            "download_url": dl_attachment,
            "dl_page_url": dl_page_url,
            "probe_url": urllib.parse.urljoin(base_url, f"probe/{new_token}"),
            "transcode_url": urllib.parse.urljoin(base_url, f"transcode/{new_token}"),
            "hls_url": urllib.parse.urljoin(base_url, f"hls/{new_token}/index.m3u8"),
            "subtitle_url": urllib.parse.urljoin(base_url, f"subtitle/{new_token}"),
            "watch_url": watch_url,
            "file_name": new_name,
            "file_size": sz_str,
        })
    except InvalidHash as e:
        raise web.HTTPForbidden(text=e.message)
    except FIleNotFound as e:
        raise web.HTTPNotFound(text=e.message)
    except Exception as exc:
        logging.warning("switch_quality_handler error: %s", exc)
        return web.json_response({"ok": False, "error": "Failed to switch quality."}, status=500)


@routes.get(r"/hls/{token}/index.m3u8", allow_head=True)
async def hls_playlist_handler(request: web.Request):
    try:
        token = request.match_info.get("token", "")
        msg_id, secure_hash = _parse_token_str(token)
        index, tg_connect, file_id = await _get_verified_streamer(msg_id, secure_hash)
        ffmpeg_exe = get_ffmpeg_exe()
        if not ffmpeg_exe:
            return web.Response(status=501, text="FFmpeg is not installed on this server.")

        _, audio_idx, video_codec_mode, max_height = _parse_compat_query(request, default_height=0)
        headers = {
            "Content-Type": "application/vnd.apple.mpegurl",
            "Cache-Control": "no-store",
            "Access-Control-Allow-Origin": "*",
        }
        if request.method == "HEAD":
            return web.Response(status=200, headers=headers)

        info = await _probe_or_cached(
            request, msg_id, secure_hash, index, tg_connect, file_id, include_qualities=False
        )
        duration = float(info.get("duration") or 7200.0)
        playlist = build_hls_playlist(
            duration,
            f"/hls/{token}/seg",
            segment_seconds=_HLS_SEGMENT_SECONDS,
            audio_index=audio_idx,
            video_codec_mode=video_codec_mode,
            height=max_height,
        )
        return web.Response(text=playlist, headers=headers)
    except InvalidHash as e:
        raise web.HTTPForbidden(text=e.message)
    except FIleNotFound as e:
        raise web.HTTPNotFound(text=e.message)
    except web.HTTPException:
        raise
    except Exception as exc:
        logging.warning("hls_playlist_handler error: %s", exc)
        return web.Response(status=500, text=str(exc))


@routes.get(r"/hls/{token}/seg/{seg_idx:\d+}.ts", allow_head=True)
async def hls_segment_handler(request: web.Request):
    try:
        token = request.match_info.get("token", "")
        msg_id, secure_hash = _parse_token_str(token)
        try:
            seg_idx = int(request.match_info.get("seg_idx", "0"))
        except ValueError:
            raise web.HTTPNotFound(text="Invalid HLS segment.")
        if seg_idx < 0 or seg_idx >= 5000:
            raise web.HTTPNotFound(text="HLS segment out of range.")

        index, tg_connect, file_id = await _get_verified_streamer(msg_id, secure_hash)
        ffmpeg_exe = get_ffmpeg_exe()
        if not ffmpeg_exe:
            return web.Response(status=501, text="FFmpeg is not installed on this server.")

        _, audio_idx, video_codec_mode, max_height = _parse_compat_query(request, default_height=480)
        headers = {
            "Content-Type": "video/mp2t",
            "Cache-Control": "public, max-age=300",
            "Access-Control-Allow-Origin": "*",
        }
        if request.method == "HEAD":
            return web.Response(status=200, headers=headers)

        info = await _probe_or_cached(
            request, msg_id, secure_hash, index, tg_connect, file_id, include_qualities=False
        )
        start_sec = float(seg_idx) * float(_HLS_SEGMENT_SECONDS)
        source_url = _local_source_url(request, secure_hash, msg_id)
        cmd = build_hls_segment_cmd(
            ffmpeg_exe,
            source_url,
            start_sec,
            float(_HLS_SEGMENT_SECONDS),
            audio_index=audio_idx,
            source_video_codec=info.get("video_codec", ""),
            video_codec_mode=video_codec_mode,
            max_height=max_height,
        )
        return await _stream_ffmpeg_pipe(
            request,
            cmd,
            headers,
            error_text=f"HLS segment {seg_idx} generation failed.",
            acquire_sem=_VIDEO_TRANSCODE_SEM if video_codec_mode == "h264" else None,
            sem_timeout=15.0,
            busy_text="Transcoder busy, please retry.",
        )
    except InvalidHash as e:
        raise web.HTTPForbidden(text=e.message)
    except FIleNotFound as e:
        raise web.HTTPNotFound(text=e.message)
    except web.HTTPException:
        raise
    except Exception as exc:
        logging.critical("hls_segment_handler error: %s", exc, exc_info=True)
        return web.Response(status=500, text=str(exc))


@routes.get(r"/{path:.+}", allow_head=True)
async def stream_handler(request: web.Request):
    try:
        id, secure_hash, is_named_download = _extract_id_and_hash(request)
        if not secure_hash:
            raise InvalidHash
        return await media_streamer(request, id, secure_hash, is_named_download=is_named_download)
    except InvalidHash as e:
        raise web.HTTPForbidden(text=e.message)
    except FIleNotFound as e:
        raise web.HTTPNotFound(text=e.message)
    except (BadStatusLine, ConnectionResetError):
        return web.Response(status=499)
    except Exception as e:
        logging.critical("stream_handler error: %s", e, exc_info=True)
        raise web.HTTPInternalServerError(text=str(e))


async def media_streamer(
    request: web.Request,
    id: int,
    secure_hash: str,
    is_named_download: bool = False,
):
    if not work_loads or not multi_clients:
        return web.Response(status=503, text="Stream clients are initializing, please retry.")

    index = min(work_loads, key=work_loads.get)
    faster_client = multi_clients[index]

    if MULTI_CLIENT:
        logging.info(f"Client {index} is now serving {request.remote}")

    tg_connect = class_cache.get(faster_client)
    if tg_connect is None:
        tg_connect = ByteStreamer(faster_client)
        class_cache[faster_client] = tg_connect

    file_id = await tg_connect.get_file_properties(id)
    if not file_id or file_id.unique_id[:6] != secure_hash:
        logging.debug(f"Invalid hash for message with ID {id}")
        raise InvalidHash

    file_size = int(getattr(file_id, "file_size", 0) or 0)

    (
        from_bytes,
        until_bytes,
        offset,
        first_part_cut,
        last_part_cut,
        req_length,
        part_count,
        has_range,
    ) = calculate_range_chunks(file_size, request.http_range, chunk_size=1024 * 1024)

    chunk_size = select_chunk_size(req_length)
    if chunk_size != 1024 * 1024:
        (
            from_bytes,
            until_bytes,
            offset,
            first_part_cut,
            last_part_cut,
            req_length,
            part_count,
            has_range,
        ) = calculate_range_chunks(file_size, request.http_range, chunk_size=chunk_size)

    if file_size > 0 and (from_bytes < 0 or from_bytes >= file_size or until_bytes < from_bytes):
        return web.Response(
            status=416,
            body="416: Range not satisfiable",
            headers={"Content-Range": f"bytes */{file_size}"},
        )

    mime_type = getattr(file_id, "mime_type", None) or ""
    file_name = getattr(file_id, "file_name", None) or ""

    if mime_type:
        if not file_name:
            try:
                file_name = f"{secrets.token_hex(2)}.{mime_type.split('/')[1]}"
            except (IndexError, AttributeError):
                file_name = f"{secrets.token_hex(2)}.unknown"
    else:
        if file_name:
            guessed = mimetypes.guess_type(file_name)[0]
            mime_type = guessed or "application/octet-stream"
        else:
            mime_type = "application/octet-stream"
            file_name = f"{secrets.token_hex(2)}.unknown"

    # Use inline disposition for direct player stream URLs (/{hash}{id}) and attachment for download URLs
    disposition = "attachment" if is_named_download else "inline"
    status = 206 if has_range else 200
    headers = {
        "Content-Type": str(mime_type),
        "Content-Length": str(req_length),
        "Content-Disposition": _safe_content_disposition(disposition, file_name),
        "Accept-Ranges": "bytes",
        "Access-Control-Allow-Origin": "*",
        "Cache-Control": "no-store",
    }
    if has_range and file_size > 0:
        headers["Content-Range"] = f"bytes {from_bytes}-{until_bytes}/{file_size}"

    if request.method == "HEAD" or req_length == 0:
        return web.Response(status=status, headers=headers)

    body_gen = tg_connect.yield_file(
        file_id,
        index,
        offset,
        first_part_cut,
        last_part_cut,
        part_count,
        chunk_size,
        msg_id=id,
    )

    try:
        try:
            first_chunk = await body_gen.__anext__()
        except StopAsyncIteration:
            first_chunk = b""
        except Exception as exc:
            logging.error("Failed to fetch initial stream chunk for msg %s: %s", id, exc, exc_info=True)
            return web.Response(status=503, text="Unable to stream file from Telegram right now. Please retry.")

        if not first_chunk:
            return web.Response(status=503, text="Empty stream chunk received from Telegram. Please retry.")

        resp = web.StreamResponse(status=status, headers=headers)
        await resp.prepare(request)
        await resp.write(first_chunk)

        async for chunk in body_gen:
            if chunk:
                await resp.write(chunk)

        await resp.write_eof()
        return resp
    except (ConnectionResetError, ConnectionError, asyncio.CancelledError):
        return web.Response(status=499)
    finally:
        try:
            await body_gen.aclose()
        except Exception:
            pass
