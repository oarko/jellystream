"""Channel calculator (static/js/capacity.js), run through node."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parents[1] / "app/web/php/static/js/capacity.js"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="needs node")


def _row(output, encoder, decoder, total, single, cpu, limited_by, preset=None, channels=1, **kw):
    return {"status": "ok", "output": output, "source": "sdr", "encoder": encoder, "decoder": decoder,
            "preset": preset, "total_speed": total, "single_speed": single, "cpu_percent": cpu,
            "limited_by": limited_by, "stream_memory_mb": 200, "channels": channels, "tight": False, **kw}


REPORT = {"results": [
    _row("1080", "none", "none", 10, 7, 100, "cpu", "ultrafast"),
    _row("1080", "none", "none", 5, 4, 100, "cpu", "medium"),
    _row("1080", "vaapi:A", "none", 20, 10, 50, "gpu"),
    _row("1080", "vaapi:B", "none", 20, 10, 50, "gpu"),
    _row("4k", "vaapi:A", "vaapi:A", 5, 3, 10, "gpu"),
    _row("slow", "vaapi:A", "vaapi:A", 1.7, 1.06, 10, "gpu"),
    {"status": "failed", "output": "bad", "source": "sdr", "encoder": "vaapi:A", "decoder": "none",
     "preset": None, "error": "x"},
]}


def _run(expression, memory=None):
    code = (f"const {{CapacityPlanner}} = require({json.dumps(str(JS))});"
            f"const p = new CapacityPlanner({json.dumps(REPORT)}, {json.dumps(memory)});"
            f"console.log(JSON.stringify({expression}))")
    return json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout)


def test_uses_no_gpu_when_the_cpu_is_enough():
    plan = _run('p.plan({"1080|sdr": 3})')
    assert plan["use"] == {"cpu": pytest.approx(0.6), "memory": 0, "A": 0, "B": 0}
    assert [(c["count"], c["result"]["preset"]) for c in plan["channels"]] == [(3, "medium")]


def test_uses_a_faster_preset_when_the_slow_one_doesnt_fit():
    plan = _run('p.plan({"1080|sdr": 6}, [])')
    assert plan["channels"][0]["result"]["preset"] == "ultrafast"


def test_room_shrinks_and_excluded_gpus_stay_unused():
    assert _run('p.room({}, "4k|sdr")') == 4
    assert _run('p.room({"4k|sdr": 3}, "4k|sdr")') == 1
    assert _run('p.room({}, "4k|sdr", ["B"])') == 0
    assert _run('p.plan({"4k|sdr": 1}, ["B"])') is None
    assert _run('p.plan({"1080|sdr": 12}, ["B"])')["use"]["A"] == 0


def test_a_stream_without_slack_cant_share():
    assert _run('p.plan({"slow|sdr": 1})')
    assert _run('p.plan({"slow|sdr": 1, "4k|sdr": 1})') is None


def test_memory_and_failed_setups():
    assert _run('p.room({}, "1080|sdr")', memory=1000) == 3
    assert _run('p.room({}, "bad|sdr")') == 0
