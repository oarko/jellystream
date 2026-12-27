"""Pydantic request/response schemas for JellyStream API."""

from typing import List, Optional
from pydantic import BaseModel


# ─── Channel Schemas ──────────────────────────────────────────────────────────

class LibraryConfig(BaseModel):
    """A Jellyfin library attached to a channel."""
    library_id: str
    library_name: str
    collection_type: str  # "movies" | "tvshows" | "mixed"


class GenreFilterConfig(BaseModel):
    """A genre filter applied to a channel's schedule generation."""
    genre: str
    content_type: str = "both"   # "movie" | "episode" | "both"
    filter_type: str = "include"  # "include" | "exclude"


class CollectionSourceConfig(BaseModel):
    """A JellyStream collection attached to a channel as a content source."""
    collection_id: int
    collection_name: str


class OrderedSeriesConfig(BaseModel):
    """A series that plays in episode order on a channel."""
    series_key: str
    series_name: str


class CreateChannelRequest(BaseModel):
    """Request body for POST /api/channels/"""
    name: str
    description: Optional[str] = None
    channel_number: Optional[str] = None
    channel_type: str = "video"        # "video" | "music" (music planned)
    schedule_type: str = "genre_auto"  # "manual" | "genre_auto"
    libraries: List[LibraryConfig] = []
    genre_filters: Optional[List[GenreFilterConfig]] = None
    collection_sources: Optional[List[CollectionSourceConfig]] = None
    # Episode ordering — see app/models/channel.py for field semantics
    keep_parts_together: bool = True
    episode_order: str = "shuffle"      # "shuffle" | "selected" | "in_order"
    ordered_series: Optional[List[OrderedSeriesConfig]] = None  # used by "selected"
    # Transcode settings — see app/models/channel.py for field semantics
    transcode_max_height: Optional[int] = 1080
    output_fps: str = "24000/1001"      # constant output frame rate
    output_audio: str = "stereo"        # "stereo" | "5.1"
    captions: str = "off"               # "off" | "burned" | "hls"
    caption_language: Optional[str] = None  # e.g. "en"; None = the preferred audio language
    output_aspect: str = "16:9"         # "16:9" | "4:3"
    output_range: str = "sdr"           # "sdr" | "hdr" (HDR10; needs hwaccel or allow_cpu_hdr)
    hdr_only: bool = False              # HDR channels: only schedule HDR titles
    allow_cpu_hdr: bool = False         # do HDR work on the CPU when there's no GPU
    decode_hwaccel: str = "none"        # "none" (CPU) | "vaapi" | "nvdec"
    decode_device: Optional[str] = None # e.g. "/dev/dri/renderD129"; may differ from hwaccel_device
    decode_4k_only: bool = True         # decode smaller files on the CPU
    transcode_preset: str = "veryfast"
    hwaccel: str = "none"               # "none" | "vaapi" | "qsv" | "nvenc"
    hwaccel_device: Optional[str] = None
    # On-screen graphic ("bug") settings — the image itself is uploaded
    # separately via POST /api/channels/{id}/bug-image, so there's no
    # bug_image_path field here.
    bug_enabled: bool = False
    bug_position: str = "bottom-right"  # top-left|top-right|bottom-left|bottom-right|center
    bug_interval_seconds: int = 0       # 0 = always visible while bug_enabled
    bug_duration_seconds: int = 10
    bug_scale_percent: int = 12         # width, as % of video width
    bug_max_height_percent: int = 30    # upper bound on height, as % of video height
    bug_opacity_percent: int = 100      # 100 = fully opaque
    # Channel logo (shown in the Jellyfin/IPTV guide — tvg-logo / XMLTV <icon>).
    # Uploaded separately via POST /api/channels/{id}/logo-image. When
    # logo_use_bug_image is true, the on-screen graphic image IS the logo and
    # any separately-uploaded logo_image_path is ignored (but left on disk).
    logo_use_bug_image: bool = False


class UpdateChannelRequest(BaseModel):
    """Request body for PUT /api/channels/{id}"""
    name: Optional[str] = None
    description: Optional[str] = None
    channel_number: Optional[str] = None
    enabled: Optional[bool] = None
    channel_type: Optional[str] = None
    schedule_type: Optional[str] = None
    libraries: Optional[List[LibraryConfig]] = None
    genre_filters: Optional[List[GenreFilterConfig]] = None
    collection_sources: Optional[List[CollectionSourceConfig]] = None
    # Episode ordering — omit to leave unchanged; takes effect for newly
    # generated schedule entries, not ones already scheduled.
    keep_parts_together: Optional[bool] = None
    episode_order: Optional[str] = None
    ordered_series: Optional[List[OrderedSeriesConfig]] = None
    # Transcode settings — omit (leave as null/absent) to leave unchanged.
    transcode_max_height: Optional[int] = None
    output_fps: Optional[str] = None
    output_audio: Optional[str] = None
    captions: Optional[str] = None
    caption_language: Optional[str] = None  # "" = the preferred audio language
    output_range: Optional[str] = None
    hdr_only: Optional[bool] = None
    allow_cpu_hdr: Optional[bool] = None
    decode_hwaccel: Optional[str] = None    # sent together with decode_device
    decode_device: Optional[str] = None
    decode_4k_only: Optional[bool] = None
    output_aspect: Optional[str] = None
    transcode_preset: Optional[str] = None
    hwaccel: Optional[str] = None
    hwaccel_device: Optional[str] = None
    # On-screen graphic ("bug") settings — omit to leave unchanged.
    bug_enabled: Optional[bool] = None
    bug_position: Optional[str] = None
    bug_interval_seconds: Optional[int] = None
    bug_duration_seconds: Optional[int] = None
    bug_scale_percent: Optional[int] = None
    bug_max_height_percent: Optional[int] = None
    bug_opacity_percent: Optional[int] = None
    # Channel logo — omit to leave unchanged.
    logo_use_bug_image: Optional[bool] = None


class SubChannelConfig(BaseModel):
    """
    Body for POST and PUT /api/channels/{id}/sub-channels. None = same as the
    channel. See app/models/sub_channel.py for field semantics.
    """
    name: str
    channel_number: Optional[str] = None        # None = follows the channel's number
    enabled: bool = True
    show_in_guide: bool = True
    transcode_max_height: Optional[int] = None
    output_range: Optional[str] = None          # "sdr" | "hdr"
    output_audio: Optional[str] = None          # "stereo" | "5.1"
    captions: Optional[str] = None              # "off" | "burned" | "hls"
    caption_language: Optional[str] = None
    transcode_preset: Optional[str] = None
    hwaccel: Optional[str] = None
    hwaccel_device: Optional[str] = None
    decode_hwaccel: Optional[str] = None
    decode_device: Optional[str] = None
    max_bitrate_kbps: Optional[int] = None      # whole stream, None = no extra limit
    follow_remote_limit: bool = False
    follow_user_id: Optional[str] = None        # None = the lowest limit of any user
    follow_user_name: Optional[str] = None


class ChannelNumber(BaseModel):
    channel_id: int
    number: str


class RenumberRequest(BaseModel):
    """Request body for PUT /api/channels/numbering"""
    numbers: List[ChannelNumber]
    dry_run: bool = False


# ─── Schedule Schemas ─────────────────────────────────────────────────────────

class CreateScheduleEntryRequest(BaseModel):
    """Request body for POST /api/schedules/"""
    channel_id: int
    title: str
    media_item_id: str
    library_id: str
    item_type: str          # "Movie" | "Episode"
    start_time: str         # ISO 8601 datetime string
    duration: int           # seconds
    series_name: Optional[str] = None
    season_number: Optional[int] = None
    episode_number: Optional[int] = None
    genres: Optional[str] = None  # JSON array string e.g. '["Sci-Fi","Action"]'


class UpdateScheduleEntryRequest(BaseModel):
    """Request body for PUT /api/schedules/{id}"""
    title: Optional[str] = None
    media_item_id: Optional[str] = None
    start_time: Optional[str] = None   # ISO 8601
    duration: Optional[int] = None
    series_name: Optional[str] = None
    season_number: Optional[int] = None
    episode_number: Optional[int] = None


# ─── Collection Schemas ───────────────────────────────────────────────────────

class CollectionItemInput(BaseModel):
    """One media item to add to a collection (sent by the browse UI)."""
    media_item_id: str
    item_type: str                     # "Movie" | "Series" | "Season" | "Episode" | "BoxSet" | "Collection"
    title: str
    library_id: str
    series_name: Optional[str] = None
    season_number: Optional[int] = None
    episode_number: Optional[int] = None
    duration: Optional[int] = None     # seconds
    genres: Optional[str] = None       # JSON array string
    file_path: Optional[str] = None    # local path from Jellyfin Path field
    sort_order: int = 0


class CreateCollectionRequest(BaseModel):
    """Request body for POST /api/collections/"""
    name: str
    description: Optional[str] = None
    items: List[CollectionItemInput] = []


class UpdateCollectionRequest(BaseModel):
    """Request body for PUT /api/collections/{id}"""
    name: Optional[str] = None
    description: Optional[str] = None
    items: Optional[List[CollectionItemInput]] = None   # if present, replaces all items


# ─── Live TV Registration Schemas ─────────────────────────────────────────────

class RegisterLiveTVRequest(BaseModel):
    """
    Request body for POST /api/channels/{id}/register-livetv

    public_url must be reachable from the Jellyfin server
    (e.g. "http://192.168.1.100:8000").
    """
    public_url: str                        # JellyStream base URL as seen by Jellyfin
    tuner_count: int = 1                   # Max simultaneous streams (0 = unlimited)
    allow_hw_transcoding: bool = False
    allow_fmp4_transcoding: bool = False
    allow_stream_sharing: bool = True
    enable_stream_looping: bool = True
    fallback_max_bitrate: int = 0          # 0 = no limit
    ignore_dts: bool = False
    read_at_native_framerate: bool = False
