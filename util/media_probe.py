"""Lightweight FFmpeg and Matroska (MKV) probing, multi-audio transcode, and subtitle helpers."""

from __future__ import annotations

import re
import shutil
from typing import Any

UNSUPPORTED_BROWSER_AUDIO_CODECS = frozenset({
    "eac3",
    "ac3",
    "dts",
    "dca",
    "truehd",
    "mlp",
})

TEXT_SUBTITLE_CODECS = frozenset({
    "subrip",
    "srt",
    "ass",
    "ssa",
    "webvtt",
    "mov_text",
    "text",
})

MKV_UNSUPPORTED_AUDIO_MARKERS = (
    b"A_EAC3",
    b"A_AC3",
    b"A_DTS",
    b"A_TRUEHD",
    b"A_MLP",
)

_LANG_LABELS = {
    "hin": "Hindi",
    "hi": "Hindi",
    "eng": "English",
    "en": "English",
    "tam": "Tamil",
    "ta": "Tamil",
    "tel": "Telugu",
    "te": "Telugu",
    "mal": "Malayalam",
    "ml": "Malayalam",
    "kan": "Kannada",
    "kn": "Kannada",
    "mar": "Marathi",
    "mr": "Marathi",
    "ben": "Bengali",
    "bn": "Bengali",
    "pan": "Punjabi",
    "pa": "Punjabi",
    "guj": "Gujarati",
    "gu": "Gujarati",
    "urd": "Urdu",
    "ur": "Urdu",
    "kor": "Korean",
    "ko": "Korean",
    "jpn": "Japanese",
    "ja": "Japanese",
    "chi": "Chinese",
    "zho": "Chinese",
    "zh": "Chinese",
    "spa": "Spanish",
    "es": "Spanish",
    "fre": "French",
    "fra": "French",
    "fr": "French",
    "ger": "German",
    "deu": "German",
    "de": "German",
    "ita": "Italian",
    "it": "Italian",
    "rus": "Russian",
    "ru": "Russian",
    "ara": "Arabic",
    "ar": "Arabic",
    "tur": "Turkish",
    "tr": "Turkish",
    "ind": "Indonesian",
    "id": "Indonesian",
}

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VIDEO_STREAM_RE = re.compile(r"Stream\s+#\d+:\d+[^\n]*?:\s*Video:\s*([A-Za-z0-9_]+)")
_STREAM_LINE_RE = re.compile(
    r"^\s*Stream\s+#\d+:\d+(?:\(([A-Za-z0-9_-]+)\))?[^:]*:\s*(Audio|Subtitle):\s*([A-Za-z0-9_]+)(.*)$"
)
_TITLE_META_RE = re.compile(r"^\s*title\s*:\s*(.+)$", re.IGNORECASE)
_QUALITY_TAG_RE = re.compile(r"\b(2160p|4k|1440p|1080p|720p|480p|360p|240p)\b", re.IGNORECASE)
_EPISODE_TAG_RE = re.compile(r"\b(?:s(\d{1,2})\s*e(\d{1,3})|e(?:p)?\s*(\d{1,3}))\b", re.IGNORECASE)
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_NOISE_TOKEN_RE = re.compile(
    r"(?:@\w+|\[[^\]]*\]|\([^)]*\)|"
    r"\b(?:2160p|4k|1440p|1080p|720p|480p|360p|240p|hdrip|web[\s\-]*dl|webrip|bluray|brrip|"
    r"dvdrip|hdcam|camrip|predvd|x264|x265|hevc|h\.?264|h\.?265|10bit|aac|eac3|ac3|ddp\d*|dts|"
    r"esub|esubs|hindi|english|tamil|telugu|malayalam|kannada|dual\s*audio|multi\s*audio|"
    r"mkv|mp4|avi|webm)\b)",
    re.IGNORECASE,
)


def _format_lang_name(code: str, fallback: str) -> str:
    clean = (code or "").strip().lower()
    if not clean or clean == "und":
        return fallback
    return _LANG_LABELS.get(clean, clean.upper())


def get_ffmpeg_exe() -> str | None:
    """Return path to system ffmpeg binary or bundled imageio-ffmpeg executable."""
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        return exe or None
    except Exception:
        return None


def parse_ffmpeg_probe_output(stderr_text: str) -> dict[str, Any]:
    """Parse duration, video codec, multi-audio tracks, and subtitle tracks from `ffmpeg -i`."""
    text = stderr_text or ""
    duration: float | None = None
    dur_match = _DURATION_RE.search(text)
    if dur_match:
        hours, mins, secs = dur_match.groups()
        try:
            duration = int(hours) * 3600 + int(mins) * 60 + float(secs)
        except ValueError:
            duration = None

    vid_match = _VIDEO_STREAM_RE.search(text)
    video_codec = vid_match.group(1).lower() if vid_match else ""

    audio_tracks: list[dict[str, Any]] = []
    subtitle_tracks: list[dict[str, Any]] = []
    current_track: dict[str, Any] | None = None
    in_metadata = False

    for line in text.splitlines():
        m = _STREAM_LINE_RE.match(line)
        if m:
            in_metadata = False
            raw_lang, kind, raw_codec, tail = m.groups()
            lang_code = (raw_lang or "und").lower()
            codec = (raw_codec or "").lower()
            if kind == "Audio":
                idx = len(audio_tracks)
                lang_name = _format_lang_name(lang_code, f"Audio {idx + 1}")
                ch_match = re.search(r"\b(5\.1|7\.1|stereo|mono|\d+\s*channels)\b", tail, re.IGNORECASE)
                ch_tag = f" {ch_match.group(1)}" if ch_match else ""
                track = {
                    "index": idx,
                    "lang": lang_code,
                    "codec": codec,
                    "label": f"{lang_name} ({codec.upper()}{ch_tag})",
                    "needs_aac": codec in UNSUPPORTED_BROWSER_AUDIO_CODECS,
                }
                audio_tracks.append(track)
                current_track = track
            else:
                idx = len(subtitle_tracks)
                lang_name = _format_lang_name(lang_code, f"Subtitle {idx + 1}")
                track = {
                    "index": idx,
                    "lang": lang_code,
                    "codec": codec,
                    "label": f"{lang_name} ({codec.upper()})",
                    "text_supported": codec in TEXT_SUBTITLE_CODECS,
                }
                subtitle_tracks.append(track)
                current_track = track
            continue

        stripped = line.strip()
        if current_track is not None:
            if stripped.startswith("Metadata:"):
                in_metadata = True
                continue
            if stripped.startswith(("Stream ", "Output ", "Duration:", "Input ")):
                current_track = None
                in_metadata = False
                continue
            if in_metadata:
                tm = _TITLE_META_RE.match(line)
                if tm:
                    custom_title = tm.group(1).strip()
                    if custom_title and custom_title.lower() not in ("und", "default"):
                        codec_tag = current_track["codec"].upper()
                        lang_name = _format_lang_name(current_track["lang"], "")
                        if lang_name and lang_name.lower() not in custom_title.lower():
                            current_track["label"] = f"{lang_name} — {custom_title[:28]} ({codec_tag})"
                        else:
                            current_track["label"] = f"{custom_title[:32]} ({codec_tag})"
                    in_metadata = False

    audio_codecs = [t["codec"] for t in audio_tracks]
    needs_aac = bool(audio_codecs and audio_codecs[0] in UNSUPPORTED_BROWSER_AUDIO_CODECS)

    return {
        "duration": duration,
        "video_codec": video_codec,
        "audio_codecs": audio_codecs,
        "needs_aac": needs_aac,
        "audio_tracks": audio_tracks,
        "subtitle_tracks": subtitle_tracks,
    }


def detect_mkv_audio_markers(header_bytes: bytes) -> dict[str, Any]:
    """Inspect raw MKV/EBML header bytes for unsupported audio CodecID markers."""
    markers = [m.decode("ascii", "ignore") for m in re.findall(b"[AV]_[A-Z0-9/_-]+", header_bytes or b"")]
    audio_markers = [m for m in markers if m.startswith("A_")]
    unsupported_bytes = {m.decode("ascii") for m in MKV_UNSUPPORTED_AUDIO_MARKERS}
    audio_codecs = [m[2:].lower() for m in audio_markers]
    needs_aac = bool(audio_markers and audio_markers[0] in unsupported_bytes)
    audio_tracks = [
        {
            "index": idx,
            "lang": "und",
            "codec": c,
            "label": f"Audio {idx + 1} ({c.upper()})",
            "needs_aac": c in UNSUPPORTED_BROWSER_AUDIO_CODECS,
        }
        for idx, c in enumerate(audio_codecs)
    ]
    return {
        "duration": None,
        "video_codec": next((m[2:].lower() for m in markers if m.startswith("V_")), ""),
        "audio_codecs": audio_codecs,
        "needs_aac": needs_aac,
        "audio_tracks": audio_tracks,
        "subtitle_tracks": [],
    }


def build_transcode_cmd(
    ffmpeg_exe: str,
    source_url: str,
    start_sec: float = 0.0,
    audio_index: int = 0,
    video_codec_mode: str = "copy",
    max_height: int = 0,
    source_video_codec: str = "",
) -> list[str]:
    """Build FFmpeg CLI arguments for fMP4 remux (zero-CPU video copy) or safe H.264 fallback."""
    safe_a = max(0, int(audio_index or 0))
    v_mode = (video_codec_mode or "copy").strip().lower()
    cmd = [ffmpeg_exe, "-hide_banner", "-loglevel", "error"]
    if start_sec and start_sec > 0.5:
        if v_mode == "h264":
            cmd.extend(["-ss", f"{start_sec:.3f}"])
        else:
            cmd.extend(["-noaccurate_seek", "-ss", f"{start_sec:.3f}"])

    cmd.extend(["-i", source_url, "-map", "0:v:0?", "-map", f"0:a:{safe_a}"])

    if v_mode == "h264":
        safe_h = max(240, min(720, int(max_height or 480)))
        maxrate = "500k" if safe_h <= 360 else ("850k" if safe_h <= 480 else "1400k")
        cmd.extend([
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-tune", "zerolatency",
            "-crf", "28",
            "-pix_fmt", "yuv420p",
            "-threads", "1",
            "-vf", f"scale=-2:{safe_h}:flags=fast_bilinear",
            "-maxrate", maxrate,
            "-bufsize", "1600k",
        ])
    else:
        cmd.extend(["-c:v", "copy"])
        if (source_video_codec or "").strip().lower() in ("hevc", "h265"):
            cmd.extend(["-tag:v", "hvc1"])
        cmd.extend(["-copyts", "-start_at_zero"])

    cmd.extend([
        "-c:a", "aac",
        "-ac", "2",
        "-b:a", "192k",
        "-avoid_negative_ts", "make_zero",
        "-movflags", "frag_keyframe+empty_moov+default_base_moof",
        "-flush_packets", "1",
        "-f", "mp4",
        "pipe:1",
    ])
    return cmd


def build_hls_playlist(
    duration: float,
    seg_base_url: str,
    *,
    segment_seconds: int = 10,
    audio_index: int = 0,
    video_codec_mode: str = "copy",
    height: int = 0,
) -> str:
    """Build a lightweight VOD HLS (.m3u8) playlist for iOS Safari native playback & seeking."""
    total = max(10.0, float(duration or 7200.0))
    step = max(4, int(segment_seconds or 10))
    lines = [
        "#EXTM3U",
        "#EXT-X-VERSION:3",
        f"#EXT-X-TARGETDURATION:{step + 1}",
        "#EXT-X-MEDIA-SEQUENCE:0",
        "#EXT-X-PLAYLIST-TYPE:VOD",
    ]
    qs_parts = [f"a={max(0, int(audio_index or 0))}"]
    if (video_codec_mode or "").lower() == "h264":
        qs_parts.append("v=h264")
        if height:
            qs_parts.append(f"h={max(240, min(720, int(height)))}")
    qs = "&".join(qs_parts)

    offset = 0.0
    idx = 0
    while offset < total and idx < 2000:
        seg_len = min(float(step), total - offset)
        if seg_len < 0.25:
            break
        lines.append(f"#EXTINF:{seg_len:.3f},")
        lines.append(f"{seg_base_url}/{idx}.ts?{qs}")
        offset += step
        idx += 1
    lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


def build_hls_segment_cmd(
    ffmpeg_exe: str,
    source_url: str,
    start_sec: float,
    seg_duration: float = 10.0,
    *,
    audio_index: int = 0,
    source_video_codec: str = "",
    video_codec_mode: str = "copy",
    max_height: int = 480,
) -> list[str]:
    """Build FFmpeg CLI arguments to remux/transcode one on-demand MPEG-TS HLS segment."""
    safe_start = max(0.0, float(start_sec or 0.0))
    safe_dur = max(1.0, min(30.0, float(seg_duration or 10.0)))
    safe_a = max(0, int(audio_index or 0))
    v_mode = (video_codec_mode or "copy").strip().lower()
    src_vc = (source_video_codec or "").strip().lower()

    cmd = [
        ffmpeg_exe,
        "-hide_banner",
        "-loglevel",
        "error",
    ]
    if safe_start >= 0.5:
        cmd.extend(["-ss", f"{safe_start:.3f}"])
    cmd.extend([
        "-i",
        source_url,
        "-t",
        f"{safe_dur:.3f}",
        "-map",
        "0:v:0?",
        "-map",
        f"0:a:{safe_a}?",
    ])
    if v_mode == "h264":
        safe_h = max(240, min(720, int(max_height or 480)))
        cmd.extend([
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-tune", "zerolatency",
            "-crf", "28",
            "-pix_fmt", "yuv420p",
            "-threads", "1",
            "-vf", f"scale=-2:{safe_h}:flags=fast_bilinear",
        ])
    else:
        cmd.extend(["-c:v", "copy"])
        if src_vc in ("h264", "avc1"):
            cmd.extend(["-bsf:v", "h264_mp4toannexb"])
        elif src_vc in ("hevc", "h265"):
            cmd.extend(["-bsf:v", "hevc_mp4toannexb"])

    cmd.extend([
        "-c:a", "aac",
        "-ac", "2",
        "-b:a", "160k",
        "-output_ts_offset", f"{safe_start:.3f}",
        "-f", "mpegts",
        "pipe:1",
    ])
    return cmd


def build_subtitle_vtt_cmd(ffmpeg_exe: str, source_url: str, sub_index: int = 0) -> list[str]:
    """Build FFmpeg CLI arguments to extract a text subtitle stream as WebVTT."""
    safe_s = max(0, int(sub_index or 0))
    return [
        ffmpeg_exe,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        source_url,
        "-map",
        f"0:s:{safe_s}",
        "-f",
        "webvtt",
        "pipe:1",
    ]


def _normalize_quality(raw_q: str | None) -> str | None:
    if not raw_q:
        return None
    low = raw_q.strip().lower()
    if low == "4k":
        return "2160p"
    return low


def _extract_episode_key(name: str) -> str | None:
    m = _EPISODE_TAG_RE.search(name or "")
    if not m:
        return None
    if m.group(1) and m.group(2):
        return f"s{int(m.group(1)):02d}e{int(m.group(2)):02d}"
    if m.group(3):
        return f"e{int(m.group(3)):02d}"
    return None


def extract_sibling_lookup_parts(file_name: str) -> dict[str, Any]:
    """Extract clean title, year, episode key, and quality tag from a movie/episode filename."""
    raw = str(file_name or "")
    qm = _QUALITY_TAG_RE.search(raw)
    quality = _normalize_quality(qm.group(1)) if qm else None

    ym = _YEAR_RE.search(raw)
    year = ym.group(1) if ym else None

    ep_key = _extract_episode_key(raw)

    cleaned = _NOISE_TOKEN_RE.sub(" ", raw)
    cleaned = re.sub(r"[._\-]+", " ", cleaned)
    cleaned = _EPISODE_TAG_RE.sub(" ", cleaned)
    cleaned = _YEAR_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[^A-Za-z0-9\s]", " ", cleaned)
    words = [w for w in cleaned.split() if len(w) >= 2]
    search_query = " ".join(words[:4]).strip()
    return {
        "search_query": search_query,
        "quality": quality,
        "year": year,
        "episode_key": ep_key,
    }


_QUALITY_ORDER = {"2160p": 0, "1440p": 1, "1080p": 2, "720p": 3, "480p": 4, "360p": 5, "240p": 6}


def rank_sibling_quality_candidates(source_name: str, docs: list[Any], current_size: int = 0) -> list[dict[str, Any]]:
    """Filter candidate DB files down to matching title/year/episode siblings grouped by resolution."""
    src_parts = extract_sibling_lookup_parts(source_name)
    src_words = {w.lower() for w in (src_parts["search_query"] or "").split() if len(w) >= 2}
    if not src_words:
        return []

    by_quality: dict[str, dict[str, Any]] = {}
    if src_parts["quality"]:
        by_quality[src_parts["quality"]] = {
            "quality": src_parts["quality"],
            "file_id": None,
            "file_name": source_name,
            "file_size": int(current_size or 0),
            "current": True,
        }

    for doc in docs:
        cand_name = getattr(doc, "file_name", None) or (doc.get("file_name") if isinstance(doc, dict) else "") or ""
        cand_fid = getattr(doc, "file_id", None) or (doc.get("_id") if isinstance(doc, dict) else None)
        cand_sz = int(getattr(doc, "file_size", 0) or (doc.get("file_size", 0) if isinstance(doc, dict) else 0) or 0)
        if not cand_name or not cand_fid:
            continue

        c_parts = extract_sibling_lookup_parts(cand_name)
        c_qual = c_parts["quality"]
        if not c_qual:
            continue
        if src_parts["year"] and c_parts["year"] and src_parts["year"] != c_parts["year"]:
            continue
        if src_parts["episode_key"] != c_parts["episode_key"]:
            continue

        cand_words = {w.lower() for w in (c_parts["search_query"] or "").split() if len(w) >= 2}
        if not src_words.issubset(cand_words):
            continue

        existing = by_quality.get(c_qual)
        if existing is not None and existing.get("current"):
            continue
        if existing is None:
            by_quality[c_qual] = {
                "quality": c_qual,
                "file_id": str(cand_fid),
                "file_name": cand_name,
                "file_size": cand_sz,
                "current": False,
            }

    return sorted(by_quality.values(), key=lambda x: _QUALITY_ORDER.get(x["quality"], 99))
