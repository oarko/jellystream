"""Tests for the colour-tag check, fixed output format and TS continuity."""

import json
import shutil
import subprocess

import pytest

from app.services.stream_proxy import (
    _build_ffmpeg_cmd,
    _color_tag_filter,
    _ContinuityFixer,
    _probe_media,
)

needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed"
)
HD = {"pix_fmt": "yuv420p", "height": 1080}


def _make(path, size, rate, pix_fmt, *extra):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y",
         "-f", "lavfi", "-i", f"testsrc2=s={size}:r={rate}:d=1",
         "-f", "lavfi", "-i", "sine=r=44100:d=1", "-pix_fmt", pix_fmt,
         "-c:v", "libx264", "-preset", "ultrafast", *extra, "-c:a", "aac", str(path)],
        check=True, timeout=30,
    )
    return str(path)


def _run(cmd):
    cmd = [c for c in cmd if c != "-re"]
    done = subprocess.run(cmd, capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return done.stdout


def _streams(data):
    done = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-"],
        input=data, capture_output=True, timeout=30,
    )
    return json.loads(done.stdout)["streams"]


def _sps(data):
    """Distinct H.264 sequence headers: more than one = a mid-stream format change."""
    raw = subprocess.run(
        ["ffmpeg", "-v", "quiet", "-i", "-", "-map", "0:v", "-c", "copy",
         "-bsf:v", "filter_units=pass_types=7", "-f", "h264", "-"],
        input=data, capture_output=True, timeout=30,
    ).stdout
    return {p.rstrip(b"\0") for p in raw.split(b"\0\0\1") if p.strip(b"\0")}


@pytest.mark.parametrize("info,expected", [
    (None, None),
    ({**HD, "color_space": "bt709"}, None),
    ({**HD, "color_space": "bt2020nc"}, None),
    ({"pix_fmt": "gbrp", "height": 1080, "color_space": "gbr"}, None),   # genuine RGB
    (HD, None),                                                          # merely untagged
    ({**HD, "color_space": "gbr"},
     "setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709"),
    ({**HD, "height": 480, "color_space": "gbr", "color_primaries": "bt709"},
     "setparams=colorspace=smpte170m:color_trc=smpte170m"),
])
def test_color_tag_filter(info, expected):
    assert _color_tag_filter(info) == expected


def test_good_file_command_is_unchanged():
    plain = _build_ffmpeg_cmd("in.mkv", 0)
    assert _build_ffmpeg_cmd("in.mkv", 0, video_info={**HD, "color_space": "bt709"}) == plain


@pytest.mark.parametrize("hwaccel,upload", [("vaapi", "hwupload"), ("nvenc", "hwupload_cuda")])
def test_hardware_encode_uploads_last(hwaccel, upload):
    cmd = _build_ffmpeg_cmd("in.mkv", 0, hwaccel=hwaccel, hw_decode=False,
                            video_info=HD, normalize_output=True)
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.endswith(f"format=nv12,{upload}") and "pad=1920:1080" in vf


def test_continuity_fixer():
    def pkt(pid, cc, payload=True):
        return bytes([0x47, pid >> 8, pid & 0xFF, (0x10 if payload else 0x20) | cc]) + bytes(184)

    fixer = _ContinuityFixer()
    out = fixer.fix(pkt(256, 14) + pkt(256, 15) + pkt(257, 3))
    out += fixer.fix(pkt(256, 0) + pkt(256, 0, payload=False) + pkt(0x1FFF, 9) + pkt(257, 0)
                     + pkt(256, 1))
    assert [out[i + 3] & 0x0F for i in range(0, len(out), 188)] == [14, 15, 3, 0, 0, 9, 4, 1]


@needs_ffmpeg
@pytest.mark.asyncio
async def test_gbr_tag_is_corrected_in_output(tmp_path):
    src = _make(tmp_path / "bad.mp4", "1280x720", 24, "yuv420p",
                "-bsf:v", "h264_metadata=matrix_coefficients=0")
    duration, info = await _probe_media(src)
    assert info["color_space"] == "gbr" and duration == pytest.approx(1, abs=0.2)
    before = _streams(_run(_build_ffmpeg_cmd(src, 0)))[0]
    after = _streams(_run(_build_ffmpeg_cmd(src, 0, video_info=info)))[0]
    assert before["color_space"] == "gbr"
    assert after["color_space"] == "bt709"


@needs_ffmpeg
@pytest.mark.asyncio
async def test_normalized_entries_join_without_a_format_change(tmp_path):
    sources = [
        _make(tmp_path / "a.mkv", "1920x1080", "24000/1001", "yuv420p10le"),
        _make(tmp_path / "b.mkv", "640x480", "30000/1001", "yuv420p"),
        _make(tmp_path / "c.mkv", "720x480", "25", "yuv420p", "-vf", "setsar=32/27"),
    ]

    async def joined(normalize):
        fixer, data = _ContinuityFixer(), b""
        for i, src in enumerate(sources):
            _, info = await _probe_media(src)
            data += fixer.fix(_run(_build_ffmpeg_cmd(
                src, 0, max_height=720, video_info=info,
                normalize_output=normalize, output_ts_offset=i * 1.3)))
        return data

    single = _build_ffmpeg_cmd(sources[1], 0, video_info=HD, normalize_output=True)
    assert _streams(_run(single))[0]["r_frame_rate"] == "24000/1001"
    assert len(_sps(await joined(False))) > 1      # the problem being fixed
    data = await joined(True)
    assert len(_sps(data)) == 1
    video, audio = _streams(data)
    assert (video["width"], video["height"], video["pix_fmt"]) == (1280, 720, "yuv420p")
    assert video["color_space"] == "bt709"
    assert (audio["sample_rate"], audio["channels"]) == ("48000", 2)
    check = subprocess.run(["ffmpeg", "-v", "warning", "-i", "-", "-f", "null", "-"],
                           input=data, capture_output=True, timeout=30)
    assert b"corrupt" not in check.stderr.lower()


@needs_ffmpeg
@pytest.mark.parametrize("size,sar,bars", [
    ("640x480", "1", (960, 720)),            # 4:3 -> bars at the sides
    ("720x480", "32/27", (1280, 720)),       # anamorphic 16:9 -> fills the frame
    ("1280x536", "1", (1280, 536)),          # widescreen movie -> bars top/bottom
])
def test_picture_shape_is_preserved(tmp_path, size, sar, bars):
    src = tmp_path / "white.mkv"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=white:s={size}:r=24:d=1",
         "-f", "lavfi", "-i", "sine=d=1", "-vf", f"setsar={sar}", "-c:v", "libx264",
         "-preset", "ultrafast", str(src)], check=True, timeout=30)
    out = _run(_build_ffmpeg_cmd(str(src), 0, max_height=720, video_info={"pix_fmt": "yuv420p"},
                                 normalize_output=True))
    log = subprocess.run(["ffmpeg", "-i", "-", "-vf", "cropdetect=round=2:skip=0",
                          "-f", "null", "-"],
                         input=out, capture_output=True, timeout=30).stderr.decode()
    crop = log.rsplit("crop=", 1)[1].split()[0].split(":")
    assert (int(crop[0]), int(crop[1])) == pytest.approx(bars, abs=4)
