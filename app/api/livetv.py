"""Live TV API endpoints — M3U playlist and XMLTV EPG generation.

IMPORTANT: Literal routes (/m3u/all, /xmltv/all) are registered BEFORE
parameterised routes (/m3u/{channel_id}, /xmltv/{channel_id}) so that
FastAPI does not match "all" as an integer channel_id.
"""

import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.core.logging_config import get_logger
from app.models.channel import Channel
from app.models.schedule_entry import ScheduleEntry
from app.models.sub_channel import SubChannel
from app.services.sub_channels import (
    choose_version, describe_version, hls_path, main_number, number_key, sub_number, version_name,
)

logger = get_logger(__name__)
router = APIRouter()

# Matches app/services/stream_proxy.py's _MEDIA_TYPE — kept as a separate
# constant here (rather than importing it) since this module already avoids
# top-level imports from stream_proxy to prevent an import cycle (livetv.py
# imports stream_proxy functions locally, inside each route, instead).
_MEDIA_TYPE = "video/mp2t"

# ── helpers ──────────────────────────────────────────────────────────────────

def _base_url() -> str:
    if settings.JELLYSTREAM_PUBLIC_URL:
        return settings.JELLYSTREAM_PUBLIC_URL.rstrip("/")
    host = settings.HOST.rstrip("/")
    if not host.startswith("http"):
        host = f"http://{host}"
    return f"{host}:{settings.PORT}"


def _channel_logo_url(channel: Channel) -> Optional[str]:
    """
    URL for this channel's logo, or None if it doesn't have one.

    The effective path (dedicated upload, or the on-screen-graphic image
    when logo_use_bug_image is set) is resolved by GET /api/channels/{id}/
    logo-image itself at request time — this just decides whether to emit
    the URL at all, mirroring how schedule-entry thumbnails are handled
    below (emit if a path is set; let the serving endpoint 404 if it's
    since gone missing on disk).
    """
    effective_path = channel.bug_image_path if channel.logo_use_bug_image else channel.logo_image_path
    if not effective_path:
        return None
    return f"{_base_url()}/api/channels/{channel.id}/logo-image"


async def _enabled_channels(db: AsyncSession) -> list:
    """Enabled channels in number order."""
    result = await db.execute(select(Channel).where(Channel.enabled == True))
    return sorted(result.scalars().all(), key=lambda c: (number_key(main_number(c)), c.id))


async def _guide_versions(channel: Channel, db: AsyncSession) -> list:
    """The versions listed for a channel: None (itself), then its sub-channels."""
    result = await db.execute(
        select(SubChannel)
        .where(SubChannel.channel_id == channel.id, SubChannel.enabled == True,
               SubChannel.show_in_guide == True)
        .order_by(SubChannel.position)
    )
    return [None, *result.scalars().all()]


def _guide_id(channel_id: int, sub: Optional[SubChannel]) -> str:
    """Links an M3U line to its guide. Not a plain number for sub-channels, as players could take it for one."""
    return f"{channel_id}-sub{sub.id}" if sub else str(channel_id)


def _m3u_line(channel: Channel, sub: Optional[SubChannel] = None) -> str:
    # Quotes would end the attribute, and a line break the entry.
    name = " ".join(version_name(channel, sub).replace('"', "'").split())
    ch_num = sub_number(channel, sub) if sub else main_number(channel)
    if ((sub and sub.captions) or channel.captions) == "hls":
        stream_url = _base_url() + hls_path(channel, sub)
    else:
        stream_url = f"{_base_url()}/api/livetv/stream/{channel.id}" + (f"/{sub.id}" if sub else "")
    logo_url = _channel_logo_url(channel)
    logo_attr = f' tvg-logo="{logo_url}"' if logo_url else ""
    lines = (
        f'#EXTINF:-1 tvg-id="{_guide_id(channel.id, sub)}" tvg-name="{name}" '
        f'tvg-chno="{ch_num}"{logo_attr} group-title="JellyStream",'
        f'{ch_num} {name}\n'
        f'{stream_url}\n'
    )
    return lines


def _xmltv_channel(channel: Channel, sub: Optional[SubChannel] = None) -> str:
    logo_url = _channel_logo_url(channel)
    icon_line = f'    <icon src="{logo_url}"/>\n' if logo_url else ""
    return (
        f'  <channel id="{_guide_id(channel.id, sub)}">\n'
        f'    <display-name>{_xml_escape(version_name(channel, sub))}</display-name>\n'
        f'{icon_line}'
        f'  </channel>\n'
    )


def _xmltv_programme(entry: ScheduleEntry, sub: Optional[SubChannel] = None) -> str:
    start = entry.start_time.strftime("%Y%m%d%H%M%S +0000")
    stop = entry.end_time.strftime("%Y%m%d%H%M%S +0000")

    if entry.series_name:
        # Episode: show series name as title, episode title as sub-title
        main_title = _xml_escape(entry.series_name)
        sub_title = _xml_escape(entry.title)
    else:
        # Movie: just use the title, no sub-title
        main_title = _xml_escape(entry.title)
        sub_title = None

    lines = (
        f'  <programme channel="{_guide_id(entry.channel_id, sub)}" start="{start}" stop="{stop}">\n'
        f'    <title>{main_title}</title>\n'
    )

    if sub_title:
        lines += f'    <sub-title>{sub_title}</sub-title>\n'

    if entry.description:
        lines += f'    <desc lang="en">{_xml_escape(entry.description)}</desc>\n'

    # Thumbnail icon served via JellyStream's thumbnail endpoint
    if entry.thumbnail_path:
        thumb_url = f"{_base_url()}/api/livetv/thumbnail/{entry.id}"
        lines += f'    <icon src="{thumb_url}"/>\n'

    if entry.air_date:
        # XMLTV <date> wants YYYYMMDD; strip any "-" separators
        lines += f'    <date>{entry.air_date.replace("-", "")}</date>\n'

    if entry.season_number and entry.episode_number:
        # XMLTV uses 0-based season/episode numbers
        lines += (
            f'    <episode-num system="xmltv_ns">'
            f'{entry.season_number - 1}.{entry.episode_number - 1}.'
            f'</episode-num>\n'
        )

    # item_type as primary category, then genres
    lines += f'    <category>{_xml_escape(entry.item_type)}</category>\n'
    if entry.genres:
        try:
            genre_list = json.loads(entry.genres)
            for g in genre_list:
                lines += f'    <category>{_xml_escape(g)}</category>\n'
        except (json.JSONDecodeError, TypeError):
            pass

    if entry.content_rating:
        lines += (
            f'    <rating system="MPAA">'
            f'<value>{_xml_escape(entry.content_rating)}</value>'
            f'</rating>\n'
        )

    lines += '  </programme>\n'
    return lines


def _xml_escape(text: str) -> str:
    """Minimal XML character escaping."""
    return (
        text
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _xmltv_header() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE tv SYSTEM "xmltv.dtd">\n'
        '<tv generator-info-name="JellyStream">\n'
    )


# ─── GET /api/livetv/m3u/all ─────────────────────────────────────────────────
# MUST be registered before /m3u/{channel_id}

@router.get("/m3u/all")
async def get_all_m3u(db: AsyncSession = Depends(get_db)):
    """Generate M3U playlist for all enabled channels."""
    logger.debug("get_all_m3u called")

    channels = await _enabled_channels(db)

    m3u = "#EXTM3U\n"
    for ch in channels:
        for version in await _guide_versions(ch, db):
            m3u += _m3u_line(ch, version)

    logger.info(f"get_all_m3u: returned {len(channels)} channels")
    return Response(content=m3u, media_type="application/x-mpegURL")


# ─── GET /api/livetv/xmltv/all ───────────────────────────────────────────────
# MUST be registered before /xmltv/{channel_id}

@router.get("/xmltv/all")
async def get_all_xmltv(db: AsyncSession = Depends(get_db)):
    """Generate XMLTV EPG for all enabled channels (EPG window: -3h to +7d)."""
    logger.debug("get_all_xmltv called")

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    window_start = now - timedelta(hours=3)
    window_end = now + timedelta(days=7)

    channels = await _enabled_channels(db)

    xmltv = _xmltv_header()

    # Channel definitions
    versions = {ch.id: await _guide_versions(ch, db) for ch in channels}
    for ch in channels:
        for version in versions[ch.id]:
            xmltv += _xmltv_channel(ch, version)

    # Programme entries
    for ch in channels:
        entries_result = await db.execute(
            select(ScheduleEntry)
            .where(
                ScheduleEntry.channel_id == ch.id,
                ScheduleEntry.end_time > window_start,
                ScheduleEntry.start_time < window_end,
            )
            .order_by(ScheduleEntry.start_time)
        )
        entries = entries_result.scalars().all()
        for version in versions[ch.id]:
            for entry in entries:
                xmltv += _xmltv_programme(entry, version)

    xmltv += "</tv>\n"

    total_entries = sum(1 for line in xmltv.splitlines() if "<programme " in line)
    logger.info(
        f"get_all_xmltv: {len(channels)} channels, "
        f"~{total_entries} programme entries in window"
    )
    return Response(
        content=xmltv,
        media_type="application/xml",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


# ─── GET /api/livetv/m3u/{channel_id} ────────────────────────────────────────

@router.get("/m3u/{channel_id}")
async def get_channel_m3u(channel_id: int, db: AsyncSession = Depends(get_db)):
    """Generate M3U playlist for a single channel."""
    logger.debug(f"get_channel_m3u called: channel_id={channel_id}")

    result = await db.execute(select(Channel).where(Channel.id == channel_id))
    channel = result.scalar_one_or_none()

    if not channel:
        logger.warning(f"get_channel_m3u: channel {channel_id} not found")
        raise HTTPException(status_code=404, detail="Channel not found")

    m3u = "#EXTM3U\n"
    for version in await _guide_versions(channel, db):
        m3u += _m3u_line(channel, version)

    logger.info(f"get_channel_m3u: returned M3U for channel '{channel.name}'")
    return Response(content=m3u, media_type="application/x-mpegURL")


# ─── GET /api/livetv/xmltv/{channel_id} ──────────────────────────────────────

@router.get("/xmltv/{channel_id}")
async def get_channel_xmltv(channel_id: int, db: AsyncSession = Depends(get_db)):
    """Generate XMLTV EPG for a single channel (EPG window: -3h to +7d)."""
    logger.debug(f"get_channel_xmltv called: channel_id={channel_id}")

    result = await db.execute(select(Channel).where(Channel.id == channel_id))
    channel = result.scalar_one_or_none()

    if not channel:
        logger.warning(f"get_channel_xmltv: channel {channel_id} not found")
        raise HTTPException(status_code=404, detail="Channel not found")

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    window_start = now - timedelta(hours=3)
    window_end = now + timedelta(days=7)

    entries_result = await db.execute(
        select(ScheduleEntry)
        .where(
            ScheduleEntry.channel_id == channel_id,
            ScheduleEntry.end_time > window_start,
            ScheduleEntry.start_time < window_end,
        )
        .order_by(ScheduleEntry.start_time)
    )
    entries = entries_result.scalars().all()

    xmltv = _xmltv_header()
    versions = await _guide_versions(channel, db)
    for version in versions:
        xmltv += _xmltv_channel(channel, version)
    for version in versions:
        for entry in entries:
            xmltv += _xmltv_programme(entry, version)
    xmltv += "</tv>\n"

    logger.info(
        f"get_channel_xmltv: channel '{channel.name}', "
        f"{len(entries)} entries in EPG window"
    )
    return Response(content=xmltv, media_type="application/xml")


# ─── GET /api/livetv/thumbnail/{entry_id} ────────────────────────────────────

@router.get("/thumbnail/{entry_id}")
async def get_entry_thumbnail(entry_id: int, db: AsyncSession = Depends(get_db)):
    """Serve the preview thumbnail for a schedule entry."""
    result = await db.execute(
        select(ScheduleEntry).where(ScheduleEntry.id == entry_id)
    )
    entry = result.scalar_one_or_none()
    if not entry or not entry.thumbnail_path:
        raise HTTPException(status_code=404, detail="No thumbnail available")
    if not os.path.isfile(entry.thumbnail_path):
        raise HTTPException(status_code=404, detail="Thumbnail file not found on disk")
    logger.debug(f"get_entry_thumbnail: serving {entry.thumbnail_path!r}")
    return FileResponse(entry.thumbnail_path, media_type="image/jpeg")


# ─── GET /api/livetv/versions/{channel_id} ───────────────────────────────────

@router.get("/versions/{channel_id}")
async def get_versions(
    channel_id: int,
    max_bitrate_kbps: Optional[int] = None,
    max_height: Optional[int] = None,
    hdr: Optional[bool] = None,
    db: AsyncSession = Depends(get_db),
):
    """
    All versions of a channel, and which one suits a viewer with these limits.
    For media server plugins. Leave out whatever isn't known.
    """
    channel = await db.get(Channel, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail="Channel not found")
    subs = (await db.execute(
        select(SubChannel)
        .where(SubChannel.channel_id == channel_id, SubChannel.enabled == True)
        .order_by(SubChannel.position)
    )).scalars().all()
    versions = [describe_version(channel, s) for s in (None, *subs)]
    return {"chosen": choose_version(versions, max_bitrate_kbps, max_height, hdr), "versions": versions}


async def _check_sub(channel_id: int, sub_id: Optional[int], db: AsyncSession) -> None:
    """404/403 unless sub_id is None or a usable sub-channel of this channel."""
    if sub_id is None:
        return
    sub = await db.get(SubChannel, sub_id)
    if sub is None or sub.channel_id != channel_id:
        raise HTTPException(status_code=404, detail="Sub-channel not found")
    if not sub.enabled:
        raise HTTPException(status_code=403, detail="Sub-channel is disabled")


# ─── HEAD /api/livetv/stream/{channel_id}[/{sub_id}] ────────────────────────────────────
# Jellyfin probes streams with HEAD before opening them.  Return 200 + correct
# Content-Type without starting ffmpeg.

@router.head("/stream/{channel_id}")
@router.head("/stream/{channel_id}/{sub_id}")
async def stream_channel_head(
    channel_id: int, sub_id: Optional[int] = None, db: AsyncSession = Depends(get_db)
):
    """Probe endpoint — confirms stream availability without starting ffmpeg."""
    await _check_sub(channel_id, sub_id, db)
    from app.services.stream_proxy import get_current_entry
    entry = await get_current_entry(channel_id, db)
    if not entry:
        raise HTTPException(status_code=404, detail="No content scheduled at this time")
    return Response(
        status_code=200,
        headers={"Content-Type": _MEDIA_TYPE, "Accept-Ranges": "none"},
    )


# ─── GET /api/livetv/stream/{channel_id}[/{sub_id}] ─────────────────────────────────────

@router.get("/stream/{channel_id}")
@router.get("/stream/{channel_id}/{sub_id}")
async def stream_channel(
    channel_id: int, sub_id: Optional[int] = None, db: AsyncSession = Depends(get_db)
):
    """
    Proxy the current scheduled item for a channel, or one of its sub-channels,
    through ffmpeg.

    Seeks to the correct offset so the viewer joins the stream mid-programme,
    matching what real broadcast TV does.
    """
    logger.debug(f"stream_channel called: channel_id={channel_id}")

    result = await db.execute(select(Channel).where(Channel.id == channel_id))
    channel = result.scalar_one_or_none()

    if not channel:
        logger.warning(f"stream_channel: channel {channel_id} not found")
        raise HTTPException(status_code=404, detail="Channel not found")

    if not channel.enabled:
        logger.warning(f"stream_channel: channel {channel_id} is disabled")
        raise HTTPException(status_code=403, detail="Channel is disabled")
    await _check_sub(channel_id, sub_id, db)

    try:
        from app.services.stream_proxy import stream_channel as proxy_stream
        logger.info(f"stream_channel: delegating to stream_proxy for channel '{channel.name}'")
        return await proxy_stream(channel_id, db, sub_id)
    except ImportError:
        logger.error("stream_channel: stream_proxy service not yet available")
        raise HTTPException(status_code=503, detail="Stream proxy service not available")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"stream_channel: unexpected error for channel {channel_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


# ─── /api/livetv/hls/{version}/{name} ────────────────────────────────────────
# The stream as HLS, with captions that can be turned on and off if the captions
# setting is "hls". It works with any setting, as media servers remember this
# address for a while. version is "{channel_id}" or "{channel_id}-{sub_id}".

_NO_CACHE = {"Cache-Control": "no-cache"}


async def _hls_session(channel_id: int, sub_id: Optional[int], db: AsyncSession) -> tuple:
    """(session, settings), starting the stream if necessary."""
    from app.services import hls
    from app.services.stream_proxy import _TranscodeSettings, open_hub

    channel = await db.get(Channel, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail="Channel not found")
    if not channel.enabled:
        raise HTTPException(status_code=403, detail="Channel is disabled")
    await _check_sub(channel_id, sub_id, db)
    sub = await db.get(SubChannel, sub_id) if sub_id is not None else None
    s = _TranscodeSettings(channel, sub, sub.last_limit_kbps if sub else None)
    key = (channel_id, sub_id)
    session = hls.get_session(key)
    if session is None:
        hub, _, _ = await open_hub(channel_id, db, sub_id)
        session = hls.start_session(key, hub, s.caption_language)
    return session, s


@router.head("/hls/{version}/{name}")
async def hls_head(version: str, name: str, db: AsyncSession = Depends(get_db)):
    """Probe endpoint — doesn't start anything."""
    match = re.fullmatch(r"(\d+)(?:-(\d+))?", version)
    if not match or name != "master.m3u8":
        raise HTTPException(status_code=404, detail="Not found")
    await _check_sub(int(match[1]), int(match[2]) if match[2] else None, db)
    return await stream_channel_head(int(match[1]), None, db)


@router.get("/hls/{version}/{name}")
async def hls_file(version: str, name: str, request: Request, db: AsyncSession = Depends(get_db)):
    """Playlists, video pieces and WebVTT captions. Players start at master.m3u8."""
    from app.services import hls

    match = re.fullmatch(r"(\d+)(?:-(\d+))?", version)
    if not match:
        raise HTTPException(status_code=404, detail="Not found")
    channel_id, sub_id = int(match[1]), int(match[2]) if match[2] else None

    if name in ("master.m3u8", "video.m3u8", "captions.m3u8"):
        session, s = await _hls_session(channel_id, sub_id, db)
        if name == "master.m3u8":
            # Full addresses: for external players Jellyfin passes this text on from
            # its own address, where short ones would lead nowhere.
            base = (settings.JELLYSTREAM_PUBLIC_URL or str(request.base_url)).rstrip("/")
            text = hls.master_playlist(s, session.language, f"{base}/api/livetv/hls/{version}/")
        else:
            # Don't hold a database connection while waiting for the stream.
            await db.close()
            await session.ready()
            text = session.playlist(*(("v", "ts") if name == "video.m3u8" else ("c", "vtt")))
        return Response(text, media_type="application/vnd.apple.mpegurl", headers=_NO_CACHE)

    piece = re.fullmatch(r"(?:v(\d+)\.ts|c(\d+)\.vtt)", name)
    session = hls.get_session((channel_id, sub_id)) if piece else None
    if session is None:
        raise HTTPException(status_code=404, detail="Not found")
    await db.close()
    if piece[1]:
        return Response(session.find(int(piece[1])).data, media_type=_MEDIA_TYPE)
    return Response(await session.captions(int(piece[2])), media_type="text/vtt", headers=_NO_CACHE)
