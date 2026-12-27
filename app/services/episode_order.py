"""Episode ordering rules — multi-part episodes and in-order series.

Pure logic with no I/O and no media-server specifics: each server's items are
converted to `Episode` by an adapter (`episode_from_item` handles Jellyfin, and
Emby, which uses the same field names), and everything below works only on that.

Terms:
    Episode — one playable file. May cover several episode numbers (S01E01-E02).
    Slot    — one position in a series' running order. Extra copies of the same
              episode share a slot; episodes already contained in another file
              don't get one.
    Unit    — one or more slots that must air back to back (a two-parter).
"""

import re
from dataclasses import dataclass, field
from statistics import median
from typing import Dict, List, Optional, Tuple

from app.core.logging_config import get_logger

logger = get_logger(__name__)

# A single file claiming more episodes than this is misread metadata: Jellyfin
# reads "S08E01 - x265" as "episodes 1 to 265".
_MAX_SPAN = 10

# A reported range without a matching filename must run at least this many
# times the series' usual length to be believed.
_MIN_RANGE_RATIO = 1.4

# A "(1)" running this many times as long as its "(2)" already contains it.
_CONTAINS_NEXT_RATIO = 1.6

# Below this many episodes the series' median runtime says nothing useful.
_MIN_FOR_MEDIAN = 4

_WORDS = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]
_ROMAN = ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"]
_NUMBERS = {
    **{w: n for n, w in enumerate(_WORDS, 1)},
    **{r: n for n, r in enumerate(_ROMAN, 1)},
}
_NUM = r"(\d{1,2}|" + "|".join(sorted(_NUMBERS, key=len, reverse=True)) + r")"

# All anchored at the end of the title, so "Death Do Us Part", "The City Part
# of Town" and "Part-Time Hires" never match.
_PART_PATTERNS = [
    # "Parts One and Two", "Parts 1 & 2", "Parts 1-2"
    re.compile(rf"[\s.:,(-]+parts[\s.]+{_NUM}\s*(?:and|to|&|,|-)\s*{_NUM}\)?$", re.I),
    # "(1)", "(Part 1)", "(II)", "(1 of 2)"
    re.compile(rf"[\s.:,-]*\((?:(?:part|pt)\b[\s.]*)?{_NUM}(?:\s*(?:of|/)\s*\w+)?\)$", re.I),
    # "Part 1", ": Part II", ", Pt. 2", "Part One of Two"
    re.compile(rf"[\s.:,-]+(?:part|pt)[\s.]*{_NUM}(?:\s+of\s+\w+)?$", re.I),
]

# "S01E01-E02", "S01E01E02", "S05E21 E22", "S01E01-02" — but not "S01E05-10bit"
_FILE_RANGE = re.compile(
    r"S\d{1,4}E(\d{1,4})(?:(?:[\s._-]*E\d{1,4})*[\s._-]*E(\d{1,4})|-(\d{1,3}))(?![\w])", re.I
)


@dataclass
class Episode:
    """One playable episode file, independent of which media server it came from."""
    item: dict                      # the original item, handed back when scheduled
    item_id: str
    series_id: Optional[str]
    series_name: str
    title: str
    season: Optional[int]
    number: Optional[int]
    reported_end: Optional[int]     # last episode number in the file, per the server
    runtime: float                  # seconds
    path: Optional[str]
    # Worked out by build_series():
    end: Optional[int] = None       # last episode number, once checked
    first_part: Optional[int] = None
    last_part: Optional[int] = None
    first_base: str = ""            # title without its part number, for comparing
    last_base: str = ""


@dataclass
class Slot:
    """One position in a series' running order."""
    copies: List[Episode]
    joined_to_next: bool = False    # the next slot is the next part of this story

    @property
    def episode(self) -> Episode:
        return self.copies[0]


@dataclass
class Series:
    key: str
    name: str
    items: List[dict]               # every original item, including ones given no slot
    slots: List[Slot] = field(default_factory=list)

    def next_index(
        self, item_id: Optional[str], season: Optional[int], number: Optional[int]
    ) -> int:
        """
        Index of the slot to play after the given episode, wrapping to 0 after
        the last one. Falls back to the episode's number when that file is no
        longer in the library (deleted, or replaced by a better copy).
        """
        if item_id is None:
            return 0
        for i, slot in enumerate(self.slots):
            if any(c.item_id == item_id for c in slot.copies):
                return (i + 1) % len(self.slots)
        last = _sort_key(season, number)
        for i, slot in enumerate(self.slots):
            if _sort_key(slot.episode.season, slot.episode.number) > last:
                return i
        return 0

    def run_from(self, index: int, keep_parts: bool = True) -> List[Slot]:
        """The slot at *index* plus any later parts of the same story."""
        run = [self.slots[index]]
        while keep_parts and run[-1].joined_to_next:
            index += 1
            run.append(self.slots[index])
        return run

    def units(self) -> List[List[Slot]]:
        """All slots, grouped so that multi-part stories stay together."""
        result, i = [], 0
        while i < len(self.slots):
            run = self.run_from(i)
            result.append(run)
            i += len(run)
        return result


def episode_from_item(item: dict) -> Episode:
    """Adapter for Jellyfin/Emby item dicts."""
    sources = item.get("MediaSources") or []
    return Episode(
        item=item,
        item_id=item.get("Id", ""),
        series_id=item.get("SeriesId"),
        series_name=item.get("SeriesName") or "",
        title=(item.get("Name") or "").strip(),
        season=item.get("ParentIndexNumber"),
        number=item.get("IndexNumber"),
        reported_end=item.get("IndexNumberEnd"),
        runtime=(item.get("RunTimeTicks") or 0) / 10_000_000,
        path=item.get("Path") or (sources[0].get("Path") if sources else None),
    )


def parse_part(title: str) -> Tuple[Optional[int], Optional[int], str]:
    """
    Read a trailing part number from an episode title.

    Returns (first part, last part, title without the part number); both parts
    are None when the title has no part number.
    """
    title = title.strip()
    for pattern in _PART_PATTERNS:
        match = pattern.search(title)
        if match:
            numbers = [
                int(g) if g.isdigit() else _NUMBERS[g.lower()]
                for g in match.groups() if g
            ]
            return numbers[0], numbers[-1], title[:match.start()]
    return None, None, title


def _plain(title: str) -> str:
    return "".join(ch for ch in title.casefold() if ch.isalnum())


def _sort_key(season: Optional[int], number: Optional[int]) -> tuple:
    # Specials (season 0) and unnumbered extras go after the regular episodes.
    special = not season or number is None
    unknown = 1_000_000
    return (
        special,
        unknown if season is None else season,
        unknown if number is None else number,
    )


def _work_out_range(ep: Episode, usual_runtime: Optional[float]) -> None:
    """Set ep.end: the last episode number this file really covers."""
    ep.end = ep.number
    if ep.number is None:
        return

    match = _FILE_RANGE.search(re.split(r"[\\/]", ep.path or "")[-1])
    if match:
        extra = int(match.group(2) or match.group(3)) - int(match.group(1))
        if 0 < extra < _MAX_SPAN:
            ep.end = ep.number + extra
            return

    if ep.reported_end is None:
        return
    extra = ep.reported_end - ep.number
    long_enough = usual_runtime is None or ep.runtime >= _MIN_RANGE_RATIO * usual_runtime
    if 0 < extra < _MAX_SPAN and long_enough:
        ep.end = ep.reported_end


def _work_out_parts(ep: Episode) -> None:
    """Set the part numbers this file starts and ends with."""
    span = 1 if ep.number is None else ep.end - ep.number + 1
    titles = [ep.title]
    if ep.reported_end is not None or span > 1:
        # Combined files get joined titles, "Rising (1) / Rising (2)", sometimes
        # with repeats or with every title in the season tacked on.
        titles = list(dict.fromkeys(ep.title.split(" / ")))[:span]

    ep.first_part, last, base = parse_part(titles[0])
    ep.first_base = ep.last_base = _plain(base)
    if len(titles) > 1:
        _, ep.last_part, base = parse_part(titles[-1])
        ep.last_base = _plain(base)
    elif last is not None:
        # "Camdenites: Part 1" on a file holding episodes 21-22 ends with part 2
        ep.last_part = max(last, ep.first_part + span - 1)


def _continues(a: Episode, b: Episode) -> bool:
    """True if *b* is the next part of the story in *a* (they must be adjacent)."""
    if b.first_part is None:
        return False
    if a.last_part is not None:
        return b.first_part == a.last_part + 1
    # First half has no number: "My Finale" → "My Finale: Part 2"
    return b.first_part == 2 and bool(a.last_base) and a.last_base == b.first_base


def _adjacent(a: Episode, b: Episode, last_of_season: Dict[int, int]) -> bool:
    if None in (a.season, a.number, b.season, b.number):
        return False
    if a.season == b.season:
        return b.number == a.end + 1
    # Season finale → next season's opener
    return (
        a.season > 0 and b.season == a.season + 1
        and b.number == 1 and a.end >= last_of_season[a.season]
    )


def _build_slots(name: str, episodes: List[Episode]) -> List[Slot]:
    runtimes = [e.runtime for e in episodes if e.season]
    usual = median(runtimes) if len(runtimes) >= _MIN_FOR_MEDIAN else None
    for ep in episodes:
        _work_out_range(ep, usual)
        _work_out_parts(ep)

    # Same number: the file covering the most episodes first.
    episodes = sorted(
        episodes,
        key=lambda e: (_sort_key(e.season, e.number), -(e.end or 0), e.title),
    )

    slots: List[Slot] = []
    for ep in episodes:
        prev = slots[-1].episode if slots else None
        if prev and ep.number is not None and prev.season == ep.season and prev.number is not None:
            if ep.number == prev.number and (
                ep.end < prev.end or _plain(ep.title) == _plain(prev.title)
            ):
                # Another copy. A shorter-range copy is only a stand-in for part
                # of the file, so it isn't kept as an alternative.
                if ep.end == prev.end:
                    slots[-1].copies.append(ep)
                continue
            if ep.path and ep.path == prev.path:
                # Plex lists a combined file once per episode it holds
                prev.end = max(prev.end, ep.end)
                prev.last_part = ep.last_part or prev.last_part
                prev.last_base = ep.last_base
                continue
            if prev.number < ep.number <= prev.end:
                logger.debug(
                    f"{name}: S{ep.season}E{ep.number} skipped — already part of "
                    f"the file for E{prev.number}-E{prev.end}"
                )
                continue
        slots.append(Slot([ep]))

    last_of_season: Dict[int, int] = {}
    for slot in slots:
        ep = slot.episode
        if ep.season is not None and ep.number is not None:
            last_of_season[ep.season] = max(last_of_season.get(ep.season, 0), ep.end)

    result: List[Slot] = []
    for slot in slots:
        prev_slot = result[-1] if result else None
        if prev_slot:
            a, b = prev_slot.episode, slot.episode
            if _adjacent(a, b, last_of_season) and _continues(a, b):
                if (
                    a.end == a.number and b.runtime
                    and a.runtime >= _CONTAINS_NEXT_RATIO * b.runtime
                ):
                    # Labelled "(1)" but long enough to be the whole story.
                    # Playing "(2)" after it would repeat the second half.
                    logger.info(
                        f"{name}: '{a.title}' runs {a.runtime / 60:.0f} min, so it "
                        f"already contains '{b.title}' ({b.runtime / 60:.0f} min) — "
                        f"the separate second part won't be scheduled"
                    )
                    a.last_part = b.last_part
                    if a.season == b.season:
                        a.end = b.end
                    continue
                prev_slot.joined_to_next = True
        result.append(slot)
    return result


def build_series(items: List[dict]) -> List[Series]:
    """Group episode items into series, each with its slots in running order."""
    episodes = [episode_from_item(i) for i in items]

    # Items saved in a collection may not carry a series ID. Match them by name,
    # unless two different shows share it (a series and its remake).
    ids_by_name: Dict[str, set] = {}
    for ep in episodes:
        if ep.series_id:
            ids_by_name.setdefault(ep.series_name.casefold(), set()).add(ep.series_id)

    grouped: Dict[str, List[Episode]] = {}
    for ep in episodes:
        if ep.series_id:
            key = ep.series_id
        else:
            ids = ids_by_name.get(ep.series_name.casefold(), set())
            if len(ids) == 1:
                key = next(iter(ids))
            else:
                # No series at all: keep such items apart from each other
                key = f"name:{ep.series_name.casefold()}" if ep.series_name else f"item:{ep.item_id}"
        grouped.setdefault(key, []).append(ep)

    return [
        Series(
            key=key,
            name=eps[0].series_name,
            items=[e.item for e in eps],
            slots=_build_slots(eps[0].series_name, eps),
        )
        for key, eps in grouped.items()
    ]
