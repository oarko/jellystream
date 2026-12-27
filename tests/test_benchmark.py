"""Performance test: turning measurements into channel counts, and real runs."""
import asyncio
import shutil

import pytest

from app.services import benchmark

GB = 1024 ** 3
OPTS = {"max_height": 480, "output_aspect": "4:3", "output_fps": "24000/1001",
        "output_audio": "stereo", "output_range": "sdr", "preset": "ultrafast"}


@pytest.mark.parametrize("args,channels,limited_by,tight", [
    ((8.5, 10.25, GB // 4, 20 * GB, None), 8, "speed", False),
    ((1.1, 1.1, GB, 20 * GB, None), 1, "speed", True),       # keeps up, only just
    ((0.7, 0.7, GB, 20 * GB, None), 0, "speed", False),
    ((0.9, 3.0, GB, 20 * GB, None), 0, "speed", False),      # fast in total, no stream is
    ((8.0, 10.0, GB, 4 * GB, None), 2, "memory", False),
    ((8.0, 10.0, GB, 0, None), 0, "memory", False),
    ((8.0, 10.0, GB, None, 3), 3, "encoder", False),
])
def test_estimate(args, channels, limited_by, tight):
    got = benchmark._estimate(*args)
    assert (got["channels"], got["limited_by"], got["tight"]) == (channels, limited_by, tight)


def test_access_problem_names_the_group(tmp_path, monkeypatch):
    node = tmp_path / "renderD128"
    node.touch()
    monkeypatch.setattr(benchmark.os, "access", lambda *a: False)
    assert str(node.stat().st_gid) in benchmark._access_problem(str(node))


def _encoder(device=None, hwaccel="none"):
    return {"id": hwaccel, "label": hwaccel, "hwaccel": hwaccel, "device": device, "problem": None}


@pytest.fixture
def quick(tmp_path, monkeypatch):
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    monkeypatch.setattr(benchmark, "_data_dir", lambda: tmp_path)
    monkeypatch.setattr(benchmark, "_MEASURE_SECONDS", 1.0)
    monkeypatch.setattr(benchmark, "_MAX_PARALLEL", 2)
    monkeypatch.setattr(benchmark, "_SAMPLES", {"sdr": benchmark._SAMPLES["sdr"]})
    monkeypatch.setattr(benchmark, "_state",
                        {"running": False, "step": None, "done": 0, "total": 0, "report": None})


@pytest.mark.asyncio
async def test_working_and_broken_encoders(quick):
    await benchmark._run_job([_encoder(), _encoder("/dev/dri/nope", "vaapi")], OPTS)
    cpu, gpu = benchmark.benchmark_status()["report"]["results"]
    assert cpu["status"] == "ok" and cpu["single_speed"] > 0
    assert gpu["status"] == "failed" and gpu["error"]
    assert benchmark._report_path().is_file()


@pytest.mark.asyncio
async def test_stop_ends_the_ffmpeg_processes(quick, monkeypatch):
    monkeypatch.setattr(benchmark, "_MEASURE_SECONDS", 60.0)
    runs, start = [], benchmark._Run.start

    async def spy(self, cmd):
        await start(self, cmd)
        runs.append(self)

    monkeypatch.setattr(benchmark._Run, "start", spy)
    await benchmark.start_benchmark(["none"], OPTS)
    with pytest.raises(RuntimeError):
        await benchmark.start_benchmark(["none"], OPTS)
    while not (runs and runs[0].points):
        await asyncio.sleep(0.1)
    await benchmark.stop_benchmark()
    assert all(r.proc.returncode is not None for r in runs)
    assert benchmark.benchmark_status()["running"] is False
