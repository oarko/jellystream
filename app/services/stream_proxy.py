"""ffmpeg-based stream proxy.

One shared pipeline per channel (and per sub-channel): the first viewer starts it, later viewers
attach to the same live MPEG-TS stream instead of spawning another ffmpeg,
and it stops shortly after the last viewer leaves. The pipeline plays the
channel's schedule entry by entry (joining the current one at the correct
offset, like real TV) and starts the next entry's ffmpeg just before the
current one ends so there is no gap at the boundary. See _ChannelHub.
"""

import asyncio
import json
import os
import time
from asyncio.subprocess import PIPE
from collections import deque
from datetime import datetime, timezone
from typing import NamedTuple, Optional

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.logging_config import get_logger
from app.integrations.jellyfin import JellyfinClient
from app.models.channel import Channel
from app.models.schedule_entry import ScheduleEntry
from app.models.sub_channel import SubChannel
from app.services import captions as captions_service
from app.services.bitrate import height_for, split_bitrate, total_bitrate, under_limit
from app.services.remote_limit import get_remote_limits
from app.services.ts_segments import TsReader, first_keyframe

logger = get_logger(__name__)

# ffmpeg output format sent to Jellyfin Live TV clients
_OUTPUT_FORMAT = "mpegts"
_MEDIA_TYPE = "video/mp2t"

# How long (seconds) to wait when there is a gap in the schedule before
# re-checking whether a new entry has become available.
_GAP_POLL_INTERVAL = 5

# Valid hwaccel backends — kept in sync with app/api/channels.py VALID_HWACCEL.
_VALID_HWACCEL = {"none", "vaapi", "qsv", "nvenc"}
_DEFAULT_VAAPI_DEVICE = "/dev/dri/renderD128"

def _video_bitrate(height: int, hevc: bool) -> int:
    """
    Video bitrate cap in kbit/s. Hardware encoders, which have no equivalent of
    libx264's -crf, use it as their target too, so quality is roughly
    comparable across backends. HEVC needs about two thirds of H.264's.
    """
    if height > 1080:
        return 16000 if hevc else 24000
    return 8000


# nvenc's named presets (p1=fastest/lowest quality .. p7=slowest/highest
# quality) don't share libx264's naming, unlike h264_qsv which accepts the
# same preset names as libx264 directly.
_NVENC_PRESET_MAP = {
    "ultrafast": "p1",
    "superfast": "p2",
    "veryfast": "p3",
    "faster": "p4",
    "fast": "p5",
    "medium": "p6",
}

# On-screen graphic ("bug") corner positions — kept in sync with
# app/api/channels.py VALID_BUG_POSITIONS. overlay filter variables:
# main_w/main_h = base video frame; overlay_w/overlay_h = the bug image frame.
_BUG_POSITION_EXPR = {
    "top-left": "x=10:y=10",
    "top-right": "x=main_w-overlay_w-10:y=10",
    "bottom-left": "x=10:y=main_h-overlay_h-10",
    "bottom-right": "x=main_w-overlay_w-10:y=main_h-overlay_h-10",
    "center": "x=(main_w-overlay_w)/2:y=(main_h-overlay_h)/2",
}


# Frame rate used when a channel has none (or an invalid one) set.
# Kept in sync with app/api/channels.py VALID_OUTPUT_FPS.
_DEFAULT_OUTPUT_FPS = "24000/1001"
_VALID_OUTPUT_FPS = {"24000/1001", "25", "30000/1001", "60000/1001"}
# Output height for a channel with no transcode_max_height.
_DEFAULT_CANVAS_HEIGHT = 1080

# Channel aspect ratio option. Kept in sync with app/api/channels.py
# VALID_OUTPUT_ASPECTS.
_OUTPUT_ASPECTS = {"16:9": 16 / 9, "4:3": 4 / 3}

# Channel audio option → (channel count, AAC bitrate). ffmpeg does the
# conversion: 5.1 → stereo is a proper downmix; stereo → 5.1 puts left/right on
# the front left/right speakers and leaves the others silent.
# Kept in sync with app/api/channels.py VALID_OUTPUT_AUDIO.
_OUTPUT_AUDIO = {"stereo": (2, 192), "5.1": (6, 384)}      # channels, kbit/s

_HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}
_UNSET_COLOR = {None, "", "unknown", "unspecified", "reserved"}


def _is_hdr(video_info: Optional[dict]) -> bool:
    return (video_info or {}).get("color_transfer") in _HDR_TRANSFERS


def _has_bad_color_tag(video_info: Optional[dict]) -> bool:
    """
    True if a file's pixels are YUV but its colour matrix claims RGB ("gbr").

    The two contradict each other (genuine RGB video probes as gbrp etc.), so
    the tag must be wrong. Players that honour it show a green picture.
    """
    info = video_info or {}
    return info.get("color_space") == "gbr" and (info.get("pix_fmt") or "").startswith(
        ("yuv", "nv", "p010")
    )


def _color_tag_filter(video_info: Optional[dict], fill_missing: bool = False) -> Optional[str]:
    """
    Return a setparams filter correcting the input's colour tags, or None if
    they should be left alone. Only relabels frames; pixels are untouched.

    fill_missing: also label files with no colour matrix at all. Needed before
        converting to bt709, because the scale filter assumes bt601 for
        unlabelled input, which would shift the colours of HD files.
    """
    if not video_info:
        return None
    missing = video_info.get("color_space") in _UNSET_COLOR
    if not (_has_bad_color_tag(video_info) or (fill_missing and missing)):
        return None

    if video_info.get("color_transfer") in _HDR_TRANSFERS:
        matrix, primaries, transfer = "bt2020nc", "bt2020", None
    elif (video_info.get("height") or 0) >= 720:
        matrix, primaries, transfer = "bt709", "bt709", "bt709"
    else:
        matrix, primaries, transfer = "smpte170m", "smpte170m", "smpte170m"

    parts = [f"colorspace={matrix}"]
    if video_info.get("color_primaries") in _UNSET_COLOR:
        parts.append(f"color_primaries={primaries}")
    if transfer and video_info.get("color_transfer") in _UNSET_COLOR:
        parts.append(f"color_trc={transfer}")
    return "setparams=" + ":".join(parts)


def _canvas(max_height: Optional[int], aspect: str = "16:9") -> tuple:
    """The channel's fixed output size (width, height), always square pixels."""
    height = max_height if max_height and max_height > 0 else _DEFAULT_CANVAS_HEIGHT
    height -= height % 2
    return round(height * _OUTPUT_ASPECTS.get(aspect, 16 / 9) / 2) * 2, height


def _fit(width: int, height: int) -> str:
    """
    Scale options for the largest size that fits. dar accounts for non-square
    pixels, so anamorphic sources keep the shape they are meant to have.
    """
    return (
        f"w=trunc(min({width}\\,{height}*dar)/2)*2"
        f":h=trunc(min({height}\\,{width}/dar)/2)*2"
    )


def _needs_gpu_convert(video_info: Optional[dict], hwaccel: str, hdr_output: bool) -> bool:
    """
    True if this entry goes through libplacebo (Vulkan): HDR sources on an SDR
    channel, and everything on an HDR one.
    """
    return hwaccel != "none" and (hdr_output or _is_hdr(video_info))


def _output_filters(
    video_info: Optional[dict], max_height: Optional[int], fps: str,
    hdr_output: bool, gpu_convert: bool, aspect: str = "16:9",
) -> list:
    """
    Filters that turn any input into the channel's one fixed output format: a
    canvas of its aspect ratio (letterboxed/pillarboxed, never stretched),
    constant frame rate, and either 8-bit bt709 (SDR) or 10-bit bt2020 PQ (HDR10).
    """
    width, height = _canvas(max_height, aspect)
    size = _fit(width, height)
    if hdr_output:
        pix_fmt = "yuv420p10le"
        color = ("bt2020nc", "bt2020", "smpte2084")
    else:
        pix_fmt = "yuv420p"
        color = ("bt709", "bt709", "bt709")

    filters = []
    # Label untagged files first: the converters below assume bt601 for
    # unlabelled input, which would shift the colours of HD files.
    if color_fix := _color_tag_filter(video_info, fill_missing=True):
        filters.append(color_fix)
    filters.append(f"fps={fps}")

    if gpu_convert:
        # Scales and converts between HDR and SDR in one GPU pass. Takes and
        # returns ordinary system-memory frames. Dolby Vision metadata is
        # ignored in favour of the HDR10 picture underneath it.
        filters.append(
            f"libplacebo={size}:format={pix_fmt}:colorspace={color[0]}"
            f":color_primaries={color[1]}:color_trc={color[2]}:range=tv"
            f":apply_dolbyvision=0"
        )
    elif hdr_output:
        # npl puts SDR white at 203 nits; it has no effect on HDR sources.
        filters += [
            f"scale={size}",
            "format=yuv420p10le",
            "zscale=t=smpte2084:p=bt2020:m=bt2020nc:r=tv:npl=203",
        ]
    elif _is_hdr(video_info):
        # Heavy on the CPU, so scaled first to run on as few pixels as possible.
        filters += [
            f"scale={size}",
            "zscale=t=linear:npl=100",
            "format=gbrpf32le",
            "zscale=p=bt709",
            "tonemap=tonemap=hable:desat=0",
            "zscale=t=bt709:m=bt709:r=tv",
        ]
    else:
        matrix = ":out_color_matrix=bt709:out_range=tv" if video_info else ""
        filters.append(f"scale={size}{matrix}")

    return filters + [
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2",
        "setsar=1",
        f"format={pix_fmt}",
        f"setparams=range=tv:colorspace={color[0]}"
        f":color_primaries={color[1]}:color_trc={color[2]}",
    ]


def _filter_path(path: str) -> str:
    """Quote a file name for use as an option inside a filter graph (two levels)."""
    for special in ("\\", "'", ":"):
        path = path.replace(special, "\\" + special)
    for special in ("\\", "'", "[", "]", ",", ";"):
        path = path.replace(special, "\\" + special)
    return path


def _caption_filters(captions: captions_service.Captions, offset_seconds: int, hdr_output: bool) -> list:
    """Draw a text subtitle file onto finished frames, so black bars are used too."""
    draw = f"subtitles=filename={_filter_path(captions.file)}"
    if hdr_output:
        # Plain white would be shown at the display's peak brightness: this is
        # SDR white (203 nits), like _pq_from_sdr() gives.
        draw += ":force_style=PrimaryColour=&H00949494"
    # The picture's clock starts at 0 wherever playback starts; the file's doesn't.
    shift = offset_seconds - captions.file_base
    if not shift:
        return [draw]
    return [f"setpts=PTS+{shift}/TB", draw, f"setpts=PTS-{shift}/TB"]


def _image_caption_box(subtitle, video_info: Optional[dict], width: int, height: int) -> tuple:
    """((width, height), x, y) at which a subtitle's canvas matches the picture under it."""
    info = video_info or {}
    shape = (subtitle.width or info.get("width") or 16) / (subtitle.height or info.get("height") or 9)
    if subtitle.codec == "dvd_subtitle":
        # DVD pixels aren't square: its canvas covers the video, whatever shape that is.
        try:
            across, down = (int(v) for v in info["sample_aspect_ratio"].split(":"))
            shape = info["width"] / info["height"] * (across / down if across and down else 1)
        except (KeyError, ValueError, ZeroDivisionError):
            shape = 4 / 3 if not info.get("width") else info["width"] / info["height"]
    w = min(width, round(height * shape / 2) * 2)
    h = min(height, round(width / shape / 2) * 2)
    return (w, h), (width - w) // 2, (height - h) // 2


def _pq_from_sdr() -> str:
    """
    lutrgb expression mapping an SDR channel value (0-255) to HDR10's PQ curve,
    with SDR white at 203 nits. Without it a white logo on an HDR channel would
    be shown at full HDR peak brightness.
    """
    y = "pow(203/10000*pow(val/255\\,2.4)\\,0.1593017578125)"
    return f"255*pow((0.8359375+18.8515625*{y})/(1+18.6875*{y})\\,78.84375)"


def _get_client() -> JellyfinClient:
    return JellyfinClient(
        base_url=settings.JELLYFIN_URL,
        api_key=settings.JELLYFIN_API_KEY,
        user_id=settings.JELLYFIN_USER_ID or None,
        client_name=getattr(settings, "JELLYFIN_CLIENT_NAME", "JellyStream"),
        device_name=getattr(settings, "JELLYFIN_DEVICE_NAME", "JellyStream Server"),
        device_id=getattr(settings, "JELLYFIN_DEVICE_ID", None),
    )


async def get_current_entry(
    channel_id: int, db: AsyncSession
) -> Optional[ScheduleEntry]:
    """
    Return the ScheduleEntry that spans the current UTC time for a channel.

    Returns None if nothing is scheduled right now.
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    logger.debug(
        f"get_current_entry: channel_id={channel_id}, now={now.isoformat()}"
    )

    result = await db.execute(
        select(ScheduleEntry)
        .where(
            ScheduleEntry.channel_id == channel_id,
            ScheduleEntry.start_time <= now,
            ScheduleEntry.end_time > now,
        )
        .order_by(ScheduleEntry.start_time)
        .limit(1)
    )
    entry = result.scalar_one_or_none()

    if entry:
        offset = (now - entry.start_time).total_seconds()
        logger.debug(
            f"get_current_entry: found '{entry.title}' "
            f"(id={entry.id}), offset={offset:.1f}s"
        )
    else:
        logger.debug(f"get_current_entry: no entry found for channel {channel_id}")

    return entry


async def get_next_entry(
    channel_id: int, after_entry: ScheduleEntry, db: AsyncSession
) -> Optional[ScheduleEntry]:
    """
    Return the ScheduleEntry that comes immediately after `after_entry` in
    this channel's timeline (ordered by start_time), regardless of the
    current wall-clock time.

    Used by _ChannelHub to advance from one entry to the next by playback
    order rather than by re-deriving position from "now" — see
    _ChannelHub._plan_next for why that distinction matters.
    """
    logger.debug(
        f"get_next_entry: channel_id={channel_id}, after entry id={after_entry.id} "
        f"start_time={after_entry.start_time.isoformat()}"
    )

    result = await db.execute(
        select(ScheduleEntry)
        .where(
            ScheduleEntry.channel_id == channel_id,
            ScheduleEntry.start_time > after_entry.start_time,
        )
        .order_by(ScheduleEntry.start_time)
        .limit(1)
    )
    entry = result.scalar_one_or_none()

    if entry:
        logger.debug(f"get_next_entry: found '{entry.title}' (id={entry.id})")
    else:
        logger.debug(
            f"get_next_entry: no further entries scheduled for channel {channel_id}"
        )

    return entry


async def _detect_preferred_audio_index(source: str) -> Optional[int]:
    """
    Run ffprobe to find the absolute stream index of the first audio track
    matching settings.PREFERRED_AUDIO_LANGUAGE.

    Compares against both 2-letter (en) and 3-letter (eng) ISO 639 codes so
    that files tagged either way are handled correctly.

    Returns the stream index (int) if found, or None to fall back to the
    first audio track.
    """
    want = settings.PREFERRED_AUDIO_LANGUAGE.lower().strip()
    if not want:
        return None

    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe",
            "-v", "quiet",
            "-print_format", "json",
            "-show_streams",
            "-select_streams", "a",
            source,
            stdout=PIPE,
            stderr=PIPE,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10.0)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
            logger.warning(
                f"_detect_preferred_audio_index: ffprobe timed out for {source!r}"
            )
            return None

        data = json.loads(stdout)
        for stream in data.get("streams", []):
            tags = stream.get("tags") or {}
            lang = (
                tags.get("language") or tags.get("LANGUAGE") or ""
            ).lower().strip()
            if lang and (lang == want or lang[:2] == want[:2]):
                idx = stream.get("index")
                logger.debug(
                    f"_detect_preferred_audio_index: "
                    f"preferred language '{want}' found at stream index {idx}"
                )
                return idx

        logger.debug(
            f"_detect_preferred_audio_index: "
            f"no '{want}' audio track found, using default"
        )

    except Exception as exc:
        logger.warning(f"_detect_preferred_audio_index: ffprobe failed: {exc}")

    return None


# What GPU video decoders can generally handle. Anything else goes straight to
# the CPU rather than through a failed attempt first.
_GPU_DECODE_CODECS = {"h264", "hevc", "mpeg2video", "vc1", "vp8", "vp9", "av1"}
_GPU_DECODE_FORMATS = {"yuv420p": "nv12", "yuvj420p": "nv12", "yuv420p10le": "p010le"}


def _can_gpu_decode(video_info: Optional[dict]) -> bool:
    info = video_info or {}
    return info.get("codec_name") in _GPU_DECODE_CODECS and info.get("pix_fmt") in _GPU_DECODE_FORMATS


def _is_4k(video_info: Optional[dict]) -> bool:
    """4K or larger. Checks the width too: widescreen 4K movies are only ~1600 lines high."""
    info = video_info or {}
    return (info.get("width") or 0) > 2560 or (info.get("height") or 0) > 1440


def decode_args(decode_hwaccel: str, decode_device: Optional[str]) -> list:
    """ffmpeg input options for decoding on a GPU; empty for the CPU."""
    if decode_hwaccel == "vaapi":
        return ["-init_hw_device", f"vaapi=dec:{decode_device or _DEFAULT_VAAPI_DEVICE}",
                "-hwaccel", "vaapi", "-hwaccel_device", "dec"]
    if decode_hwaccel == "nvdec":
        return ["-init_hw_device", f"cuda=dec:{decode_device or '0'}",
                "-hwaccel", "cuda", "-hwaccel_device", "dec"]
    return []


def _download_filters(decode_hwaccel: str, video_info: dict, max_height: Optional[int], aspect: str) -> list:
    """
    Filters bringing GPU-decoded frames into system memory. That copy is the
    slow part, so larger pictures are first shrunk to the channel's size on the
    GPU that decoded them. (Leaving the copy to ffmpeg's own -hwaccel handling
    measured around three times slower than the hwdownload filter.)
    """
    filters = []
    width, height = _canvas(max_height, aspect)
    if (video_info.get("height") or 0) > height:
        scaler = {"vaapi": "scale_vaapi", "nvdec": "scale_cuda"}[decode_hwaccel]
        filters.append(f"{scaler}={_fit(width, height)}")
    return filters + ["hwdownload", f"format={_GPU_DECODE_FORMATS[video_info['pix_fmt']]}"]


def _build_ffmpeg_cmd(
    source: str,
    offset_seconds: int,
    audio_stream_index: Optional[int] = None,
    max_height: Optional[int] = 1080,
    preset: str = "veryfast",
    hwaccel: str = "none",
    hwaccel_device: Optional[str] = None,
    decode_hwaccel: str = "none",
    decode_device: Optional[str] = None,
    output_ts_offset: float = 0.0,
    bug_image_path: Optional[str] = None,
    bug_position: str = "bottom-right",
    bug_interval_seconds: int = 0,
    bug_duration_seconds: int = 10,
    bug_scale_percent: int = 12,
    bug_max_height_percent: int = 30,
    bug_opacity_percent: int = 100,
    video_info: Optional[dict] = None,
    output_fps: str = _DEFAULT_OUTPUT_FPS,
    output_audio: str = "stereo",
    hdr_output: bool = False,
    output_aspect: str = "16:9",
    max_bitrate: Optional[int] = None,
    captions: Optional[captions_service.Captions] = None,
) -> list:
    """
    Build the ffmpeg command for one schedule entry.

    Always includes -re (read input at native frame rate). Without it,
    ffmpeg decodes/encodes as fast as the hardware allows — not at 1x
    playback speed — and the only thing that happens to slow it down to
    roughly real-time is TCP/pipe backpressure from however fast the
    downstream client happens to be reading. That's not reliable: a client
    that buffers ahead aggressively (common for live-TV style playback) lets
    ffmpeg race through an entire file in minutes. From ffmpeg's side that's
    a completely normal, clean finish — it really did reach EOF — so
    _Segment has no way to tell that apart from a genuine finish, and the
    schedule advances immediately, looking exactly like the channel
    "jumping ahead" through content far faster than anyone could be
    watching it.

    output_ts_offset: seconds added to every output timestamp. Each schedule
        entry is a separate ffmpeg process whose MPEG-TS timestamps would
        otherwise restart near zero, so the client sees the timeline jump
        backwards at every item boundary — which ffmpeg-based players (incl.
        Jellyfin's own live-TV pipeline) commonly fail on. _ChannelHub passes
        the running total of everything already sent on the channel so the
        timeline keeps moving forward across items.

    Every entry is converted to the same frame size, frame rate, bit depth,
    colour and audio format: clients (Jellyfin included) stop playback when
    the stream changes format between entries.

    max_height: the channel's exact output height (1080 if unset). Smaller and
        larger sources are both scaled to it, with black bars as needed.
    preset: libx264 speed/quality preset. Also accepted as-is by h264_qsv
        (which uses the same preset names); mapped to nvenc's p1-p7 scale
        for "nvenc"; ignored entirely for "vaapi", which has no equivalent.
    hwaccel: "none" (software libx264, default) | "vaapi" | "qsv" | "nvenc".
        Falls back to "none" if given an unrecognized value.
    hwaccel_device: optional explicit device (e.g. "/dev/dri/renderD128" for
        vaapi) for machines with more than one GPU. Blank = auto-detect.
    decode_hwaccel: "none" (decode on the CPU, default) | "vaapi" | "nvdec".
        Independent of hwaccel: decoded frames always come back to system
        memory, so one GPU can decode while another encodes. Formats GPUs
        don't handle are decoded on the CPU.
    decode_device: which GPU decodes (same format as hwaccel_device).
    bug_image_path: optional path to a still image (e.g. a channel logo)
        composited onto the video as a corner "bug". None, or a path that
        doesn't exist on disk, leaves the command byte-for-byte identical to
        not passing this argument at all — the no-bug case is the common
        one and must never be put at risk by this feature.
    bug_position: one of _BUG_POSITION_EXPR's keys; falls back to
        "bottom-right" if unrecognized.
    bug_interval_seconds: how often the bug appears, in seconds. 0 (default)
        means always visible for the whole entry once bug_image_path is set.
    bug_duration_seconds: how long each appearance lasts, when
        bug_interval_seconds > 0.
    bug_scale_percent: the bug's width as a percentage of the video's width
        (height follows automatically, keeping the image's own aspect ratio).
    bug_max_height_percent: upper bound on the bug's height, as a percentage
        of the video's height — independent of bug_scale_percent, so a
        tall/narrow image can't blow up to an unreasonable height just
        because its width fits the width cap. Whichever of the two
        constraints (width % or height %) is more restrictive wins; aspect
        ratio is always preserved either way.
    bug_opacity_percent: 1-100 (100 = fully opaque). Below 100, multiplied
        into whatever alpha the source image already has (via
        colorchannelmixer), so a PNG with partial transparency still gets
        proportionally more transparent instead of having its own alpha
        overridden outright.
    video_info: the source's video stream as reported by _probe_media. Used to
        correct impossible or missing colour tags and to detect HDR. None =
        unknown, treated as ordinary SDR.
    output_fps: constant output frame rate.
    output_audio: "stereo" or "5.1" (see _OUTPUT_AUDIO).
    hdr_output: produce HDR10 (HEVC, 10-bit) instead of SDR H.264.
    output_aspect: shape of the output picture, one of _OUTPUT_ASPECTS.
    max_bitrate: upper limit in kbit/s for the whole stream, audio and
        packaging included. None = the usual one for the output size.
    captions: subtitles to draw into the picture (and play_seconds, which
        limits how much of the entry this command plays).
    """
    # When any -map is present ffmpeg disables automatic stream selection, so
    # we must map both video and audio explicitly.  If ffprobe identified a
    # preferred-language track use its absolute index; otherwise fall back to
    # the first audio stream in the file.
    audio_map = (
        ["-map", f"0:{audio_stream_index}"]
        if audio_stream_index is not None
        else ["-map", "0:a:0"]
    )

    if hwaccel not in _VALID_HWACCEL:
        logger.warning(f"_build_ffmpeg_cmd: unrecognized hwaccel {hwaccel!r}, using software")
        hwaccel = "none"

    if output_aspect not in _OUTPUT_ASPECTS:
        logger.warning(f"_build_ffmpeg_cmd: unrecognized output_aspect {output_aspect!r}, using 16:9")
        output_aspect = "16:9"
    if output_fps not in _VALID_OUTPUT_FPS:
        logger.warning(
            f"_build_ffmpeg_cmd: unrecognized output_fps {output_fps!r}, "
            f"using {_DEFAULT_OUTPUT_FPS}"
        )
        output_fps = _DEFAULT_OUTPUT_FPS
    if output_audio not in _OUTPUT_AUDIO:
        logger.warning(f"_build_ffmpeg_cmd: unrecognized output_audio {output_audio!r}, using stereo")
        output_audio = "stereo"

    gpu_convert = _needs_gpu_convert(video_info, hwaccel, hdr_output)
    cmd = ["ffmpeg"]

    # ── Hardware device init (must precede -i). The encoder needs a device
    # context to allocate hardware surfaces on.
    if gpu_convert:
        # libplacebo runs on Vulkan. Deriving that device from the encoder's
        # guarantees both use the same GPU, and fails cleanly (→ next fallback
        # tier) rather than landing on a software Vulkan driver.
        if hwaccel == "nvenc":
            cmd += ["-init_hw_device", f"cuda=cu:{hwaccel_device or '0'}",
                    "-init_hw_device", "vulkan=vk@cu"]
        else:
            cmd += ["-init_hw_device", f"vaapi=va:{hwaccel_device or _DEFAULT_VAAPI_DEVICE}"]
            if hwaccel == "qsv":
                cmd += ["-init_hw_device", "qsv=hw@va"]
            cmd += ["-init_hw_device", "vulkan=vk@va"]
        cmd += ["-filter_hw_device", "vk"]
    elif hwaccel == "vaapi":
        # -filter_hw_device pins the upload (and so the encoder) to this GPU;
        # without it ffmpeg uses the last device opened, i.e. the decoding one.
        cmd += ["-init_hw_device", f"vaapi=va:{hwaccel_device or _DEFAULT_VAAPI_DEVICE}",
                "-filter_hw_device", "va"]
    elif hwaccel == "qsv":
        cmd += ["-init_hw_device", f"qsv=hw:{hwaccel_device or 'auto'}", "-filter_hw_device", "hw"]
    elif hwaccel == "nvenc":
        cmd += ["-init_hw_device", f"cuda=cu:{hwaccel_device or '0'}", "-filter_hw_device", "cu"]

    # ── Input / seek ─────────────────────────────────────────────────────────
    cmd += [
        "-ss", str(offset_seconds),    # fast seek in local file / HTTP Range
        "-re",                         # read the input at its native frame rate
        "-probesize", "262144",        # 256 KB probe instead of default 5 MB
        "-analyzeduration", "1000000", # 1 s analysis instead of default 5 s
        "-fflags", "nobuffer",         # pass frames through without extra buffering
    ]

    if decode_hwaccel != "none" and not _can_gpu_decode(video_info):
        decode_hwaccel = "none"
    if decode_hwaccel != "none":
        cmd += [*decode_args(decode_hwaccel, decode_device),
                "-hwaccel_output_format", {"nvdec": "cuda"}.get(decode_hwaccel, decode_hwaccel)]
    burn_image = captions.subtitle if captions and captions.draws and not captions.file else None
    if burn_image and burn_image.width and burn_image.height:
        # Otherwise ffmpeg assumes the video's size, which is wrong for cropped movies.
        cmd += ["-canvas_size", f"{burn_image.width}x{burn_image.height}"]
    cmd += ["-i", source]

    bug_active = bool(bug_image_path and os.path.isfile(bug_image_path))
    if bug_active and bug_position not in _BUG_POSITION_EXPR:
        logger.warning(f"_build_ffmpeg_cmd: unrecognized bug_position {bug_position!r}, using bottom-right")
        bug_position = "bottom-right"
    if bug_active:
        # A still image has no framerate of its own; -loop 1 keeps re-sending
        # the same frame so the overlay filter always has one to composite,
        # for as long as the main video runs. No -ss/-re — it isn't a seekable
        # timeline, just a single looping source frame.
        # Once a second is enough: every repeat is decoded and resized again,
        # which for a large image takes more CPU than the video.
        cmd += ["-framerate", "1", "-loop", "1", "-i", bug_image_path]

    # ── Video filter. pre_parts brings frames into system memory if a GPU
    # decoded them and converts them to the channel's format, then the bug image (if active) is
    # composited, then post_parts uploads them for a hardware encoder.
    if not gpu_convert:
        upload = {"vaapi": ["hwupload"], "qsv": ["hwupload"], "nvenc": ["hwupload_cuda"]}.get(hwaccel)
    elif hwaccel == "vaapi":
        # Filters default to the Vulkan device here; go back to the VAAPI one
        # it was derived from. (QSV/NVENC encoders take system frames directly.)
        upload = ["hwupload=derive_device=vaapi"]
    else:
        upload = []
    hw_format = "format=p010le" if hdr_output else "format=nv12"
    sw_filters = _output_filters(
        video_info, max_height, output_fps, hdr_output, gpu_convert, output_aspect
    )
    pre_parts = list(sw_filters)
    if captions and captions.file:
        pre_parts += _caption_filters(captions, offset_seconds, hdr_output)
    if decode_hwaccel != "none":
        pre_parts = _download_filters(decode_hwaccel, video_info, max_height, output_aspect) + pre_parts
    post_parts = [] if hwaccel == "none" else [hw_format, *upload]

    fc_parts = []
    base_pad = "[0:v]"
    overlay_format = ":format=yuv420p10" if hdr_output else ""   # default is 8-bit
    if bug_active or burn_image:
        fc_parts.append(f"[0:v]{','.join(pre_parts)}[base]")
        base_pad = "[base]"
    if burn_image:
        size, x, y = _image_caption_box(burn_image, video_info, *_canvas(max_height, output_aspect))
        to_pq = f",format=rgba,lutrgb=r={_pq_from_sdr()}:g={_pq_from_sdr()}:b={_pq_from_sdr()}" if hdr_output else ""
        # ffmpeg repeats the caption for every frame, and converting it each time
        # takes longer than the encoding: 8 times a second is plenty.
        fc_parts.append(f"[0:{burn_image.stream_index}]fps=8,scale={size[0]}:{size[1]}{to_pq}[cc]")
        fc_parts.append(f"[base][cc]overlay={x}:{y}:eof_action=pass{overlay_format}[captioned]")
        base_pad = "[captioned]"

    if not bug_active and not burn_image:
        vf_parts = pre_parts + post_parts
        if vf_parts:
            cmd += ["-vf", ",".join(vf_parts)]
        cmd += ["-map", "0:v:0", *audio_map]
    elif not bug_active:
        fc_parts.append(f"{base_pad}{','.join(post_parts) or 'null'}[vfinal]")
        cmd += ["-filter_complex", ";".join(fc_parts), "-map", "[vfinal]", *audio_map]
    else:
        scale_pct = max(1, min(100, bug_scale_percent)) / 100.0
        max_h_pct = max(1, min(100, bug_max_height_percent)) / 100.0
        opacity = max(1, min(100, bug_opacity_percent)) / 100.0
        enable_clause = ""
        if bug_interval_seconds and bug_interval_seconds > 0:
            enable_clause = f":enable='lt(mod(t\\,{bug_interval_seconds}),{bug_duration_seconds})'"
        position_expr = _BUG_POSITION_EXPR[bug_position]

        # scale2ref: scale input [1:v] (the bug) relative to the reference's
        # ([base_pad]) dimensions — [wm] is the scaled bug, [basev] is the
        # reference passed through unchanged. Confirmed empirically (actual
        # ffmpeg variable semantics here are the OPPOSITE of what the scale
        # filter's own docs suggest): within this expression, iw/ih are the
        # REFERENCE's (video's) width/height, main_w/main_h are the bug
        # image's OWN original width/height, and mdar is the bug's own
        # aspect ratio. The width is the smaller of two independent bounds —
        # scale_pct of the video's width, or whatever width would produce a
        # height of max_h_pct of the video's height at the bug's own aspect
        # ratio — so one constraint (commonly width) usually governs, but a
        # tall/narrow image never exceeds the height bound just because it
        # fits the width one. h always derives from the resulting width to
        # keep the image's own proportions.
        fc_parts.append(
            f"[1:v]{base_pad}scale2ref="
            f"w=min(iw*{scale_pct}\\,ih*{max_h_pct}*mdar):h=ow/mdar[wm][basev]"
        )
        wm_label = "[wm]"
        if hdr_output:
            pq = _pq_from_sdr()
            fc_parts.append(f"[wm]format=rgba,lutrgb=r={pq}:g={pq}:b={pq}[wmh]")
            wm_label = "[wmh]"
        if opacity < 1.0:
            # format=rgba guarantees an alpha channel exists (opaque sources
            # have none), then colorchannelmixer multiplies whatever alpha is
            # already there by `opacity` — a PNG with its own partial
            # transparency still gets proportionally MORE transparent rather
            # than having its alpha overwritten outright.
            fc_parts.append(f"{wm_label}format=rgba,colorchannelmixer=aa={opacity}[wmt]")
            wm_label = "[wmt]"
        fc_parts.append(f"[basev]{wm_label}overlay={position_expr}{enable_clause}{overlay_format}[vout]")
        final_label = "[vout]"
        if post_parts:
            fc_parts.append(f"[vout]{','.join(post_parts)}[vfinal]")
            final_label = "[vfinal]"

        cmd += ["-filter_complex", ";".join(fc_parts)]
        cmd += ["-map", final_label, *audio_map]
        # -loop 1 on the bug image means that input never reaches EOF on its
        # own, so without -shortest ffmpeg would wait on it indefinitely
        # instead of stopping when the actual video/audio ends (confirmed:
        # omitting this hangs well past the real content's duration).
        cmd += ["-shortest"]

    # ── Video codec ──────────────────────────────────────────────────────────
    codec = "hevc" if hdr_output else "h264"
    kbps = _video_bitrate(_canvas(max_height)[1], hdr_output)
    channels, audio_kbps = _OUTPUT_AUDIO[output_audio]
    buffer_kbits = kbps // 2
    if max_bitrate:
        video_kbps, audio_kbps = split_bitrate(max_bitrate, audio_kbps)
        kbps = min(kbps, video_kbps)
        buffer_kbits = kbps     # a full second: small budgets need more room to even out
    if hwaccel == "none" and hdr_output:
        cmd += [
            "-c:v", "libx265",
            "-preset", preset,
            "-tune", "zerolatency",
            "-crf", "22",
            "-forced-idr", "1",         # make the 2s keyframes real entry points
            # Repeat headers so a viewer can join at any keyframe.
            "-x265-params", "repeat-headers=1:log-level=error",
        ]
    elif hwaccel == "none":
        cmd += [
            "-c:v", "libx264",
            "-preset", preset,          # fast encode, lower CPU than slow/medium
            "-tune", "zerolatency",     # minimize encoder buffering for live use
            "-crf", "20",               # visually lossless at typical bitrates
        ]
    else:
        cmd += ["-c:v", f"{codec}_{hwaccel}", "-b:v", f"{kbps}k"]
        if hwaccel == "qsv":
            cmd += ["-preset", preset]
        elif hwaccel == "nvenc":
            cmd += ["-preset", _NVENC_PRESET_MAP.get(preset, "p3")]
        if hdr_output:
            cmd += ["-profile:v", "main10"]
    # The filters always produce the same size, so ffmpeg's own scaler isn't
    # needed. It can't handle GPU frames, so with it any file whose format
    # changes part-way stops a hardware encode.
    cmd += ["-noautoscale"]
    # A keyframe every 2s: a viewer joining an already-running stream can only
    # start decoding at one, so this bounds how long they wait.
    cmd += ["-force_key_frames", "expr:gte(t,n_forced*2)"]
    cmd += ["-maxrate", f"{kbps}k", "-bufsize", f"{buffer_kbits}k"]

    # ── Audio ────────────────────────────────────────────────────────────────
    cmd += ["-c:a", "aac", "-b:a", f"{audio_kbps}k", "-ac", str(channels), "-ar", "48000"]
    if captions and captions.play_seconds:
        cmd += ["-t", str(captions.play_seconds)]
    if output_ts_offset > 0:
        cmd += ["-output_ts_offset", f"{output_ts_offset:.3f}"]
    cmd += [
        # ── Output ───────────────────────────────────────────────────────────
        "-f", _OUTPUT_FORMAT,          # MPEG-TS container
        "-loglevel", "warning",
        "pipe:1",
    ]
    return cmd


async def _resolve_source(entry: ScheduleEntry, channel_id: int) -> str:
    """Return the local file path or Jellyfin HTTP URL for an entry."""
    if entry.file_path and os.path.isfile(entry.file_path):
        logger.info(
            f"_resolve_source: channel={channel_id}, title='{entry.title}' — local file"
        )
        return entry.file_path

    client = _get_client()
    source = await client.get_stream_url(entry.media_item_id)
    if entry.file_path:
        logger.warning(
            f"_resolve_source: '{entry.file_path}' not accessible, "
            f"falling back to Jellyfin HTTP stream"
        )
    else:
        logger.info(
            f"_resolve_source: channel={channel_id}, title='{entry.title}' — HTTP stream"
        )
    return source


async def _drain_stderr(process, tail: bytearray, max_tail: int = 4000) -> None:
    """
    Continuously read ffmpeg's stderr so the pipe never fills up and blocks
    the process — nothing else reads it — keeping only the last max_tail
    bytes around in case we need to log them on failure.
    """
    try:
        while True:
            chunk = await process.stderr.read(4096)
            if not chunk:
                break
            tail.extend(chunk)
            if len(tail) > max_tail:
                del tail[: len(tail) - max_tail]
    except Exception:
        pass


async def _probe_media(source: str) -> tuple:
    """
    Probe the playing time and first video stream's format in one ffprobe
    run. The playing time is that of the video and audio: a file as a whole
    can be longer, when its subtitles run on after the end.

    Returns (duration_seconds or None, video_info or None). video_info is
    ffprobe's own stream dict: codec_name, pix_fmt, width, height, color_space, color_transfer,
    color_primaries — any of which may be missing.
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error",
            "-print_format", "json",
            "-show_entries",
            "format=duration:stream_tags:stream=codec_type,duration,codec_name,pix_fmt,width,height,sample_aspect_ratio,color_space,color_transfer,color_primaries",
            source,
            stdout=PIPE, stderr=PIPE,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10.0)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
            logger.warning(f"_probe_media: ffprobe timed out for {source!r}")
            return None, None
        data = json.loads(stdout)
    except Exception as exc:
        logger.warning(f"_probe_media: could not probe media: {exc}")
        return None, None

    try:
        duration = float((data.get("format") or {}).get("duration"))
    except (TypeError, ValueError):
        duration = 0.0
    streams = data.get("streams") or []
    videos = [s for s in streams if s.get("codec_type") == "video"]
    played = [_track_seconds(s) for s in streams if s.get("codec_type") in ("video", "audio")]
    if videos and all(played) and max(played) < duration:
        duration = max(played)
    return (duration if duration > 0 else None), (videos[0] if videos else None)


def _track_seconds(stream: dict) -> float:
    """Length of one track as ffprobe reports it (Matroska keeps it in a tag), 0 = unknown."""
    try:
        return float(stream["duration"])
    except (KeyError, ValueError):
        pass
    tag = next((v for k, v in (stream.get("tags") or {}).items() if k.upper().startswith("DURATION")), "")
    try:
        hours, minutes, seconds = tag.split(":")
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except ValueError:
        return 0.0


# ── Shared per-channel streaming ─────────────────────────────────────────────
#
# One ChannelHub per channel that has at least one viewer. It owns the only
# ffmpeg pipeline for that channel and fans the resulting MPEG-TS out to every
# connected viewer, so a second device watching the same channel joins the
# live stream where it currently is (like real TV) instead of spawning a
# second encode. Each schedule entry is a _Segment (one ffmpeg process); the
# next segment is started a few seconds before the current one ends so its
# first frames are already waiting at the boundary.

_TS_PACKET = 188
_TS_CHUNK = _TS_PACKET * 348            # ~64 KB — always a whole number of TS packets, so a
                                        # viewer joining at any chunk starts on a packet boundary
_SEGMENT_QUEUE_CHUNKS = 200             # ~12 MB of look-ahead per segment
_SUBSCRIBER_QUEUE_CHUNKS = 400          # ~25 MB per viewer before it's dropped as too slow
_PREROLL_SECONDS = 3.0                  # start the next ffmpeg this long before the current one ends
_PREPARE_SECONDS = 12.0                 # look up/probe the next entry this long before it ends
_HUB_IDLE_GRACE = 15.0                  # keep the pipeline alive this long after the last viewer leaves
_MAX_FAILED_ENTRIES = 5                 # stop the channel after this many entries in a row play nothing
_IDLE = object()

_hubs: dict = {}       # (channel_id, sub_channel_id or None) -> _ChannelHub


class _ContinuityFixer:
    """
    Renumbers MPEG-TS continuity counters across a channel's segments.

    Every segment is its own ffmpeg process, so each one's per-PID 4-bit
    packet counters restart at 0. To a client that looks like lost packets at
    every entry boundary ("Packet corrupt"). Rewriting them to carry on from
    the previous segment makes the output one continuous stream.
    """

    def __init__(self):
        self._last: dict = {}   # PID -> last counter value sent

    def fix(self, chunk: bytes) -> bytes:
        """Return `chunk` (whole TS packets) with continuous counters."""
        out = bytearray(chunk)
        last = self._last
        for pos in range(0, len(out) - _TS_PACKET + 1, _TS_PACKET):
            pid = ((out[pos + 1] & 0x1F) << 8) | out[pos + 2]
            if out[pos] != 0x47 or pid == 0x1FFF:    # not a packet / null packet
                continue
            flags = out[pos + 3]
            counter = last.get(pid)
            if counter is None:
                counter = flags & 0x0F
            elif flags & 0x10:                       # only payload packets count
                counter = (counter + 1) & 0x0F
            last[pid] = counter
            out[pos + 3] = (flags & 0xF0) | counter
        return bytes(out)


class _ChannelGone(Exception):
    """The channel row no longer exists."""


class _TranscodeSettings:
    """
    Plain snapshot of a channel's transcode settings (no ORM object), with a
    sub-channel's own settings applied on top if one is given.

    limit_kbps: the media server's limit for remote viewers, for a sub-channel
        that follows it. None or 0 = no limit known.
    """

    __slots__ = (
        "max_height", "preset", "hwaccel", "hwaccel_device",
        "decode_hwaccel", "decode_device", "decode_4k_only",
        "bug_image_path", "bug_position", "bug_interval_seconds",
        "bug_duration_seconds", "bug_scale_percent",
        "bug_max_height_percent", "bug_opacity_percent",
        "output_fps", "output_audio", "output_aspect", "hdr_output", "allow_cpu_hdr",
        "max_bitrate", "captions", "caption_language",
    )

    def __init__(self, channel: Channel, sub: Optional[SubChannel] = None,
                 limit_kbps: Optional[int] = None):
        def owner(field):
            """Whichever of the two decides this setting."""
            return sub if sub is not None and getattr(sub, field) is not None else channel

        self.max_height = owner("transcode_max_height").transcode_max_height
        self.preset = owner("transcode_preset").transcode_preset or "veryfast"
        # A device only makes sense together with its own backend.
        self.hwaccel = owner("hwaccel").hwaccel or "none"
        self.hwaccel_device = owner("hwaccel").hwaccel_device
        self.decode_hwaccel = owner("decode_hwaccel").decode_hwaccel or "none"
        self.decode_device = owner("decode_hwaccel").decode_device
        self.decode_4k_only = channel.decode_4k_only is not False
        # A bad/missing file on disk is handled by _build_ffmpeg_cmd itself
        # (falls back to no overlay), so only bug_enabled is gated here.
        self.bug_image_path = channel.bug_image_path if channel.bug_enabled else None
        self.bug_position = channel.bug_position or "bottom-right"
        self.bug_interval_seconds = channel.bug_interval_seconds or 0
        self.bug_duration_seconds = channel.bug_duration_seconds or 10
        self.bug_scale_percent = channel.bug_scale_percent or 12
        self.bug_max_height_percent = channel.bug_max_height_percent or 30
        self.bug_opacity_percent = channel.bug_opacity_percent or 100
        self.output_fps = channel.output_fps or _DEFAULT_OUTPUT_FPS
        self.output_audio = owner("output_audio").output_audio or "stereo"
        self.output_aspect = channel.output_aspect or "16:9"
        self.allow_cpu_hdr = bool(channel.allow_cpu_hdr)
        # The API refuses this combination; ignore HDR here if that's bypassed.
        self.hdr_output = owner("output_range").output_range == "hdr" and (
            self.hwaccel != "none" or self.allow_cpu_hdr
        )

        self.captions = owner("captions").captions or "off"
        self.caption_language = captions_service.wanted_language(owner("caption_language").caption_language)

        self.max_bitrate = sub.max_bitrate_kbps if sub is not None else None
        if sub is not None and sub.follow_remote_limit and limit_kbps:
            allowed = under_limit(limit_kbps)
            self.max_bitrate = min(self.max_bitrate or allowed, allowed)
            video, _ = split_bitrate(self.max_bitrate, _OUTPUT_AUDIO[self.output_audio][1])
            self.max_height = height_for(video, self.output_height(), self.hdr_output)

    def output_size(self) -> tuple:
        return _canvas(self.max_height, self.output_aspect)

    def output_height(self) -> int:
        return self.output_size()[1]

    def total_bitrate(self) -> int:
        """Most the whole stream uses, in kbit/s."""
        usual = total_bitrate(_video_bitrate(self.output_height(), self.hdr_output),
                              _OUTPUT_AUDIO[self.output_audio][1])
        return min(usual, self.max_bitrate or usual)


class _Start(NamedTuple):
    """Queued ahead of a segment's output: what its first picture is."""
    position: int                       # seconds into the program
    captions: Optional[captions_service.Captions]


class _Clock(NamedTuple):
    """Ties a timestamp in the stream to a moment in a program."""
    timestamp: int
    position: int
    captions: Optional[captions_service.Captions]


class _Segment:
    """
    One schedule entry being encoded by ffmpeg into a bounded queue of
    TS-aligned chunks. A trailing None marks a normal end. The queue's bound
    is also the backpressure: ffmpeg blocks (via its pipe) instead of racing
    ahead if nothing is consuming.

    Tries, in order — each only if the one before produced no output or
    exited abnormally:
      1. GPU decode, when the channel asks for it. Opt-in, because a GPU driver
         can "successfully" decode a file into corrupted frames — no error,
         clean exit code — which nothing here could detect. The performance
         test compares the two decoders for that reason.
      2. software decode + hardware encode (skipped when hwaccel is "none")
      3. full software — on an HDR channel only if allow_cpu_hdr is set
    and with captions to burn in, once more without them.

    If captions.play_seconds is set it ends there, and the entry carries on in
    another segment from continues_at.
    """

    def __init__(self, entry, offset_seconds, settings, channel_id, source,
                 audio_idx, expected_media, ts_offset, video_info=None, captions=None):
        self.entry = entry
        self.offset_seconds = offset_seconds
        self.settings = settings
        self.channel_id = channel_id
        self.source = source
        self.audio_idx = audio_idx
        self.captions = captions
        self.continues_at = None
        if captions and captions.play_seconds:
            # Not worth another segment for the last few seconds.
            if expected_media is None or captions.play_seconds < expected_media - 5:
                self.continues_at = offset_seconds + captions.play_seconds
                expected_media = captions.play_seconds
            else:
                captions.play_seconds = None
        self.expected_media = expected_media   # media seconds this run will produce, or None
        self.ts_offset = ts_offset             # first timestamp of this segment's output
        self.video_info = video_info           # source video format from _probe_media, or None
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=_SEGMENT_QUEUE_CHUNKS)
        self.proc_started = time.monotonic()
        self.wall_elapsed = 0.0
        self.clean = False
        self.has_output = False
        self.task = asyncio.create_task(self._run())

    def remaining(self) -> Optional[float]:
        """Seconds of media still to be produced, or None if the length is unknown."""
        if self.expected_media is None:
            return None
        return self.expected_media - (time.monotonic() - self.proc_started)

    def end_offset(self) -> float:
        """Where the next segment's timestamps should begin so the timeline never steps backwards."""
        # While still running (the early-start case) the only number available
        # is the predicted length; once finished, a clean run is exactly that
        # length and anything else falls back to how long it actually ran.
        if self.expected_media is not None and (self.clean or not self.task.done()):
            media = self.expected_media
        else:
            media = self.wall_elapsed
        return self.ts_offset + media + 0.3

    async def cancel(self) -> None:
        self.task.cancel()
        try:
            await self.task
        except (asyncio.CancelledError, Exception):
            pass

    async def _run(self) -> None:
        try:
            await self._run_stages()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(
                f"_Segment: unexpected error playing '{self.entry.title}': {exc}",
                exc_info=True,
            )
        await self.queue.put(None)

    async def _run_stages(self) -> None:
        s = self.settings
        hwaccel = s.hwaccel
        if hwaccel == "none":
            stages = [("none", "none")]
        elif s.hdr_output and not s.allow_cpu_hdr:
            stages = [(hwaccel, "none")]
        else:
            stages = [(hwaccel, "none"), ("none", "none")]
        if s.decode_hwaccel != "none" and (_is_4k(self.video_info) or not s.decode_4k_only):
            stages.insert(0, (hwaccel, s.decode_hwaccel))
        stages = [(*stage, self.captions) for stage in stages]
        if self.captions and s.captions == "burned" and self.captions.draws:
            # A damaged subtitle must not cost viewers the program.
            without = captions_service.Captions(play_seconds=self.captions.play_seconds)
            stages.append((hwaccel, "none", without))

        for stage_index, (stage_hwaccel, stage_decode, stage_captions) in enumerate(stages):
            is_last_stage = stage_index == len(stages) - 1
            cmd = _build_ffmpeg_cmd(
                self.source, self.offset_seconds, self.audio_idx,
                max_height=s.max_height,
                preset=s.preset,
                hwaccel=stage_hwaccel,
                hwaccel_device=s.hwaccel_device,
                decode_hwaccel=stage_decode,
                decode_device=s.decode_device,
                output_ts_offset=self.ts_offset,
                bug_image_path=s.bug_image_path,
                bug_position=s.bug_position,
                bug_interval_seconds=s.bug_interval_seconds,
                bug_duration_seconds=s.bug_duration_seconds,
                bug_scale_percent=s.bug_scale_percent,
                bug_max_height_percent=s.bug_max_height_percent,
                bug_opacity_percent=s.bug_opacity_percent,
                video_info=self.video_info,
                output_fps=s.output_fps,
                output_audio=s.output_audio,
                hdr_output=s.hdr_output,
                output_aspect=s.output_aspect,
                max_bitrate=s.max_bitrate,
                captions=stage_captions if s.captions == "burned" else None,
            )
            logger.debug(
                f"_Segment: starting ffmpeg for '{self.entry.title}' (id={self.entry.id}), "
                f"offset={self.offset_seconds}s, hwaccel={stage_hwaccel}, decode={stage_decode}, "
                f"ts_offset={self.ts_offset:.1f}s, "
                f"audio_stream={self.audio_idx if self.audio_idx is not None else 'default'}"
            )

            try:
                process = await asyncio.create_subprocess_exec(*cmd, stdout=PIPE, stderr=PIPE)
            except FileNotFoundError:
                logger.error("_Segment: ffmpeg not found")
                return
            self.proc_started = time.monotonic()

            stderr_tail = bytearray()
            stderr_task = asyncio.create_task(_drain_stderr(process, stderr_tail))
            sent = 0
            buf = bytearray()
            await self.queue.put(_Start(self.offset_seconds, stage_captions))
            try:
                while True:
                    data = await process.stdout.read(65536)
                    if not data:
                        break
                    buf += data
                    while len(buf) >= _TS_CHUNK:
                        await self.queue.put(bytes(buf[:_TS_CHUNK]))
                        del buf[:_TS_CHUNK]
                        sent += _TS_CHUNK
                # Flush whole packets; a trailing partial packet (a killed
                # process) is dropped so the stream stays packet-aligned.
                usable = len(buf) - (len(buf) % _TS_PACKET)
                if usable:
                    await self.queue.put(bytes(buf[:usable]))
                    sent += usable
            finally:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
                stderr_task.cancel()
                try:
                    await stderr_task
                except (asyncio.CancelledError, Exception):
                    pass

            self.wall_elapsed = time.monotonic() - self.proc_started
            self.has_output = self.has_output or sent > 0
            returncode = process.returncode

            # A clean finish needs BOTH output AND a zero exit code: a process
            # killed part-way (e.g. OOM) still closes its pipe, which looks
            # like a normal EOF if only the byte count is checked.
            if sent > 0 and returncode == 0:
                self.clean = True
                logger.info(
                    f"_Segment: channel={self.channel_id} '{self.entry.title}' finished "
                    f"(hwaccel={stage_hwaccel}, decode={stage_decode}, bytes={sent})"
                )
                return

            if is_last_stage:
                logger.error(
                    f"_Segment: channel={self.channel_id} '{self.entry.title}' gave up after "
                    f"exhausting all fallback tiers (hwaccel={stage_hwaccel}, decode={stage_decode}, "
                    f"returncode={returncode}, bytes={sent}) — moving on to the next scheduled "
                    f"entry. ffmpeg stderr tail: {bytes(stderr_tail)[-2000:]!r}"
                )
                return

            if sent > 0:
                # Some output already went to viewers; the retry must continue
                # after it on the timeline rather than restart underneath it.
                self.ts_offset += self.wall_elapsed + 0.5
            logger.error(
                f"_Segment: hwaccel={stage_hwaccel} decode={stage_decode} "
                f"{'produced no output' if sent == 0 else f'exited abnormally (returncode={returncode}) after {sent} bytes'} "
                f"for '{self.entry.title}' (channel={self.channel_id}), trying next fallback "
                f"stage. ffmpeg stderr tail: {bytes(stderr_tail)[-2000:]!r}"
            )


class _Subscriber:
    __slots__ = ("queue", "end_reason", "joined_at")

    def __init__(self):
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=_SUBSCRIBER_QUEUE_CHUNKS)
        self.end_reason: Optional[str] = None   # set when the SERVER ends this viewer
        self.joined_at = time.monotonic()


def _close_subscriber(sub: "_Subscriber", reason: str) -> None:
    """Discard anything buffered and tell the viewer's response to end."""
    sub.end_reason = reason
    try:
        while True:
            sub.queue.get_nowait()
    except asyncio.QueueEmpty:
        pass
    sub.queue.put_nowait(None)


class _ChannelHub:
    """
    The single ffmpeg pipeline for one channel, or for one of its sub-channels,
    shared by all its viewers.
    """

    def __init__(self, channel_id: int, sub_id: Optional[int] = None):
        self.channel_id = channel_id
        self.sub_id = sub_id
        self.key = (channel_id, sub_id)
        self.label = f"{channel_id}/{sub_id}" if sub_id is not None else str(channel_id)
        self._height: Optional[tuple] = None    # (height asked for, height in use)
        self.subscribers: set = set()
        self.task: Optional[asyncio.Task] = None
        self.alive = True
        self.current_title: Optional[str] = None
        self._idle_handle = None
        self._continuity = _ContinuityFixer()
        self.clocks: deque = deque(maxlen=6)    # the latest _Clocks, for hls.py
        self._starting: Optional[_Start] = None
        self._reader = TsReader()
        self._prefetch: Optional[asyncio.Task] = None

    # ── viewers ──────────────────────────────────────────────────────────────

    def subscribe(self) -> _Subscriber:
        sub = _Subscriber()
        self.subscribers.add(sub)
        if self._idle_handle is not None:
            self._idle_handle.cancel()
            self._idle_handle = None
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._produce())
        logger.info(
            f"ChannelHub {self.label}: viewer joined ({len(self.subscribers)} watching)"
        )
        return sub

    def unsubscribe(self, sub: _Subscriber) -> None:
        self.subscribers.discard(sub)
        # The server sets end_reason when IT ended the viewer (too slow, pipeline
        # stopped); otherwise the client went away on its own.
        reason = sub.end_reason or "client closed the connection"
        logger.info(
            f"ChannelHub {self.label}: viewer left after "
            f"{time.monotonic() - sub.joined_at:.0f}s — {reason} "
            f"({len(self.subscribers)} watching)"
        )
        if not self.subscribers and self.alive and self._idle_handle is None:
            self._idle_handle = asyncio.get_running_loop().call_later(
                _HUB_IDLE_GRACE, self._stop_if_idle
            )

    def _stop_if_idle(self) -> None:
        self._idle_handle = None
        if not self.subscribers and self.task and not self.task.done():
            logger.info(
                f"ChannelHub {self.label}: no viewers for {_HUB_IDLE_GRACE:.0f}s, stopping"
            )
            self.task.cancel()

    def _broadcast(self, chunk: bytes) -> None:
        chunk = self._continuity.fix(chunk)
        if self._starting is not None:
            timestamp = first_keyframe(chunk, self._reader)
            if timestamp is not None:
                self.clocks.append(_Clock(timestamp, *self._starting))
                self._starting = None
        for sub in list(self.subscribers):
            try:
                sub.queue.put_nowait(chunk)
            except asyncio.QueueFull:
                # Dropping chunks would break packet alignment, so a viewer
                # that can't keep up is disconnected (it can simply reconnect).
                logger.warning(
                    f"ChannelHub {self.label}: dropping a viewer that fell too far behind "
                    f"({_SUBSCRIBER_QUEUE_CHUNKS} chunks, ~{_SUBSCRIBER_QUEUE_CHUNKS * _TS_CHUNK // 1_000_000} MB, "
                    f"unread — client stalled or paused)"
                )
                self.subscribers.discard(sub)
                _close_subscriber(sub, "server dropped it: not reading fast enough (stalled/paused?)")

    # ── schedule lookup ──────────────────────────────────────────────────────

    async def _plan_next(self, previous_entry, resume_at: Optional[int] = None):
        """
        Pick the next entry to play. Returns (entry, offset_seconds, settings),
        or None if nothing is scheduled. Raises _ChannelGone if the channel
        was deleted.

        The first entry is chosen by wall clock, so someone tuning in lands
        mid-show like real TV. Every entry after that follows playback order
        and starts at 0 — schedule lengths come from Jellyfin's reported
        runtime, which can differ slightly from the real file, and re-deriving
        position from the clock would skip or repeat content. If nothing is
        scheduled after the previous entry this returns None (a gap).

        resume_at: carry on with previous_entry from there instead, because the
        segment that played it stopped early (see _Segment.continues_at).
        """
        offset_seconds = 0
        # Short-lived session per lookup: holding one for the life of a
        # stream (hours) leaks pooled connections, and the ORM would keep
        # returning an already-loaded (stale) Channel from its identity map.
        async with AsyncSessionLocal() as session:
            if resume_at is not None:
                entry, offset_seconds = previous_entry, resume_at
            elif previous_entry is None:
                entry = await get_current_entry(self.channel_id, session)
                if entry:
                    now = datetime.now(timezone.utc).replace(tzinfo=None)
                    offset_seconds = max(0, int((now - entry.start_time).total_seconds()))
            else:
                # No wall-clock fallback here: if nothing starts after the previous
                # entry, a clock lookup can only return that same entry or an
                # earlier one (this pipeline plays slightly ahead of the clock),
                # i.e. a replay. Report a gap instead; the caller keeps polling
                # until the nightly job extends the schedule.
                entry = await get_next_entry(self.channel_id, previous_entry, session)

            if not entry:
                return None

            result = await session.execute(select(Channel).where(Channel.id == self.channel_id))
            channel = result.scalar_one_or_none()
            sub = await session.get(SubChannel, self.sub_id) if self.sub_id is not None else None
            if channel is None or (self.sub_id is not None and sub is None):
                raise _ChannelGone()
        # The session is closed by now: asking the media server can take a while.
        return entry, offset_seconds, await self._settings(channel, sub)

    async def _settings(self, channel: Channel, sub: Optional[SubChannel]) -> _TranscodeSettings:
        if sub is None or not sub.follow_remote_limit:
            self._height = None
            return _TranscodeSettings(channel, sub)
        s = _TranscodeSettings(channel, sub, await self._remote_limit(sub))
        # Players stop when the picture size changes, so a new limit only
        # changes the bitrate until this pipeline is started again.
        asked = _TranscodeSettings(channel, sub).output_height()
        if self._height is None or self._height[0] != asked:
            self._height = (asked, s.max_height)
        s.max_height = self._height[1]
        logger.info(
            f"ChannelHub {self.label}: following the remote limit with "
            f"{s.total_bitrate()} kbit/s at {s.output_height()}p"
        )
        return s

    async def _remote_limit(self, sub: SubChannel) -> Optional[int]:
        """The limit to follow, or the last known one if it can't be read."""
        try:
            limit = (await get_remote_limits()).limit_for(sub.follow_user_id)
        except Exception as exc:
            logger.warning(
                f"ChannelHub {self.label}: could not read the media server's remote limit "
                f"({exc!r}), using the last known one ({sub.last_limit_kbps})"
            )
            return sub.last_limit_kbps
        if limit != sub.last_limit_kbps:
            try:
                async with AsyncSessionLocal() as session:
                    await session.execute(
                        update(SubChannel).where(SubChannel.id == sub.id).values(last_limit_kbps=limit))
                    await session.commit()
            except Exception as exc:
                logger.warning(f"ChannelHub {self.label}: could not save the remote limit: {exc}")
        return limit

    async def _prepare(self, entry, offset_seconds):
        """
        Resolve the source and probe it.

        Returns (source, audio_idx, expected_media, video_info), or None if
        the source couldn't be resolved.
        """
        try:
            source = await _resolve_source(entry, self.channel_id)
        except Exception as exc:
            logger.error(
                f"ChannelHub {self.label}: could not resolve source for entry "
                f"{entry.id} '{entry.title}': {exc}",
                exc_info=True,
            )
            return None
        audio_idx, (duration, video_info) = await asyncio.gather(
            _detect_preferred_audio_index(source), _probe_media(source)
        )
        if _has_bad_color_tag(video_info):
            logger.warning(
                f"ChannelHub {self.label}: '{entry.title}' has a wrong colour tag "
                f"(color_space=gbr on {video_info.get('pix_fmt')} video), correcting it "
                f"for this stream. File: {entry.file_path or entry.media_item_id}"
            )
        if duration is None and getattr(entry, "duration", None):
            duration = float(entry.duration)
        expected = max(0.0, duration - offset_seconds) if duration else None
        return source, audio_idx, expected, video_info

    async def _prepare_captions(self, source, offset_seconds, settings, extra: dict) -> None:
        """Add the entry's captions, if the channel shows them, to a _Segment's arguments."""
        if getattr(settings, "captions", "off") == "off":
            return
        try:
            extra["captions"] = await captions_service.prepare(
                source, offset_seconds, settings.captions, settings.caption_language)
        except Exception as exc:
            logger.error(f"ChannelHub {self.label}: captions failed, playing without: {exc}", exc_info=True)

    async def _read_captions_ahead(self, entry) -> None:
        """Read the captions of the entry after this one, which can take minutes, while there's time."""
        try:
            plan = await self._plan_next(entry)
            if plan and plan[2].captions != "off":
                source = await _resolve_source(plan[0], self.channel_id)
                subtitle = await captions_service.find_subtitle(
                    source, plan[2].caption_language, images=plan[2].captions == "burned")
                if subtitle and not subtitle.is_image:
                    captions_service.open_track(source, subtitle, 0, gently=True)
        except _ChannelGone:
            pass
        except Exception as exc:
            logger.warning(f"ChannelHub {self.label}: could not read captions ahead: {exc!r}")

    async def _prepare_next(self, cur: _Segment) -> Optional[_Segment]:
        """
        Look up and probe the entry after `cur`, wait until it's nearly time,
        then launch its ffmpeg so its first output is already buffered when
        `cur` ends. Returns None if there's nothing to pre-start.
        """
        plan = await (self._plan_next(cur.entry) if cur.continues_at is None
                      else self._plan_next(cur.entry, cur.continues_at))
        if plan is None:
            return None
        entry, offset_seconds, settings = plan
        prepared = await self._prepare(entry, offset_seconds)
        if prepared is None:
            return None
        source, audio_idx, expected, video_info = prepared
        extra: dict = {}
        await self._prepare_captions(source, offset_seconds, settings, extra)

        wait = (cur.remaining() or 0.0) - _PREROLL_SECONDS
        if wait > 0:
            await asyncio.sleep(wait)
        return _Segment(
            entry, offset_seconds, settings, self.channel_id, source, audio_idx,
            expected, ts_offset=cur.end_offset(), video_info=video_info, **extra,
        )

    # ── the pipeline ─────────────────────────────────────────────────────────

    async def _produce(self) -> None:
        cur: Optional[_Segment] = None
        next_task: Optional[asyncio.Task] = None
        previous_entry = None
        resume_at = None
        ts_offset = 0.0
        gap_logged = False
        failed_in_a_row = 0
        logger.info(f"ChannelHub {self.label}: pipeline started")
        try:
            while True:
                if cur is None:
                    try:
                        plan = await (self._plan_next(previous_entry) if resume_at is None
                                      else self._plan_next(previous_entry, resume_at))
                    except _ChannelGone:
                        logger.warning(f"ChannelHub {self.label}: channel deleted, stopping")
                        return
                    if plan is None:
                        if not gap_logged:
                            logger.warning(
                                f"ChannelHub {self.label}: nothing scheduled after the "
                                f"last entry (schedule needs extending); polling every "
                                f"{_GAP_POLL_INTERVAL}s"
                            )
                            gap_logged = True
                        await asyncio.sleep(_GAP_POLL_INTERVAL)
                        continue
                    gap_logged = False
                    entry, offset_seconds, settings = plan
                    prepared = await self._prepare(entry, offset_seconds)
                    if prepared is None:
                        previous_entry, resume_at = entry, None     # skip an entry we can't open
                        await asyncio.sleep(2)
                        continue
                    source, audio_idx, expected, video_info = prepared
                    extra = {}
                    await self._prepare_captions(source, offset_seconds, settings, extra)
                    cur = _Segment(entry, offset_seconds, settings, self.channel_id,
                                   source, audio_idx, expected, ts_offset, video_info, **extra)

                self.current_title = cur.entry.title
                logger.info(
                    f"ChannelHub {self.label}: now playing '{cur.entry.title}' "
                    f"(id={cur.entry.id}, offset={cur.offset_seconds}s)"
                )

                if getattr(getattr(cur, "settings", None), "captions", "off") != "off":
                    self._prefetch = asyncio.create_task(self._read_captions_ahead(cur.entry))

                # Forward this segment to every viewer until it ends.
                while True:
                    try:
                        chunk = await asyncio.wait_for(cur.queue.get(), timeout=0.5)
                    except asyncio.TimeoutError:
                        chunk = _IDLE
                    if chunk is None:
                        break
                    if isinstance(chunk, _Start):
                        self._starting = chunk
                        continue
                    if chunk is _IDLE:
                        if cur.task.done() and cur.queue.empty():
                            break
                    else:
                        self._broadcast(chunk)

                    if next_task is None:
                        remaining = cur.remaining()
                        if remaining is not None and remaining <= _PREPARE_SECONDS:
                            next_task = asyncio.create_task(self._prepare_next(cur))

                # This segment is over: pick up where it left off. Let it finish
                # settling first so its final numbers (clean / elapsed) are set.
                await asyncio.wait({cur.task}, timeout=5.0)
                previous_entry = cur.entry
                resume_at = getattr(cur, "continues_at", None)
                ts_offset = cur.end_offset()
                failed_in_a_row = 0 if cur.has_output else failed_in_a_row + 1
                if failed_in_a_row >= _MAX_FAILED_ENTRIES:
                    # Something is wrong with more than one file (e.g. the GPU).
                    # Carrying on would race through the whole schedule.
                    logger.error(
                        f"ChannelHub {self.label}: {failed_in_a_row} entries in a row "
                        f"produced no video, stopping the channel"
                    )
                    return
                cur = None
                if next_task is not None:
                    try:
                        cur = await next_task
                    except _ChannelGone:
                        return
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.error(
                            f"ChannelHub {self.label}: preparing the next entry failed: {exc}",
                            exc_info=True,
                        )
                        cur = None
                    next_task = None
                await asyncio.sleep(0)   # yield so a burst never starves other tasks
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(f"ChannelHub {self.label}: pipeline crashed: {exc}", exc_info=True)
        finally:
            self.alive = False
            if self._prefetch is not None:
                self._prefetch.cancel()
            if _hubs.get(self.key) is self:
                del _hubs[self.key]
            if next_task is not None:
                if not next_task.done():
                    next_task.cancel()
                    try:
                        await next_task
                    except (asyncio.CancelledError, Exception):
                        pass
                elif not next_task.cancelled() and next_task.exception() is None:
                    pending = next_task.result()
                    if pending is not None:
                        await pending.cancel()
            if cur is not None:
                await cur.cancel()
            for sub in list(self.subscribers):
                _close_subscriber(sub, "the channel pipeline stopped")
            self.subscribers.clear()
            if self._idle_handle is not None:
                self._idle_handle.cancel()
            logger.info(f"ChannelHub {self.label}: pipeline stopped")


async def _subscriber_stream(hub: _ChannelHub, sub: _Subscriber):
    try:
        while True:
            chunk = await sub.queue.get()
            if chunk is None:
                break
            yield chunk
    finally:
        hub.unsubscribe(sub)


def active_viewers() -> int:
    """How many viewers are watching right now, across all channels."""
    return sum(len(h.subscribers) for h in _hubs.values() if h.alive)


async def shutdown_streams() -> None:
    """Stop every channel pipeline (and its ffmpeg processes). Called on app shutdown."""
    tasks = [h.task for h in list(_hubs.values()) if h.task and not h.task.done()]
    for t in tasks:
        t.cancel()
    for t in tasks:
        try:
            await t
        except (asyncio.CancelledError, Exception):
            pass
    await captions_service.shutdown()


async def open_hub(
    channel_id: int, db: AsyncSession, sub_id: Optional[int] = None
) -> tuple:
    """
    The pipeline of a channel (or its sub-channel sub_id), a new one if nobody
    is watching it yet. It starts playing when someone subscribes to it.

    Returns (hub, title of what's playing, offset or "live"). Raises 404 if
    there's nothing to play.
    """
    logger.info(f"stream_channel: channel_id={channel_id}, sub_id={sub_id}")

    key = (channel_id, sub_id)
    hub = _hubs.get(key)
    title = hub.current_title if hub and hub.alive else None
    offset_header = "live"

    if hub is None or not hub.alive:
        channel_result = await db.execute(select(Channel).where(Channel.id == channel_id))
        if channel_result.scalar_one_or_none() is None:
            logger.warning(f"stream_channel: channel {channel_id} not found")
            raise HTTPException(status_code=404, detail="Channel not found")

        # Return 404 up front if nothing is playing so clients don't hang.
        entry = await get_current_entry(channel_id, db)
        if not entry:
            logger.warning(f"stream_channel: nothing playing on channel {channel_id}")
            raise HTTPException(status_code=404, detail="No content scheduled at this time")
        title = entry.title
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        offset_header = str(max(0, int((now - entry.start_time).total_seconds())))

        # Re-check: another request may have created the hub while we awaited.
        hub = _hubs.get(key)
        if hub is None or not hub.alive:
            hub = _ChannelHub(channel_id, sub_id)
            _hubs[key] = hub

    return hub, title, offset_header


async def stream_channel(
    channel_id: int, db: AsyncSession, sub_id: Optional[int] = None
) -> StreamingResponse:
    """
    Attach the caller to the live stream of a channel or sub-channel. A second
    (third, ...) viewer joins the existing pipeline at its current position
    rather than starting another encode.
    """
    hub, title, offset_header = await open_hub(channel_id, db, sub_id)
    sub = hub.subscribe()
    return StreamingResponse(
        _subscriber_stream(hub, sub),
        media_type=_MEDIA_TYPE,
        headers={
            "Cache-Control": "no-cache",
            "X-Channel-Id": str(channel_id),
            "X-Entry-Title": (title or "").encode("ascii", errors="replace").decode("ascii"),
            "X-Offset-Seconds": offset_header,
        },
    )
