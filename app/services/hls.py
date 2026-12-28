"""
HLS version of a channel's stream, with captions the viewer can turn on and off.

It is another viewer of the channel's pipeline (_ChannelHub): the video is cut
into pieces as it is, without encoding it again, and kept in memory. Captions go
next to it as WebVTT, placed with the hub's `clocks`, which say what
moment of which program each timestamp is.
"""

import asyncio
import time
from collections import deque
from typing import Optional

from fastapi import HTTPException

from app.core.logging_config import get_logger
from app.services.captions import LANGUAGE_NAMES
from app.services.ts_segments import CLOCK, Piece, TsCutter, WRAP, ts_difference

logger = get_logger(__name__)

_LISTED = 8                 # pieces in the playlist (~2 s each)
_KEPT = 14                  # older ones stay a little longer for slow players
_TARGET_SECONDS = 4         # no piece is longer; must never change
_IDLE_SECONDS = 30          # HLS viewers don't disconnect, they just stop asking
_START_TIMEOUT = 25
_CUE_TIMEOUT = 2
_CUES_AHEAD = 4.1           # list captions this many seconds (two pieces) before they show

_sessions: dict = {}


class HlsSession:
    """One channel version being cut up, for all its HLS viewers."""

    def __init__(self, key: tuple, hub, language: str):
        self.key = key
        self.hub = hub
        self.language = language
        self.pieces: deque = deque(maxlen=_KEPT)    # (number, Piece)
        self.last_used = time.monotonic()
        self.ended = False
        self._jumps_gone = 0                        # in pieces no longer listed
        # Later sessions always get higher numbers, so a player that was still
        # connected to an earlier one carries on.
        self._next_number = self.first_number = int(time.time())
        self._changed = asyncio.Event()
        self._sub = hub.subscribe()
        self.task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        cutter = TsCutter()
        try:
            while time.monotonic() - self.last_used < _IDLE_SECONDS:
                try:
                    chunk = await asyncio.wait_for(self._sub.queue.get(), timeout=2)
                except asyncio.TimeoutError:
                    continue
                if chunk is None:
                    break
                for piece in cutter.feed(chunk):
                    if len(self.pieces) >= _LISTED:
                        self._jumps_gone += self.pieces[-_LISTED][1].jump
                    self.pieces.append((self._next_number, piece))
                    self._next_number += 1
                    self._changed.set()
        except Exception as exc:
            logger.error(f"hls {self.hub.label}: {exc}", exc_info=True)
        finally:
            self.ended = True
            self._changed.set()
            self.hub.unsubscribe(self._sub)
            if _sessions.get(self.key) is self:
                del _sessions[self.key]

    def touch(self) -> None:
        self.last_used = time.monotonic()

    async def ready(self) -> None:
        """Wait until there is enough to start playing."""
        deadline = time.monotonic() + _START_TIMEOUT
        while len(self.pieces) < 2 and not self.ended and time.monotonic() < deadline:
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), timeout=1)
            except asyncio.TimeoutError:
                pass
            self.touch()
        if len(self.pieces) < 2:
            raise HTTPException(status_code=503, detail="The stream didn't start in time")

    def playlist(self, prefix: str, ext: str) -> str:
        listed = list(self.pieces)[-_LISTED:]
        lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{_TARGET_SECONDS}",
                 f"#EXT-X-MEDIA-SEQUENCE:{listed[0][0]}",
                 f"#EXT-X-DISCONTINUITY-SEQUENCE:{self._jumps_gone}"]
        for number, piece in listed:
            if piece.jump:
                lines.append("#EXT-X-DISCONTINUITY")
            lines += [f"#EXTINF:{piece.duration:.3f},", f"{prefix}{number}.{ext}"]
        return "\n".join(lines) + "\n"

    def find(self, number: int) -> Piece:
        for known, piece in self.pieces:
            if known == number:
                return piece
        raise HTTPException(status_code=404, detail="That part of the stream is no longer available")

    async def captions(self, number: int) -> str:
        """The WebVTT file that goes with one piece of video.

        VLC opens a piece's captions only as it starts playing it, and drops what
        comes too late, so captions are listed two pieces before they show. Each is
        listed in one piece only: players based on ffmpeg show repeats stacked.
        """
        piece = self.find(number)
        # Caption times are the video's own timestamps, so that players that
        # ignore this line (anything using ffmpeg) show them at the right time too.
        out = ["WEBVTT", "X-TIMESTAMP-MAP=MPEGTS:0,LOCAL:00:00:00.000", ""]

        # Times below are seconds from the start of this piece.
        clocks = [(ts_difference(c.timestamp, piece.start) / CLOCK, c) for c in self.hub.clocks]
        for i, (begins, clock) in enumerate(clocks):
            ends = clocks[i + 1][0] if i + 1 < len(clocks) else float("inf")
            # Earlier pieces may have been read before this program was known, so
            # none of them list its captions: the piece it begins in catches up.
            first = begins >= 0 or number == self.first_number
            show_from, show_to = max(0.0, begins), min(piece.duration + _CUES_AHEAD, ends)
            if (clock.captions is None or clock.captions.track is None
                    or begins >= piece.duration or show_from >= show_to):
                continue
            shift = clock.position - begins         # program time at the start of this piece
            track = clock.captions.track
            await track.wait(shift + show_to, _CUE_TIMEOUT)
            for start, end, text in track.cues(shift + show_from, shift + show_to):
                if not first and start - shift < _CUES_AHEAD:
                    continue                       # listed in an earlier piece
                start, end = max(start - shift, begins), min(end - shift, ends)
                at = (piece.start + round(start * CLOCK)) % WRAP / CLOCK
                out += [f"{_vtt_time(at)} --> {_vtt_time(at + end - start)}", text, ""]
        return "\n".join(out) + "\n"


def _vtt_time(seconds: float) -> str:
    ms = max(0, round(seconds * 1000))
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02}.{ms % 1000:03}"


def master_playlist(settings, language: str, folder: str) -> str:
    """The address players open: the video, and its captions as a choice."""
    width, height = settings.output_size()
    name = LANGUAGE_NAMES.get(language, language or "Captions")
    code = f',LANGUAGE="{language}"' if language else ""
    media, group = [], ""
    if settings.captions == "hls":
        media = [f'#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="cc",NAME="{name}"{code},DEFAULT=YES,AUTOSELECT=YES,'
                 f'FORCED=NO,URI="{folder}captions.m3u8"']
        group = ',SUBTITLES="cc"'
    # Without CLOSED-CAPTIONS=NONE, Android players offer an empty "CC1" track.
    return "\n".join([
        "#EXTM3U", "#EXT-X-VERSION:3", *media,
        f"#EXT-X-STREAM-INF:BANDWIDTH={settings.total_bitrate() * 1000},RESOLUTION={width}x{height}{group},CLOSED-CAPTIONS=NONE",
        f"{folder}video.m3u8", "",
    ])


def get_session(key: tuple) -> Optional[HlsSession]:
    session = _sessions.get(key)
    if session is None or session.ended:
        return None
    session.touch()
    return session


def start_session(key: tuple, hub, language: str) -> HlsSession:
    session = get_session(key)
    if session is None:
        session = _sessions[key] = HlsSession(key, hub, language)
    return session
