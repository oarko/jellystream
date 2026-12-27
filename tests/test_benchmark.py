"""Performance test: turning measurements into channel counts, and real runs."""
import asyncio
import shutil

import pytest

from app.services import benchmark

GB = 1024 ** 3
OUT = {"id": "480-sdr", "label": "480p", "height": 480, "range": "sdr"}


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


def test_a_hair_too_slow_doesnt_cost_a_channel():
    assert benchmark._estimate(1.99, 2.47, 0, None, None)["channels"] == 2
    assert benchmark._estimate(1.94, 2.28, 0, None, None)["channels"] == 1


def test_saved_reports_get_the_same_estimates():
    def row(total, **kw):
        return {"status": "ok", "single_speed": 1.5, "total_speed": total, "channels": 1,
                "tight": False, "limited_by": "gpu", **kw}
    report = {"results": [row(2.47), row(2.47, limited_by="memory"), row(0.8, single_speed=0.8, channels=0),
                          {"status": "skipped", "channels": 0}]}
    benchmark._add_estimates(report)
    assert [r["channels"] for r in report["results"]] == [2, 1, 0, 0]


def test_access_problem_names_the_group(tmp_path, monkeypatch):
    node = tmp_path / "renderD128"
    node.touch()
    monkeypatch.setattr(benchmark.os, "access", lambda *a: False)
    assert str(node.stat().st_gid) in benchmark._access_problem(str(node))


@pytest.mark.parametrize("log,name", [
    ("[x @ 0x5] Device 1 selected: Intel(R) Arc(tm) A310 Graphics (DG2) (discrete) (0x56a6)", "Intel Arc A310 Graphics"),
    ("Device 0 selected: AMD Radeon RX 6900 XT (RADV NAVI21) (discrete) (0x73af)", "AMD Radeon RX 6900 XT"),
    ("VAAPI driver: Mesa Gallium driver 26.2.4 for AMD Radeon RX 6900 XT (radeonsi, navi21).", "AMD Radeon RX 6900 XT"),
    ("VAAPI driver: Intel iHD driver for Intel(R) Gen Graphics - 25.2.3 ().", None),
])
def test_gpu_name_comes_from_the_driver(log, name):
    assert benchmark._name_from_driver(log) == name


@pytest.mark.asyncio
async def test_damaged_frames_are_noticed(quick, tmp_path, monkeypatch):
    """Stand in for a bad GPU by altering the picture on the 'GPU' side only."""
    good = await benchmark._sample("sdr")
    dec = {"id": "x", "label": "x", "hwaccel": "none", "device": None}
    assert (await benchmark._compare_decoding(good, 0, dec))["match"] is True
    real = benchmark._output_of

    async def damaged(*cmd):
        return await real(*(c.replace("[gpu];", ",hue=h=90[gpu];") for c in cmd))

    monkeypatch.setattr(benchmark, "_output_of", damaged)
    assert (await benchmark._compare_decoding(good, 0, dec))["match"] is False
    assert (await benchmark._compare_decoding(str(tmp_path / "gone.mkv"), 0, dec))["match"] is None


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
    monkeypatch.setattr(benchmark, "_OUTPUTS", [{**OUT, "id": "1080-sdr"}])
    monkeypatch.setattr(benchmark, "_PRESETS", ["ultrafast", "medium"])
    monkeypatch.setattr(benchmark, "_state",
                        {"running": False, "step": None, "done": 0, "total": 0, "seconds_left": None, "report": None})


def _hardware(monkeypatch, encoders, decoders=()):
    async def detect():
        return {"cpu": "x", "cpu_threads": 1, "ffmpeg_version": "x",
                "encoders": encoders, "decoders": [_encoder(), *decoders]}
    monkeypatch.setattr(benchmark, "detect_hardware", detect)


def test_plan_tests_presets_only_where_they_exist():
    plan = benchmark._plan([_encoder(), _encoder("/dev/a", "vaapi")], [_encoder(), _encoder("/dev/b", "vaapi")])
    kinds = len(benchmark._OUTPUTS) * len(benchmark._SAMPLES)
    assert len(plan) == kinds * 2 * (len(benchmark._PRESETS) + 1)
    assert {t["preset"] for t in plan if t["encoder"]["hwaccel"] == "vaapi"} == {None}


def test_nothing_harder_is_tried_after_too_slow():
    def t(height, preset, source="sdr", rng="sdr"):
        return {"encoder": _encoder(), "decoder": _encoder(), "source": source, "preset": preset,
                "output": {"height": height, "range": rng}}
    slow = benchmark._TooSlow()
    slow.add(t(1080, "fast"))
    assert slow.covers(t(1080, "medium")) and slow.covers(t(2160, "fast"))
    assert not slow.covers(t(1080, "veryfast")) and not slow.covers(t(720, "medium"))
    assert not slow.covers(t(2160, "ultrafast"))
    assert not slow.covers(t(1080, "medium", source="hdr")) and not slow.covers(t(1080, "medium", rng="hdr"))


@pytest.mark.asyncio
async def test_working_and_broken_encoders(quick, monkeypatch):
    _hardware(monkeypatch, [_encoder(), _encoder("/dev/dri/nope", "vaapi")])
    await benchmark._run_job()
    report = benchmark.benchmark_status()["report"]
    assert report["complete"] and benchmark._report_path().is_file()
    cpu, gpu = report["encoders"]
    assert cpu["problem"] is None and gpu["problem"]
    assert [r["preset"] for r in report["results"]] == ["ultrafast", "medium"]
    assert all(r["encoder"] == "none" and r["single_speed"] > 0 for r in report["results"])
    assert report["results"][0]["total_speed"] > report["results"][1]["total_speed"]


@pytest.mark.asyncio
async def test_pauses_while_someone_watches(quick, monkeypatch):
    viewers = [0, 1]            # someone tunes in during the first run
    monkeypatch.setattr(benchmark, "active_viewers", lambda: viewers.pop(0) if viewers else 0)
    monkeypatch.setattr(benchmark.asyncio, "sleep", lambda s: asyncio.wait([asyncio.create_task(_nothing())]))
    runs = []

    async def run():
        runs.append(1)
        return len(runs)

    assert await benchmark._undisturbed(run) == 2      # first result thrown away


async def _nothing():
    pass


@pytest.mark.asyncio
async def test_stop_ends_the_ffmpeg_processes(quick, monkeypatch):
    _hardware(monkeypatch, [_encoder()])
    monkeypatch.setattr(benchmark, "_MEASURE_SECONDS", 60.0)
    runs, start = [], benchmark._Run.start

    async def spy(self, cmd):
        await start(self, cmd)
        runs.append(self)

    monkeypatch.setattr(benchmark._Run, "start", spy)
    benchmark.start_benchmark()
    with pytest.raises(RuntimeError):
        benchmark.start_benchmark()
    while not (len(runs) > 1 and runs[-1].points):
        await asyncio.sleep(0.1)
    await benchmark.stop_benchmark()
    assert all(r.proc.returncode is not None for r in runs)
    assert benchmark.benchmark_status()["running"] is False
