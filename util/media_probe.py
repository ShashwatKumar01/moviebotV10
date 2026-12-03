"""Lightweight FFmpeg and Matroska (MKV) audio codec probing & transcode helpers."""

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

MKV_UNSUPPORTED_AUDIO_MARKERS = (
    b"A_EAC3",
    b"A_AC3",
    b"A_DTS",
    b"A_TRUEHD",
    b"A_MLP",
)

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VIDEO_STREAM_RE = re.compile(r"Stream\s+#\d+:\d+[^\n]*?:\s*Video:\s*([A-Za-z0-9_]+)")
_AUDIO_STREAM_RE = re.compile(r"Stream\s+#\d+:\d+[^\n]*?:\s*Audio:\s*([A-Za-z0-9_]+)")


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
    """Parse duration, video codec, and audio codecs from `ffmpeg -i` stderr output."""
    duration: float | None = None
    dur_match = _DURATION_RE.search(stderr_text or "")
    if dur_match:
        hours, mins, secs = dur_match.groups()
        try:
            duration = int(hours) * 3600 + int(mins) * 60 + float(secs)
        except ValueError:
            duration = None

    vid_match = _VIDEO_STREAM_RE.search(stderr_text or "")
    video_codec = vid_match.group(1).lower() if vid_match else ""

    audio_codecs = [m.lower() for m in _AUDIO_STREAM_RE.findall(stderr_text or "")]
    needs_aac = bool(audio_codecs and audio_codecs[0] in UNSUPPORTED_BROWSER_AUDIO_CODECS)

    return {
        "duration": duration,
        "video_codec": video_codec,
        "audio_codecs": audio_codecs,
        "needs_aac": needs_aac,
    }


def detect_mkv_audio_markers(header_bytes: bytes) -> dict[str, Any]:
    """Inspect raw MKV/EBML header bytes for unsupported audio CodecID markers."""
    markers = [m.decode("ascii", "ignore") for m in re.findall(b"[AV]_[A-Z0-9/_-]+", header_bytes or b"")]
    audio_markers = [m for m in markers if m.startswith("A_")]
    unsupported_bytes = {m.decode("ascii") for m in MKV_UNSUPPORTED_AUDIO_MARKERS}
    needs_aac = bool(audio_markers and audio_markers[0] in unsupported_bytes)
    return {
        "duration": None,
        "video_codec": next((m[2:].lower() for m in markers if m.startswith("V_")), ""),
        "audio_codecs": [m[2:].lower() for m in audio_markers],
        "needs_aac": needs_aac,
    }


def build_transcode_cmd(ffmpeg_exe: str, source_url: str, start_sec: float = 0.0) -> list[str]:
    """Build FFmpeg CLI arguments that copy video untouched and transcode audio to stereo AAC fMP4.
    Uses `-noaccurate_seek` + `-copyts` + `-start_at_zero` when seeking so copied video keyframes
    and transcoded audio stay tightly synchronized without multi-second lip-sync drift.
    """
    cmd = [ffmpeg_exe, "-hide_banner", "-loglevel", "error"]
    if start_sec and start_sec > 0.5:
        cmd.extend(["-noaccurate_seek", "-ss", f"{start_sec:.3f}"])
    cmd.extend([
        "-i",
        source_url,
        "-map",
        "0:v:0?",
        "-map",
        "0:a:0",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-ac",
        "2",
        "-b:a",
        "192k",
        "-copyts",
        "-start_at_zero",
        "-avoid_negative_ts",
        "make_zero",
        "-movflags",
        "frag_keyframe+empty_moov+default_base_moof",
        "-flush_packets",
        "1",
        "-f",
        "mp4",
        "pipe:1",
    ])
    return cmd
