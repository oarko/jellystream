"""Tests for the fixed output format, HDR conversion, colour tags and TS continuity."""

import asyncio
import json
import shutil
import subprocess

import pytest

from app.models.channel import Channel
from app.services import stream_proxy
from app.services.stream_proxy import (
    _TranscodeSettings,
    _build_ffmpeg_cmd,
    _color_tag_filter,
    _ContinuityFixer,
    _probe_media,
)

needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed"
)
HD = {"pix_fmt": "yuv420p", "height": 1080}
HDR = {"pix_fmt": "yuv420p10le", "height": 2160, "color_space": "bt2020nc",
       "color_transfer": "smpte2084", "color_primaries": "bt2020"}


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


def _vf(**kwargs):
    cmd = _build_ffmpeg_cmd("in.mkv", 0, **kwargs)
    return cmd, cmd[cmd.index("-vf") + 1]


@pytest.mark.parametrize("height,size", [
    (None, "1920:1080"), (0, "1920:1080"), (480, "854:480"), (720, "1280:720"), (2160, "3840:2160")])
def test_channel_resolution_is_exact(height, size):
    assert f"pad={size}:" in _vf(max_height=height, video_info=HD)[1]


def test_hdr_source_uses_gpu_when_there_is_one():
    cmd, vf = _vf(hwaccel="vaapi", video_info=HDR)
    assert "libplacebo=" in vf and "color_trc=bt709" in vf and "tonemap" not in vf
    assert vf.endswith("format=nv12,hwupload=derive_device=vaapi")
    assert "vulkan=vk@va" in cmd and "h264_vaapi" in cmd
    cmd, vf = _vf(video_info=HDR)                     # the software fallback
    assert "tonemap" in vf and "libplacebo" not in vf and "libx264" in cmd


def test_sdr_source_on_sdr_channel_never_touches_vulkan():
    cmd, vf = _vf(hwaccel="vaapi", video_info=HD)
    assert "libplacebo" not in vf and not any("vulkan" in c for c in cmd)


@pytest.mark.parametrize("hwaccel", ["vaapi", "qsv", "nvenc"])
@pytest.mark.parametrize("info", [HD, HDR, None])
def test_hdr_channel_converts_everything_to_hdr10(hwaccel, info):
    cmd, vf = _vf(hwaccel=hwaccel, video_info=info, hdr_output=True)
    assert f"hevc_{hwaccel}" in cmd and "main10" in cmd
    assert "libplacebo=" in vf and "color_trc=smpte2084" in vf and "format=p010le" in vf


def test_hdr_on_the_cpu():
    """Used when allow_cpu_hdr is set: 10-bit HEVC with no GPU parts."""
    for info in (HDR, HD):
        cmd, vf = _vf(video_info=info, hdr_output=True)
        assert "libx265" in cmd and "-init_hw_device" not in cmd
        assert "libplacebo" not in vf


@pytest.mark.parametrize("hwaccel,allow,hdr", [("none", False, False), ("none", True, True), ("vaapi", False, True)])
def test_hdr_needs_a_gpu_or_permission(hwaccel, allow, hdr):
    channel = Channel(output_range="hdr", hwaccel=hwaccel, allow_cpu_hdr=allow)
    assert _TranscodeSettings(channel).hdr_output is hdr


@pytest.mark.parametrize("height,size", [(480, "640:480"), (576, "768:576"), (1080, "1440:1080")])
def test_4_3_canvas(height, size):
    _, vf = _vf(max_height=height, output_aspect="4:3")
    assert f"pad={size}" in vf


@pytest.mark.parametrize("hwaccel,upload", [("vaapi", "hwupload"), ("nvenc", "hwupload_cuda")])
def test_hardware_encode_uploads_last(hwaccel, upload):
    cmd = _build_ffmpeg_cmd("in.mkv", 0, hwaccel=hwaccel, video_info=HD)
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.endswith(f"format=nv12,{upload}") and "pad=1920:1080" in vf


H264 = {"codec_name": "h264", "pix_fmt": "yuv420p", "height": 1080}
HEVC_4K = {**HDR, "codec_name": "hevc", "pix_fmt": "yuv420p10le", "height": 2160}


def test_decoding_and_encoding_on_different_gpus():
    cmd, vf = _vf(hwaccel="vaapi", hwaccel_device="/dev/dri/renderD128",
                  decode_hwaccel="vaapi", decode_device="/dev/dri/renderD129", video_info=H264)
    assert "vaapi=va:/dev/dri/renderD128" in cmd and "vaapi=dec:/dev/dri/renderD129" in cmd
    # Without this the encoder silently follows the decoder's GPU.
    assert cmd[cmd.index("-filter_hw_device") + 1] == "va"
    assert cmd[cmd.index("-hwaccel_device") + 1] == "dec"
    assert vf.startswith("hwdownload,format=nv12")


@pytest.mark.parametrize("decoder,scaler", [("vaapi", "scale_vaapi"), ("nvdec", "scale_cuda")])
def test_4k_is_shrunk_before_leaving_the_gpu(decoder, scaler):
    _, vf = _vf(decode_hwaccel=decoder, video_info=HEVC_4K, max_height=1080)
    assert vf.startswith(scaler + "=") and "hwdownload,format=p010le" in vf
    _, vf = _vf(decode_hwaccel=decoder, video_info=HEVC_4K, max_height=2160)
    assert scaler not in vf


@pytest.mark.parametrize("info", [None, {**H264, "codec_name": "mpeg4"}, {**H264, "pix_fmt": "yuv444p"}])
def test_formats_gpus_cant_decode_use_the_cpu(info):
    cmd, vf = _vf(decode_hwaccel="vaapi", video_info=info)
    assert "-hwaccel" not in cmd and "hwdownload" not in vf


@pytest.mark.parametrize("size,only_4k,decoder", [
    ((1920, 1080), True, "none"), ((3840, 2160), True, "vaapi"),
    ((3840, 1600), True, "vaapi"),                  # widescreen 4K movie
    ((1920, 1080), False, "vaapi"),
])
@pytest.mark.asyncio
async def test_gpu_decoding_only_for_4k(monkeypatch, size, only_4k, decoder):
    first = []

    def build(*args, **kwargs):
        first.append(kwargs["decode_hwaccel"])
        return ["true"]

    monkeypatch.setattr(stream_proxy, "_build_ffmpeg_cmd", build)
    settings = _TranscodeSettings(Channel(decode_hwaccel="vaapi", decode_4k_only=only_4k))
    entry = type("Entry", (), {"title": "x", "id": 1})()
    seg = stream_proxy._Segment(entry, 0, settings, 1, "x.mkv", None, 5, 0.0,
                                {"width": size[0], "height": size[1]})
    await seg.task
    assert first[0] == decoder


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
    after = _streams(_run(_build_ffmpeg_cmd(src, 0, video_info=info)))[0]
    assert after["color_space"] == "bt709"


@needs_ffmpeg
@pytest.mark.asyncio
async def test_entries_join_without_a_format_change(tmp_path):
    sources = [
        _make(tmp_path / "a.mkv", "1920x1080", "24000/1001", "yuv420p10le"),
        _make(tmp_path / "b.mkv", "640x480", "30000/1001", "yuv420p"),
        _make(tmp_path / "c.mkv", "720x480", "25", "yuv420p", "-vf", "setsar=32/27"),
    ]

    fixer, data = _ContinuityFixer(), b""
    for i, src in enumerate(sources):
        _, info = await _probe_media(src)
        data += fixer.fix(_run(_build_ffmpeg_cmd(
            src, 0, max_height=720, video_info=info, output_ts_offset=i * 1.3)))

    single = _build_ffmpeg_cmd(sources[1], 0, video_info=HD)
    assert _streams(_run(single))[0]["r_frame_rate"] == "24000/1001"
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
    out = _run(_build_ffmpeg_cmd(str(src), 0, max_height=720, video_info={"pix_fmt": "yuv420p"}))
    log = subprocess.run(["ffmpeg", "-i", "-", "-vf", "cropdetect=round=2:skip=0",
                          "-f", "null", "-"],
                         input=out, capture_output=True, timeout=30).stderr.decode()
    crop = log.rsplit("crop=", 1)[1].split()[0].split(":")
    assert (int(crop[0]), int(crop[1])) == pytest.approx(bars, abs=4)


def _speaker_levels(data):
    """RMS level of each output channel in dB (None = silent)."""
    log = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", "-", "-vn", "-af",
         "astats=measure_overall=none:measure_perchannel=RMS_level", "-f", "null", "-"],
        input=data, capture_output=True, timeout=30).stderr.decode()
    levels = [line.split()[-1] for line in log.splitlines() if "RMS level dB" in line]
    return [None if v == "-inf" else float(v) for v in levels]


@needs_ffmpeg
@pytest.mark.parametrize("layout,active,option,expected", [
    ("stereo", (0, 1), "5.1", [True, True, False, False, False, False]),  # front left/right only
    ("5.1(side)", (2,), "stereo", [True, True]),                          # dialogue survives the downmix
    ("5.1(side)", (4, 5), "stereo", [True, True]),                        # so do the surrounds
    ("5.1(side)", (2,), "5.1", [False, False, True, False, False, False]),
    ("7.1", (0, 1), "5.1", [True, True, False, False, False, False]),
])
def test_audio_option(tmp_path, layout, active, option, expected):
    count = {"stereo": 2, "5.1(side)": 6, "7.1": 8}[layout]
    tones = "|".join("0.3*sin(2*PI*440*t)" if i in active else "0" for i in range(count))
    src = tmp_path / "in.mkv"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=gray:s=320x180:r=24:d=1",
         "-f", "lavfi", "-i", f"aevalsrc={tones}:c={layout}:d=1",
         "-c:v", "libx264", "-c:a", "flac", str(src)], check=True, timeout=30)
    out = _run(_build_ffmpeg_cmd(str(src), 0, max_height=180, video_info=HD, output_audio=option))
    assert [v is not None for v in _speaker_levels(out)] == expected


@needs_ffmpeg
def test_hdr_software_fallback_produces_sdr(tmp_path):
    src = tmp_path / "hdr.mkv"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=24:d=1",
         "-f", "lavfi", "-i", "sine=d=1", "-vf",
         "format=yuv420p10le,setparams=colorspace=bt2020nc:color_primaries=bt2020:color_trc=smpte2084",
         "-c:v", "libx264", "-preset", "ultrafast", str(src)], check=True, timeout=30)
    _, info = asyncio.run(_probe_media(str(src)))
    assert info["color_transfer"] == "smpte2084"
    video = _streams(_run(_build_ffmpeg_cmd(str(src), 0, max_height=360, video_info=info)))[0]
    assert (video["pix_fmt"], video["color_transfer"], video["color_space"]) == (
        "yuv420p", "bt709", "bt709")


@pytest.mark.asyncio
async def test_channel_stops_when_nothing_plays(monkeypatch):
    """A broken GPU must not make a channel race through its whole schedule."""
    played = []

    class DeadSegment:
        def __init__(self, entry, *args, **kwargs):
            played.append(entry.id)
            self.entry, self.offset_seconds, self.has_output = entry, 0, False
            self.queue = asyncio.Queue()
            self.queue.put_nowait(None)
            self.task = asyncio.create_task(asyncio.sleep(0))

        def end_offset(self):
            return 0.0

        async def cancel(self):
            pass

    class Entry:
        def __init__(self, id):
            self.id, self.title = id, f"Entry {id}"

    hub = stream_proxy._ChannelHub(1)

    async def plan(previous):
        return Entry(previous.id + 1 if previous else 1), 0, None

    async def prepare(entry, offset):
        return "file", None, None, None

    monkeypatch.setattr(stream_proxy, "_Segment", DeadSegment)
    monkeypatch.setattr(hub, "_plan_next", plan)
    monkeypatch.setattr(hub, "_prepare", prepare)
    await asyncio.wait_for(hub._produce(), timeout=10)
    assert played == [1, 2, 3, 4, 5]


def test_channel_graphic_is_not_reloaded_for_every_frame(tmp_path):
    image = tmp_path / "bug.png"
    image.write_bytes(b"x")
    cmd = _build_ffmpeg_cmd("a.mkv", 0, bug_image_path=str(image))
    at = cmd.index(str(image))
    assert cmd[at - 5:at] == ["-framerate", "1", "-loop", "1", "-i"]
