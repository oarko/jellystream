"""Cutting a live MPEG-TS stream into pieces that each start with a keyframe. No I/O."""

from typing import Iterator, List, NamedTuple, Optional

PACKET = 188
CLOCK = 90000                   # MPEG timestamps count at 90 kHz ...
WRAP = 1 << 33                 # ... and start again at 0 after 26.5 hours
_VIDEO_TYPES = {0x1B, 0x24}     # H.264, HEVC


def ts_difference(a: int, b: int) -> int:
    """a - b for timestamps, allowing for the wrap-around."""
    return (a - b + WRAP // 2) % WRAP - WRAP // 2


class Piece(NamedTuple):
    start: int          # timestamp of its first picture
    duration: float     # seconds
    data: bytes
    jump: bool = False  # the timestamps don't carry on from the piece before


def _payload(packet: bytes) -> bytes:
    control = packet[3] >> 4 & 3
    if not control & 1:
        return b""
    return packet[5 + packet[4]:] if control & 2 else packet[4:]


class TsReader:
    """Follows a stream's tables to find its video, and that video's keyframes."""

    def __init__(self):
        self.pat = self.pmt = b""
        self._pmt_pid = self._video_pid = None

    def keyframe(self, packet: bytes) -> Optional[int]:
        """The timestamp, if a keyframe starts in this packet."""
        if packet[0] != 0x47 or not packet[1] & 0x40:       # nothing starts here
            return None
        pid = (packet[1] & 0x1F) << 8 | packet[2]
        if pid == 0:
            self.pat = packet
            table = _payload(packet)
            if table:
                table = table[1 + table[0]:]
                end = 3 + ((table[1] & 0x0F) << 8 | table[2]) - 4
                for i in range(8, end, 4):
                    if table[i] << 8 | table[i + 1]:        # 0 is the network table
                        self._pmt_pid = (table[i + 2] & 0x1F) << 8 | table[i + 3]
                        break
        elif pid == self._pmt_pid:
            self.pmt = packet
            table = _payload(packet)
            table = table[1 + table[0]:]
            end = 3 + ((table[1] & 0x0F) << 8 | table[2]) - 4
            i = 12 + ((table[10] & 0x0F) << 8 | table[11])
            while i + 4 < end:
                if table[i] in _VIDEO_TYPES:
                    self._video_pid = (table[i + 1] & 0x1F) << 8 | table[i + 2]
                    break
                i += 5 + ((table[i + 3] & 0x0F) << 8 | table[i + 4])
        elif pid == self._video_pid and packet[3] & 0x20 and packet[4] and packet[5] & 0x40:
            pes = _payload(packet)
            if len(pes) >= 14 and pes[:3] == b"\0\0\1" and pes[7] & 0x80:
                t = pes[9:14]
                return (t[0] >> 1 & 7) << 30 | t[1] << 22 | t[2] >> 1 << 15 | t[3] << 7 | t[4] >> 1
        return None


def first_keyframe(chunk: bytes, reader: TsReader) -> Optional[int]:
    """Timestamp of the first keyframe in a chunk of whole packets."""
    for pos in range(0, len(chunk) - PACKET + 1, PACKET):
        found = reader.keyframe(chunk[pos:pos + PACKET])
        if found is not None:
            return found
    return None


class TsCutter:
    """
    Turns chunks of whole packets into Pieces. Each can be played by itself, as
    it starts with the stream's tables and a keyframe.
    """

    def __init__(self, min_seconds: float = 1.0, max_seconds: float = 4.4):
        self._min, self._max = min_seconds, max_seconds
        self._usual = 2.0
        self._jump = False
        self._reader = TsReader()
        self._parts: List[bytes] = []
        self._start: Optional[int] = None

    def feed(self, chunk: bytes) -> Iterator[Piece]:
        begin = 0
        for pos in range(0, len(chunk) - PACKET + 1, PACKET):
            at = self._reader.keyframe(chunk[pos:pos + PACKET])
            if at is None:
                continue
            if self._start is not None:
                duration = ts_difference(at, self._start) / CLOCK
                if 0 <= duration < self._min:
                    continue
                self._parts.append(chunk[begin:pos])
                jumps = not 0 <= duration <= self._max
                self._usual = duration = self._usual if jumps else duration
                yield Piece(self._start, duration, b"".join(self._parts), self._jump)
                self._jump = jumps
            self._parts = [self._reader.pat, self._reader.pmt]
            self._start, begin = at, pos
        if self._start is not None:
            self._parts.append(chunk[begin:])
