"""Hardware detection and streaming performance test.

Answers two questions for whatever machine JellyStream runs on: does each
encoder actually work, and how many channels can it stream at once?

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
import re
import stat
import time
from asyncio.subprocess import DEVNULL, PIPE
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from app.core.config import settings
from app.core.logging_config import get_logger
from app.services.stream_proxy import _build_ffmpeg_cmd

logger = get_logger(__name__)

_MEASURE_SECONDS = 5.0       # how long each run is timed for
_STARTUP_TIMEOUT = 30.0      # to produce the first output (GPU start-up can be slow)
_MAX_PARALLEL = 8            # copies run at once to find the machine's total throughput
_HEADROOM = 0.8              # share of the measured speed counted on in practice
_MEMORY_SHARE = 0.7          # share of the free memory streams may use

_VENDORS = {"0x8086": "Intel", "0x1002": "AMD", "0x10de": "NVIDIA"}
_PCI_IDS = ("/usr/share/misc/pci.ids", "/usr/share/hwdata/pci.ids")

# What viewers' files are typically like: the everyday case and the worst case.
_SAMPLES = {
    "sdr": {
        "label": "1080p show",
        "info": {"pix_fmt": "yuv420p", "height": 1080, "color_space": "bt709",
                 "color_primaries": "bt709", "color_transfer": "bt709"},
    },
    "hdr": {
        "label": "4K HDR movie",
        "info": {"pix_fmt": "yuv420p10le", "height": 2160, "color_space": "bt2020nc",
                 "color_primaries": "bt2020", "color_transfer": "smpte2084"},
    },
}


# ── Hardware detection ───────────────────────────────────────────────────────

def _read(path: str) -> str:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


def _gpu_name(vendor: str, device: str) -> str:
    """Look the GPU up in the system's PCI ID list, if it has one."""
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
    """(version, encoder names, filter names) of the installed ffmpeg."""
    async def out(*args):
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-hide_banner", *args, stdout=PIPE, stderr=DEVNULL)
            return (await asyncio.wait_for(proc.communicate(), 15))[0].decode(errors="replace")
        except (OSError, asyncio.TimeoutError):
            return ""
    version, encoders, filters = await asyncio.gather(out("-version"), out("-encoders"), out("-filters"))
    names = lambda text: {p[1] for p in (line.split() for line in text.splitlines()) if len(p) > 2}  # noqa: E731
    match = re.match(r"ffmpeg version (\S+)", version)
    return (match.group(1) if match else None), names(encoders), names(filters)


def _cpu_count() -> int:
    try:
        return len(os.sched_getaffinity(0))
    except AttributeError:
        return os.cpu_count() or 1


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
    version, encoders, filters = await _ffmpeg_lists()
    match = re.search(r"model name\s*:\s*(.+)", _read("/proc/cpuinfo"))
    cpu = match.group(1) if match else (platform.processor() or platform.machine())

    options = [{
        "id": "none", "label": f"CPU — {cpu}", "hwaccel": "none", "device": None,
        "problem": None if "libx264" in encoders else "This ffmpeg has no libx264 encoder",
        "suggested": True,
    }]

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
        name = _gpu_name(vendor, device) if vendor else f"GPU {node.name}"
        problem = _access_problem(str(node))
        add("vaapi", str(node), f"{name} — VAAPI", True, problem)
        if vendor == "0x8086":
            add("qsv", str(node), f"{name} — Quick Sync", False, problem)

    for node in sorted(Path("/dev").glob("nvidia[0-9]*")):
        if stat.S_ISCHR(node.stat().st_mode):
            index = node.name[len("nvidia"):]
            add("nvenc", index, f"NVIDIA GPU {index} — NVENC", True, _access_problem(str(node)))

    free = _free_memory()
    return {
        "cpu": cpu,
        "cpu_threads": _cpu_count(),
        "free_memory_mb": free // 1024 ** 2 if free is not None else None,
        "ffmpeg_version": version,
        "hdr_gpu_filter": "libplacebo" in filters,
        "hdr_cpu_filter": {"zscale", "tonemap"} <= filters,
        "encoders": options,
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

def _test_cmd(source: str, kind: str, hwaccel: str, device: Optional[str], opts: dict) -> list:
    cmd = _build_ffmpeg_cmd(
        source, 0, video_info=_SAMPLES[kind]["info"], hwaccel=hwaccel, hwaccel_device=device,
        hw_decode=False, max_height=opts["max_height"], preset=opts["preset"],
        output_fps=opts["output_fps"], output_audio=opts["output_audio"],
        output_aspect=opts["output_aspect"], hdr_output=opts["output_range"] == "hdr",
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


async def _measure(cmd: list, copies: int) -> dict:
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
        start = time.monotonic()
        while time.monotonic() - start < _MEASURE_SECONDS:
            if all(r.proc.returncode is not None for r in runs):
                break
            await asyncio.sleep(0.1)
        end = time.monotonic()
        alive = [r for r in runs if r.proc.returncode is None and r.points]
        memory = max((r.memory() for r in alive), default=0)
        speeds = [r.speed(start, end) for r in alive]
    finally:
        await asyncio.gather(*(r.stop() for r in runs), return_exceptions=True)
    failed = [r for r in runs if r not in alive]
    error = failed[0].stderr.decode(errors="replace").strip() if failed else ""
    return {"speeds": speeds, "memory": memory, "error": error, "failed": len(failed)}


def _estimate(single: float, total: float, stream_memory: int, free: Optional[int],
              encoder_limit: Optional[int]) -> dict:
    """Turn measured speeds into a number of channels."""
    channels, limited_by = int(total * _HEADROOM), "speed"
    tight = False
    if channels < 1 and single >= 1.05:
        channels, tight = 1, True       # keeps up, with nothing to spare
    if single < 1.05:
        channels = 0                    # no single stream reaches real time
    if channels and stream_memory and free is not None:
        fits = int(free * _MEMORY_SHARE / stream_memory)
        if fits < channels:
            channels, limited_by = fits, "memory"
    if encoder_limit is not None and encoder_limit < channels:
        channels, limited_by = encoder_limit, "encoder"
    return {"channels": channels, "tight": tight, "limited_by": limited_by}


async def _test_one(kind: str, hwaccel: str, device: Optional[str], opts: dict) -> dict:
    cmd = _test_cmd(await _sample(kind), kind, hwaccel, device, opts)
    free = _free_memory()
    first = await _measure(cmd, 1)
    if not first["speeds"] or first["speeds"][0] <= 0:
        return {"status": "failed", "error": first["error"][-800:] or "ffmpeg produced no video"}

    single = total = first["speeds"][0]
    encoder_limit = None
    # One stream rarely keeps a whole machine busy, so run several together to
    # see what it can really do. Never more than fit in memory.
    copies = min(_MAX_PARALLEL, max(2, math.ceil(single)))
    if free is not None and first["memory"]:
        copies = min(copies, int(free * _MEMORY_SHARE / first["memory"]))
    if single >= 1.05 and copies >= 2:
        together = await _measure(cmd, copies)
        total = max(total, sum(together["speeds"]))
        if together["failed"]:
            encoder_limit = max(1, len(together["speeds"]))     # e.g. a GPU's session limit
    return {
        "status": "ok",
        "single_speed": round(single, 2),
        "total_speed": round(total, 2),
        "stream_memory_mb": first["memory"] // 1024 ** 2,
        **_estimate(single, total, first["memory"], free, encoder_limit),
    }


# ── The background job ───────────────────────────────────────────────────────

_job: Optional[asyncio.Task] = None
_state: dict = {"running": False, "step": None, "done": 0, "total": 0, "report": None}


def _report_path() -> Path:
    return _data_dir() / "last_report.json"


def benchmark_status() -> dict:
    """Progress of the running test, plus the latest (possibly partial) report."""
    if _state["report"] is None:
        try:
            _state["report"] = json.loads(_report_path().read_text())
        except (OSError, ValueError):
            pass
    return dict(_state)


async def _run_job(encoders: List[dict], opts: dict) -> None:
    report = {"started_at": datetime.now(timezone.utc).isoformat(), "settings": opts,
              "complete": False, "results": []}
    _state.update(running=True, done=0, total=len(encoders) * len(_SAMPLES), report=report)
    try:
        for enc in encoders:
            for kind, sample in _SAMPLES.items():
                _state["step"] = f"{enc['label']}: {sample['label']}"
                if enc["problem"]:
                    result = {"status": "failed", "error": enc["problem"]}
                else:
                    try:
                        result = await _test_one(kind, enc["hwaccel"], enc["device"], opts)
                    except Exception as exc:
                        logger.error(f"benchmark: {_state['step']} failed: {exc}", exc_info=True)
                        result = {"status": "failed", "error": str(exc)}
                report["results"].append({
                    "encoder": enc["id"], "encoder_label": enc["label"],
                    "hwaccel": enc["hwaccel"], "device": enc["device"],
                    "source": kind, "source_label": sample["label"], **result,
                })
                _state["done"] += 1
                logger.info(f"benchmark: {_state['step']} → {result}")
        report["complete"] = True
        try:
            _report_path().parent.mkdir(parents=True, exist_ok=True)
            _report_path().write_text(json.dumps(report))
        except OSError as exc:
            logger.warning(f"benchmark: couldn't save the report: {exc}")
    finally:
        _state.update(running=False, step=None)


async def start_benchmark(encoder_ids: List[str], opts: dict) -> None:
    """Start the test in the background. Raises ValueError for unknown encoders."""
    global _job
    known = {e["id"]: e for e in (await detect_hardware())["encoders"]}
    unknown = [i for i in encoder_ids if i not in known]
    if unknown or not encoder_ids:
        raise ValueError(f"Unknown encoder: {unknown[0]}" if unknown else "Choose at least one encoder")
    if _state["running"]:
        raise RuntimeError("A test is already running")
    _state["running"] = True
    _job = asyncio.create_task(_run_job([known[i] for i in dict.fromkeys(encoder_ids)], opts))


async def stop_benchmark() -> None:
    """Cancel a running test and its ffmpeg processes."""
    if _job and not _job.done():
        _job.cancel()
        try:
            await _job
        except (asyncio.CancelledError, Exception):
            pass
    _state.update(running=False, step=None)
