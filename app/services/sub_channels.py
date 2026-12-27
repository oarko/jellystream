"""Channel numbers, and what each version of a channel is like."""

import re
from decimal import Decimal
from typing import Dict, List, Optional

from app.models.channel import Channel
from app.models.sub_channel import SubChannel
from app.services.stream_proxy import _TranscodeSettings

MAX_SUB_CHANNELS = 9        # one decimal digit
_NUMBER = re.compile(r"\d{1,6}(\.\d{1,3})?")


# ── Numbers ───────────────────────────────────────────────────────────────────

def is_valid_number(number: str) -> bool:
    return bool(_NUMBER.fullmatch(number)) and Decimal(number) > 0


def main_number(channel: Channel) -> str:
    return channel.channel_number or f"100.{channel.id}"


def sub_number(channel: Channel, sub: SubChannel) -> str:
    """
    A sub-channel's own number, or one that follows its channel:
    101 → 101.1, 101.0 → 101.1, and 101.7 → 101.71.
    """
    if sub.channel_number:
        return sub.channel_number
    whole, _, decimals = main_number(channel).partition(".")
    return f"{whole}.{decimals.rstrip('0')}{sub.position}"


def number_key(number: str):
    """Sorts numbers by value. Equal for numbers players can't tell apart (101.1, 101.10)."""
    return (0, Decimal(number), "") if _NUMBER.fullmatch(number) else (1, Decimal(0), number)


def find_clashes(numbers: Dict[str, str]) -> Dict[str, List[str]]:
    """{name: number} → {number: [names]} for every number used more than once."""
    by_key: dict = {}
    for name, number in numbers.items():
        by_key.setdefault(number_key(number), []).append(name)
    return {numbers[names[0]]: names for names in by_key.values() if len(names) > 1}


def line_up(channels: List[Channel], subs: List[SubChannel]) -> Dict[str, str]:
    """{display name: number} of every channel and sub-channel."""
    by_id = {c.id: c for c in channels}
    numbers = {f"{c.name} (channel {c.id})": main_number(c) for c in channels}
    for s in subs:
        if s.channel_id in by_id:
            channel = by_id[s.channel_id]
            numbers[f"{version_name(channel, s)} (sub-channel {s.id})"] = sub_number(channel, s)
    return numbers


def suggest_numbers(channels: List[Channel], start: Optional[int] = None) -> Dict[int, str]:
    """
    Whole numbers for every channel, in their current order, which leaves the
    decimals for sub-channels. From `start` they simply count up; without it
    each keeps its whole number where that's free (101.1, 101.2, 109.1 → 101, 102, 109).
    """
    suggested, following = {}, start or 1
    for channel in sorted(channels, key=lambda c: (number_key(main_number(c)), c.id)):
        number = main_number(channel)
        if start is None and _NUMBER.fullmatch(number):
            following = max(following, int(Decimal(number)))
        suggested[channel.id] = str(following)
        following += 1
    return suggested


# ── Versions ──────────────────────────────────────────────────────────────────

def version_name(channel: Channel, sub: Optional[SubChannel] = None) -> str:
    return f"{channel.name} ({sub.name})" if sub else channel.name


def hls_path(channel: Channel, sub: Optional[SubChannel] = None) -> str:
    return f"/api/livetv/hls/{channel.id}{f'-{sub.id}' if sub else ''}/master.m3u8"


def describe_version(channel: Channel, sub: Optional[SubChannel] = None) -> dict:
    """What a viewer of the channel, or of one of its sub-channels, gets."""
    s = _TranscodeSettings(channel, sub, sub.last_limit_kbps if sub else None)
    path = f"/api/livetv/stream/{channel.id}" + (f"/{sub.id}" if sub else "")
    return {
        "sub_channel_id": sub.id if sub else None,
        "number": sub_number(channel, sub) if sub else main_number(channel),
        "name": version_name(channel, sub),
        "height": s.output_height(),
        "range": "hdr" if s.hdr_output else "sdr",
        "audio": s.output_audio,
        "bitrate_kbps": s.total_bitrate(),
        "captions": s.captions,
        "stream_path": path,
        "hls_path": hls_path(channel, sub) if s.captions == "hls" else None,
    }


def choose_version(
    versions: List[dict],
    max_bitrate_kbps: Optional[int] = None,
    max_height: Optional[int] = None,
    hdr: Optional[bool] = None,
) -> dict:
    """
    The best version for one viewer. `versions` starts with the main channel.

    Anything unknown (None) doesn't rule a version out, so a viewer nothing is
    known about gets the main channel. If nothing suits, the lightest is the
    most likely to play.
    """
    if max_bitrate_kbps is None and max_height is None and hdr is None:
        return versions[0]
    suitable = [
        v for v in versions
        if (not max_bitrate_kbps or v["bitrate_kbps"] <= max_bitrate_kbps)
        and (not max_height or v["height"] <= max_height)
        and (hdr is not False or v["range"] == "sdr")
    ]
    if suitable:
        # max() keeps the first of equals, i.e. the main channel.
        return max(suitable, key=lambda v: (v["height"], v["range"] == "hdr", v["bitrate_kbps"]))
    playable = [v for v in versions if hdr is not False or v["range"] == "sdr"] or versions
    return min(playable, key=lambda v: v["bitrate_kbps"])
