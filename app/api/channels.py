"""Channel API endpoints."""

import asyncio
import os
from typing import List
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete

from app.core.config import settings
from app.core.database import get_db
from app.core.logging_config import get_logger
from app.models.channel import Channel
from app.models.channel_library import ChannelLibrary
from app.models.channel_collection_source import ChannelCollectionSource
from app.models.channel_series import ChannelOrderedSeries, ChannelSeriesProgress
from app.models.genre_filter import GenreFilter
from app.models.schedule_entry import ScheduleEntry
from app.models.sub_channel import SubChannel
from app.api.schemas import CreateChannelRequest, UpdateChannelRequest, RegisterLiveTVRequest
from app.services.captions import MODES as VALID_CAPTIONS, language_code
from app.services.sub_channels import describe_version

logger = get_logger(__name__)
router = APIRouter()

# Allowed values for channel transcode settings — validated on create/update
# so an invalid value never reaches ffmpeg command construction downstream.
VALID_PRESETS = {"ultrafast", "superfast", "veryfast", "faster", "fast", "medium"}
VALID_HWACCEL = {"none", "vaapi", "qsv", "nvenc"}
# Kept in sync with app/services/stream_proxy.py _VALID_OUTPUT_FPS.
VALID_OUTPUT_FPS = {"24000/1001", "25", "30000/1001", "60000/1001"}
# Kept in sync with app/services/stream_proxy.py _OUTPUT_AUDIO.
VALID_OUTPUT_AUDIO = {"stereo", "5.1"}
VALID_OUTPUT_RANGES = {"sdr", "hdr"}
# Kept in sync with app/services/stream_proxy.py decode_args().
VALID_DECODE_HWACCEL = {"none", "vaapi", "nvdec"}
# Kept in sync with app/services/stream_proxy.py _OUTPUT_ASPECTS.
VALID_OUTPUT_ASPECTS = {"16:9", "4:3"}
_DEFAULT_HEIGHT = 1080
# Kept in sync with app/services/stream_proxy.py _BUG_POSITION_EXPR.
VALID_BUG_POSITIONS = {"top-left", "top-right", "bottom-left", "bottom-right", "center"}

VALID_EPISODE_ORDERS = {"shuffle", "selected", "in_order"}


def _validate_episode_order(episode_order: str = None) -> None:
    if episode_order is not None and episode_order not in VALID_EPISODE_ORDERS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid episode_order '{episode_order}'. Must be one of: {sorted(VALID_EPISODE_ORDERS)}",
        )


def _clean_captions(mode: str = None, language: str = None) -> tuple:
    """Checked (captions, caption_language) for storing. The language may be '' for the default."""
    if mode is not None and mode not in VALID_CAPTIONS:
        raise HTTPException(
            status_code=400, detail=f"Invalid captions '{mode}'. Must be one of: {list(VALID_CAPTIONS)}")
    code = language_code(language)
    if code and not (code.isalpha() and len(code) <= 3):
        raise HTTPException(
            status_code=400, detail=f"'{language}' isn't a language code. Use something like en or eng")
    return mode, code or None


def _validate_transcode_settings(
    preset: str = None, hwaccel: str = None, output_fps: str = None,
    output_audio: str = None, output_range: str = None,
    output_aspect: str = None, allow_cpu_hdr: bool = False,
    decode_hwaccel: str = None,
) -> None:
    """
    hwaccel, output_range and allow_cpu_hdr are checked together: pass the
    channel's resulting values.
    """
    if decode_hwaccel is not None and decode_hwaccel not in VALID_DECODE_HWACCEL:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid decode_hwaccel '{decode_hwaccel}'. Must be one of: {sorted(VALID_DECODE_HWACCEL)}",
        )
    if output_aspect is not None and output_aspect not in VALID_OUTPUT_ASPECTS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid output_aspect '{output_aspect}'. Must be one of: {sorted(VALID_OUTPUT_ASPECTS)}",
        )
    if output_audio is not None and output_audio not in VALID_OUTPUT_AUDIO:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid output_audio '{output_audio}'. Must be one of: {sorted(VALID_OUTPUT_AUDIO)}",
        )
    if output_range is not None and output_range not in VALID_OUTPUT_RANGES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid output_range '{output_range}'. Must be one of: {sorted(VALID_OUTPUT_RANGES)}",
        )
    if output_range == "hdr" and hwaccel == "none" and not allow_cpu_hdr:
        raise HTTPException(
            status_code=400,
            detail="HDR output needs Hardware Acceleration, or 'Convert HDR on the CPU' turned on",
        )
    if output_fps is not None and output_fps not in VALID_OUTPUT_FPS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid output_fps '{output_fps}'. Must be one of: {sorted(VALID_OUTPUT_FPS)}",
        )
    if preset is not None and preset not in VALID_PRESETS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid transcode_preset '{preset}'. Must be one of: {sorted(VALID_PRESETS)}",
        )
    if hwaccel is not None and hwaccel not in VALID_HWACCEL:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid hwaccel '{hwaccel}'. Must be one of: {sorted(VALID_HWACCEL)}",
        )


def _validate_bug_settings(
    position: str = None, interval_seconds: int = None,
    duration_seconds: int = None, scale_percent: int = None,
    max_height_percent: int = None, opacity_percent: int = None,
) -> None:
    if position is not None and position not in VALID_BUG_POSITIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid bug_position '{position}'. Must be one of: {sorted(VALID_BUG_POSITIONS)}",
        )
    if interval_seconds is not None and interval_seconds < 0:
        raise HTTPException(status_code=400, detail="bug_interval_seconds must be >= 0")
    if duration_seconds is not None and duration_seconds <= 0:
        raise HTTPException(status_code=400, detail="bug_duration_seconds must be > 0")
    if scale_percent is not None and not (1 <= scale_percent <= 100):
        raise HTTPException(status_code=400, detail="bug_scale_percent must be between 1 and 100")
    if max_height_percent is not None and not (1 <= max_height_percent <= 100):
        raise HTTPException(status_code=400, detail="bug_max_height_percent must be between 1 and 100")
    if opacity_percent is not None and not (1 <= opacity_percent <= 100):
        raise HTTPException(status_code=400, detail="bug_opacity_percent must be between 1 and 100")


def _channel_to_dict(channel: Channel) -> dict:
    """Serialize a Channel ORM object to a dict."""
    return {
        "id": channel.id,
        "name": channel.name,
        "description": channel.description,
        "channel_number": channel.channel_number,
        "enabled": channel.enabled,
        "channel_type": channel.channel_type,
        "schedule_type": channel.schedule_type,
        "keep_parts_together": channel.keep_parts_together,
        "episode_order": channel.episode_order,
        "tuner_host_id": channel.tuner_host_id,
        "listing_provider_id": channel.listing_provider_id,
        "schedule_generated_through": channel.schedule_generated_through,
        "transcode_max_height": channel.transcode_max_height,
        "transcode_preset": channel.transcode_preset,
        "output_fps": channel.output_fps,
        "output_audio": channel.output_audio,
        "captions": channel.captions or "off",
        "caption_language": channel.caption_language,
        "output_range": channel.output_range,
        "output_aspect": channel.output_aspect,
        "hdr_only": channel.hdr_only,
        "allow_cpu_hdr": channel.allow_cpu_hdr,
        "decode_hwaccel": channel.decode_hwaccel,
        "decode_device": channel.decode_device,
        "decode_4k_only": channel.decode_4k_only,
        "hwaccel": channel.hwaccel,
        "hwaccel_device": channel.hwaccel_device,
        "bug_image_path": channel.bug_image_path,
        "bug_enabled": channel.bug_enabled,
        "bug_position": channel.bug_position,
        "bug_interval_seconds": channel.bug_interval_seconds,
        "bug_duration_seconds": channel.bug_duration_seconds,
        "bug_scale_percent": channel.bug_scale_percent,
        "bug_max_height_percent": channel.bug_max_height_percent,
        "bug_opacity_percent": channel.bug_opacity_percent,
        "logo_image_path": channel.logo_image_path,
        "logo_use_bug_image": channel.logo_use_bug_image,
        "created_at": channel.created_at,
        "updated_at": channel.updated_at,
    }


async def _attach_relations(channel: Channel, d: dict, db: AsyncSession) -> dict:
    """Attach libraries, filters, sub-channels etc. to a channel dict."""
    channel_id = channel.id
    lib_result = await db.execute(
        select(ChannelLibrary).where(ChannelLibrary.channel_id == channel_id)
    )
    d["libraries"] = [
        {
            "library_id": lib.library_id,
            "library_name": lib.library_name,
            "collection_type": lib.collection_type,
        }
        for lib in lib_result.scalars().all()
    ]

    gf_result = await db.execute(
        select(GenreFilter).where(GenreFilter.channel_id == channel_id)
    )
    d["genre_filters"] = [
        {"genre": gf.genre, "content_type": gf.content_type, "filter_type": gf.filter_type}
        for gf in gf_result.scalars().all()
    ]

    cs_result = await db.execute(
        select(ChannelCollectionSource).where(
            ChannelCollectionSource.channel_id == channel_id
        )
    )
    d["collection_sources"] = [
        {"collection_id": cs.collection_id, "collection_name": cs.collection_name}
        for cs in cs_result.scalars().all()
    ]

    os_result = await db.execute(
        select(ChannelOrderedSeries).where(ChannelOrderedSeries.channel_id == channel_id)
    )
    d["ordered_series"] = [
        {"series_key": s.series_key, "series_name": s.series_name}
        for s in os_result.scalars().all()
    ]

    sub_result = await db.execute(
        select(SubChannel).where(SubChannel.channel_id == channel.id).order_by(SubChannel.position)
    )
    d["sub_channels"] = [
        {"id": s.id, "enabled": s.enabled, "show_in_guide": s.show_in_guide,
         **describe_version(channel, s)}
        for s in sub_result.scalars().all()
    ]
    return d


# ─── GET /api/channels/ ───────────────────────────────────────────────────────

@router.get("/")
async def get_channels(db: AsyncSession = Depends(get_db)):
    """Return all channels with their libraries and genre filters."""
    logger.debug("get_channels called")
    result = await db.execute(select(Channel).order_by(Channel.id))
    channels = result.scalars().all()

    output = []
    for ch in channels:
        d = await _attach_relations(ch, _channel_to_dict(ch), db)
        output.append(d)

    logger.info(f"get_channels: returned {len(output)} channels")
    return output


# ─── GET /api/channels/{channel_id} ──────────────────────────────────────────

@router.get("/{channel_id}")
async def get_channel(channel_id: int, db: AsyncSession = Depends(get_db)):
    """Return a single channel with its libraries and genre filters."""
    logger.debug(f"get_channel called: channel_id={channel_id}")
    result = await db.execute(select(Channel).where(Channel.id == channel_id))
    channel = result.scalar_one_or_none()

    if not channel:
        logger.warning(f"get_channel: channel {channel_id} not found")
        raise HTTPException(status_code=404, detail="Channel not found")

    d = await _attach_relations(channel, _channel_to_dict(channel), db)
    logger.info(f"get_channel: returned channel '{channel.name}' (id={channel_id})")
    return d


# ─── POST /api/channels/ ─────────────────────────────────────────────────────

@router.post("/")
async def create_channel(data: CreateChannelRequest, db: AsyncSession = Depends(get_db)):
    """
    Create a new channel.

    Accepts a JSON body with name, description, channel_number, schedule_type,
    a list of library configs, and optional genre filters.

    If schedule_type is 'genre_auto', triggers initial 7-day schedule generation.
    """
    logger.debug(
        f"create_channel called: name='{data.name}', "
        f"libraries={len(data.libraries)}, "
        f"genre_filters={len(data.genre_filters or [])}, "
        f"schedule_type={data.schedule_type}, hwaccel={data.hwaccel}"
    )

    _validate_transcode_settings(
        data.transcode_preset, data.hwaccel, data.output_fps,
        data.output_audio, data.output_range, data.output_aspect, data.allow_cpu_hdr,
        data.decode_hwaccel,
    )
    _validate_episode_order(data.episode_order)
    captions, caption_language = _clean_captions(data.captions, data.caption_language)
    _validate_bug_settings(
        data.bug_position, data.bug_interval_seconds,
        data.bug_duration_seconds, data.bug_scale_percent,
        data.bug_max_height_percent, data.bug_opacity_percent,
    )

    channel = Channel(
        name=data.name,
        description=data.description,
        channel_number=data.channel_number,
        channel_type=data.channel_type,
        schedule_type=data.schedule_type,
        keep_parts_together=data.keep_parts_together,
        episode_order=data.episode_order,
        transcode_max_height=(data.transcode_max_height or _DEFAULT_HEIGHT),
        transcode_preset=data.transcode_preset,
        output_fps=data.output_fps,
        output_audio=data.output_audio,
        captions=captions,
        caption_language=caption_language,
        output_range=data.output_range,
        hdr_only=data.hdr_only,
        allow_cpu_hdr=data.allow_cpu_hdr,
        decode_hwaccel=data.decode_hwaccel,
        decode_device=data.decode_device or None,
        decode_4k_only=data.decode_4k_only,
        output_aspect=data.output_aspect,
        hwaccel=data.hwaccel,
        hwaccel_device=(data.hwaccel_device or None),
        bug_enabled=data.bug_enabled,
        bug_position=data.bug_position,
        bug_interval_seconds=data.bug_interval_seconds,
        bug_duration_seconds=data.bug_duration_seconds,
        bug_scale_percent=data.bug_scale_percent,
        bug_max_height_percent=data.bug_max_height_percent,
        bug_opacity_percent=data.bug_opacity_percent,
        logo_use_bug_image=data.logo_use_bug_image,
    )
    db.add(channel)
    await db.flush()  # Assign ID without committing

    # Persist library associations
    for lib in data.libraries:
        db.add(ChannelLibrary(
            channel_id=channel.id,
            library_id=lib.library_id,
            library_name=lib.library_name,
            collection_type=lib.collection_type,
        ))

    # Persist genre filters
    for gf in (data.genre_filters or []):
        db.add(GenreFilter(
            channel_id=channel.id,
            genre=gf.genre,
            content_type=gf.content_type,
            filter_type=gf.filter_type,
        ))

    # Persist collection sources
    for cs in (data.collection_sources or []):
        db.add(ChannelCollectionSource(
            channel_id=channel.id,
            collection_id=cs.collection_id,
            collection_name=cs.collection_name,
        ))

    # Persist in-order series
    for s in (data.ordered_series or []):
        db.add(ChannelOrderedSeries(
            channel_id=channel.id,
            series_key=s.series_key,
            series_name=s.series_name,
        ))

    await db.commit()
    await db.refresh(channel)
    logger.info(f"create_channel: created channel '{channel.name}' (id={channel.id})")

    # Kick off initial schedule generation for auto-schedule channels
    if channel.schedule_type == "genre_auto":
        try:
            from app.services.schedule_generator import generate_channel_schedule
            count = await generate_channel_schedule(channel.id, days=7, db=db)
            logger.info(
                f"create_channel: initial schedule generated — "
                f"{count} entries for channel {channel.id}"
            )
        except Exception as e:
            logger.error(
                f"create_channel: schedule generation failed for channel {channel.id}: {e}",
                exc_info=True
            )

    return {"id": channel.id, "message": "Channel created successfully"}


# ─── PUT /api/channels/{channel_id} ──────────────────────────────────────────

@router.put("/{channel_id}")
async def update_channel(
    channel_id: int,
    data: UpdateChannelRequest,
    db: AsyncSession = Depends(get_db)
):
    """
    Update an existing channel.

    Providing 'libraries' replaces all existing library associations.
    Providing 'genre_filters' replaces all existing genre filters.
    Omitting either field leaves them unchanged.
    """
    logger.debug(f"update_channel called: channel_id={channel_id}")
    result = await db.execute(select(Channel).where(Channel.id == channel_id))
    channel = result.scalar_one_or_none()

    if not channel:
        logger.warning(f"update_channel: channel {channel_id} not found")
        raise HTTPException(status_code=404, detail="Channel not found")

    _validate_transcode_settings(
        data.transcode_preset,
        data.hwaccel if data.hwaccel is not None else channel.hwaccel,
        data.output_fps,
        data.output_audio,
        data.output_range if data.output_range is not None else channel.output_range,
        data.output_aspect,
        data.allow_cpu_hdr if data.allow_cpu_hdr is not None else channel.allow_cpu_hdr,
        data.decode_hwaccel,
    )
    _validate_episode_order(data.episode_order)
    _validate_bug_settings(
        data.bug_position, data.bug_interval_seconds,
        data.bug_duration_seconds, data.bug_scale_percent,
        data.bug_max_height_percent, data.bug_opacity_percent,
    )
    captions, caption_language = _clean_captions(data.captions, data.caption_language)

    if data.name is not None:
        channel.name = data.name
    if data.description is not None:
        channel.description = data.description
    if data.channel_number is not None:
        channel.channel_number = data.channel_number
    if data.enabled is not None:
        channel.enabled = data.enabled
    if data.channel_type is not None:
        channel.channel_type = data.channel_type
    if data.schedule_type is not None:
        channel.schedule_type = data.schedule_type
    if data.keep_parts_together is not None:
        channel.keep_parts_together = data.keep_parts_together
    if data.episode_order is not None:
        channel.episode_order = data.episode_order

    if data.transcode_max_height is not None:
        channel.transcode_max_height = data.transcode_max_height or _DEFAULT_HEIGHT
    if data.transcode_preset is not None:
        channel.transcode_preset = data.transcode_preset
    if data.output_fps is not None:
        channel.output_fps = data.output_fps
    if data.output_audio is not None:
        channel.output_audio = data.output_audio
    if captions is not None:
        channel.captions = captions
    if data.caption_language is not None:
        channel.caption_language = caption_language     # "" = back to the default
    if data.output_range is not None:
        channel.output_range = data.output_range
    if data.hdr_only is not None:
        channel.hdr_only = data.hdr_only
    if data.allow_cpu_hdr is not None:
        channel.allow_cpu_hdr = data.allow_cpu_hdr
    if data.decode_hwaccel is not None:
        # Always arrive together: a device only makes sense for its decoder.
        channel.decode_hwaccel = data.decode_hwaccel
        channel.decode_device = data.decode_device or None
    if data.decode_4k_only is not None:
        channel.decode_4k_only = data.decode_4k_only
    if data.output_aspect is not None:
        channel.output_aspect = data.output_aspect
    if data.hwaccel is not None:
        channel.hwaccel = data.hwaccel
    if data.hwaccel_device is not None:
        channel.hwaccel_device = data.hwaccel_device or None
    if data.bug_enabled is not None:
        channel.bug_enabled = data.bug_enabled
    if data.bug_position is not None:
        channel.bug_position = data.bug_position
    if data.bug_interval_seconds is not None:
        channel.bug_interval_seconds = data.bug_interval_seconds
    if data.bug_duration_seconds is not None:
        channel.bug_duration_seconds = data.bug_duration_seconds
    if data.bug_scale_percent is not None:
        channel.bug_scale_percent = data.bug_scale_percent
    if data.bug_max_height_percent is not None:
        channel.bug_max_height_percent = data.bug_max_height_percent
    if data.bug_opacity_percent is not None:
        channel.bug_opacity_percent = data.bug_opacity_percent
    if data.logo_use_bug_image is not None:
        channel.logo_use_bug_image = data.logo_use_bug_image

    if data.libraries is not None:
        await db.execute(
            delete(ChannelLibrary).where(ChannelLibrary.channel_id == channel_id)
        )
        for lib in data.libraries:
            db.add(ChannelLibrary(
                channel_id=channel_id,
                library_id=lib.library_id,
                library_name=lib.library_name,
                collection_type=lib.collection_type,
            ))

    if data.genre_filters is not None:
        await db.execute(
            delete(GenreFilter).where(GenreFilter.channel_id == channel_id)
        )
        for gf in data.genre_filters:
            db.add(GenreFilter(
                channel_id=channel_id,
                genre=gf.genre,
                content_type=gf.content_type,
                filter_type=gf.filter_type,
            ))

    if data.collection_sources is not None:
        await db.execute(
            delete(ChannelCollectionSource).where(
                ChannelCollectionSource.channel_id == channel_id
            )
        )
        for cs in data.collection_sources:
            db.add(ChannelCollectionSource(
                channel_id=channel_id,
                collection_id=cs.collection_id,
                collection_name=cs.collection_name,
            ))

    if data.ordered_series is not None:
        await db.execute(
            delete(ChannelOrderedSeries).where(ChannelOrderedSeries.channel_id == channel_id)
        )
        for s in data.ordered_series:
            db.add(ChannelOrderedSeries(
                channel_id=channel_id,
                series_key=s.series_key,
                series_name=s.series_name,
            ))

    await db.commit()
    await db.refresh(channel)
    logger.info(f"update_channel: updated channel '{channel.name}' (id={channel_id})")
    return {"id": channel.id, "message": "Channel updated successfully"}


# ─── DELETE /api/channels/{channel_id} ───────────────────────────────────────

@router.delete("/{channel_id}")
async def delete_channel(channel_id: int, db: AsyncSession = Depends(get_db)):
    """
    Delete a channel.

    Also removes everything that belongs to it: schedule, libraries, genre
    filters, collection sources, series ordering and sub-channels.
    """
    logger.debug(f"delete_channel called: channel_id={channel_id}")
    result = await db.execute(select(Channel).where(Channel.id == channel_id))
    channel = result.scalar_one_or_none()

    if not channel:
        logger.warning(f"delete_channel: channel {channel_id} not found")
        raise HTTPException(status_code=404, detail="Channel not found")

    name = channel.name
    bug_path = channel.bug_image_path
    logo_path = channel.logo_image_path
    # SQLite only applies ON DELETE CASCADE with foreign keys switched on, which
    # this app doesn't do — remove these explicitly so a new channel that gets
    # the same id can't inherit them.
    for model in (
        ScheduleEntry, ChannelLibrary, GenreFilter, ChannelCollectionSource,
        ChannelOrderedSeries, ChannelSeriesProgress, SubChannel,
    ):
        await db.execute(delete(model).where(model.channel_id == channel_id))
    await db.delete(channel)
    await db.commit()
    for path, label in ((bug_path, "bug image"), (logo_path, "logo image")):
        if path and os.path.isfile(path):
            try:
                os.remove(path)
            except OSError as exc:
                logger.warning(f"delete_channel: could not remove {label} {path!r}: {exc}")
    logger.info(f"delete_channel: deleted channel '{name}' (id={channel_id})")
    return {"message": "Channel deleted successfully"}


# ─── POST /api/channels/{channel_id}/bug-image ───────────────────────────────
# Image for the channel's on-screen graphic ("bug"). Stored under
# settings.LOGOS_PATH as channel_{id}_bug{ext}; bug_image_path is only set
# once ffprobe confirms the upload actually decodes as an image, so a bad
# upload can't silently break the stream later.

_BUG_IMAGE_MAX_BYTES = 5 * 1024 * 1024  # 5MB
_BUG_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


async def _probe_is_image(path: str) -> bool:
    """True if ffprobe can find a video/image stream in the file at `path`."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height",
            "-of", "csv=p=0",
            path,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10.0)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return False
        if proc.returncode != 0:
            return False
        # A corrupt file can still be "demuxed" by extension with a stream
        # entry of width=0,height=0 and exit code 0 — require real dimensions.
        try:
            width_str, height_str = stdout.decode().strip().split(",")
            return int(width_str) > 0 and int(height_str) > 0
        except (ValueError, UnicodeDecodeError):
            return False
    except Exception as exc:
        logger.warning(f"_probe_is_image: ffprobe failed for {path!r}: {exc}")
        return False


_BUG_IMAGE_MEDIA_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
}


@router.get("/{channel_id}/bug-image")
async def get_bug_image(channel_id: int, db: AsyncSession = Depends(get_db)):
    """Serve the uploaded on-screen graphic image (for preview in the UI)."""
    logger.debug(f"get_bug_image: channel_id={channel_id}")
    result = await db.execute(select(Channel).where(Channel.id == channel_id))
    channel = result.scalar_one_or_none()
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")
    if not channel.bug_image_path or not os.path.isfile(channel.bug_image_path):
        raise HTTPException(status_code=404, detail="No bug image uploaded")
    ext = os.path.splitext(channel.bug_image_path)[1].lower()
    media_type = _BUG_IMAGE_MEDIA_TYPES.get(ext, "application/octet-stream")
    return FileResponse(channel.bug_image_path, media_type=media_type)


@router.post("/{channel_id}/bug-image")
async def upload_bug_image(
    channel_id: int,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    """Upload (or replace) the image used for this channel's on-screen graphic."""
    logger.debug(f"upload_bug_image: channel_id={channel_id}, filename={file.filename!r}")
    result = await db.execute(select(Channel).where(Channel.id == channel_id))
    channel = result.scalar_one_or_none()
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")

    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in _BUG_IMAGE_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Allowed: {sorted(_BUG_IMAGE_EXTENSIONS)}",
        )

    data = await file.read(_BUG_IMAGE_MAX_BYTES + 1)
    if len(data) > _BUG_IMAGE_MAX_BYTES:
        raise HTTPException(status_code=400, detail="Image must be 5MB or smaller")
    if not data:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")

    os.makedirs(settings.LOGOS_PATH, exist_ok=True)
    tmp_path = os.path.join(settings.LOGOS_PATH, f".channel_{channel_id}_bug_upload{ext}")
    with open(tmp_path, "wb") as f:
        f.write(data)

    if not await _probe_is_image(tmp_path):
        os.remove(tmp_path)
        logger.warning(f"upload_bug_image: channel {channel_id} — upload did not decode as an image")
        raise HTTPException(status_code=400, detail="That file doesn't look like a valid image")

    final_path = os.path.join(settings.LOGOS_PATH, f"channel_{channel_id}_bug{ext}")
    old_path = channel.bug_image_path
    os.replace(tmp_path, final_path)
    if old_path and old_path != final_path and os.path.isfile(old_path):
        try:
            os.remove(old_path)
        except OSError:
            pass

    channel.bug_image_path = final_path
    await db.commit()
    logger.info(f"upload_bug_image: channel {channel_id} — saved to {final_path!r}")
    return {"message": "Image uploaded", "bug_image_path": final_path}


@router.delete("/{channel_id}/bug-image")
async def delete_bug_image(channel_id: int, db: AsyncSession = Depends(get_db)):
    """Remove the on-screen graphic image (and clear the channel's setting)."""
    logger.debug(f"delete_bug_image: channel_id={channel_id}")
    result = await db.execute(select(Channel).where(Channel.id == channel_id))
    channel = result.scalar_one_or_none()
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")

    if channel.bug_image_path and os.path.isfile(channel.bug_image_path):
        try:
            os.remove(channel.bug_image_path)
        except OSError as exc:
            logger.warning(f"delete_bug_image: could not remove file: {exc}")
    channel.bug_image_path = None
    await db.commit()
    logger.info(f"delete_bug_image: channel {channel_id} — image removed")
    return {"message": "Image removed"}


# ─── POST /api/channels/{channel_id}/logo-image ──────────────────────────────
# The channel logo shown in the Jellyfin/IPTV guide (M3U tvg-logo, XMLTV
# <icon>) — a separate image from the on-screen graphic by default, but
# logo_use_bug_image lets a channel reuse the same upload for both instead
# of requiring two. Validation mirrors the bug-image endpoints above exactly
# (same size/type/decode checks) since the requirements are identical.

@router.get("/{channel_id}/logo-image")
async def get_logo_image(channel_id: int, db: AsyncSession = Depends(get_db)):
    """Serve the channel's effective logo image (for preview in the UI and for the M3U/XMLTV guide)."""
    logger.debug(f"get_logo_image: channel_id={channel_id}")
    result = await db.execute(select(Channel).where(Channel.id == channel_id))
    channel = result.scalar_one_or_none()
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")
    effective_path = channel.bug_image_path if channel.logo_use_bug_image else channel.logo_image_path
    if not effective_path or not os.path.isfile(effective_path):
        raise HTTPException(status_code=404, detail="No logo image available")
    ext = os.path.splitext(effective_path)[1].lower()
    media_type = _BUG_IMAGE_MEDIA_TYPES.get(ext, "application/octet-stream")
    return FileResponse(effective_path, media_type=media_type)


@router.post("/{channel_id}/logo-image")
async def upload_logo_image(
    channel_id: int,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    """Upload (or replace) a dedicated channel logo image."""
    logger.debug(f"upload_logo_image: channel_id={channel_id}, filename={file.filename!r}")
    result = await db.execute(select(Channel).where(Channel.id == channel_id))
    channel = result.scalar_one_or_none()
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")

    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in _BUG_IMAGE_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Allowed: {sorted(_BUG_IMAGE_EXTENSIONS)}",
        )

    data = await file.read(_BUG_IMAGE_MAX_BYTES + 1)
    if len(data) > _BUG_IMAGE_MAX_BYTES:
        raise HTTPException(status_code=400, detail="Image must be 5MB or smaller")
    if not data:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")

    os.makedirs(settings.LOGOS_PATH, exist_ok=True)
    tmp_path = os.path.join(settings.LOGOS_PATH, f".channel_{channel_id}_logo_upload{ext}")
    with open(tmp_path, "wb") as f:
        f.write(data)

    if not await _probe_is_image(tmp_path):
        os.remove(tmp_path)
        logger.warning(f"upload_logo_image: channel {channel_id} — upload did not decode as an image")
        raise HTTPException(status_code=400, detail="That file doesn't look like a valid image")

    final_path = os.path.join(settings.LOGOS_PATH, f"channel_{channel_id}_logo{ext}")
    old_path = channel.logo_image_path
    os.replace(tmp_path, final_path)
    if old_path and old_path != final_path and os.path.isfile(old_path):
        try:
            os.remove(old_path)
        except OSError:
            pass

    channel.logo_image_path = final_path
    await db.commit()
    logger.info(f"upload_logo_image: channel {channel_id} — saved to {final_path!r}")
    return {"message": "Image uploaded", "logo_image_path": final_path}


@router.delete("/{channel_id}/logo-image")
async def delete_logo_image(channel_id: int, db: AsyncSession = Depends(get_db)):
    """Remove the dedicated channel logo image (and clear the channel's setting)."""
    logger.debug(f"delete_logo_image: channel_id={channel_id}")
    result = await db.execute(select(Channel).where(Channel.id == channel_id))
    channel = result.scalar_one_or_none()
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")

    if channel.logo_image_path and os.path.isfile(channel.logo_image_path):
        try:
            os.remove(channel.logo_image_path)
        except OSError as exc:
            logger.warning(f"delete_logo_image: could not remove file: {exc}")
    channel.logo_image_path = None
    await db.commit()
    logger.info(f"delete_logo_image: channel {channel_id} — image removed")
    return {"message": "Image removed"}


# ─── GET /api/channels/{channel_id}/series ───────────────────────────────────

@router.get("/{channel_id}/series")
async def get_channel_series(channel_id: int, db: AsyncSession = Depends(get_db)):
    """
    List the series this channel's saved sources and filters produce.

    Used by the editor to pick which ones play in order. Fetches from Jellyfin,
    so it can take a few seconds on a large library.
    """
    logger.debug(f"get_channel_series called: channel_id={channel_id}")
    result = await db.execute(select(Channel.id).where(Channel.id == channel_id))
    if result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Channel not found")
    try:
        from app.services.schedule_generator import list_channel_series
        return {"series": await list_channel_series(channel_id, db)}
    except Exception as e:
        logger.error(f"get_channel_series failed for {channel_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


# ─── POST /api/channels/{channel_id}/generate-schedule ───────────────────────

@router.post("/{channel_id}/generate-schedule")
async def trigger_schedule_generation(
    channel_id: int,
    days: int = 7,
    reset: bool = False,
    restart_series: bool = False,
    db: AsyncSession = Depends(get_db)
):
    """
    Manually trigger schedule generation for a channel.

    With reset=true (default from UI): deletes all existing schedule entries
    and regenerates from now.  Without reset: appends from schedule_generated_through.

    In-order series carry on after the last episode that fully aired. With
    restart_series=true (needs reset=true) they start again from the beginning.
    """
    logger.debug(
        f"trigger_schedule_generation called: channel_id={channel_id}, days={days}, reset={reset}"
    )
    result = await db.execute(select(Channel).where(Channel.id == channel_id))
    channel = result.scalar_one_or_none()

    if not channel:
        logger.warning(f"trigger_schedule_generation: channel {channel_id} not found")
        raise HTTPException(status_code=404, detail="Channel not found")

    if reset:
        from sqlalchemy import delete as sa_delete
        from app.services.schedule_generator import save_series_progress
        await save_series_progress(channel, db, restart=restart_series)
        deleted = await db.execute(
            sa_delete(ScheduleEntry).where(ScheduleEntry.channel_id == channel_id)
        )
        channel.schedule_generated_through = None
        await db.commit()
        logger.info(
            f"trigger_schedule_generation: reset — deleted all entries for channel {channel_id}"
        )

    try:
        from app.services.schedule_generator import generate_channel_schedule
        count = await generate_channel_schedule(channel_id, days=days, db=db)
        logger.info(
            f"trigger_schedule_generation: {count} entries created for channel {channel_id}"
        )
        return {"message": f"Schedule generated: {count} entries created", "count": count}
    except Exception as e:
        logger.error(
            f"trigger_schedule_generation: failed for channel {channel_id}: {e}",
            exc_info=True
        )
        raise HTTPException(status_code=500, detail=str(e))


# ─── POST /api/channels/{channel_id}/register-livetv ─────────────────────────

@router.post("/{channel_id}/register-livetv")
async def register_livetv(
    channel_id: int,
    data: RegisterLiveTVRequest,
    db: AsyncSession = Depends(get_db),
):
    """
    Register JellyStream with Jellyfin Live TV.

    Creates a single global TunerHost (pointing at /api/livetv/m3u/all) and a
    single global ListingProvider (pointing at /api/livetv/xmltv/all), so that
    ALL channels — including ones added later — are served by one registration.

    The returned Jellyfin IDs are stored on this channel row so they can be used
    to unregister later.  public_url must be the JellyStream base URL as
    reachable from the Jellyfin server (e.g. "http://192.168.1.100:8000").
    """
    logger.debug(
        f"register_livetv called: channel_id={channel_id}, "
        f"public_url={data.public_url}, tuner_count={data.tuner_count}"
    )

    result = await db.execute(select(Channel).where(Channel.id == channel_id))
    channel = result.scalar_one_or_none()
    if not channel:
        logger.warning(f"register_livetv: channel {channel_id} not found")
        raise HTTPException(status_code=404, detail="Channel not found")

    # Global endpoints — all channels covered by a single Jellyfin tuner
    base = data.public_url.rstrip("/")
    m3u_url   = f"{base}/api/livetv/m3u/all"
    xmltv_url = f"{base}/api/livetv/xmltv/all"

    from app.core.config import settings
    from app.integrations.jellyfin import JellyfinClient

    client = JellyfinClient(
        base_url=settings.JELLYFIN_URL,
        api_key=settings.JELLYFIN_API_KEY,
        user_id=settings.JELLYFIN_USER_ID or None,
    )

    # ── Clean up any stale registrations before creating new ones ─────────────
    # This prevents duplicate tuners/providers when retrying after a partial
    # failure (e.g. tuner failed but listing provider already succeeded).
    if channel.tuner_host_id:
        logger.info(
            f"register_livetv: removing stale tuner {channel.tuner_host_id} "
            f"before re-registering"
        )
        try:
            await client.unregister_tuner_host(channel.tuner_host_id)
        except Exception as exc:
            logger.warning(f"register_livetv: stale tuner removal failed (ignored): {exc}")
        channel.tuner_host_id = None

    if channel.listing_provider_id:
        logger.info(
            f"register_livetv: removing stale listing provider "
            f"{channel.listing_provider_id} before re-registering"
        )
        try:
            await client.unregister_listing_provider(channel.listing_provider_id)
        except Exception as exc:
            logger.warning(
                f"register_livetv: stale listing provider removal failed (ignored): {exc}"
            )
        channel.listing_provider_id = None

    errors = []

    # ── Register tuner host ────────────────────────────────────────────────────
    try:
        tuner = await client.register_tuner_host(
            url=m3u_url,
            friendly_name="JellyStream",
            tuner_count=data.tuner_count,
            allow_hw_transcoding=data.allow_hw_transcoding,
            allow_fmp4_transcoding=data.allow_fmp4_transcoding,
            allow_stream_sharing=data.allow_stream_sharing,
            enable_stream_looping=data.enable_stream_looping,
            fallback_max_bitrate=data.fallback_max_bitrate,
            ignore_dts=data.ignore_dts,
            read_at_native_framerate=data.read_at_native_framerate,
        )
        channel.tuner_host_id = tuner.get("Id")
        logger.info(
            f"register_livetv: tuner registered id={channel.tuner_host_id} "
            f"(global, all channels) triggered by channel {channel_id}"
        )
    except Exception as exc:
        logger.error(
            f"register_livetv: tuner registration failed for channel {channel_id}: {exc}",
            exc_info=True,
        )
        errors.append(f"TunerHost: {exc}")

    # ── Register listing provider ──────────────────────────────────────────────
    try:
        provider = await client.register_listing_provider(
            listing_provider_type="xmltv",
            xmltv_url=xmltv_url,
            friendly_name="JellyStream EPG",
        )
        channel.listing_provider_id = provider.get("Id")
        logger.info(
            f"register_livetv: listing provider registered id={channel.listing_provider_id} "
            f"for channel {channel_id}"
        )
    except Exception as exc:
        logger.error(
            f"register_livetv: listing provider registration failed "
            f"for channel {channel_id}: {exc}",
            exc_info=True,
        )
        errors.append(f"ListingProvider: {exc}")

    await db.commit()
    await db.refresh(channel)

    if errors:
        raise HTTPException(
            status_code=502,
            detail=f"Partial registration failure: {'; '.join(errors)}",
        )

    return {
        "message": "Channel registered with Jellyfin Live TV",
        "tuner_host_id": channel.tuner_host_id,
        "listing_provider_id": channel.listing_provider_id,
        "m3u_url": m3u_url,
        "xmltv_url": xmltv_url,
    }


# ─── DELETE /api/channels/{channel_id}/register-livetv ───────────────────────

@router.delete("/{channel_id}/register-livetv")
async def unregister_livetv(channel_id: int, db: AsyncSession = Depends(get_db)):
    """
    Unregister this channel from Jellyfin Live TV.

    Removes the TunerHost and ListingProvider from Jellyfin, then clears
    the stored IDs from the channel row.
    """
    logger.debug(f"unregister_livetv called: channel_id={channel_id}")

    result = await db.execute(select(Channel).where(Channel.id == channel_id))
    channel = result.scalar_one_or_none()
    if not channel:
        logger.warning(f"unregister_livetv: channel {channel_id} not found")
        raise HTTPException(status_code=404, detail="Channel not found")

    if not channel.tuner_host_id and not channel.listing_provider_id:
        logger.info(f"unregister_livetv: channel {channel_id} is not registered, nothing to do")
        return {"message": "Channel is not registered with Jellyfin Live TV"}

    from app.core.config import settings
    from app.integrations.jellyfin import JellyfinClient

    client = JellyfinClient(
        base_url=settings.JELLYFIN_URL,
        api_key=settings.JELLYFIN_API_KEY,
        user_id=settings.JELLYFIN_USER_ID or None,
    )

    errors = []

    if channel.tuner_host_id:
        try:
            await client.unregister_tuner_host(channel.tuner_host_id)
            logger.info(
                f"unregister_livetv: removed tuner {channel.tuner_host_id} "
                f"for channel {channel_id}"
            )
            channel.tuner_host_id = None
        except Exception as exc:
            logger.error(
                f"unregister_livetv: failed to remove tuner "
                f"{channel.tuner_host_id}: {exc}",
                exc_info=True,
            )
            errors.append(f"TunerHost: {exc}")

    if channel.listing_provider_id:
        try:
            await client.unregister_listing_provider(channel.listing_provider_id)
            logger.info(
                f"unregister_livetv: removed listing provider "
                f"{channel.listing_provider_id} for channel {channel_id}"
            )
            channel.listing_provider_id = None
        except Exception as exc:
            logger.error(
                f"unregister_livetv: failed to remove listing provider "
                f"{channel.listing_provider_id}: {exc}",
                exc_info=True,
            )
            errors.append(f"ListingProvider: {exc}")

    await db.commit()
    await db.refresh(channel)

    if errors:
        raise HTTPException(
            status_code=502,
            detail=f"Partial unregistration failure: {'; '.join(errors)}",
        )

    return {"message": "Channel unregistered from Jellyfin Live TV"}
