"""Channel model — represents a virtual TV channel."""

from sqlalchemy import Column, Integer, String, Boolean, DateTime, Text
from sqlalchemy.sql import func

from app.core.database import Base


class Channel(Base):
    """
    A virtual TV channel with scheduled programming.

    Channels are backed by one or more Jellyfin libraries and can be
    configured with genre filters for automatic schedule generation.
    """

    __tablename__ = "channels"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    channel_number = Column(String(10), nullable=True)   # e.g. "100.1"
    enabled = Column(Boolean, default=True)

    # "video" — sources from movies/tvshows libraries (default)
    # "music" — sources from music libraries (planned, not yet active)
    channel_type = Column(String(20), default="video", nullable=False)

    # "manual"     — user manually adds schedule entries
    # "genre_auto" — auto-generated from library + genre filters
    schedule_type = Column(String(20), default="genre_auto", nullable=False)

    # ── Episode ordering (auto schedules only) ─────────────────────────────────
    # When true, the parts of a multi-part episode are scheduled back to back,
    # and extra copies of one episode count as a single episode.
    keep_parts_together = Column(Boolean, nullable=False, default=True)

    # "shuffle"  — every episode is picked at random
    # "selected" — series in channel_ordered_series play in order, rest shuffled
    # "in_order" — every series plays in order
    # Different shows are always mixed; this only affects which episode of a
    # show comes up next.
    episode_order = Column(String(20), nullable=False, default="shuffle")

    # Jellyfin Live TV registration IDs (set after registering with Jellyfin)
    tuner_host_id = Column(String(255), nullable=True)
    listing_provider_id = Column(String(255), nullable=True)

    # Tracks how far ahead the schedule has been generated
    schedule_generated_through = Column(DateTime, nullable=True)

    # ── Transcode settings (per-channel ffmpeg tuning) ─────────────────────────
    # The channel's output height in pixels. Everything is converted to a
    # picture (shaped by output_aspect) of exactly this size (black bars where needed), because clients
    # stop playback if the stream changes format between entries.
    # NULL or 0 = 1080.
    transcode_max_height = Column(Integer, nullable=True, default=1080)

    # libx264/QSV named preset controlling encode speed vs quality. Ignored
    # by the "vaapi" hwaccel path (VAAPI has no equivalent preset concept).
    # One of: ultrafast, superfast, veryfast, faster, fast, medium.
    transcode_preset = Column(String(20), nullable=False, default="veryfast")

    # Hardware-accelerated decode/encode backend.
    # "none" (software libx264, default) | "vaapi" (Intel/AMD) | "qsv" (Intel
    # Quick Sync) | "nvenc" (NVIDIA).
    hwaccel = Column(String(20), nullable=False, default="none")

    # Optional device path for the hwaccel backend, e.g. "/dev/dri/renderD128"
    # for vaapi when a machine has more than one GPU. Blank = auto-detect.
    hwaccel_device = Column(String(255), nullable=True)

    # Which hardware decodes the source files: "none" (CPU) | "vaapi" | "nvdec".
    # May be a different GPU from the one encoding.
    decode_hwaccel = Column(String(20), nullable=False, default="none")
    decode_device = Column(String(255), nullable=True)
    # Use decode_hwaccel only for 4K and larger files. Smaller ones are often
    # faster on the CPU, because frames have to be copied back from the GPU.
    decode_4k_only = Column(Boolean, nullable=False, default=True)

    # Unused: the fixed output format it used to switch on is now permanent.
    # Still mapped because databases created while it was an option have it as
    # NOT NULL without a default.
    normalize_output = Column(Boolean, nullable=False, default=True)

    # Constant output frame rate.
    # One of: "24000/1001", "25", "30000/1001", "60000/1001".
    output_fps = Column(String(20), nullable=False, default="24000/1001")

    # Shape of the output picture: "16:9" | "4:3" (e.g. for CRT displays).
    # Anything of another shape gets black bars.
    output_aspect = Column(String(10), nullable=False, default="16:9")

    # "stereo" — surround sources are downmixed
    # "5.1"    — stereo sources play from the front left/right speakers
    output_audio = Column(String(20), nullable=False, default="stereo")

    # "sdr" — H.264; HDR sources are tone-mapped
    # "hdr" — HDR10 in HEVC; SDR sources are mapped into it
    output_range = Column(String(10), nullable=False, default="sdr")

    # On an "hdr" channel, only schedule titles that are HDR themselves.
    hdr_only = Column(Boolean, nullable=False, default=False)

    # Allow HDR conversion and HDR10 encoding on the CPU. Off by default because
    # many CPUs can't do it in real time; without it (and without hwaccel) the
    # channel leaves HDR titles out of its schedule and can't be "hdr".
    allow_cpu_hdr = Column(Boolean, nullable=False, default=False)

    # Closed captions: "off" | "burned" (drawn into the picture) | "hls" (sent
    # next to it as WebVTT, listed with an HLS address instead of MPEG-TS).
    captions = Column(String(10), nullable=False, default="off")
    # ISO 639 code, e.g. "en". NULL = the preferred audio language.
    caption_language = Column(String(10), nullable=True)

    # ── On-screen graphic ("bug") ───────────────────────────────────────────────
    # Absolute path to the uploaded image (under LOGOS_PATH), or NULL if none
    # has been uploaded. The bug never appears unless BOTH this is set AND
    # bug_enabled is true.
    bug_image_path = Column(String(500), nullable=True)
    bug_enabled = Column(Boolean, nullable=False, default=False)

    # "top-left" | "top-right" | "bottom-left" | "bottom-right" | "center"
    bug_position = Column(String(20), nullable=False, default="bottom-right")

    # How often the bug appears, in seconds. 0 = always visible while
    # bug_enabled (no flashing). >0 = appears for bug_duration_seconds every
    # bug_interval_seconds, restarting from the beginning of each schedule
    # entry (each is a separate ffmpeg process).
    bug_interval_seconds = Column(Integer, nullable=False, default=0)
    bug_duration_seconds = Column(Integer, nullable=False, default=10)

    # The bug's width as a percentage of the video's width; height follows
    # automatically from the image's own aspect ratio (unless capped below).
    bug_scale_percent = Column(Integer, nullable=False, default=12)

    # Upper bound on the bug's height, as a percentage of the video's height —
    # independent of bug_scale_percent, so a tall/narrow image can't blow up
    # to an unreasonable height just because its width fits the width cap.
    # Whichever of the two constraints (width % or height %) is more
    # restrictive wins; aspect ratio is always preserved.
    bug_max_height_percent = Column(Integer, nullable=False, default=30)

    # The bug's opacity, 1-100 (100 = fully opaque, as the source image's own
    # alpha channel — if any — already defines it). Below 100, this is
    # multiplied into whatever alpha the image already has, so a PNG with
    # partial transparency still gets proportionally more transparent rather
    # than having its own alpha overridden.
    bug_opacity_percent = Column(Integer, nullable=False, default=100)

    # ── Channel logo (shown in the Jellyfin/IPTV guide, not on the video) ──────
    # Absolute path to a dedicated logo image under LOGOS_PATH, or NULL.
    # Ignored when logo_use_bug_image is true (see below).
    logo_image_path = Column(String(500), nullable=True)

    # When true, the channel logo IS the on-screen graphic image
    # (bug_image_path) — one upload serves both purposes instead of two.
    # logo_image_path is left on disk untouched while this is true, so
    # turning it back off restores whatever dedicated logo was there before.
    logo_use_bug_image = Column(Boolean, nullable=False, default=False)

    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
