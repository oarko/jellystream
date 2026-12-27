"""Bitrate rules for streams that must stay under a limit. No I/O. All values in kbit/s."""

import math

MIN_TOTAL_KBPS = 300
# MPEG-TS packaging: a share of the stream plus a fixed part (measured).
_PAYLOAD = 0.97
_FIXED_OVERHEAD = 60
# Aim this far below a media server's limit, since the bitrate varies a little.
_LIMIT_MARGIN = 0.9
# The lowest video bitrate (H.264) at which each height still looks reasonable.
_MIN_VIDEO = {2160: 8000, 1080: 3000, 720: 1400, 576: 900, 480: 600}
_SMALLEST_HEIGHT = 360


def total_bitrate(video: int, audio: int) -> int:
    """What a stream with this video and audio uses on the network."""
    return math.ceil((video + audio + _FIXED_OVERHEAD) / _PAYLOAD)


def split_bitrate(total: int, usual_audio: int) -> tuple:
    """Divide a total into (video, audio), giving audio less when there's little."""
    audio = min(usual_audio, max(usual_audio // 4, total // 8))
    return max(100, int(total * _PAYLOAD) - _FIXED_OVERHEAD - audio), audio


def under_limit(limit: int) -> int:
    """The total to aim for so that a stream stays under `limit`."""
    return max(MIN_TOTAL_KBPS, int(limit * _LIMIT_MARGIN))


def height_for(video: int, wanted: int, hevc: bool = False) -> int:
    """The tallest picture, up to `wanted`, that `video` kbit/s is enough for."""
    if hevc:
        video = video * 3 / 2
    if video >= next((_MIN_VIDEO[h] for h in sorted(_MIN_VIDEO) if h >= wanted), 0):
        return wanted
    return next((h for h, needed in _MIN_VIDEO.items() if h < wanted and video >= needed),
                min(wanted, _SMALLEST_HEIGHT))
