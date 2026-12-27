"""Hardware detection and streaming performance test.

Finds the GPUs that really work, then tries every way of encoding and decoding
on them and the CPU, for each kind of channel and source file, and reports how
many channels each combination can stream at once.

The test runs the same ffmpeg commands channels use (_build_ffmpeg_cmd), only
without the real-time limit and with the output thrown away, so it exercises
the real filters, drivers and permissions rather than a lookalike.
"""

import asyncio
import grp
import json
import math
import os
import platform
import pwd
import random
import re
import stat
import time
from asyncio.subprocess import DEVNULL, PIPE, STDOUT
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.logging_config import get_logger
from app.models.schedule_entry import ScheduleEntry
from app.services.stream_proxy import _build_ffmpeg_cmd, active_viewers, decode_args

logger = get_logger(__name__)

_MEASURE_SECONDS = 3.0       # how long each run is timed for
_STARTUP_TIMEOUT = 30.0      # to produce the first output (GPU start-up can be slow)
_MAX_PARALLEL = 8            # copies run at once to find the machine's total throughput
_HEADROOM = 0.8              # share of the measured speed counted on in practice
_MEMORY_SHARE = 0.7          # share of the free memory streams may use
_CPU_FULL = 0.75             # above this share of all CPU time, the CPU is what's holding it back
_CHECK_FILES = 10            # scheduled files to compare GPU and CPU decoding on
_CHECK_SECONDS = 3           # how much of each
_CHECK_MIN_PSNR = 40.0       # dB; correct decoders are identical or far above this

_VENDORS = {"0x8086": "Intel", "0x1002": "AMD", "0x10de": "NVIDIA"}
_PCI_IDS = ("/usr/share/misc/pci.ids", "/usr/share/hwdata/pci.ids")

# What viewers' files are typically like: the everyday case and the worst case.
_SAMPLES = {
    "sdr": {
        "label": "1080p show",
        "info": {"codec_name": "h264", "pix_fmt": "yuv420p", "height": 1080, "color_space": "bt709",
                 "color_primaries": "bt709", "color_transfer": "bt709"},
    },
    "hdr": {
        "label": "4K HDR movie",
        "info": {"codec_name": "hevc", "pix_fmt": "yuv420p10le", "height": 2160, "color_space": "bt2020nc",
                 "color_primaries": "bt2020", "color_transfer": "smpte2084"},
    },
}

# Kinds of channel to test, smallest first in each range (see _TooSlow).
_OUTPUTS = [
    {"id": "720-sdr", "label": "720p SDR", "height": 720, "range": "sdr"},
    {"id": "1080-sdr", "label": "1080p SDR", "height": 1080, "range": "sdr"},
    {"id": "2160-sdr", "label": "4K SDR", "height": 2160, "range": "sdr"},
    {"id": "1080-hdr", "label": "1080p HDR10", "height": 1080, "range": "hdr"},
    {"id": "2160-hdr", "label": "4K HDR10", "height": 2160, "range": "hdr"},
]
# Fastest first (see _TooSlow).
_PRESETS = ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium"]
_REALTIME = 1.05             # a stream has to be at least this fast to play smoothly


# ── Hardware detection ───────────────────────────────────────────────────────

def _read(path: str) -> str:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


def _pci_name(vendor: str, device: str) -> str:
    """Name from the system's PCI ID list if it has one, else the bare ids."""
    maker = _VENDORS.get(vendor, "Unknown")
    for path in _PCI_IDS:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                in_vendor = False
                for line in f:
                    if line[:1] not in "\t#\n":
                        in_vendor = line.startswith(vendor[2:])
                    elif in_vendor and line.startswith("\t" + device[2:]):
                        name = line.strip()[4:].strip()
                        marketing = re.search(r"\[(.+)\]", name)
                        return f"{maker} {marketing.group(1) if marketing else name}"
        except OSError:
            continue
    return f"{maker} GPU ({vendor[2:]}:{device[2:]})"


def _name_from_driver(log: str) -> Optional[str]:
    """Pick the card's name out of ffmpeg's messages about opening it."""
    match = (re.search(r"Device \d+ selected: (.+?) \((?:discrete|integrated|virtual|software|unknown)\)", log)
             or re.search(r"VAAPI driver: Mesa .+? for (.+?) \(", log))
    if not match:
        return None
    name = re.sub(r"\((?:R|TM|C)\)", "", match.group(1), flags=re.I)   # Intel(R) Arc(tm)
    name = re.sub(r"\s*\([^)]*\)\s*$", "", name)                      # driver's code name
    return " ".join(name.split()) or None


async def _output_of(*cmd: str) -> str:
    """stdout and stderr of a short command, or "" if it can't be run."""
    try:
        proc = await asyncio.create_subprocess_exec(*cmd, stdin=DEVNULL, stdout=PIPE, stderr=STDOUT)
    except OSError:
        return ""
    try:
        return (await asyncio.wait_for(proc.communicate(), 15))[0].decode(errors="replace")
    except asyncio.TimeoutError:
        return ""
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


_names: Dict[str, str] = {}     # device → name reported by its driver


async def _dri_name(node: str, vendor: str, device: str) -> str:
    """
    The card's name as its own driver reports it. That needs nothing but the
    device and the driver, so it works the same inside a container.
    """
    if node not in _names:
        name = _name_from_driver(await _output_of(
            "ffmpeg", "-hide_banner", "-v", "verbose", "-init_hw_device", f"vaapi=va:{node}",
            "-init_hw_device", "vulkan=vk@va",
            "-f", "lavfi", "-i", "nullsrc=s=16x16", "-frames:v", "1", "-f", "null", "-"))
        if not name:
            return _pci_name(vendor, device) if vendor else f"GPU {Path(node).name}"
        _names[node] = name
    return _names[node]


async def _nvidia_names() -> Dict[str, str]:
    return dict(re.findall(r"^GPU (\d+): (.+?) \(UUID", await _output_of("nvidia-smi", "-L"), re.M))


def _access_problem(path: str) -> Optional[str]:
    """Explain why this process can't use a device node, or None if it can."""
    if os.access(path, os.R_OK | os.W_OK):
        return None
    try:
        info = os.stat(path)
    except OSError as exc:
        return f"Can't read {path}: {exc.strerror}"
    try:
        group = f"'{grp.getgrgid(info.st_gid).gr_name}' (id {info.st_gid})"
    except KeyError:
        group = f"id {info.st_gid}"
    try:
        user = pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        user = str(os.geteuid())
    return (
        f"JellyStream (user '{user}') isn't allowed to use {path}, which belongs to group "
        f"{group}. Add the user to that group and restart JellyStream. In a container, also "
        f"check that the group id passed in for the device matches the container's 'render' group."
    )


async def _ffmpeg_lists() -> tuple:
    """(version, encoder names, filter names, hwaccel names) of the installed ffmpeg."""
    version, encoders, filters, hwaccels = await asyncio.gather(
        *(_output_of("ffmpeg", "-hide_banner", "-v", "error", arg)
          for arg in ("-version", "-encoders", "-filters", "-hwaccels")))
    names = lambda text: {p[1] for p in (line.split() for line in text.splitlines()) if len(p) > 2}  # noqa: E731
    match = re.match(r"ffmpeg version (\S+)", version)
    return (match.group(1) if match else None), names(encoders), names(filters), set(hwaccels.split())


def _cpu_count() -> float:
    """Processor threads this process may use, honouring a container's CPU limit."""
    try:
        count = len(os.sched_getaffinity(0))
    except AttributeError:
        count = os.cpu_count() or 1
    quota, _, period = _read("/sys/fs/cgroup/cpu.max").partition(" ")
    if quota.isdigit() and period.isdigit():
        count = min(count, round(int(quota) / int(period), 1))
    return count


def _free_memory() -> Optional[int]:
    """Bytes available to new processes, honouring a container's own limit."""
    match = re.search(r"MemAvailable:\s+(\d+)", _read("/proc/meminfo"))
    free = int(match.group(1)) * 1024 if match else None
    limit, used = _read("/sys/fs/cgroup/memory.max"), _read("/sys/fs/cgroup/memory.current")
    if limit.isdigit() and used.isdigit():
        left = max(0, int(limit) - int(used))
        free = left if free is None else min(free, left)
    return free


async def detect_hardware() -> dict:
    """What this machine has, and which encoders could be used on it."""
    version, encoders, filters, hwaccels = await _ffmpeg_lists()
    match = re.search(r"model name\s*:\s*(.+)", _read("/proc/cpuinfo"))
    cpu = match.group(1) if match else (platform.processor() or platform.machine())

    options = [{
        "id": "none", "label": f"CPU — {cpu}", "hwaccel": "none", "device": None,
        "problem": None if "libx264" in encoders else "This ffmpeg has no libx264 encoder",
        "suggested": True,
    }]
    decoders = [{"id": "none", "label": "CPU", "hwaccel": "none", "device": None, "problem": None}]

    def add_decoder(hwaccel, device, label, problem):
        if {"nvdec": "cuda"}.get(hwaccel, hwaccel) not in hwaccels:
            problem = f"This ffmpeg was built without {hwaccel} support"
        decoders.append({"id": f"{hwaccel}:{device}", "label": label, "hwaccel": hwaccel,
                         "device": device, "problem": problem})

    def add(hwaccel, device, label, suggested, problem):
        if f"h264_{hwaccel}" not in encoders:
            problem = f"This ffmpeg was built without {hwaccel} support"
        options.append({"id": f"{hwaccel}:{device}", "label": label, "hwaccel": hwaccel,
                        "device": device, "problem": problem, "suggested": suggested})

    for node in sorted(Path("/dev/dri").glob("renderD*")):
        sysfs = f"/sys/class/drm/{node.name}/device"
        vendor, device = _read(f"{sysfs}/vendor"), _read(f"{sysfs}/device")
        if vendor == "0x10de":
            continue    # NVIDIA encodes through NVENC, below
        problem = _access_problem(str(node))
        name = await _dri_name(str(node), vendor, device)
        add_decoder("vaapi", str(node), name, problem)
        add("vaapi", str(node), f"{name} — VAAPI", True, problem)
        if vendor == "0x8086":
            add("qsv", str(node), f"{name} — Quick Sync", False, problem)

    nvidia = [n for n in sorted(Path("/dev").glob("nvidia[0-9]*")) if stat.S_ISCHR(n.stat().st_mode)]
    names = await _nvidia_names() if nvidia else {}
    for node in nvidia:
        index = node.name[len("nvidia"):]
        name, problem = names.get(index, f"NVIDIA GPU {index}"), _access_problem(str(node))
        add("nvenc", index, f"{name} — NVENC", True, problem)
        add_decoder("nvdec", index, name, problem)

    free = _free_memory()
    return {
        "cpu": cpu,
        "cpu_threads": _cpu_count(),
        "free_memory_mb": free // 1024 ** 2 if free is not None else None,
        "ffmpeg_version": version,
        "hdr_gpu_filter": "libplacebo" in filters,
        "hdr_cpu_filter": {"zscale", "tonemap"} <= filters,
        "encoders": options,
        "decoders": decoders,
    }


# ── Test clips ───────────────────────────────────────────────────────────────

def _data_dir() -> Path:
    return Path(settings.LOGOS_PATH).resolve().parent / "benchmark"


async def _sample(kind: str) -> str:
    """Path of a test clip, generating it the first time it's needed."""
    path = _data_dir() / f"{kind}.mkv"
    if path.is_file():
        return str(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{kind}.partial.mkv")

    # Noise makes the clip as demanding to decode as real film. The bitrates
    # are typical of a good 1080p file and of a 4K disc copy.
    if kind == "sdr":
        size, seconds = "1920x1080", 4
        video = ["-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "veryfast",
                 "-b:v", "8M", "-maxrate", "12M", "-bufsize", "12M"]
    else:
        size, seconds = "3840x2160", 2
        video = ["-pix_fmt", "yuv420p10le", "-c:v", "libx265", "-preset", "ultrafast",
                 "-b:v", "50M", "-maxrate", "60M", "-bufsize", "60M",
                 "-x265-params", "log-level=error"]
    info = _SAMPLES[kind]["info"]
    tags = (f"setparams=range=tv:colorspace={info['color_space']}"
            f":color_primaries={info['color_primaries']}:color_trc={info['color_transfer']}")
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=s={size}:r=24000/1001:d={seconds}",
        "-f", "lavfi", "-i", f"anoisesrc=a=0.1:r=48000:d={seconds}",
        "-vf", f"noise=alls=10:allf=t,{tags}", *video, "-g", "48",
        "-c:a", "ac3", "-ac", "6", str(temp),
    ]
    logger.info(f"_sample: creating test clip {path}")
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=DEVNULL, stderr=PIPE)
    try:
        _, err = await asyncio.wait_for(proc.communicate(), 300)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        temp.unlink(missing_ok=True)
        raise
    if proc.returncode != 0:
        temp.unlink(missing_ok=True)
        raise RuntimeError(f"Couldn't create the test clip: {err.decode(errors='replace')[-300:]}")
    temp.replace(path)
    return str(path)


# ── Measuring ────────────────────────────────────────────────────────────────

def _test_cmd(source: str, kind: str, enc: dict, dec: dict, output: dict, preset: Optional[str]) -> list:
    cmd = _build_ffmpeg_cmd(
        source, 0, video_info=_SAMPLES[kind]["info"], hwaccel=enc["hwaccel"],
        hwaccel_device=enc["device"], decode_hwaccel=dec["hwaccel"], decode_device=dec["device"],
        max_height=output["height"], hdr_output=output["range"] == "hdr", preset=preset or "veryfast",
    )
    cmd.remove("-re")                                   # run flat out
    at = cmd.index("-i")
    cmd[at:at] = ["-stream_loop", "-1"]                 # until told to stop
    cmd[-3:] = ["-loglevel", "error", "-nostats", "-stats_period", "0.2",
                "-progress", "pipe:1", "-y", "/dev/null"]
    cmd.insert(1, "-nostdin")
    return cmd


class _Run:
    """One ffmpeg process, tracking how much video it has produced."""

    def __init__(self):
        self.points: List[tuple] = []       # (wall time, media seconds)
        self.first = asyncio.Event()        # first output, or exit
        self.stderr = b""
        self.proc = None

    async def start(self, cmd: list) -> None:
        self.proc = await asyncio.create_subprocess_exec(*cmd, stdout=PIPE, stderr=PIPE)
        self._tasks = [asyncio.create_task(self._progress()), asyncio.create_task(self._errors())]

    async def _progress(self) -> None:
        async for line in self.proc.stdout:
            key, _, value = line.decode(errors="replace").strip().partition("=")
            if key == "out_time_us" and value.lstrip("-").isdigit() and int(value) > 0:
                self.points.append((time.monotonic(), int(value) / 1e6))
                self.first.set()
        self.first.set()

    async def _errors(self) -> None:
        async for line in self.proc.stderr:
            self.stderr = (self.stderr + line)[-3000:]

    def speed(self, start: float, end: float) -> float:
        """Seconds of video produced per second between two moments."""
        inside = [p for p in self.points if start <= p[0] <= end]
        if len(inside) < 2:
            return 0.0
        (t0, m0), (t1, m1) = inside[0], inside[-1]
        return (m1 - m0) / (t1 - t0) if t1 > t0 else 0.0

    def memory(self) -> int:
        match = re.search(r"VmHWM:\s+(\d+)", _read(f"/proc/{self.proc.pid}/status"))
        return int(match.group(1)) * 1024 if match else 0

    def cpu_seconds(self) -> float:
        fields = _read(f"/proc/{self.proc.pid}/stat").rpartition(")")[2].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK") if fields else 0.0

    async def stop(self) -> None:
        if self.proc is None:
            return
        if self.proc.returncode is None:
            try:
                self.proc.kill()
            except ProcessLookupError:
                pass
        await self.proc.wait()
        await asyncio.gather(*self._tasks, return_exceptions=True)


async def _measure(cmd: list, copies: int, seconds: Optional[float] = None) -> dict:
    """Run *copies* of cmd together. speeds holds one figure per surviving copy."""
    runs = [_Run() for _ in range(copies)]
    try:
        for run in runs:
            await run.start(cmd)
        try:
            await asyncio.wait_for(
                asyncio.gather(*(r.first.wait() for r in runs)), _STARTUP_TIMEOUT)
        except asyncio.TimeoutError:
            pass
        cpu_before = {r: r.cpu_seconds() for r in runs}
        start = time.monotonic()
        while time.monotonic() - start < (seconds or _MEASURE_SECONDS):
            if all(r.proc.returncode is not None for r in runs):
                break
            await asyncio.sleep(0.1)
        end = max(time.monotonic(), start + 0.001)
        alive = [r for r in runs if r.proc.returncode is None and r.points]
        memory = max((r.memory() for r in alive), default=0)
        speeds = [r.speed(start, end) for r in alive]
        cpu = sum(r.cpu_seconds() - cpu_before[r] for r in alive) / (end - start) / _cpu_count()
    finally:
        await asyncio.gather(*(r.stop() for r in runs), return_exceptions=True)
    failed = [r for r in runs if r not in alive]
    error = failed[0].stderr.decode(errors="replace").strip() if failed else ""
    return {"speeds": speeds, "memory": memory, "cpu": min(1.0, cpu), "error": error, "failed": len(failed)}


def _speed_estimate(total: float) -> float:
    """
    Channels a total speed is good for, as a decimal. The speed is rounded to a
    tenth first: runs vary by more than that, and it shouldn't cost a channel.
    """
    return round(round(total, 1) * _HEADROOM, 2)


def _estimate(single: float, total: float, stream_memory: int, free: Optional[int],
              encoder_limit: Optional[int]) -> dict:
    """Turn measured speeds into a number of channels."""
    estimate = _speed_estimate(total)
    channels, limited_by = int(estimate), "speed"
    tight = False
    if channels < 1 and single >= _REALTIME:
        channels, tight = 1, True       # keeps up, with nothing to spare
    if single < _REALTIME:
        channels = 0                    # no single stream reaches real time
    if channels and stream_memory and free is not None:
        fits = int(free * _MEMORY_SHARE / stream_memory)
        if fits < channels:
            channels, limited_by = fits, "memory"
    if encoder_limit is not None and encoder_limit < channels:
        channels, limited_by = encoder_limit, "encoder"
    return {"channels": channels, "estimate": estimate, "tight": tight, "limited_by": limited_by}


def _add_estimates(report: dict) -> None:
    """Bring a report saved before estimates were rounded up to date."""
    for r in report["results"]:
        if r["status"] != "ok" or "estimate" in r:
            continue
        r["estimate"] = _speed_estimate(r["total_speed"])
        if r["limited_by"] in ("cpu", "gpu") and r["single_speed"] >= _REALTIME:
            r["tight"] = r["estimate"] < 1
            r["channels"] = max(1, int(r["estimate"]))


async def _test_one(kind: str, enc: dict, dec: dict, output: dict, preset: Optional[str]) -> dict:
    cmd = _test_cmd(await _sample(kind), kind, enc, dec, output, preset)
    free = _free_memory()
    first = await _measure(cmd, 1)
    if not first["speeds"] or first["speeds"][0] <= 0:
        error = first["error"][-800:] or "ffmpeg produced no video"
        return {"status": "failed", "error": error}

    single = total = first["speeds"][0]
    cpu = first["cpu"]
    encoder_limit = None
    # One stream rarely keeps a whole machine busy, so run several together to
    # see what it can really do. Never more than fit in memory.
    copies = min(_MAX_PARALLEL, max(2, math.ceil(single)))
    if free is not None and first["memory"]:
        copies = min(copies, int(free * _MEMORY_SHARE / first["memory"]))
    if single >= _REALTIME and copies >= 2:
        together = await _measure(cmd, copies)
        total = max(total, sum(together["speeds"]))
        cpu = max(cpu, together["cpu"])
        if together["failed"]:
            encoder_limit = max(1, len(together["speeds"]))     # e.g. a GPU's session limit
    estimate = _estimate(round(single, 2), round(total, 2), first["memory"], free, encoder_limit)
    if estimate["limited_by"] == "speed":
        all_cpu = enc["hwaccel"] == dec["hwaccel"] == "none"
        estimate["limited_by"] = "cpu" if all_cpu or cpu >= _CPU_FULL else "gpu"
    return {
        "status": "ok",
        "single_speed": round(single, 2),
        "total_speed": round(total, 2),
        "stream_memory_mb": first["memory"] // 1024 ** 2,
        "cpu_percent": round(cpu * 100),
        **estimate,
    }


# ── Checking a GPU's decoding ────────────────────────────────────────────────

async def _scheduled_files() -> List[tuple]:
    """A random pick of (path, seconds into it) from what the channels play."""
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(
            select(ScheduleEntry.file_path, ScheduleEntry.duration)
            .where(ScheduleEntry.file_path.is_not(None)).distinct())).all()
    files = {path: (duration or 0) // 3 for path, duration in rows}
    picks = random.sample(sorted(files), min(len(files), _CHECK_FILES * 3))
    return [(p, files[p]) for p in picks if os.path.isfile(p)][:_CHECK_FILES]


async def _compare_decoding(path: str, offset: int, dec: dict) -> dict:
    """
    Decode the same few seconds on the GPU and the CPU and compare every frame.
    A driver can return damaged frames without any error, so this is the only
    way to notice.
    """
    span = ["-ss", str(offset), "-t", str(_CHECK_SECONDS)]
    log = await _output_of(
        "ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-v", "debug",
        *decode_args(dec["hwaccel"], dec["device"]), *span, "-i", path, *span, "-i", path,
        "-filter_complex",
        "[0:v:0]format=yuv420p10le[gpu];[1:v:0]format=yuv420p10le[cpu];[gpu][cpu]psnr",
        "-an", "-sn", "-f", "null", "-",
    )
    worst = re.search(r"PSNR .*?min:(\S+)", log)
    pixels = {"nvdec": "cuda"}.get(dec["hwaccel"], dec["hwaccel"])
    return {
        "file": os.path.basename(path),
        "used_gpu": f"Format {pixels} chosen" in log,
        "match": float(worst.group(1)) >= _CHECK_MIN_PSNR if worst else None,   # None = couldn't compare
    }


async def _check_decoder(dec: dict) -> dict:
    files = [(await _sample(kind), 0) for kind in _SAMPLES] + await _scheduled_files()
    results = [await _compare_decoding(path, offset, dec) for path, offset in files]
    for bad in (r for r in results if r["match"] is False):
        logger.warning(f"benchmark: {dec['label']} decodes '{bad['file']}' incorrectly")
    on_gpu = [r for r in results if r["used_gpu"] and r["match"] is not None]
    return {
        "checked": len(on_gpu),
        "bad_files": [r["file"] for r in on_gpu if not r["match"]],
        "cpu_files": sum(1 for r in results if not r["used_gpu"] and r["match"] is not None),
        "unreadable": sum(1 for r in results if r["match"] is None),
    }


# ── The background job ───────────────────────────────────────────────────────

_job: Optional[asyncio.Task] = None
_state: dict = {"running": False, "step": None, "done": 0, "total": 0, "seconds_left": None, "report": None}
_REPORT_VERSION = 2


def _report_path() -> Path:
    return _data_dir() / "last_report.json"


def benchmark_status() -> dict:
    """Progress of the running test, plus the latest (possibly partial) report."""
    if _state["report"] is None:
        try:
            report = json.loads(_report_path().read_text())
            if report.get("version") == _REPORT_VERSION:
                _add_estimates(report)
                _state["report"] = report
        except (OSError, ValueError):
            pass
    return dict(_state)


class _TooSlow:
    """
    Remembers what couldn't keep up. A slower preset or a larger picture can't
    do better, so those don't need testing.
    """

    def __init__(self):
        self._seen: List[tuple] = []

    @staticmethod
    def _key(t: dict) -> tuple:
        return t["encoder"]["id"], t["decoder"]["id"], t["source"], t["output"]["range"]

    @staticmethod
    def _size(t: dict) -> tuple:
        return t["output"]["height"], _PRESETS.index(t["preset"]) if t["preset"] else 0

    def add(self, test: dict) -> None:
        self._seen.append((self._key(test), self._size(test)))

    def covers(self, test: dict) -> bool:
        height, preset = self._size(test)
        return any(key == self._key(test) and height >= h and preset >= p for key, (h, p) in self._seen)


def _plan(encoders: List[dict], decoders: List[dict]) -> List[dict]:
    """Every combination to test. VAAPI has no presets, so it's tested once."""
    return [
        {"output": output, "source": source, "encoder": enc, "decoder": dec, "preset": preset}
        for output in _OUTPUTS
        for source in _SAMPLES
        for enc in encoders
        for dec in decoders
        for preset in ([None] if enc["hwaccel"] == "vaapi" else _PRESETS)
    ]


async def _wait_until_idle() -> None:
    """Testing would make a viewer's stream stutter, and spoil the results."""
    step = _state["step"]
    while active_viewers():
        _state["step"] = "Paused while someone is watching a channel"
        await asyncio.sleep(2)
    _state["step"] = step


async def _undisturbed(run):
    """The result of run(), repeated if someone started watching meanwhile."""
    while True:
        await _wait_until_idle()
        result = await run()
        if not active_viewers():
            return result


async def _check_encoder(enc: dict) -> Optional[str]:
    """Encode a moment of video. Returns what went wrong, or None if it works."""
    output = next(o for o in _OUTPUTS if o["id"] == "1080-sdr")
    cpu = {"hwaccel": "none", "device": None}
    result = await _measure(_test_cmd(await _sample("sdr"), "sdr", enc, cpu, output, "veryfast"), 1, seconds=0.5)
    if result["speeds"]:
        return None
    error = result["error"][-800:] or "ffmpeg produced no video"
    if "MFX session" in error:
        error = "Quick Sync's driver package (libmfx-gen) seems to be missing.\n\n" + error
    return error


async def _find_working_hardware(report: dict) -> tuple:
    """Try out every encoder and decoder. Returns those worth testing further."""
    hardware = await detect_hardware()
    report.update({k: hardware[k] for k in ("cpu", "cpu_threads", "ffmpeg_version", "encoders", "decoders")})
    vaapi_works = set()
    for enc in report["encoders"]:
        _state["step"] = f"Checking {enc['label']}"
        if enc["hwaccel"] == "qsv" and enc["device"] in vaapi_works:
            enc["skipped"] = "Not needed: VAAPI uses the same hardware and works."
            continue
        if not enc["problem"]:
            enc["problem"] = await _undisturbed(lambda: _check_encoder(enc))
        if not enc["problem"] and enc["hwaccel"] == "vaapi":
            vaapi_works.add(enc["device"])
    for dec in report["decoders"]:
        if dec["hwaccel"] == "none" or dec["problem"]:
            continue
        _state["step"] = f"Comparing the picture from {dec['label']} with the CPU's"
        dec["check"] = check = await _undisturbed(lambda: _check_decoder(dec))
        if check["bad_files"]:
            dec["problem"] = (f"It damaged the picture in {len(check['bad_files'])} of {check['checked']} files: "
                              + ", ".join(check["bad_files"]))
        elif not check["checked"]:
            dec["problem"] = "It didn't decode any of the test files."
    return ([e for e in report["encoders"] if not e["problem"] and "skipped" not in e],
            [d for d in report["decoders"] if not d["problem"]])


async def _run_job() -> None:
    started = time.monotonic()
    report = {"version": _REPORT_VERSION, "started_at": datetime.now(timezone.utc).isoformat(),
              "complete": False, "outputs": _OUTPUTS,
              "sources": [{"id": k, "label": v["label"]} for k, v in _SAMPLES.items()], "results": []}
    _state.update(running=True, step="Looking for hardware", done=0, total=0, seconds_left=None, report=report)
    try:
        tests = _plan(*await _find_working_hardware(report))
        _state["total"] = len(tests)
        too_slow, measured, testing_since = _TooSlow(), 0, time.monotonic()
        for i, t in enumerate(tests):
            enc, dec, output = t["encoder"], t["decoder"], t["output"]
            _state["step"] = (
                f"{_SAMPLES[t['source']]['label']} → {output['label']}: encode on {enc['label']}"
                f"{', preset ' + t['preset'] if t['preset'] else ''}; decode on {dec['label']}")
            if too_slow.covers(t):
                result = {"status": "skipped", "channels": 0}
            else:
                try:
                    result = await _undisturbed(
                        lambda: _test_one(t["source"], enc, dec, output, t["preset"]))
                except Exception as exc:
                    logger.error(f"benchmark: {_state['step']} failed: {exc}", exc_info=True)
                    result = {"status": "failed", "error": str(exc)}
                measured += 1
                if result["status"] == "failed" or result["single_speed"] < _REALTIME:
                    too_slow.add(t)
                logger.info(f"benchmark: {_state['step']} → {result}")
            report["results"].append({
                "output": output["id"], "source": t["source"], "encoder": enc["id"],
                "decoder": dec["id"], "preset": t["preset"], **result,
            })
            _state["done"] = i + 1
            left = sum(1 for later in tests[i + 1:] if not too_slow.covers(later))
            if measured:
                _state["seconds_left"] = round((time.monotonic() - testing_since) / measured * left)
        report["complete"] = True
        report["duration_seconds"] = round(time.monotonic() - started)
        try:
            _report_path().parent.mkdir(parents=True, exist_ok=True)
            _report_path().write_text(json.dumps(report))
        except OSError as exc:
            logger.warning(f"benchmark: couldn't save the report: {exc}")
    except Exception as exc:
        logger.error(f"benchmark: test failed: {exc}", exc_info=True)
        report["error"] = str(exc)
    finally:
        _state.update(running=False, step=None, seconds_left=None)


def start_benchmark() -> None:
    """Start the test in the background. Raises RuntimeError if one is running."""
    global _job
    if _state["running"]:
        raise RuntimeError("A test is already running")
    _state["running"] = True
    _job = asyncio.create_task(_run_job())


async def stop_benchmark() -> None:
    """Cancel a running test and its ffmpeg processes."""
    if _job and not _job.done():
        _job.cancel()
        try:
            await _job
        except (asyncio.CancelledError, Exception):
            pass
    _state.update(running=False, step=None)
