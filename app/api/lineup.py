"""
Channel line-up endpoints: sub-channels and channel numbers.

Shares the /channels prefix with channels.py and MUST be registered before it,
so that /channels/numbering isn't taken for a channel id.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.channels import _clean_captions, _validate_transcode_settings
from app.api.schemas import RenumberRequest, SubChannelConfig
from app.core.database import get_db
from app.core.logging_config import get_logger
from app.models.channel import Channel
from app.models.sub_channel import SubChannel
from app.services import remote_limit
from app.services.bitrate import MIN_TOTAL_KBPS
from app.services.sub_channels import (
    MAX_SUB_CHANNELS, describe_version, find_clashes, is_valid_number, line_up,
    main_number, number_key, sub_number, suggest_numbers, version_name,
)

logger = get_logger(__name__)
router = APIRouter()


async def _load(db: AsyncSession) -> tuple:
    channels = (await db.execute(select(Channel).order_by(Channel.id))).scalars().all()
    subs = (await db.execute(
        select(SubChannel).order_by(SubChannel.channel_id, SubChannel.position)
    )).scalars().all()
    return channels, subs


async def _get_channel(channel_id: int, db: AsyncSession) -> Channel:
    channel = await db.get(Channel, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail="Channel not found")
    return channel


async def _get_sub(channel_id: int, sub_id: int, db: AsyncSession) -> SubChannel:
    sub = await db.get(SubChannel, sub_id)
    if sub is None or sub.channel_id != channel_id:
        raise HTTPException(status_code=404, detail="Sub-channel not found")
    return sub


def _reject_bad_number(number: str) -> None:
    if not is_valid_number(number):
        raise HTTPException(
            status_code=400, detail=f"'{number}' isn't a channel number. Use something like 101 or 101.1")


# ── Numbering ─────────────────────────────────────────────────────────────────

def _numbering(channels, subs, numbers: dict) -> dict:
    """The line-up as it would be with `numbers` ({channel_id: number}) applied. Saves nothing."""
    planned = [Channel(id=c.id, name=c.name, channel_number=numbers.get(c.id, c.channel_number))
               for c in channels]
    rows = [
        {
            "channel_id": c.id, "name": c.name, "current": main_number(old), "number": main_number(c),
            "sub_channels": [
                {"id": s.id, "name": s.name, "number": sub_number(c, s), "automatic": not s.channel_number}
                for s in subs if s.channel_id == c.id
            ],
        }
        for old, c in zip(channels, planned)
    ]
    rows.sort(key=lambda r: (number_key(r["current"]), r["channel_id"]))
    clashes = find_clashes(line_up(planned, subs))
    return {
        "channels": rows,
        "problems": [f"{number} is used by {' and '.join(names)}" for number, names in clashes.items()],
    }


@router.get("/numbering")
async def get_numbering(start: Optional[int] = None, db: AsyncSession = Depends(get_db)):
    """
    Suggest whole numbers for every channel, leaving the decimals for sub-channels.
    `start` counts up from there instead of staying close to the current numbers.
    """
    if start is not None and not 1 <= start <= 99999:
        raise HTTPException(status_code=400, detail="start must be between 1 and 99999")
    channels, subs = await _load(db)
    return _numbering(channels, subs, suggest_numbers(channels, start))


@router.put("/numbering")
async def renumber(data: RenumberRequest, db: AsyncSession = Depends(get_db)):
    """Renumber any channels in one go. With dry_run, only show the result."""
    channels, subs = await _load(db)
    by_id = {c.id: c for c in channels}
    numbers = {}
    for item in data.numbers:
        if item.channel_id not in by_id:
            raise HTTPException(status_code=404, detail=f"Channel {item.channel_id} not found")
        number = item.number.strip()
        _reject_bad_number(number)
        numbers[item.channel_id] = number
    result = _numbering(channels, subs, numbers)
    if data.dry_run:
        return result
    if result["problems"]:
        raise HTTPException(status_code=400, detail="; ".join(result["problems"]))
    for channel_id, number in numbers.items():
        by_id[channel_id].channel_number = number
    await db.commit()
    logger.info(f"renumber: changed {len(numbers)} channel numbers")
    return _numbering(channels, subs, {})


# ── Sub-channels ──────────────────────────────────────────────────────────────

_FIELDS = [name for name in SubChannelConfig.model_fields]


def _sub_to_dict(channel: Channel, sub: SubChannel, clashes: dict) -> dict:
    version = describe_version(channel, sub)
    taken = {number_key(n) for n in clashes}
    return {
        "id": sub.id, "channel_id": sub.channel_id, "position": sub.position,
        **{field: getattr(sub, field) for field in _FIELDS},
        "last_limit_kbps": sub.last_limit_kbps,
        "version": version,
        "number_clash": number_key(version["number"]) in taken,
    }


async def _apply(channel: Channel, sub: SubChannel, data: SubChannelConfig, db: AsyncSession) -> None:
    """Check `data` and copy it onto `sub`."""
    name = data.name.strip()
    if not name or len(name) > 100:
        raise HTTPException(status_code=400, detail="Give the sub-channel a name of up to 100 characters")
    if data.transcode_max_height is not None and not 144 <= data.transcode_max_height <= 2160:
        raise HTTPException(status_code=400, detail="transcode_max_height must be between 144 and 2160")
    if data.max_bitrate_kbps is not None and not MIN_TOTAL_KBPS <= data.max_bitrate_kbps <= 100000:
        raise HTTPException(
            status_code=400, detail=f"max_bitrate_kbps must be between {MIN_TOTAL_KBPS} and 100000")
    _validate_transcode_settings(
        preset=data.transcode_preset,
        hwaccel=data.hwaccel or channel.hwaccel,
        output_audio=data.output_audio,
        output_range=data.output_range or channel.output_range,
        allow_cpu_hdr=channel.allow_cpu_hdr,
        decode_hwaccel=data.decode_hwaccel,
    )

    values = {field: getattr(data, field) for field in _FIELDS}
    values["name"] = name
    values["captions"], values["caption_language"] = _clean_captions(data.captions, data.caption_language)
    values["channel_number"] = (data.channel_number or "").strip() or None
    if not data.hwaccel:
        values["hwaccel"] = values["hwaccel_device"] = None
    if not data.decode_hwaccel:
        values["decode_hwaccel"] = values["decode_device"] = None
    if not data.follow_remote_limit:
        values["follow_user_id"] = None
    if not values["follow_user_id"]:
        values["follow_user_name"] = None

    if values["channel_number"] and values["channel_number"] != sub.channel_number:
        number = values["channel_number"]
        _reject_bad_number(number)
        channels, subs = await _load(db)
        for owner, used in line_up(channels, [s for s in subs if s.id != sub.id]).items():
            if number_key(used) == number_key(number):
                raise HTTPException(status_code=400, detail=f"{number} is already used by {owner}")

    for field, value in values.items():
        setattr(sub, field, value)
    # Work out the bitrate now, for the editor; the stream reads it again itself.
    sub.last_limit_kbps = None
    if sub.follow_remote_limit:
        try:
            sub.last_limit_kbps = (await remote_limit.get_remote_limits()).limit_for(sub.follow_user_id)
        except Exception as exc:
            logger.warning(f"sub-channel '{name}': could not read the remote limit: {exc!r}")


@router.get("/{channel_id}/sub-channels")
async def list_sub_channels(channel_id: int, db: AsyncSession = Depends(get_db)):
    """The channel's own version, and its sub-channels."""
    channel = await _get_channel(channel_id, db)
    channels, subs = await _load(db)
    clashes = find_clashes(line_up(channels, subs))
    return {
        "main": describe_version(channel),
        "sub_channels": [_sub_to_dict(channel, s, clashes) for s in subs if s.channel_id == channel_id],
    }


@router.post("/{channel_id}/sub-channels", status_code=201)
async def create_sub_channel(channel_id: int, data: SubChannelConfig, db: AsyncSession = Depends(get_db)):
    """Add a sub-channel. Its number follows the channel's unless one is given."""
    channel = await _get_channel(channel_id, db)
    used = set((await db.execute(
        select(SubChannel.position).where(SubChannel.channel_id == channel_id))).scalars())
    free = next((p for p in range(1, MAX_SUB_CHANNELS + 1) if p not in used), None)
    if free is None:
        raise HTTPException(status_code=400, detail=f"A channel can have {MAX_SUB_CHANNELS} sub-channels at most")
    sub = SubChannel(channel_id=channel_id, position=free)
    await _apply(channel, sub, data, db)
    db.add(sub)
    await db.commit()
    await db.refresh(sub)
    logger.info(f"create_sub_channel: '{version_name(channel, sub)}' (id={sub.id})")
    return _sub_to_dict(channel, sub, {})


@router.put("/{channel_id}/sub-channels/{sub_id}")
async def update_sub_channel(
    channel_id: int, sub_id: int, data: SubChannelConfig, db: AsyncSession = Depends(get_db)
):
    """Replace all of a sub-channel's settings; anything left out returns to its default."""
    channel = await _get_channel(channel_id, db)
    sub = await _get_sub(channel_id, sub_id, db)
    await _apply(channel, sub, data, db)
    await db.commit()
    await db.refresh(sub)
    logger.info(f"update_sub_channel: '{version_name(channel, sub)}' (id={sub.id})")
    return _sub_to_dict(channel, sub, {})


@router.delete("/{channel_id}/sub-channels/{sub_id}")
async def delete_sub_channel(channel_id: int, sub_id: int, db: AsyncSession = Depends(get_db)):
    """Delete a sub-channel. The channel and its schedule are not affected."""
    sub = await _get_sub(channel_id, sub_id, db)
    await db.delete(sub)
    await db.commit()
    logger.info(f"delete_sub_channel: id={sub_id} of channel {channel_id}")
    return {"message": "Sub-channel deleted"}
