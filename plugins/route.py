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
    build_transcode_cmd,
    detect_mkv_audio_markers,
    get_ffmpeg_exe,
    parse_ffmpeg_probe_output,
)
from util.range_utils import calculate_range_chunks, select_chunk_size
from util.time_format import get_readable_time
from util.render_template import render_page
from info import *


routes = web.RouteTableDef()
class_cache = {}
_PROBE_CACHE: dict[int, dict] = {}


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


@routes.get("/", allow_head=True)
async def root_route_handler(request):
    bot_uname = str(getattr(LazyPrincessBot, "username", "") or "").lstrip("@")
    return web.json_response(
        {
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
    )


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


@routes.get(r"/probe/{path:.+}")
async def probe_handler(request: web.Request):
    try:
        msg_id, secure_hash, _ = _extract_id_and_hash(request)
        if not secure_hash:
            raise InvalidHash

        index, tg_connect, file_id = await _get_verified_streamer(msg_id, secure_hash)
        ffmpeg_exe = get_ffmpeg_exe()
        can_transcode = bool(ffmpeg_exe)

        cached = _PROBE_CACHE.get(msg_id)
        if cached is not None:
            return web.json_response({**cached, "can_transcode": can_transcode})

        info = {"duration": None, "video_codec": "", "audio_codecs": [], "needs_aac": False}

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
                if not info.get("video_codec"):
                    info["video_codec"] = fallback_info.get("video_codec", "")

        if len(_PROBE_CACHE) > 500:
            _PROBE_CACHE.clear()
        _PROBE_CACHE[msg_id] = info
        return web.json_response({**info, "can_transcode": can_transcode})
    except InvalidHash as e:
        raise web.HTTPForbidden(text=e.message)
    except FIleNotFound as e:
        raise web.HTTPNotFound(text=e.message)
    except web.HTTPException:
        raise
    except Exception as e:
        logging.warning("probe_handler error: %s", e)
        return web.json_response({"duration": None, "video_codec": "", "audio_codecs": [], "needs_aac": False, "can_transcode": False})


@routes.get(r"/transcode/{path:.+}", allow_head=True)
async def transcode_handler(request: web.Request):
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
            start_sec = max(0.0, float(request.rel_url.query.get("t") or "0"))
        except ValueError:
            start_sec = 0.0

        headers = {
            "Content-Type": "video/mp4",
            "Cache-Control": "no-store",
            "Access-Control-Allow-Origin": "*",
        }
        if request.method == "HEAD":
            return web.Response(status=200, headers=headers)

        source_url = _local_source_url(request, secure_hash, msg_id)
        cmd = build_transcode_cmd(ffmpeg_exe, source_url, start_sec=start_sec)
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
            logging.error("FFmpeg transcode produced no output for %s: %s", msg_id, err_msg)
            return web.Response(status=502, text="Audio compatibility transcode failed.")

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
    except InvalidHash as e:
        raise web.HTTPForbidden(text=e.message)
    except FIleNotFound as e:
        raise web.HTTPNotFound(text=e.message)
    except (BadStatusLine, ConnectionResetError, ConnectionError, asyncio.CancelledError):
        return web.Response(status=499)
    except web.HTTPException:
        raise
    except Exception as e:
        logging.critical("transcode_handler error: %s", e, exc_info=True)
        return web.Response(status=500, text=str(e))
    finally:
        if proc and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass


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
