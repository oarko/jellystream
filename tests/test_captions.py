"""Closed captions: finding, reading, burning in, and HLS with WebVTT."""

import asyncio
import re
import shutil
import subprocess

import pytest

from app.models.channel import Channel
from app.models.sub_channel import SubChannel
from app.services import captions, hls, stream_proxy
from app.services.captions import Captions, Subtitle, choose_subtitle, language_code, plain_text, subtitle_files
from app.services.stream_proxy import _TranscodeSettings, _build_ffmpeg_cmd, _image_caption_box
from app.services.ts_segments import CLOCK, TsCutter, ts_difference
from tests.test_sub_channels import api, db  # noqa: F401  (fixtures)

needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed")
SRT = "".join(f"{i + 1}\n00:00:{s:02},000 --> 00:00:{s + 2:02},000\n{t}\n\n" for i, (s, t) in enumerate(
    [(1, "First"), (5, "<i>Second</i> & more\nline two"), (9, "Third"), (13, "Fourth"), (17, "Fifth")]))


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(captions.settings, "CAPTIONS_PATH", str(tmp_path / "it's [a] cache, really: yes"))
    monkeypatch.setattr(captions, "_tracks", {})


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    """20 s of black with embedded subtitles."""
    folder = tmp_path_factory.mktemp("v")
    (folder / "x.srt").write_text(SRT)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=640x360:r=24:d=20", "-f", "lavfi", "-i",
         "sine=d=20", "-i", str(folder / "x.srt"), "-map", "0", "-map", "1", "-map", "2", "-map", "2",
         "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-c:s", "srt",
         "-metadata:s:s:0", "language=spa", "-metadata:s:s:1", "language=eng", str(folder / "v.mkv")],
        check=True, timeout=30)
    return str(folder / "v.mkv")


# ── Rules ─────────────────────────────────────────────────────────────────────

def test_languages():
    assert [language_code(v) for v in ("eng", "EN", "en-US", "ger", "deu", "French", "und", None, "xx")] == [
        "en", "en", "en", "de", "de", "fr", "", "", "xx"]


def test_choosing():
    plain, sdh = Subtitle("en", stream_index=2, codec="subrip"), Subtitle("en", stream_index=3, hearing_impaired=True)
    file, unknown = Subtitle("en", path="a.srt"), Subtitle("", stream_index=5)
    image, forced = Subtitle("en", stream_index=6, codec="hdmv_pgs_subtitle"), Subtitle("en", path="f", forced=True)
    spanish = Subtitle("es", stream_index=8)
    assert choose_subtitle([forced, spanish, unknown, image, plain, file, sdh], "en", True) is sdh
    assert choose_subtitle([spanish, unknown, plain, file], "en", True) is file
    assert choose_subtitle([forced, spanish, image, unknown], "en", True) is image
    assert choose_subtitle([forced, spanish, image, unknown], "en", False) is unknown
    assert choose_subtitle([forced, spanish, image], "en", False) is None
    assert choose_subtitle([spanish], "", False) is spanish


def test_subtitle_files(tmp_path):
    for name in ("Movie.mkv", "Movie.srt", "Movie.en.sdh.srt", "Movie.eng.forced.ass", "Movie 2.en.srt", "Movie.pt-BR.vtt",
                 "Movie.hi.srt", "Movie.jpg"):
        (tmp_path / name).touch()
    found = {s.path.rsplit("/", 1)[1]: s for s in subtitle_files(str(tmp_path / "Movie.mkv"))}
    assert set(found) == {"Movie.srt", "Movie.en.sdh.srt", "Movie.eng.forced.ass", "Movie.pt-BR.vtt", "Movie.hi.srt"}
    assert found["Movie.en.sdh.srt"].hearing_impaired and found["Movie.eng.forced.ass"].forced
    assert found["Movie.pt-BR.vtt"].language == "pt" and found["Movie.srt"].language == ""
    assert found["Movie.hi.srt"].language == "hi" and not found["Movie.hi.srt"].hearing_impaired


@pytest.mark.parametrize("ass,text", [
    (r"{\i1}Hi{\i0} <b> & co\NNext", "<i>Hi</i> &lt;b&gt; &amp; co\nNext"),
    (r"{\an8\i1}Up", "<i>Up</i>"), (r"{\p1}m 0 0 l 1 1", ""), (r"a\N\N\hb", "a\nb"), (r"{\iclip(1,2)}x", "x")])
def test_plain_text(ass, text):
    assert plain_text(ass) == text


@pytest.mark.parametrize("sub,info,box", [
    (("hdmv_pgs_subtitle", 1920, 1080), {"width": 1920, "height": 800}, ((1280, 720), 0, 0)),
    (("dvd_subtitle", 720, 480), {"width": 720, "height": 480, "sample_aspect_ratio": "32:27"}, ((1280, 720), 0, 0)),
    (("dvd_subtitle", 720, 480), {"width": 720, "height": 480, "sample_aspect_ratio": "8:9"}, ((960, 720), 160, 0)),
    (("dvd_subtitle", 720, 480), {"width": 1440, "height": 1080}, ((960, 720), 160, 0))])
def test_image_captions_line_up_with_the_picture(sub, info, box):
    assert _image_caption_box(Subtitle(codec=sub[0], width=sub[1], height=sub[2]), info, 1280, 720) == box


def test_settings_and_commands_without_captions():
    channel = Channel(captions="burned", caption_language="spa")
    assert _TranscodeSettings(Channel()).captions == "off"
    assert _TranscodeSettings(channel, SubChannel()).caption_language == "es"
    assert _TranscodeSettings(channel, SubChannel(captions="off")).captions == "off"
    assert _build_ffmpeg_cmd("a", 0) == _build_ffmpeg_cmd("a", 0, captions=Captions())


def test_timestamps_wrap():
    assert ts_difference(5, (1 << 33) - 5) == 10 and ts_difference((1 << 33) - 5, 5) == -10


# ── Reading ───────────────────────────────────────────────────────────────────

@needs_ffmpeg
@pytest.mark.asyncio
async def test_reading_embedded_captions(video):
    sub = await captions.find_subtitle(video, "en", False)
    assert sub.stream_index == 3
    track = captions.open_track(video, sub, 0)
    await track.task
    assert [(round(s, 1), round(e, 1), text) for s, e, text in track.cues(4, 10)] == [
        (5, 7, "<i>Second</i> &amp; more\nline two"), (9, 11, "Third")]
    assert captions.open_track(video, sub, 7) is track
    captions._tracks.clear()                                # as after a restart: from the saved copy
    again = captions.open_track(video, sub, 900)
    await again.task
    assert again._process is None and again.cues(0, 99) == track.cues(0, 99)


@needs_ffmpeg
@pytest.mark.asyncio
async def test_reading_from_part_way(video, monkeypatch):
    monkeypatch.setattr(captions, "_START_EARLY_BELOW", 0)
    track = captions.open_track(video, await captions.find_subtitle(video, "en", False), 6)
    await track.task
    assert track.base == 6
    assert [(round(s, 1), text[:6]) for s, _, text in track.cues(6, 12)] == [(6.0, "<i>Sec"), (9.0, "Third")]


@needs_ffmpeg
@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "cp1252"])
@pytest.mark.asyncio
async def test_subtitle_file_encodings(tmp_path, encoding):
    (tmp_path / "m.srt").write_bytes("1\n00:00:01,000 --> 00:00:02,000\nCafé\n".encode(encoding))
    track = captions.open_track(str(tmp_path / "m.mkv"), Subtitle(path=str(tmp_path / "m.srt")), 0)
    await track.task
    assert track.cues(0, 5) == [(1, 2, "Café")]
    assert len(list(captions._cache_dir().iterdir())) == 1  # no leftovers


@pytest.mark.asyncio
async def test_starting_before_everything_is_read(monkeypatch):
    class Track:
        base, done, failed, reached = 600, False, False, 1200.0
        async def wait(self, *a): pass
        def write(self, path): pass

    async def found(*a, **k): return Subtitle("en", stream_index=2)
    monkeypatch.setattr(captions, "find_subtitle", found)
    monkeypatch.setattr(captions, "open_track", lambda *a: Track())
    got = await captions.prepare("x", 600, "burned", "en")
    assert got.play_seconds == 600 and got.file and got.file_base == 600
    Track.reached = 610.0
    got = await captions.prepare("x", 600, "burned", "en")
    assert got.play_seconds == captions._WITHOUT and got.file is None
    Track.done = True
    assert (await captions.prepare("x", 600, "burned", "en")).play_seconds is None
    Track.failed = True
    assert await captions.prepare("x", 600, "burned", "en") is None


# ── Burned in ─────────────────────────────────────────────────────────────────

def _brightest(data, at):
    """Brightest value in the lower half of the frame `at` seconds in (16 = black)."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-ss", str(at), "-frames:v", "1", "-vf",
                          "crop=iw:ih/2:0:ih/2", "-pix_fmt", "gray10le", "-f", "rawvideo", "-"],
                         input=data, capture_output=True, timeout=30).stdout
    return max(int.from_bytes(raw[i:i + 2], "little") for i in range(0, len(raw), 2)) // 4


def _play(cmd):
    done = subprocess.run([c for c in cmd if c != "-re"], capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout


@needs_ffmpeg
@pytest.mark.parametrize("offset", [0, 4])
@pytest.mark.asyncio
async def test_burned_in_at_the_right_time(video, offset):
    ready = await captions.prepare(video, offset, "burned", "en")
    data = _play(_build_ffmpeg_cmd(video, offset, max_height=360, preset="ultrafast", captions=ready))
    seen = {t: _brightest(data, t - offset) > 150 for t in (4.5, 6, 8, 10, 12)}
    assert seen == {4.5: False, 6: True, 8: False, 10: True, 12: False}


@needs_ffmpeg
@pytest.mark.asyncio
async def test_burned_in_with_channel_graphic(video, tmp_path):
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=white:s=100x50", "-frames:v", "1",
                    str(tmp_path / "bug.png")], check=True, timeout=30)
    ready = await captions.prepare(video, 0, "burned", "en")
    data = _play(_build_ffmpeg_cmd(video, 0, max_height=360, preset="ultrafast", captions=ready,
                                   bug_image_path=str(tmp_path / "bug.png"), bug_position="top-left"))
    assert _brightest(data, 6) > 150 and _brightest(data, 8) < 40


@needs_ffmpeg
@pytest.mark.asyncio
async def test_burned_in_hdr_is_not_blinding(video):
    ready = await captions.prepare(video, 0, "burned", "en")
    data = _play(_build_ffmpeg_cmd(video, 0, max_height=360, preset="ultrafast", hdr_output=True, captions=ready,
                                   video_info={"pix_fmt": "yuv420p", "width": 640, "height": 360}))
    assert 120 < _brightest(data, 6) < 165                  # 203 nits is ~143 in PQ, peak white 235


@needs_ffmpeg
@pytest.mark.asyncio
async def test_bad_caption_file_doesnt_cost_the_program(video, tmp_path):
    s = _TranscodeSettings(Channel(captions="burned", transcode_max_height=360, transcode_preset="ultrafast"))
    entry = type("Entry", (), {"title": "x", "id": 1})()
    seg = stream_proxy._Segment(entry, 18, s, 1, video, None, 2, 0.0, None,
                                captions=Captions(Subtitle(stream_index=3), file=str(tmp_path / "missing.ass")))
    await asyncio.wait_for(seg.task, 30)
    assert seg.clean and seg.has_output


@needs_ffmpeg
@pytest.mark.asyncio
async def test_program_continues_after_a_partial_segment(video, db, monkeypatch):
    """Tuning in before all captions are read plays one entry in several segments."""
    played = []

    async def prepare(source, offset, mode, language):
        played.append(offset)
        return Captions(play_seconds=3 if offset < 6 else None)

    async def no_reading_ahead(self, entry): pass
    monkeypatch.setattr(captions, "prepare", prepare)
    monkeypatch.setattr(stream_proxy._ChannelHub, "_read_captions_ahead", no_reading_ahead)
    monkeypatch.setattr(stream_proxy, "_PREROLL_SECONDS", 1.0)
    async with db() as s:
        channel = await s.get(Channel, 1)
        channel.hwaccel, channel.transcode_preset, channel.captions = "none", "ultrafast", "burned"
        channel.transcode_max_height = 360
        from app.models.schedule_entry import ScheduleEntry
        entry = await s.get(ScheduleEntry, 1)
        entry.file_path = video
        await s.commit()
    hub = stream_proxy._ChannelHub(1)
    sub = hub.subscribe()
    data = b""
    try:
        async with asyncio.timeout(20):
            while len(hub.clocks) < 3:
                data += await sub.queue.get()
    finally:
        hub.task.cancel()
        await asyncio.gather(hub.task, return_exceptions=True)
    first = played[0]
    assert played[:3] == [first, first + 3, first + 6]
    assert [c.position for c in hub.clocks] == played[:3]
    gaps = [ts_difference(b.timestamp, a.timestamp) / CLOCK for a, b in zip(hub.clocks, list(hub.clocks)[1:])]
    assert all(3 <= g < 3.6 for g in gaps), gaps


# ── HLS ───────────────────────────────────────────────────────────────────────

@needs_ffmpeg
def test_pieces_play_by_themselves(video):
    data = _play(_build_ffmpeg_cmd(video, 0, max_height=360, preset="ultrafast"))
    cutter, pieces = TsCutter(), []
    for i in range(0, len(data), 188 * 50):
        pieces += cutter.feed(data[i:i + 188 * 50])
    assert len(pieces) == 9 and all(p.duration == pytest.approx(2, abs=0.1) for p in pieces)
    out = subprocess.run(["ffmpeg", "-v", "warning", "-i", "-", "-f", "null", "-"], input=pieces[4].data,
                         capture_output=True, timeout=30)
    assert out.returncode == 0 and b"non-existing" not in out.stderr


@needs_ffmpeg
def test_jumps_in_the_timeline_are_marked(video):
    cutter, pieces = TsCutter(), []
    for start in (0, 30, 34.2, 3):
        pieces += cutter.feed(_play(_build_ffmpeg_cmd(video, 16, max_height=360, preset="ultrafast",
                                                      output_ts_offset=start)))
    assert [p.jump for p in pieces] == [False, False, True, False, False, False, True]
    assert all(1.9 < p.duration < 2.4 for p in pieces)


@needs_ffmpeg
@pytest.mark.asyncio
async def test_length_leaves_out_subtitles_that_run_on(tmp_path, video):
    late = tmp_path / "late.srt"
    late.write_text("1\n00:00:01,000 --> 00:00:55,000\nLong\n")
    for name in ("a.mkv", "a.mp4"):
        subprocess.run(["ffmpeg", "-v", "error", "-i", video, "-i", str(late), "-map", "0:v", "-map", "0:a", "-map",
                        "1", "-c:v", "copy", "-c:a", "copy", "-c:s", "mov_text" if name.endswith("4") else "srt",
                        str(tmp_path / name)], check=True, timeout=30)
        length, info = await stream_proxy._probe_media(str(tmp_path / name))
        assert length == pytest.approx(20, abs=0.1) and info["codec_name"] == "h264"


@needs_ffmpeg
@pytest.mark.asyncio
async def test_hls_captions_match_the_video(api, db, video, monkeypatch):
    async with db() as s:
        channel = await s.get(Channel, 1)
        channel.hwaccel, channel.transcode_preset, channel.transcode_max_height = "none", "ultrafast", 360
        from app.models.schedule_entry import ScheduleEntry
        (await s.get(ScheduleEntry, 1)).file_path = video
        await s.commit()
    sub = (await api.post("/api/channels/1/sub-channels", json={
        "name": "CC", "captions": "hls", "caption_language": "eng"})).json()
    assert sub["caption_language"] == "en" and sub["version"]["hls_path"] == f"/api/livetv/hls/1-{sub['id']}/master.m3u8"
    m3u = (await api.get("/api/livetv/m3u/1")).text
    assert "/api/livetv/stream/1\n" in m3u and sub["version"]["hls_path"] in m3u
    base = f"/api/livetv/hls/1-{sub['id']}/"
    assert (await api.head(base + "master.m3u8")).status_code == 200 and not hls._sessions
    assert (await api.get(base + "v1.ts")).status_code == 404
    try:
        master = (await api.get(base + "master.m3u8")).text
        assert 'NAME="English",LANGUAGE="en"' in master and "RESOLUTION=640x360" in master
        # Jellyfin passes this on from its own address, so it needs full ones.
        links = re.findall(r'URI="([^"]+)"|^(http.+)$', master, re.M)
        assert len(links) == 2 and all((a or b).startswith("http") and base in (a or b) for a, b in links)
        async with asyncio.timeout(20):
            while True:
                listed = (await api.get(base + "captions.m3u8")).text
                if listed.count(".vtt") >= 4:
                    break
                await asyncio.sleep(0.5)
        videos = (await api.get(base + "video.m3u8")).text
        assert re.search(r"MEDIA-SEQUENCE:(\d+)", videos)[1] == re.search(r"c(\d+)\.vtt", listed)[1]
        assert len(stream_proxy._hubs) == 1

        hub = stream_proxy._hubs[(1, sub["id"])]
        clock, found = hub.clocks[0], {}
        for number in re.findall(r"c(\d+)\.vtt", listed):
            vtt = (await api.get(f"{base}c{number}.vtt")).text
            zero = int(re.search(r"MPEGTS:(\d+),LOCAL:00:00:00\.000", vtt)[1])
            for h, m, sec, text in re.findall(r"(\d+):(\d+):([\d.]+) --> .*\n(.*)", vtt):
                stamp = zero + (int(h) * 3600 + int(m) * 60 + float(sec)) * CLOCK
                found[text] = clock.position + (stamp - clock.timestamp) / CLOCK
            piece = await api.get(f"{base}v{number}.ts")
            assert piece.status_code == 200 and piece.content[0] == 0x47
        assert found["<i>Second</i> &amp; more"] == pytest.approx(5, abs=0.05)
    finally:
        await stream_proxy.shutdown_streams()
    await asyncio.sleep(0.1)
    assert not hls._sessions


@pytest.mark.parametrize("mode", ["off", "burned"])
@pytest.mark.asyncio
async def test_hls_address_outlives_the_setting(api, monkeypatch, mode):
    """Media servers remember it, so changing the setting must not break the channel."""
    class Session:
        language = "en"

    async def open_hub(*a): return None, "", ""
    monkeypatch.setattr(stream_proxy, "open_hub", open_hub)
    monkeypatch.setattr(hls, "start_session", lambda *a: Session())
    await api.put("/api/channels/1", json={"captions": mode})
    got = await api.get("/api/livetv/hls/1/master.m3u8")
    assert got.status_code == 200 and "video.m3u8" in got.text and "SUBTITLES" not in got.text


@pytest.mark.asyncio
async def test_caption_settings(api):
    assert (await api.put("/api/channels/1", json={"captions": "sideways"})).status_code == 400
    assert (await api.put("/api/channels/1", json={"caption_language": "../x"})).status_code == 400
    await api.put("/api/channels/1", json={"captions": "burned", "caption_language": "spa"})
    channel = (await api.get("/api/channels/1")).json()
    assert (channel["captions"], channel["caption_language"]) == ("burned", "es")
    await api.put("/api/channels/1", json={"caption_language": ""})
    channel = (await api.get("/api/channels/1")).json()
    assert (channel["captions"], channel["caption_language"]) == ("burned", None)


@pytest.mark.asyncio
async def test_each_caption_is_listed_once_and_ahead():
    """VLC drops captions it only gets as they start; mpv stacks repeated ones."""
    class Track:
        def __init__(self, *cues): self.all = cues
        async def wait(self, *a): pass
        def cues(self, start, end): return [c for c in self.all if c[0] < end and c[1] > start]

    session = object.__new__(hls.HlsSession)
    session.first_number = 0
    session.pieces = [(n, hls.Piece(n * 2 * CLOCK, 2.0, b"")) for n in range(16)]
    one = Track((0.5, 1.5, "joined"), (3.0, 9.5, "early"), (9.0, 14.0, "long"), (16.0, 17.0, "later"), (30.0, 31.0, "never"))
    two = Track((0.2, 1.0, "new"), (3.0, 4.0, "new2"), (5.5, 6.0, "new3"))
    session.hub = type("Hub", (), {"clocks": [
        stream_proxy._Clock(0, 0, Captions(track=one)), stream_proxy._Clock(21 * CLOCK, 0, Captions(track=two))]})()
    listed = [await session.captions(n) for n in range(16)]
    where = lambda word: [n for n, text in enumerate(listed) if word in text.split("\n")]
    assert where("joined") == where("early") == [0]
    assert where("long") == [2] and where("later") == [5] and where("never") == []
    assert where("new") == where("new2") == [10] and where("new3") == [11]     # 21 s is in piece 10
    assert "00:00:09.000 --> 00:00:14.000" in listed[2] and "00:00:26.500 --> 00:00:27.000" in listed[11]


def test_playlist_says_the_video_has_no_captions_inside():
    """Android's player offers an empty caption track otherwise."""
    for captions in ("off", "burned", "hls"):
        settings = stream_proxy._TranscodeSettings(Channel(name="x", captions=captions))
        text = hls.master_playlist(settings, "eng", "http://x/")
        assert text.count("CLOSED-CAPTIONS=NONE") == 1 and ("captions.m3u8" in text) == (captions == "hls")
