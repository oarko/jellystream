"""Tests for multi-part episodes, combined files and in-order series.

Most cases copy the numbering, titles and runtimes of real library files.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models.collection  # noqa: F401 — registers tables for foreign keys
import app.models.collection_item  # noqa: F401
from app.core.database import Base
from app.models.channel import Channel
from app.models.channel_series import ChannelOrderedSeries
from app.models.schedule_entry import ScheduleEntry
from app.services import schedule_generator as gen
from app.services.episode_order import build_series, parse_part


def ep(season, number, title, minutes=45, end=None, file=None, series="Show", sid="auto", id=None):
    return {
        "Id": id or f"{series}-{season}-{number}-{title}-{file}",
        "Type": "Episode",
        "Name": title,
        "SeriesName": series,
        "SeriesId": f"id-{series}" if sid == "auto" else sid,
        "ParentIndexNumber": season,
        "IndexNumber": number,
        "IndexNumberEnd": end,
        "RunTimeTicks": minutes * 60 * 10_000_000,
        "Path": file and f"/media/{file}",
    }


def units(items):
    (series,) = build_series(items)
    return [[s.episode.title for s in unit] for unit in series.units()]


@pytest.mark.parametrize("title,expected", [
    ("The Best of Both Worlds (1)", (1, 1)),
    ("Terrorist Training: Part 2", (2, 2)),
    ("The Last Day Pt 2", (2, 2)),
    ("The Last Day, Pt. 2", (2, 2)),
    ("Escape to the House of Mummies Part II", (2, 2)),
    ("Stays Together (Part I)", (1, 1)),
    ("The Best of Both Worlds, Part One", (1, 1)),
    ("Finale (1 of 2)", (1, 1)),
    ("Beginning of the End, Parts One and Two", (1, 2)),
    ("'Til Death Do Us Part", (None, None)),
    ("The City Part of Town", (None, None)),
    ("Part-Time Hires", (None, None)),
    ("The Reunion (2009)", (None, None)),
    ("Apartment 2", (None, None)),
])
def test_parse_part(title, expected):
    assert parse_part(title)[:2] == expected


def test_parts_join_across_seasons():
    assert units([
        ep(4, 1, "Redemption (2)"), ep(3, 26, "Redemption (1)"), ep(3, 25, "Before"), ep(4, 2, "After"),
    ]) == [["Before"], ["Redemption (1)", "Redemption (2)"], ["After"]]


def test_parts_join_with_different_titles_and_more_than_two():
    assert units([
        ep(4, 4, "Borderland (1)"), ep(4, 5, "Cold Station 12 (2)"), ep(4, 6, "The Augments (3)"),
        ep(4, 7, "The Forge (1)"), ep(4, 8, "Awakening (2)"),
    ]) == [["Borderland (1)", "Cold Station 12 (2)", "The Augments (3)"], ["The Forge (1)", "Awakening (2)"]]


def test_unnumbered_first_half_joins_only_with_same_title():
    assert units([ep(8, 18, "My Finale"), ep(8, 19, "My Finale: Part 2")]) == [["My Finale", "My Finale: Part 2"]]
    assert units([ep(6, 1, "Essential"), ep(6, 2, "California (2)")]) == [["Essential"], ["California (2)"]]


def test_parts_that_are_not_adjacent_stay_apart():
    assert units([ep(3, 1, "That Hope Is You (1)"), ep(3, 13, "That Hope Is You (2)")]) == [
        ["That Hope Is You (1)"], ["That Hope Is You (2)"]]


def test_combined_file_is_one_episode_and_hides_its_separate_parts():
    pilot = ep(1, 1, "Children of the Gods (1) / Children of the Gods (2)", 97, end=2,
               file="SG-1 - S01E01-E02 - Children of the Gods.mkv")
    assert units([pilot, ep(1, 2, "Children of the Gods (2)"), ep(1, 3, "The Enemy Within")]) == [
        [pilot["Name"]], ["The Enemy Within"]]


def test_combined_file_still_joins_the_part_after_it():
    assert units([ep(1, 1, "Air (1) / Air (2)", 90, end=2), ep(1, 3, "Air (3)")]) == [
        ["Air (1) / Air (2)", "Air (3)"]]


def test_long_part_one_already_contains_part_two():
    # TNG: the file for S03E26 is the full 86 minute story
    assert units([
        ep(3, 25, "Transfigurations"), ep(3, 26, "The Best of Both Worlds (1)", 86),
        ep(4, 1, "The Best of Both Worlds (2)", 46), ep(4, 2, "Family"),
    ]) == [["Transfigurations"], ["The Best of Both Worlds (1)"], ["Family"]]


def test_x265_misread_as_episode_range_is_ignored():
    names = ["Brunchsquatch", "The Silence of the Louise", "The Wolf", "Thanks-hoarding",
             "The Bleakening (1)", "The Bleakening (2)", "V for Valentine-detta"]
    items = [
        ep(8, n, " / ".join(names[n - 1:]), 44 if n == 5 else 22, end=265,
           file=f"Bob's Burgers - S08E0{n}{'-E06' if n == 5 else ''} - x265 Opus.mkv")
        for n in (1, 2, 3, 4, 5, 7)
    ]
    (series,) = build_series(items)
    assert [(s.episode.number, s.episode.end) for s in series.slots] == [
        (1, 1), (2, 2), (3, 3), (4, 4), (5, 6), (7, 7)]
    assert all(len(u) == 1 for u in series.units())


def test_copies_share_a_slot_but_different_episodes_with_one_number_do_not():
    (series,) = build_series([
        ep(1, 1, "Pilot", file="a.mkv"), ep(1, 1, "Pilot", file="b.mkv"), ep(1, 1, "Unaired"),
    ])
    assert sorted(len(s.copies) for s in series.slots) == [1, 2]


def test_same_file_listed_once_per_episode_like_plex():
    (series,) = build_series([
        ep(1, 1, "Rising (1)", 88, file="double.mkv"), ep(1, 2, "Rising (2)", 88, file="double.mkv"),
        ep(1, 3, "Hide and Seek", 44, file="c.mkv"),
    ])
    assert [(s.episode.number, s.episode.end) for s in series.slots] == [(1, 2), (3, 3)]


def test_same_named_shows_stay_separate_and_items_without_id_match_by_name():
    assert len(build_series([ep(1, 1, "A", sid="x"), ep(1, 1, "A", sid="y")])) == 2
    assert len(build_series([ep(1, 1, "A", sid="x"), ep(1, 2, "B", sid=None)])) == 1


def test_specials_and_unnumbered_come_last():
    assert units([ep(0, 1, "Special"), ep(None, None, "Extra"), ep(2, 1, "B"), ep(1, 1, "A")]) == [
        ["A"], ["B"], ["Special"], ["Extra"]]


# ── Schedule generation ──────────────────────────────────────────────────────

STORY = [ep(s, n, f"S{s}E{n}", series="Story") for s in (1, 2) for n in range(1, 11)]
OTHER = [ep(1, n, f"Other {n}", 20, series="Other") for n in range(1, 21)]
MOVIES = [{"Id": f"m{n}", "Type": "Movie", "Name": f"Movie {n}", "RunTimeTicks": 6000 * 10**7}
          for n in range(5)]


def run(tmp_path, monkeypatch, pool, body, **channel):
    """Run body(db, channel) against a fresh database with a fixed item pool."""
    async def fake_pool(channel_id, db):
        return list(pool)
    monkeypatch.setattr(gen, "_build_item_pool", fake_pool)

    async def main():
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            ch = Channel(name="Test", **channel)
            db.add(ch)
            await db.commit()
            await body(db, ch)
        await engine.dispose()
    asyncio.run(main())


async def entries(db, series=None):
    rows = (await db.execute(select(ScheduleEntry).order_by(ScheduleEntry.start_time))).scalars().all()
    return [r for r in rows if series is None or r.series_name == series]


def assert_in_sequence(rows, start=0):
    titles = [e["Name"] for e in STORY]
    assert [r.title for r in rows] == [titles[(start + i) % len(titles)] for i in range(len(rows))]


def test_selected_series_plays_in_order_and_continues_when_extended(tmp_path, monkeypatch):
    async def body(db, ch):
        db.add(ChannelOrderedSeries(channel_id=ch.id, series_key="id-Story", series_name="Story"))
        await db.commit()
        await gen.generate_channel_schedule(ch.id, days=1, db=db)
        first = len(await entries(db, "Story"))
        await gen.generate_channel_schedule(ch.id, days=3, db=db)
        story = await entries(db, "Story")
        assert len(story) > first > 0 and len(story) > len(STORY)  # extended, and wrapped
        assert_in_sequence(story)
        other = [r.title for r in await entries(db, "Other")]
        assert other != sorted(other, key=lambda t: int(t.split()[1]))  # still random
        every = await entries(db)
        assert all(a.end_time == b.start_time for a, b in zip(every, every[1:]))
        assert {r.item_type for r in every} == {"Movie", "Episode"}
    run(tmp_path, monkeypatch, STORY + OTHER + MOVIES, body, episode_order="selected")


def test_reset_resumes_after_last_fully_aired_episode(tmp_path, monkeypatch):
    async def body(db, ch):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        ch.schedule_generated_through = None
        await gen.generate_channel_schedule(ch.id, days=1, db=db)
        # Pretend it started 100 minutes ago: two episodes finished, third airing
        for r in await entries(db):
            r.start_time -= timedelta(minutes=100)
            r.end_time -= timedelta(minutes=100)
        await db.commit()

        async def reset(**kw):
            await gen.save_series_progress(ch, db, **kw)
            await db.execute(gen.delete(ScheduleEntry))
            ch.schedule_generated_through = None
            await db.commit()
            await gen.generate_channel_schedule(ch.id, days=1, db=db)
            return await entries(db)

        assert_in_sequence(await reset(), start=2)
        assert_in_sequence(await reset(), start=2)       # nothing aired in between
        assert_in_sequence(await reset(restart=True), start=0)
    run(tmp_path, monkeypatch, STORY, body, episode_order="in_order")


def test_turning_order_on_ignores_earlier_random_episodes(tmp_path, monkeypatch):
    async def body(db, ch):
        await gen.generate_channel_schedule(ch.id, days=1, db=db)
        before = len(await entries(db))
        ch.episode_order = "in_order"
        await db.commit()
        await gen.generate_channel_schedule(ch.id, days=1, db=db)
        assert_in_sequence((await entries(db))[before:])
    run(tmp_path, monkeypatch, STORY, body)


@pytest.mark.parametrize("order", ["shuffle", "in_order"])
def test_parts_air_back_to_back(tmp_path, monkeypatch, order):
    pool = OTHER + MOVIES + [
        ep(3, 26, "Descent (1)", series="TNG"), ep(4, 1, "Descent (2)", series="TNG"),
        ep(4, 2, "Liaisons", series="TNG"),
    ]

    async def body(db, ch):
        for _ in range(4):  # several short runs, so it often ends on a part 1
            await gen.generate_channel_schedule(ch.id, days=1, db=db)
        titles = [r.title for r in await entries(db)]
        assert titles.count("Descent (1)") == titles.count("Descent (2)") > 0
        assert all(titles[i + 1] == "Descent (2)" for i, t in enumerate(titles) if t == "Descent (1)")
    run(tmp_path, monkeypatch, pool, body, episode_order=order)


def test_keep_parts_off_uses_every_file(tmp_path, monkeypatch):
    pool = [ep(1, 1, "A (1)", 86), ep(1, 2, "A (2)", 43), ep(1, 3, "B", file="x"), ep(1, 3, "B", file="y")]

    async def body(db, ch):
        await gen.generate_channel_schedule(ch.id, days=2, db=db)
        assert {r.media_item_id for r in await entries(db)} == {i["Id"] for i in pool}
    run(tmp_path, monkeypatch, pool, body, keep_parts_together=False)


def test_position_survives_a_replaced_file():
    (series,) = build_series(STORY)
    assert series.next_index("deleted-file", 1, 4) == 4   # → S1E5
    assert series.next_index("deleted-file", 2, 10) == 0  # finale → start over


# ── HDR titles ───────────────────────────────────────────────────────────────

def _movie(name, hdr):
    video = {"Type": "Video", "VideoRange": "HDR" if hdr else "SDR"}
    return {"Id": name, "Name": name, "MediaSources": [{"MediaStreams": [{"Type": "Audio"}, video]}]}


@pytest.mark.parametrize("settings,expected", [
    ({"hwaccel": "none"}, {"sdr", "unknown"}),              # can't convert HDR in real time
    ({"hwaccel": "vaapi"}, {"sdr", "hdr", "unknown"}),
    ({"hwaccel": "vaapi", "output_range": "hdr"}, {"sdr", "hdr", "unknown"}),
    ({"hwaccel": "vaapi", "output_range": "hdr", "hdr_only": True}, {"hdr"}),
    ({"hwaccel": "vaapi", "output_range": "sdr", "hdr_only": True}, {"sdr", "hdr", "unknown"}),
])
def test_hdr_titles_are_only_scheduled_where_they_can_play(settings, expected):
    items = [_movie("sdr", False), _movie("hdr", True), {"Id": "unknown", "Name": "unknown"}]
    assert {i["Id"] for i in gen._filter_by_range(Channel(id=1, **settings), items)} == expected
