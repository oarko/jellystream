"""Sub-channels, channel numbers, bitrate limits and version selection."""

import asyncio
import shutil
import subprocess
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import router
from app.core.database import Base, get_db
from app.models.channel import Channel
from app.models.schedule_entry import ScheduleEntry
from app.models.sub_channel import SubChannel
from app.services import remote_limit, stream_proxy
from app.services.bitrate import height_for, split_bitrate, total_bitrate
from app.services.remote_limit import RemoteLimits
from app.services.stream_proxy import _TranscodeSettings, _build_ffmpeg_cmd
from app.services.sub_channels import choose_version, sub_number, suggest_numbers

LIMITS = RemoteLimits(8000, [{"id": "a", "name": "Ann", "limit_kbps": 8000},
                             {"id": "b", "name": "Bo", "limit_kbps": 2000}])


@pytest_asyncio.fixture
async def db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    make = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(stream_proxy, "AsyncSessionLocal", make)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with make() as session:
        session.add_all([
            Channel(id=1, name="Tom & Jerry", channel_number="101.1", hwaccel="vaapi", hwaccel_device="/a"),
            Channel(id=2, name="Movies", channel_number="101.2"),
            Channel(id=3, name="Trek", channel_number="109.1"),
            ScheduleEntry(channel_id=1, title="Now", media_item_id="x", library_id="l", item_type="Movie",
                          start_time=now - timedelta(seconds=1), end_time=now + timedelta(hours=1),
                          duration=3600, file_path=str(tmp_path / "v.mkv")),
        ])
        await session.commit()
    yield make
    await engine.dispose()


@pytest_asyncio.fixture
async def api(db):
    app = FastAPI()
    app.include_router(router, prefix="/api")

    async def session():
        async with db() as s:
            yield s

    app.dependency_overrides[get_db] = session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        yield client


def _limits(monkeypatch, value):
    async def read(fresh=False):
        if isinstance(value, Exception):
            raise value
        return value
    monkeypatch.setattr(remote_limit, "get_remote_limits", read)
    monkeypatch.setattr(stream_proxy, "get_remote_limits", read)


# ── Rules ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("main,own,expected", [
    ("101", None, "101.2"), ("101.0", None, "101.2"), ("101.7", None, "101.72"), ("101", "500", "500")])
def test_sub_number(main, own, expected):
    assert sub_number(Channel(id=1, channel_number=main), SubChannel(position=2, channel_number=own)) == expected


def test_suggested_numbers():
    channels = [Channel(id=i, channel_number=n) for i, n in
                enumerate(["101.10", "101.2", "109.1", None, "170.1"], 1)]
    assert suggest_numbers(channels) == {4: "100", 1: "101", 2: "102", 3: "109", 5: "170"}
    assert suggest_numbers(channels, 20) == {4: "20", 1: "21", 2: "22", 3: "23", 5: "24"}


@pytest.mark.parametrize("total", [300, 1000, 3000, 20000])
@pytest.mark.parametrize("audio", [192, 384])
def test_split_stays_within_total(total, audio):
    video, got = split_bitrate(total, audio)
    assert audio // 4 <= got <= audio and video >= 100
    assert total_bitrate(video, got) <= total + 1


@pytest.mark.parametrize("video,wanted,hevc,height", [
    (5000, 1080, False, 1080), (2000, 1080, False, 720), (700, 720, False, 480), (200, 720, False, 360),
    (2000, 1080, True, 1080), (200, 240, False, 240), (9000, 2160, False, 2160), (5000, 1000, False, 1000)])
def test_height_for(video, wanted, hevc, height):
    assert height_for(video, wanted, hevc) == height


def test_limits():
    assert LIMITS.limit_for("a") == 8000 and LIMITS.limit_for() == LIMITS.limit_for("gone") == 2000
    unlimited = [{"id": "a", "name": "", "limit_kbps": 0}]
    assert RemoteLimits(0, unlimited).limit_for() == 0
    assert RemoteLimits(0, unlimited + LIMITS.users).limit_for() == 2000
    assert RemoteLimits(500).limit_for() == 500


@pytest.mark.asyncio
async def test_reading_jellyfins_limits(monkeypatch):
    class Client:
        def __init__(self, **kwargs): pass

        async def get_server_configuration(self):
            return {"RemoteClientBitrateLimit": 5_000_000}

        async def get_users(self):
            def user(name, **policy): return {"Id": name, "Name": name, "Policy": policy}
            return [user("own", RemoteClientBitrateLimit=9_000_000), user("server", RemoteClientBitrateLimit=0),
                    user("off", IsDisabled=True, RemoteClientBitrateLimit=1),
                    user("home", EnableRemoteAccess=False, RemoteClientBitrateLimit=1)]

    monkeypatch.setattr(remote_limit, "JellyfinClient", Client)
    monkeypatch.setattr(remote_limit.settings, "JELLYFIN_URL", "http://x")
    monkeypatch.setattr(remote_limit.settings, "JELLYFIN_API_KEY", "k")
    limits = await remote_limit.get_remote_limits(fresh=True)
    assert limits.server_kbps == 5000
    assert {u["id"]: u["limit_kbps"] for u in limits.users} == {"own": 9000, "server": 5000}
    monkeypatch.setattr(remote_limit, "_cache", None)


def test_settings_override_only_whats_set():
    channel = Channel(transcode_max_height=1080, hwaccel="vaapi", hwaccel_device="/a", output_audio="5.1",
                      output_range="hdr", decode_hwaccel="vaapi", decode_device="/b")
    same = _TranscodeSettings(channel, SubChannel())
    main = _TranscodeSettings(channel)
    assert all(getattr(same, f) == getattr(main, f) for f in _TranscodeSettings.__slots__)
    s = _TranscodeSettings(channel, SubChannel(hwaccel="none", output_audio="stereo", output_range="sdr",
                                               transcode_max_height=720, max_bitrate_kbps=3000))
    assert (s.hwaccel, s.hwaccel_device, s.decode_device) == ("none", None, "/b")
    assert (s.output_audio, s.hdr_output, s.max_height, s.total_bitrate()) == ("stereo", False, 720, 3000)


def test_following_a_limit():
    def follow(limit, **kw):
        return _TranscodeSettings(Channel(), SubChannel(follow_remote_limit=True, **kw), limit)
    assert follow(0).max_bitrate is None                                    # no limit
    assert follow(None, max_bitrate_kbps=3000).max_bitrate == 3000          # unknown: own maximum
    assert follow(10000, max_bitrate_kbps=3000).max_bitrate == 3000
    low = follow(1000, max_bitrate_kbps=3000, transcode_max_height=720)
    assert (low.max_bitrate, low.max_height) == (900, 480)


def test_choose_version():
    def v(name, height, kbps, rng="sdr"): return {"name": name, "height": height, "bitrate_kbps": kbps, "range": rng}
    main, hd, sd, hdr = v("main", 1080, 8600), v("hd", 720, 3000), v("sd", 480, 1500), v("hdr", 1080, 8600, "hdr")
    versions = [main, hd, sd]
    assert choose_version(versions) is main                                 # nothing known
    assert choose_version(versions, max_bitrate_kbps=20000) is main
    assert choose_version(versions, max_bitrate_kbps=4000) is hd
    assert choose_version(versions, max_height=480) is sd
    assert choose_version(versions, max_bitrate_kbps=100) is sd             # nothing fits
    assert choose_version([hdr, hd], hdr=False) is hd
    assert choose_version([main, hdr], hdr=True) is hdr
    assert choose_version([hdr, hd], max_bitrate_kbps=4000) is hd


# ── API ───────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_sub_channel_life_cycle(api, db):
    made = await api.post("/api/channels/1/sub-channels", json={
        "name": "Mobile", "transcode_max_height": 720, "max_bitrate_kbps": 3000})
    assert made.status_code == 201
    sub = made.json()
    assert (sub["version"]["number"], sub["version"]["height"], sub["version"]["bitrate_kbps"]) == ("101.11", 720, 3000)
    url = f"/api/channels/1/sub-channels/{sub['id']}"
    hidden = await api.post("/api/channels/1/sub-channels", json={"name": "Hidden", "show_in_guide": False})
    assert hidden.json()["position"] == 2

    m3u = (await api.get("/api/livetv/m3u/all")).text
    assert f'tvg-id="1-sub{sub["id"]}" tvg-name="Tom & Jerry (Mobile)" tvg-chno="101.11"' in m3u
    assert f"/api/livetv/stream/1/{sub['id']}\n" in m3u and "Hidden" not in m3u
    for path in ("all", "1"):
        guide = ET.fromstring((await api.get(f"/api/livetv/xmltv/{path}")).text.split("\n", 2)[2])
        assert [p.get("channel") for p in guide.iter("programme")] == ["1", f"1-sub{sub['id']}"]

    versions = (await api.get("/api/livetv/versions/1", params={"max_bitrate_kbps": 3000})).json()
    assert len(versions["versions"]) == 3 and versions["chosen"]["sub_channel_id"] == sub["id"]
    assert len((await api.get("/api/channels/1")).json()["sub_channels"]) == 2

    # PUT replaces everything, so what's left out is the channel's again
    assert (await api.put(url, json={"name": "Phone", "enabled": False})).json()["version"]["height"] == 1080
    assert (await api.get(f"/api/livetv/stream/1/{sub['id']}")).status_code == 403
    assert (await api.get(f"/api/livetv/stream/2/{sub['id']}")).status_code == 404
    assert (await api.put(url.replace("/1/", "/2/"), json={"name": "x"})).status_code == 404

    assert (await api.delete(url)).status_code == 200
    assert (await api.post("/api/channels/1/sub-channels", json={"name": "Again"})).json()["position"] == 1
    await api.delete("/api/channels/1")
    async with db() as s:
        assert (await s.execute(SubChannel.__table__.select())).all() == []


@pytest.mark.parametrize("bad", [
    {"name": " "}, {"name": "x", "max_bitrate_kbps": 10}, {"name": "x", "transcode_max_height": 9000},
    {"name": "x", "channel_number": "abc"}, {"name": "x", "channel_number": "0"},
    {"name": "x", "channel_number": "101.20"}, {"name": "x", "output_range": "hdr", "hwaccel": "none"},
    {"name": "x", "hwaccel": "magic"}])
@pytest.mark.asyncio
async def test_bad_settings_are_refused(api, bad):
    assert (await api.post("/api/channels/1/sub-channels", json=bad)).status_code == 400


@pytest.mark.asyncio
async def test_renumbering(api):
    sub = (await api.post("/api/channels/1/sub-channels", json={"name": "Mobile"})).json()
    rows = (await api.get("/api/channels/numbering")).json()
    assert [r["number"] for r in rows["channels"]] == ["101", "102", "109"] and not rows["problems"]
    assert rows["channels"][0]["sub_channels"][0]["number"] == "101.1"

    async def put(numbers, **kw):
        return await api.put("/api/channels/numbering", json={
            "numbers": [{"channel_id": i, "number": n} for i, n in numbers.items()], **kw})
    clash = await put({2: "101.110"}, dry_run=True)
    assert clash.status_code == 200 and "Mobile" in clash.json()["problems"][0]
    assert (await put({2: "101.110"})).status_code == 400
    assert (await put({2: "nope"})).status_code == 400
    assert (await put({99: "5"})).status_code == 404
    assert (await api.get("/api/channels/2")).json()["channel_number"] == "101.2"
    saved = await put({1: "101", 2: "102", 3: "109"})
    assert saved.status_code == 200 and saved.json()["channels"][0]["current"] == "101"
    listed = (await api.get("/api/channels/1/sub-channels")).json()
    assert listed["main"]["number"] == "101" and listed["sub_channels"][0]["version"]["number"] == "101.1"
    assert sub["id"] == listed["sub_channels"][0]["id"]


@pytest.mark.asyncio
async def test_remote_limits_endpoint(api, monkeypatch):
    _limits(monkeypatch, LIMITS)
    assert (await api.get("/api/system/remote-limits")).json()["lowest_kbps"] == 2000
    _limits(monkeypatch, OSError("down"))
    assert (await api.get("/api/system/remote-limits")).json()["available"] is False


# ── Streaming ─────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_limit_changes_while_streaming(api, db, monkeypatch):
    _limits(monkeypatch, LIMITS)
    sub = (await api.post("/api/channels/1/sub-channels", json={
        "name": "Mobile", "transcode_max_height": 720, "follow_remote_limit": True})).json()
    assert sub["last_limit_kbps"] == 2000

    async def play(hub):
        s = (await hub._plan_next(None))[2]
        return s.max_bitrate, s.max_height
    hub = stream_proxy._ChannelHub(1, sub["id"])
    assert await play(hub) == (1800, 720)
    _limits(monkeypatch, RemoteLimits(1000))
    assert await play(hub) == (900, 720)                                    # same size mid-stream
    assert await play(stream_proxy._ChannelHub(1, sub["id"])) == (900, 480)
    _limits(monkeypatch, asyncio.TimeoutError())
    assert await play(stream_proxy._ChannelHub(1, sub["id"])) == (900, 480)  # last known
    await api.delete(f"/api/channels/1/sub-channels/{sub['id']}")
    with pytest.raises(stream_proxy._ChannelGone):
        await hub._plan_next(None)


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed")
@pytest.mark.asyncio
async def test_channel_and_sub_channel_stream_separately(api, db, tmp_path):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24:d=12", "-f", "lavfi", "-i",
         "sine=d=12", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(tmp_path / "v.mkv")],
        check=True, timeout=30)
    async with db() as s:
        (await s.get(Channel, 1)).hwaccel = "none"
        (await s.get(Channel, 1)).transcode_preset = "ultrafast"
        (await s.get(Channel, 1)).transcode_max_height = 480
        await s.commit()
    sub = (await api.post("/api/channels/1/sub-channels", json={
        "name": "Mobile", "transcode_max_height": 360, "max_bitrate_kbps": 1000})).json()["id"]

    async def height(sub_id):
        async with db() as s:
            response = await stream_proxy.stream_channel(1, s, sub_id)
        data = b""
        async for chunk in response.body_iterator:
            data += chunk
            if len(data) > 200_000:
                break
        await response.body_iterator.aclose()
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=height",
                              "-of", "csv=p=0", "-"], input=data, capture_output=True, timeout=30)
        return int(out.stdout.split()[0].strip(b","))

    try:
        assert await asyncio.wait_for(asyncio.gather(height(None), height(sub)), 30) == [480, 360]
        assert set(stream_proxy._hubs) == {(1, None), (1, sub)}
    finally:
        await stream_proxy.shutdown_streams()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_real_bitrate_stays_under_the_limit(tmp_path):
    """Noise is the hardest thing to compress."""
    src = str(tmp_path / "n.mkv")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "nullsrc=s=640x360:r=24:d=10,geq=random(1)*255:128:128",
                    "-f", "lavfi", "-i", "sine=d=10", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", src],
                   check=True, timeout=60)
    cmd = [c for c in _build_ffmpeg_cmd(src, 0, max_height=360, max_bitrate=1500, preset="veryfast") if c != "-re"]
    out = subprocess.run(cmd, capture_output=True, timeout=60).stdout
    assert 600 < len(out) * 8 / 1000 / 10 < 1500 * 1.1
