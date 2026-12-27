"""
Closed captions: finding a program's subtitles and reading their text.

Used in two ways (Channel.captions): "burned" draws them into the picture,
"hls" sends them next to the video as WebVTT (see hls.py).

Reading embedded subtitles means reading the whole video file, which takes
seconds for a TV episode but minutes for a large movie. A CaptionTrack can
therefore be used while it is still being read: it knows how far it has got.
"""

import asyncio
import hashlib
import json
import os
import re
import time
from asyncio.subprocess import DEVNULL, PIPE
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from app.core.config import settings
from app.core.logging_config import get_logger

logger = get_logger(__name__)

MODES = ("off", "burned", "hls")
IMAGE_CODECS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle"}
_TEXT_FILES = (".srt", ".ass", ".ssa", ".vtt")
_CACHE_DAYS = 30
_START_EARLY_BELOW = 300        # tuning in this early, read from the start so the result can be kept

# ISO 639: 2-letter code, 3-letter codes (some languages have two), English name.
_LANGUAGES = [
    ("ar", "ara", "Arabic"), ("bg", "bul", "Bulgarian"), ("cs", "ces cze", "Czech"), ("da", "dan", "Danish"),
    ("de", "deu ger", "German"), ("el", "ell gre", "Greek"), ("en", "eng", "English"), ("es", "spa", "Spanish"),
    ("et", "est", "Estonian"), ("fa", "fas per", "Persian"), ("fi", "fin", "Finnish"), ("fr", "fra fre", "French"),
    ("he", "heb", "Hebrew"), ("hi", "hin", "Hindi"), ("hr", "hrv", "Croatian"), ("hu", "hun", "Hungarian"),
    ("id", "ind", "Indonesian"), ("is", "isl ice", "Icelandic"), ("it", "ita", "Italian"), ("ja", "jpn", "Japanese"),
    ("ko", "kor", "Korean"), ("lt", "lit", "Lithuanian"), ("lv", "lav", "Latvian"), ("ms", "msa may", "Malay"),
    ("nl", "nld dut", "Dutch"), ("no", "nor nob nno", "Norwegian"), ("pl", "pol", "Polish"),
    ("pt", "por", "Portuguese"), ("ro", "ron rum", "Romanian"), ("ru", "rus", "Russian"),
    ("sk", "slk slo", "Slovak"), ("sl", "slv", "Slovenian"), ("sr", "srp", "Serbian"), ("sv", "swe", "Swedish"),
    ("th", "tha", "Thai"), ("tr", "tur", "Turkish"), ("uk", "ukr", "Ukrainian"), ("vi", "vie", "Vietnamese"),
    ("zh", "zho chi", "Chinese"),
]
_TO_SHORT = {code: short for short, long, name in _LANGUAGES for code in (short, name.lower(), *long.split())}
LANGUAGE_NAMES = {short: name for short, _, name in _LANGUAGES}


def language_code(value: Optional[str]) -> str:
    """'eng', 'en-US', 'English' → 'en'. Unlisted ones stay as they are; '' = unknown."""
    value = (value or "").strip().lower()
    code = re.split(r"[-_]", value)[0]
    return "" if code in ("", "und", "unk", "mis") else _TO_SHORT.get(code, code)


def wanted_language(caption_language: Optional[str]) -> str:
    return language_code(caption_language) or language_code(settings.PREFERRED_AUDIO_LANGUAGE)


# ── Finding subtitles ─────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Subtitle:
    """One available subtitle: a file next to the video, or a stream inside it."""
    language: str = ""
    path: Optional[str] = None          # subtitle file
    stream_index: Optional[int] = None  # stream in the video
    codec: str = ""
    width: int = 0                      # canvas of image subtitles
    height: int = 0
    forced: bool = False                # only foreign dialogue
    hearing_impaired: bool = False
    commentary: bool = False

    @property
    def is_image(self) -> bool:
        return self.codec in IMAGE_CODECS


def subtitle_files(video: str) -> List[Subtitle]:
    """Text subtitle files belonging to a video, e.g. Movie.en.srt or Movie.eng.sdh.srt."""
    folder, name = os.path.split(video)
    stem = os.path.splitext(name)[0]
    try:
        names = sorted(os.listdir(folder or "."))
    except OSError:
        return []
    found = []
    for candidate in names:
        base, ext = os.path.splitext(candidate)
        if ext.lower() not in _TEXT_FILES or not (base == stem or base.startswith(stem + ".")):
            continue
        tags = [t.lower() for t in base[len(stem):].split(".") if t]
        languages = [language_code(t) for t in tags if re.split(r"[-_]", t)[0] in _TO_SHORT]
        found.append(Subtitle(
            language=languages[0] if languages else "", path=os.path.join(folder, candidate),
            forced="forced" in tags or "foreign" in tags,
            hearing_impaired=bool({"sdh", "cc", "hi"} & set(tags[1:] if languages else tags)),
            commentary="commentary" in tags,
        ))
    return found


async def _embedded(source: str) -> List[Subtitle]:
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error", "-select_streams", "s", "-print_format", "json", "-show_entries",
            "stream=index,codec_name,width,height:stream_tags=language,title"
            ":stream_disposition=forced,hearing_impaired,comment",
            source, stdout=PIPE, stderr=DEVNULL, stdin=DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        streams = json.loads(out).get("streams", [])
    except Exception as exc:
        logger.warning(f"captions: could not list the subtitles in {source.split('?')[0]}: {exc!r}")
        return []
    found = []
    for s in streams:
        tags = {k.lower(): v for k, v in (s.get("tags") or {}).items()}
        title, flags = tags.get("title", "").lower(), s.get("disposition") or {}
        found.append(Subtitle(
            language=language_code(tags.get("language")), stream_index=s["index"], codec=s.get("codec_name", ""),
            width=s.get("width") or 0, height=s.get("height") or 0,
            forced=bool(flags.get("forced")) or "forced" in title,
            hearing_impaired=bool(flags.get("hearing_impaired")) or bool(re.search(r"\b(sdh|cc)\b", title)),
            commentary=bool(flags.get("comment")) or "commentary" in title,
        ))
    return found


def choose_subtitle(available: List[Subtitle], language: str, images: bool) -> Optional[Subtitle]:
    """
    The best full subtitle in `language`, or one of unknown language. Text beats
    images, captions for the hard of hearing beat plain ones, and files next to
    the video beat streams inside it (they were usually added on purpose).
    """
    usable = [
        s for s in available
        if (not language or s.language in (language, "")) and not s.forced and not s.commentary and (images or not s.is_image)
    ]
    return min(usable, default=None, key=lambda s: (
        s.language != language, s.is_image, not s.hearing_impaired, s.path is None))


async def find_subtitle(source: str, language: str, images: bool) -> Optional[Subtitle]:
    files = subtitle_files(source) if os.path.isfile(source) else []
    return choose_subtitle(files + await _embedded(source), language, images)


# ── Reading them ──────────────────────────────────────────────────────────────

_TIME = re.compile(r"(-?\d+):(-?\d+):(-?\d+)\.(-?\d+)")
_TAG = re.compile(r"\{([^}]*)\}")


def _seconds(value: str) -> float:
    # ffmpeg writes "0:00:-1.-5" for a caption that was already showing where it started.
    h, m, s, cs = (int(v) for v in _TIME.match(value).groups())
    return max(0.0, h * 3600 + m * 60 + s + cs / 100)


def _ass_time(seconds: float) -> str:
    cs = round(seconds * 100)
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def plain_text(ass: str) -> str:
    """ASS text as WebVTT text: italics and line breaks are kept, drawings dropped."""
    if re.search(r"\\p[1-9]", ass):
        return ""
    italic, out, end = False, [], 0

    def escape(text):
        return (text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
                .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))

    for tag in _TAG.finditer(ass):
        out.append(escape(ass[end:tag.start()]))
        end = tag.end()
        for on in re.findall(r"\\i([01])(?!\d)", tag.group(1)):
            if (on == "1") != italic:
                italic = on == "1"
                out.append("<i>" if italic else "</i>")
    out.append(escape(ass[end:]) + ("</i>" if italic else ""))
    # An empty line would end the caption in WebVTT.
    return "\n".join(line.strip() for line in "".join(out).split("\n") if line.strip())


class CaptionTrack:
    """The text of one subtitle, from `base` seconds into the program onwards."""

    def __init__(self, source: str, subtitle: Subtitle, base: int, cache_file: Path, gently: bool = False):
        self.base = base
        self.done = False           # nothing more will come
        self.failed = False
        self.reached = float(base)  # captions are known up to here (program time)
        self._header: List[str] = []
        self._events: List[tuple] = []      # (start, end, Dialogue fields), relative to base
        self._cache_file = cache_file
        self._changed = asyncio.Event()
        self._process = None
        self.task = asyncio.create_task(self._read(source, subtitle, gently))

    def _add_line(self, line: str) -> None:
        if not line.startswith("Dialogue:"):
            if not self._events:
                self._header.append(line)
            return
        fields = line.split(",", 9)
        if len(fields) < 10:
            return
        try:
            start, end = _seconds(fields[1]), _seconds(fields[2])
        except (AttributeError, ValueError):
            return
        if end > start:
            self._events.append((start, end, fields))
            self.reached = max(self.reached, self.base + start)

    async def _read(self, source: str, subtitle: Subtitle, gently: bool) -> None:
        started = time.monotonic()
        converted = None
        try:
            if self._cache_file.is_file() and self.base == 0:
                for line in self._cache_file.read_text(encoding="utf-8").splitlines():
                    self._add_line(line)
                os.utime(self._cache_file)      # still in use
                return
            if subtitle.path:
                converted = source = self._as_utf8(subtitle.path)
            # gently: 10x playing speed, to leave the disk to whoever is watching.
            cmd = ["ffmpeg", "-nostdin", "-v", "error", *(["-readrate", "10"] if gently else []),
                   "-ss", str(self.base), "-i", source,
                   "-map", "0:s:0" if subtitle.path else f"0:{subtitle.stream_index}",
                   "-c:s", "ass", "-f", "ass", "-ignore_readorder", "1", "-flush_packets", "1", "pipe:1"]
            self._process = await asyncio.create_subprocess_exec(
                *cmd, stdout=PIPE, stderr=DEVNULL, stdin=DEVNULL, limit=1 << 20)
            async for line in self._process.stdout:
                self._add_line(line.decode("utf-8", errors="replace").rstrip("\r\n"))
                self._changed.set()
            code = await self._process.wait()
            self.failed = code != 0 and not self._events
            if code == 0 and self.base == 0:
                self.write(self._cache_file)
            logger.info(
                f"captions: read {len(self._events)} captions from {self.base}s on in "
                f"{time.monotonic() - started:.1f}s (exit code {code}): {subtitle.path or source.split('?')[0]}")
        except asyncio.CancelledError:
            self.failed = True
            raise
        except Exception as exc:
            self.failed = not self._events
            logger.warning(f"captions: could not read {subtitle.path or source.split('?')[0]}: {exc!r}")
        finally:
            if self._process is not None and self._process.returncode is None:
                self._process.kill()
                await self._process.wait()
            if converted:
                Path(converted).unlink(missing_ok=True)
            self.done = True
            self._changed.set()

    def _as_utf8(self, path: str) -> str:
        """Subtitle files come in many encodings, ffmpeg only takes UTF-8."""
        data = Path(path).read_bytes()
        encodings = ["utf-16"] if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ["utf-8-sig", "cp1252"]
        for encoding in encodings:
            try:
                text = data.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = data.decode("latin-1")
        copy = self._cache_file.with_name(
            f"{self._cache_file.stem}-{id(self)}-utf8{os.path.splitext(path)[1].lower()}")
        copy.write_text(text, encoding="utf-8")
        return str(copy)

    async def wait(self, until: float, timeout: float) -> None:
        """Wait until captions are known up to `until` (program time), at most `timeout` seconds."""
        deadline = time.monotonic() + timeout
        while not self.done and self.reached < until and (left := deadline - time.monotonic()) > 0:
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), timeout=left)
            except asyncio.TimeoutError:
                return

    def cues(self, start: float, end: float) -> List[tuple]:
        """(start, end, WebVTT text) of the captions showing between two program times."""
        found = []
        for s, e, fields in self._events:
            if self.base + s < end and self.base + e > start and (text := plain_text(fields[9])):
                found.append((self.base + s, self.base + e, text))
        return sorted(found)

    def write(self, path: Path) -> None:
        """Save what is known so far as an ASS file."""
        lines = [*self._header, *(
            ",".join([f[0], _ass_time(s), _ass_time(e), *f[3:]]) for s, e, f in self._events)]
        temporary = path.with_name(f"{path.name}.{id(self)}.part")
        temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
        temporary.replace(path)

    async def stop(self) -> None:
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


_tracks: dict = {}      # cache key → [CaptionTrack]


def _cache_dir() -> Path:
    path = Path(settings.CAPTIONS_PATH)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _cache_key(source: str, subtitle: Subtitle) -> str:
    parts = [source.split("?")[0], str(subtitle.stream_index)]
    for path in filter(None, (source, subtitle.path)):
        try:
            info = os.stat(path)
            parts += [path, str(info.st_mtime_ns), str(info.st_size)]
        except OSError:
            pass        # a URL
    return hashlib.sha1("|".join(parts).encode()).hexdigest()


def open_track(source: str, subtitle: Subtitle, offset: int, gently: bool = False) -> CaptionTrack:
    """The captions from `offset` seconds on: read before, being read already, or started now."""
    key = _cache_key(source, subtitle)
    known = [t for t in _tracks.get(key, []) if not t.failed]
    for track in known:
        if track.base <= offset and (track.done or track.reached >= offset):
            return track
    cache_file = _cache_dir() / f"{key}.ass"
    from_start = subtitle.path or offset < _START_EARLY_BELOW or cache_file.is_file()
    track = CaptionTrack(source, subtitle, 0 if from_start else offset, cache_file, gently)
    _tracks[key] = [*known, track]
    # Forget the oldest finished ones; whoever still uses one keeps it alive.
    for old in [k for k, tracks in _tracks.items() if all(t.done for t in tracks)][:-20]:
        del _tracks[old]
    return track


def clean_cache() -> None:
    """Delete saved captions that haven't been used for a while."""
    now = time.time()
    for path in _cache_dir().glob("*"):
        days = 1 if path.name.startswith("playing-") else _CACHE_DAYS
        if path.suffix in (".ass", ".part", ".srt", ".ssa", ".vtt") and path.stat().st_mtime < now - days * 86400:
            path.unlink(missing_ok=True)


async def shutdown() -> None:
    await asyncio.gather(*(t.stop() for tracks in _tracks.values() for t in tracks if not t.done))


# ── For the stream ────────────────────────────────────────────────────────────

_ENOUGH = 30                # seconds of captions worth starting with
_WAIT = 4.0                 # how long to hold up a stream for them
_WITHOUT = 60               # play this long without captions if there are too few yet


@dataclass
class Captions:
    """What one piece of a program is played with."""
    subtitle: Optional[Subtitle] = None
    track: Optional[CaptionTrack] = None    # "hls", and text that is being burned in
    file: Optional[str] = None              # ASS file to burn in
    file_base: int = 0                      # program time at which that file's clock starts
    play_seconds: Optional[int] = None      # stop after this long, as later captions aren't known yet

    @property
    def draws(self) -> bool:
        """Whether there's anything to burn into the picture."""
        return bool(self.file or (self.subtitle and self.subtitle.is_image))


async def prepare(source: str, offset: int, mode: str, language: str) -> Optional[Captions]:
    """Get captions ready for playing `source` from `offset`. None = it has none."""
    subtitle = await find_subtitle(source, language, images=mode == "burned")
    if subtitle is None:
        logger.info(f"captions: no usable '{language}' subtitles for {source.split('?')[0]}")
        return None
    if subtitle.is_image:
        return Captions(subtitle)
    track = open_track(source, subtitle, offset)
    if mode == "hls":
        return Captions(subtitle, track)

    await track.wait(float("inf"), _WAIT)
    if track.done:
        if track.failed:
            return None
        ready = None
    else:
        ready = int(track.reached - offset)
        if ready < _ENOUGH:
            return Captions(subtitle, track, play_seconds=_WITHOUT)
    # ffmpeg reads this file once, when it starts.
    path = _cache_dir() / f"playing-{id(track)}-{int(track.reached)}-{int(track.done)}.ass"
    track.write(path)
    return Captions(subtitle, track, str(path), track.base, ready)
