# JellyStream - Claude Context Document

## Project Overview

**This is general-purpose software.** Design options and defaults for many people's hardware and
displays, not for one particular server. Prefer a setting plus a way to test it over a hard limit.

**JellyStream** is a virtual TV channel generator built on top of Jellyfin. It creates 24/7 streaming channels with scheduled programming, generates M3U playlists and XMLTV EPG data, and proxies video through ffmpeg with time-offset support so viewers always tune in mid-show at the correct position — just like a real TV channel.

### Core Concept
- User creates a **Channel** (virtual TV channel)
- Channel is configured with one or more **Jellyfin libraries** and **genre filters**
- JellyStream **auto-generates a 7-day schedule** from matching content
- Schedule is **persistent** — same content plays at the same time on all devices
- M3U + XMLTV endpoints expose the channel to Jellyfin Live TV (or any IPTV player)
- When a viewer tunes in, ffmpeg **seeks to the correct offset** — no restarting from the beginning
- A **background scheduler** (APScheduler) runs nightly to extend schedules 48+ hours ahead
- Kodi/Jellyfin sidecar `.nfo` and `.jpg` files are read at schedule generation time to enrich EPG data
- **Collections** let users curate named sets of media (movies, shows, seasons, episodes, or other collections) for future use as channel content sources

### Key Features
- Genre-based auto-schedule generation (fills 7 days from Jellyfin content)
- Multiple libraries per channel (mix Movies + TV Shows on one channel)
- Manual schedule override support
- M3U playlist + XMLTV EPG generation (3-hour lookback, 7-day forward)
- XMLTV: episodes use `<title>` = series name, `<sub-title>` = episode title
- XMLTV enriched with plot, thumbnail, air date, content rating from `.nfo`/`.jpg` sidecars
- ffmpeg stream proxy: H.264/AAC 1080p transcoding with time-offset seeking
- Direct file access for near-instant seek (falls back to Jellyfin HTTP stream)
- Persistent schedules (same time = same content regardless of viewer)
- APScheduler daily background job for schedule maintenance
- Collections: curated media sets with browse UI, Jellyfin boxset import, file verification
- Collections-in-Collections: a collection can reference other collections as items
- Shared CSS stylesheet (`static/css/style.css`) — all pages link to it; page-specific styles in inline `<style>` only
- Comprehensive debug/notice logging in all modules
- Web interface via PHP + Lighttpd (binds to `0.0.0.0` for network access)

## Technology Stack

### Backend
- **Framework**: FastAPI (async Python web framework)
- **Database**: SQLite with SQLAlchemy ORM (async via aiosqlite)
- **API Client**: aiohttp for Jellyfin integration
- **Stream Proxy**: ffmpeg via asyncio.create_subprocess_exec
- **Scheduler**: APScheduler (AsyncIOScheduler)
- **Python Version**: 3.11+ (tested on 3.13)

### Frontend
- **Web Server**: Lighttpd with FastCGI (or PHP built-in server for dev)
- **Language**: PHP 8.x
- **JavaScript**: Vanilla JS with async/await
- **CSS**: Shared dark theme in `static/css/style.css`; page-specific rules in inline `<style>`

## Project Structure

```
jellystream/
├── app/
│   ├── api/              # API endpoints
│   │   ├── __init__.py        # Router registration
│   │   ├── channels.py        # Channel CRUD
│   │   ├── collections.py     # Collection CRUD + import + verify + thumbnail
│   │   ├── schedules.py       # Schedule management
│   │   ├── jellyfin.py        # Jellyfin integration endpoints (browse, image proxy, etc.)
│   │   ├── lineup.py          # Sub-channels + channel numbering (registered before channels.py)
│   │   ├── livetv.py          # M3U/XMLTV generation + stream proxy route
│   │   ├── system.py          # Version info + read-only GitHub update check
│   │   └── schemas.py         # Pydantic request/response models
│   ├── core/             # Core functionality
│   │   ├── config.py          # Configuration management
│   │   ├── database.py        # Database initialization + migrations
│   │   └── logging_config.py  # Logging setup (get_logger)
│   ├── integrations/     # External integrations
│   │   └── jellyfin.py        # JellyfinClient with full auth
│   ├── models/           # SQLAlchemy models
│   │   ├── channel.py
│   │   ├── channel_library.py
│   │   ├── collection.py        # Collection entity
│   │   ├── collection_item.py   # Items within a collection
│   │   ├── channel_series.py    # In-order series chosen per channel + saved progress
│   │   ├── sub_channel.py       # Other versions of a channel (NULL setting = same as the channel)
│   │   ├── genre_filter.py
│   │   └── schedule_entry.py
│   ├── services/         # Business logic services
│   │   ├── collection_service.py  # NFO/thumbnail enrichment + file verify
│   │   ├── bitrate.py             # Splitting a bitrate limit, picture size for a bitrate (no I/O)
│   │   ├── remote_limit.py        # Media server's bitrate limit for remote viewers
│   │   ├── sub_channels.py        # Channel numbers, describing and choosing versions
│   │   ├── captions.py            # Finding and reading subtitles
│   │   ├── hls.py                 # HLS + WebVTT version of a channel's stream
│   │   ├── ts_segments.py         # Cutting MPEG-TS at keyframes (no I/O)
│   │   ├── episode_order.py       # Multi-part / combined-file / in-order rules (no I/O)
│   │   ├── schedule_generator.py  # Genre-based schedule builder + NFO parsing
│   │   ├── stream_proxy.py        # ffmpeg stream proxy with offset
│   │   └── scheduler.py           # APScheduler background jobs
│   ├── web/              # Web interface
│   │   ├── php/          # PHP application
│   │   │   ├── includes/
│   │   │   │   ├── api_client.php   # PHP API client (server-side calls)
│   │   │   │   └── database.php     # SQLite PDO helper
│   │   │   ├── pages/
│   │   │   │   ├── channels.php         # Channel management list
│   │   │   │   ├── channel_edit.php     # Channel editor (libraries, genres, schedule, Live TV)
│   │   │   │   ├── collections.php      # Collection list + import boxset modal
│   │   │   │   ├── collection_edit.php  # Browse + cart + save (with series drill-down)
│   │   │   │   └── system.php           # Version info + update-channel picker + check-for-updates
│   │   │   ├── config/
│   │   │   │   ├── config.php    # Constants (API_BASE_URL, APP_NAME etc)
│   │   │   │   └── ports.php     # Port config + getApiBaseUrl() + getClientApiBaseUrl()
│   │   │   └── static/
│   │   │       └── css/
│   │   │           └── style.css  # Shared dark-theme stylesheet (all pages link here)
│   │   └── setup.php     # Config wizard (writes .env)
│   └── main.py           # Application entry point (starts scheduler)
├── config/               # Configuration files
├── data/
│   ├── commercials/      # Commercial videos (future)
│   ├── database/         # SQLite database (auto-created)
│   └── logos/            # Channel logos (future)
├── logs/                 # Log files (auto-created, daily rotation)
├── docs/
│   └── API.md            # API documentation
├── tests/
├── setup.sh              # Automated setup script (installs as a systemd service by default)
├── update.sh             # Pulls main/nightly from GitHub, reinstalls deps, restarts services
├── start.sh              # Quick start script
├── start-php.sh          # PHP built-in dev server (binds 0.0.0.0)
├── start-lighttpd.sh     # Lighttpd production server (binds 0.0.0.0)
└── run.py                # Application launcher
```

## Database Models

### Channel (`app/models/channel.py`)
```python
- id: Integer (PK)
- name: String(255) NOT NULL
- description: Text nullable
- channel_number: String(10) nullable  # e.g. "100.1"
- enabled: Boolean default=True
- schedule_type: String(20) default="genre_auto"  # "manual" | "genre_auto"
- keep_parts_together: Boolean default=True  # multi-part episodes back to back
- episode_order: String(20) default="shuffle"  # "shuffle" | "selected" | "in_order"
- tuner_host_id: String(255) nullable
- listing_provider_id: String(255) nullable
- schedule_generated_through: DateTime nullable
- transcode_max_height: Integer nullable default=1080  # exact output height; NULL/0 = 1080
- transcode_preset: String(20) default="veryfast"
- normalize_output: Boolean  # unused (the fixed output format is permanent now)
- output_fps: String(20) default="24000/1001"
- output_audio: String(20) default="stereo"  # "stereo" | "5.1"
- captions: String(10) default="off"  # "off" | "burned" | "hls"
- caption_language: String(10) nullable  # NULL = PREFERRED_AUDIO_LANGUAGE
- output_range: String(10) default="sdr"  # "sdr" | "hdr" (HDR10 HEVC, needs hwaccel or allow_cpu_hdr)
- output_aspect: String(10) default="16:9"  # "16:9" | "4:3" (CRT displays)
- allow_cpu_hdr: Boolean default=False  # HDR conversion/encoding on the CPU
- hdr_only: Boolean default=False  # hdr channels: schedule only HDR titles
- hwaccel: String(20) default="none"  # "none" | "vaapi" | "qsv" | "nvenc"
- hwaccel_device: String(255) nullable  # e.g. "/dev/dri/renderD128"
- decode_hwaccel: String(20) default="none"  # "none" (CPU) | "vaapi" | "nvdec"
- decode_device: String(255) nullable  # may be a different GPU from hwaccel_device
- decode_4k_only: Boolean default=True  # smaller files are decoded on the CPU
- bug_image_path: String(500) nullable  # uploaded on-screen graphic image
- bug_enabled: Boolean default=False
- bug_position: String(20) default="bottom-right"  # top-left|top-right|bottom-left|bottom-right|center
- bug_interval_seconds: Integer default=0  # 0 = always visible
- bug_duration_seconds: Integer default=10
- bug_scale_percent: Integer default=12  # width as % of video width
- bug_max_height_percent: Integer default=30  # upper bound on height, as % of video height
- bug_opacity_percent: Integer default=100  # 1-100, 100 = fully opaque
- logo_image_path: String(500) nullable  # dedicated channel logo image (guide icon)
- logo_use_bug_image: Boolean default=False  # if true, the on-screen graphic image IS the logo
- created_at, updated_at: DateTime server_default
```

### ChannelLibrary (`app/models/channel_library.py`)
```python
- id: Integer (PK)
- channel_id: Integer FK → channels.id CASCADE DELETE
- library_id: String(255) NOT NULL
- library_name: String(255) NOT NULL
- collection_type: String(50) NOT NULL  # "movies" | "tvshows" | "mixed"
```

### GenreFilter (`app/models/genre_filter.py`)
```python
- id: Integer (PK)
- channel_id: Integer FK → channels.id CASCADE DELETE
- genre: String(100) NOT NULL
- content_type: String(20) default="both"  # "movie" | "episode" | "both"
```

### ScheduleEntry (`app/models/schedule_entry.py`)
```python
- id: Integer (PK)
- channel_id: Integer FK → channels.id CASCADE DELETE
- title: String(255) NOT NULL
- series_name, season_number, episode_number: nullable
- media_item_id: String(255) NOT NULL   # Jellyfin item ID
- library_id: String(255) NOT NULL
- item_type: String(50) NOT NULL   # "Movie" | "Episode"
- start_time, end_time: DateTime NOT NULL
- duration: Integer NOT NULL   # seconds
- genres: Text nullable   # JSON array string
- file_path: Text nullable   # local path for direct file seek
- description: Text nullable   # <plot> from .nfo
- content_rating: String(20) nullable   # <mpaa> from .nfo
- thumbnail_path: Text nullable   # absolute path to .jpg sidecar
- air_date: String(20) nullable   # "YYYY-MM-DD" from <aired> in .nfo
- series_key: String(255) nullable  # set only on entries scheduled as "next in order"
- created_at: DateTime server_default
# Index on (channel_id, start_time) for fast EPG lookups
```

New columns added via safe `ALTER TABLE` migrations in `database.py` (silently ignored if column exists).

### Collection (`app/models/collection.py`)
```python
- id: Integer (PK)
- name: String(255) NOT NULL
- description: Text nullable
- jellyfin_id: String(255) nullable  # set when imported from a Jellyfin boxset
- created_at, updated_at: DateTime server_default
```

### CollectionItem (`app/models/collection_item.py`)
Mirrors ScheduleEntry non-time fields for future Phase 2 channel integration.
```python
- id: Integer (PK)
- collection_id: Integer FK → collections.id CASCADE DELETE (indexed)
- media_item_id: String(255) NOT NULL  # Jellyfin item ID, or str(collection.id) for type="Collection"
- item_type: String(50) NOT NULL  # "Movie" | "Episode" | "Series" | "Season" | "BoxSet" | "Collection"
- title: String(255) NOT NULL
- series_name, season_number, episode_number: nullable
- library_id: String(255) NOT NULL  # "" for Collection-type items
- duration: Integer nullable   # seconds
- genres: Text nullable        # JSON array
- file_path: Text nullable     # local path for verify + seek
- thumbnail_path: Text nullable
- description, content_rating, air_date: nullable
- sort_order: Integer default=0
- created_at: DateTime server_default
# Composite index on (collection_id, item_type)
```

Collections can be nested: `item_type="Collection"` stores the referenced
collection's `id` (as a string) in `media_item_id`, with `library_id=""`.
New tables created by `create_all()` — no ALTER TABLE migrations needed.

## API Endpoints

See [docs/API.md](docs/API.md) for comprehensive documentation.

### Important: All POST/PUT endpoints use JSON request body (Pydantic models), NOT query parameters.

### Application
- `GET /` — Web interface
- `GET /api` — API info
- `GET /health` — Health check (returns `status` + `public_url`)
- `GET /docs` — Swagger UI

### Channels (`app/api/channels.py`)
- `GET /api/channels/` — List all channels
- `GET /api/channels/{id}` — Get channel with libraries + genre filters
- `POST /api/channels/` — Create channel (JSON body: CreateChannelRequest)
- `PUT /api/channels/{id}` — Update channel (JSON body: UpdateChannelRequest)
- `DELETE /api/channels/{id}` — Delete channel (cascades all related data)
- `GET /api/channels/{id}/series` — Shows in the channel's pool (for the in-order picker)
- `POST /api/channels/{id}/generate-schedule?days=7&reset=true` — Regenerate schedule
  (`&restart_series=true` also sends in-order shows back to their first episode)
- `POST /api/channels/{id}/register-livetv` — Register global M3U+XMLTV with Jellyfin
- `POST /api/channels/{id}/unregister-livetv` — Remove Jellyfin registration
- `GET /api/channels/{id}/bug-image` — Serve the uploaded on-screen graphic image (for UI preview)
- `POST /api/channels/{id}/bug-image` — Upload/replace the on-screen graphic image (multipart `file`; ≤5MB,
  png/jpg/jpeg/gif/webp/bmp; rejected with 400 unless ffprobe confirms it decodes with real width/height)
- `DELETE /api/channels/{id}/bug-image` — Remove the on-screen graphic image
- `GET /api/channels/{id}/logo-image` — Serve the channel's *effective* logo (resolves
  `logo_use_bug_image` server-side: the bug image if true, else `logo_image_path`); used by both
  the UI preview and the M3U `tvg-logo`/XMLTV `<icon>` URLs
- `POST /api/channels/{id}/logo-image` — Upload/replace a dedicated channel logo (same validation
  as bug-image). Saved even while `logo_use_bug_image` is true — just not served until it's false
- `DELETE /api/channels/{id}/logo-image` — Remove the dedicated logo (never touches the bug image)

### Line-up (`app/api/lineup.py`)
**CRITICAL: registered BEFORE `channels.py`, or `/channels/numbering` is taken for a channel id**
- `GET|POST /api/channels/{id}/sub-channels`, `PUT|DELETE /api/channels/{id}/sub-channels/{sub_id}`
- `GET /api/channels/numbering?start=`, `PUT /api/channels/numbering` (`dry_run` to preview)

### Schedules (`app/api/schedules.py`)
- `GET /api/schedules/channel/{channel_id}` — Get schedule (default: -3h to +7d)
- `GET /api/schedules/channel/{channel_id}/now` — What is currently playing
- `POST /api/schedules/` — Create manual entry (JSON body: CreateScheduleEntryRequest)
- `DELETE /api/schedules/{id}` — Delete entry

### Collections (`app/api/collections.py`)
**CRITICAL: `/thumbnail/{id}` MUST be registered BEFORE `/{collection_id}`**
- `GET /api/collections/` — List all (id, name, item_count, jellyfin_id)
- `GET /api/collections/{id}` — Collection + all items
- `POST /api/collections/` — Create (JSON body: CreateCollectionRequest)
- `PUT /api/collections/{id}` — Update metadata + replace items
- `DELETE /api/collections/{id}` — Delete (cascade items)
- `POST /api/collections/import/{boxset_id}` — Import Jellyfin boxset as collection
- `GET /api/collections/{id}/verify` — Check file existence; re-query Jellyfin for moved files
- `DELETE /api/collections/{id}/items/{item_id}` — Remove one item
- `GET /api/collections/thumbnail/{item_id}` — Serve local thumbnail_path for a CollectionItem

### Jellyfin Integration (`app/api/jellyfin.py`)
- `GET /api/jellyfin/users` — Get current user
- `GET /api/jellyfin/libraries` — Get all libraries (views); items keyed by `Id` (not `ItemId`)
- `GET /api/jellyfin/genres/{library_id}` — Genre names present in a library
- `GET /api/jellyfin/items/{parent_id}` — Get items with pagination/sorting/genre filter
- `GET /api/jellyfin/boxsets` — List Jellyfin boxset collections
- `GET /api/jellyfin/boxsets/{id}/items` — The individual movies inside one boxset (so a single title can be picked)
- `GET /api/jellyfin/browse?library_id=&type=Movie&search=&year_from=&year_to=&limit=&offset=` — Paginated browse (admin endpoint, returns Path field)
- `GET /api/jellyfin/series/{series_id}/seasons` — Seasons for a series
- `GET /api/jellyfin/seasons/{season_id}/episodes` — Episodes for a season (with Path, duration)
- `GET /api/jellyfin/items/{item_id}/image?type=Primary&maxWidth=400` — Proxy Jellyfin image (hides API key from browser)

### Live TV (`app/api/livetv.py`)
**CRITICAL: `/all` routes MUST be registered BEFORE `/{channel_id}` routes**
- `GET /api/livetv/m3u/all` — M3U for all enabled channels
- `GET /api/livetv/m3u/{channel_id}` — M3U for one channel
- `GET /api/livetv/xmltv/all` — XMLTV EPG for all (3hr back, 7d forward)
- `GET /api/livetv/xmltv/{channel_id}` — XMLTV EPG for one channel
- `GET /api/livetv/versions/{channel_id}` — A channel's versions, and the one that suits given limits
- `GET /api/livetv/stream/{channel_id}/{sub_id}` — Stream of a sub-channel
- `GET /api/livetv/hls/{channel_id}[-{sub_id}]/master.m3u8` — HLS with WebVTT, for `captions="hls"`
- `GET /api/livetv/thumbnail/{entry_id}` — Serve `.jpg` sidecar for a schedule entry
- `HEAD /api/livetv/stream/{channel_id}` — Probe endpoint (Jellyfin uses before GET)
- `GET /api/livetv/stream/{channel_id}` — ffmpeg proxy stream at current offset

### System / Updates (`app/api/system.py`)
All read-only except the channel-preference write — see "Self-Update" under Current Status for why
applying an update is never exposed here.
- `GET /api/system/version` — current git branch/commit/commit_date/dirty + the configured `channel`
- `GET /api/system/update-check?channel=main|nightly` — compares local HEAD against that branch's tip
  on GitHub (via the public REST API — no local git fetch); omit `channel` to use the saved one
- `GET /api/system/hardware`, `GET|POST|DELETE /api/system/benchmark` — performance test
- `PUT /api/system/update-channel` — body `{"channel": "main"|"nightly"}`; persists to `.env`
  (`UPDATE_CHANNEL`) and takes effect immediately for this process (no restart needed to read it back)

## Pydantic Schemas (`app/api/schemas.py`)

```python
class LibraryConfig(BaseModel):
    library_id: str
    library_name: str
    collection_type: str  # "movies" | "tvshows" | "mixed"

class GenreFilterConfig(BaseModel):
    genre: str
    content_type: str = "both"
    filter_type: str = "include"  # "include" | "exclude"

class CollectionSourceConfig(BaseModel):
    collection_id: int
    collection_name: str

class CreateChannelRequest(BaseModel):
    name: str
    description: Optional[str] = None
    channel_number: Optional[str] = None
    channel_type: str = "video"
    schedule_type: str = "genre_auto"
    libraries: List[LibraryConfig] = []
    genre_filters: Optional[List[GenreFilterConfig]] = None
    collection_sources: Optional[List[CollectionSourceConfig]] = None
    keep_parts_together: bool = True
    episode_order: str = "shuffle"      # | "selected" | "in_order"
    ordered_series: Optional[List[OrderedSeriesConfig]] = None  # {series_key, series_name}
    transcode_max_height: Optional[int] = 1080
    output_fps: str = "24000/1001"      # | "25" | "30000/1001" | "60000/1001"
    output_audio: str = "stereo"        # | "5.1"
    captions: str = "off"               # | "burned" | "hls"
    caption_language: Optional[str] = None
    output_range: str = "sdr"           # | "hdr" (400 unless hwaccel or allow_cpu_hdr is set)
    output_aspect: str = "16:9"         # | "4:3"
    allow_cpu_hdr: bool = False
    hdr_only: bool = False
    transcode_preset: str = "veryfast"
    hwaccel: str = "none"
    hwaccel_device: Optional[str] = None
    decode_hwaccel: str = "none"        # | "vaapi" | "nvdec"
    decode_device: Optional[str] = None
    decode_4k_only: bool = True
    # On-screen graphic ("bug") — the image itself is uploaded separately
    # via POST /api/channels/{id}/bug-image, so there's no path field here.
    bug_enabled: bool = False
    bug_position: str = "bottom-right"
    bug_interval_seconds: int = 0       # 0 = always visible
    bug_duration_seconds: int = 10
    bug_scale_percent: int = 12         # width, as % of video width
    bug_max_height_percent: int = 30    # upper bound on height, as % of video height
    bug_opacity_percent: int = 100      # 1-100, 100 = fully opaque
    # Channel logo — image uploaded separately via POST .../logo-image.
    logo_use_bug_image: bool = False    # if true, the bug image IS the logo too

class UpdateChannelRequest(BaseModel):
    # all fields optional — omit to leave unchanged
    name, description, channel_number, enabled, channel_type, schedule_type
    libraries, genre_filters, collection_sources: Optional[...] = None
    transcode_max_height, transcode_preset, hwaccel, hwaccel_device: Optional[...] = None
    output_fps, output_audio, output_range, hdr_only, output_aspect, allow_cpu_hdr: Optional[...] = None
    keep_parts_together, episode_order, ordered_series: Optional[...] = None
    bug_enabled, bug_position, bug_interval_seconds, bug_duration_seconds: Optional[...] = None
    bug_scale_percent, bug_max_height_percent, bug_opacity_percent: Optional[...] = None
    logo_use_bug_image: Optional[bool] = None

class CreateScheduleEntryRequest(BaseModel):
    channel_id: int
    title: str
    media_item_id: str
    library_id: str
    item_type: str  # "Movie" | "Episode"
    start_time: str  # ISO datetime
    duration: int   # seconds
    # optional: series_name, season_number, episode_number, genres

class CollectionItemInput(BaseModel):
    media_item_id: str
    item_type: str          # "Movie" | "Episode" | "Series" | "Season" | "Collection"
    title: str
    library_id: str         # "" for Collection-type items
    series_name: Optional[str] = None
    season_number: Optional[int] = None
    episode_number: Optional[int] = None
    duration: Optional[int] = None
    genres: Optional[str] = None   # JSON array string
    file_path: Optional[str] = None
    sort_order: int = 0

class CreateCollectionRequest(BaseModel):
    name: str
    description: Optional[str] = None
    items: List[CollectionItemInput] = []

class UpdateCollectionRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    items: Optional[List[CollectionItemInput]] = None  # if present, replaces all items
```

## Services

### Schedule Generator (`app/services/schedule_generator.py`)

Fetches genre-matching items from Jellyfin for each of a channel's libraries, then
fills time slots sequentially from `schedule_generated_through` (or now). Stores
ScheduleEntry rows. Updates `channel.schedule_generated_through`.

**Uses the admin `/Items` endpoint** (not `/Users/{id}/Items`) so that the `Path`
field is returned regardless of user permission level.

**Fields requested**: `RunTimeTicks,Genres,SeriesName,ParentIndexNumber,IndexNumber,Path,MediaSources`

Path extraction order: `item["Path"]` → `item["MediaSources"][0]["Path"]` → `None`

**Sidecar parsing**: After resolving `file_path`, reads `<basename>.nfo` (Kodi XML)
for `description` / `content_rating` / `air_date`, and looks for `<basename>.jpg`
(or `-thumb.jpg`) as `thumbnail_path`.

**MEDIA_PATH_MAP**: Format `/jellyfin/prefix:/local/prefix` — rewrites Jellyfin server
paths to locally accessible paths. Leave blank when both machines share the same mount.

### Collection Service (`app/services/collection_service.py`)

Provides NFO parsing, thumbnail finding, and file verification for CollectionItems.

**NFO conventions by item type:**
- `Movie` → `movie.nfo` in same dir (fallback: `{basename}.nfo`)
- `Series` → `tvshow.nfo` in series root dir (`file_path` is the directory)
- `Season` → `tvshow.nfo` in parent of season dir
- `Episode` → `{basename}.nfo` next to video file

**Thumbnail conventions by item type:**
- `Movie` → `folder.jpg` | `{basename}.jpg` | `{basename}-thumb.jpg`
- `Series` → `folder.jpg` | `poster.jpg` in series root
- `Season` → `season{NN:02d}-poster.jpg` in series root | `folder.jpg` in season dir
- `Episode` → `{basename}-thumb.jpg` | `{basename}.jpg` | `folder.jpg`

**`enrich_item(item: dict) -> dict`**: Runs NFO parse + thumbnail find, returns enriched dict.

**`verify_collection(items, client)`**: For each item — checks `os.path.isfile(file_path)`;
if missing, re-queries Jellyfin for new path; returns status: `ok` | `moved` | `deleted` | `no_path`.
Items with `item_type="Collection"` return `no_path` (no file to verify).

### Stream Proxy (`app/services/stream_proxy.py`)

**One shared pipeline per channel (`_ChannelHub`).** The first viewer starts it; further
viewers attach to the same live MPEG-TS stream (no second ffmpeg) and join at its current
position. It stops `_HUB_IDLE_GRACE` (15s) after the last viewer leaves, so brief
reconnects (e.g. Jellyfin's HEAD/probe/GET) don't restart anything.

1. First entry is picked by wall clock (`get_current_entry`, joins mid-show at the right
   offset); every later entry follows playback order (`get_next_entry`) at offset 0 — never
   re-derived from the clock (schedule lengths come from Jellyfin metadata and drift).
   If nothing is scheduled after the last entry it polls (no wall-clock fallback: that can
   only replay something).
2. Each entry is a `_Segment` = one ffmpeg process writing TS-aligned (188-byte multiples)
   chunks into a bounded queue. Prefers `entry.file_path`, else Jellyfin HTTP stream.
3. **Gapless boundary:** ~12s before the current entry ends the next is looked up/probed;
   ~3s before, its ffmpeg is launched and its first output waits in its queue.
4. **Continuous timeline:** every segment after the first gets `-output_ts_offset` = end of
   the previous one, so MPEG-TS timestamps never step backwards (ffmpeg-based clients,
   incl. Jellyfin Live TV, fail on a reset to ~0 at each item boundary).
5. Per-segment fallback: (a) GPU decode, only if the channel opts in (a GPU can decode into
   silently corrupted frames with a clean exit code), (b) software decode + hardware encode,
   then (c) full software. A tier counts as failed on zero output OR a non-zero exit code.
6. Viewers get a bounded queue each; one that can't keep up is disconnected (dropping
   chunks would break packet alignment). Keyframes are forced every 2s so a late joiner
   waits ≤2s to start decoding.
7. Every DB lookup uses its own short-lived session (never the request's, never held during
   ffmpeg) — also means channel transcode settings (and bug/overlay settings) are re-read
   fresh for every entry.
8. `X-Entry-Title` header is ASCII-encoded (non-ASCII chars replaced with `?`) to avoid
   latin-1 encoding errors in Starlette headers
9. When the channel has an on-screen graphic configured (`bug_enabled` + a valid
   `bug_image_path`), `_build_ffmpeg_cmd()` adds a `scale2ref`+`overlay` `-filter_complex`
   instead of the plain `-vf` chain — see "On-Screen Graphic / Channel Bug" under Current
   Status for the filter graph and the `-shortest` gotcha with looping image inputs.

### Background Scheduler (`app/services/scheduler.py`)

APScheduler `AsyncIOScheduler`, runs `daily_schedule_job` at 2am:
- Queries channels where `schedule_generated_through < now + 48h`
- Calls `generate_channel_schedule(channel_id, days=2)` for each
- Started in `app/main.py` on startup

## Logging Standard

**Every module** imports and uses `get_logger`:

```python
from app.core.logging_config import get_logger
logger = get_logger(__name__)

async def my_function(param):
    logger.debug(f"my_function called: param={param}")
    try:
        result = await do_work()
        logger.info(f"my_function completed successfully")
        return result
    except SomeError as e:
        logger.error(f"my_function failed: {e}", exc_info=True)
        raise
```

Log files: `./logs/jellystream_YYYY-MM-DD.log`
Rotation: 10MB, 5 backups
Retention: 30 days

## Jellyfin Integration Details

### Authentication
```
Authorization: MediaBrowser Token="api_key", Client="JellyStream", Device="JellyStream Server", DeviceId="uuid", Version="0.1.0"
```

### Hierarchical Content Navigation
- Library → Series (recursive=false)
- Series → Seasons (parent_id=SeriesId, recursive=false)
- Season → Episodes (parent_id=SeasonId, recursive=false)
- For genre-based fetching: recursive=true with Genres= filter
- Library views endpoint returns items with key `Id` (NOT `ItemId`)

### User ID Auto-Detection
If `JELLYFIN_USER_ID` not set → calls `/Users` → uses first user's Id automatically.

### TunerHost Registration
Jellyfin requires `"Id": ""` and `"Source": ""` as explicit empty strings in the
POST payload to `/LiveTv/TunerHosts` — omitting them causes a 500 deserialization error.

### Global vs Per-Channel Registration
One tuner pointing to `m3u/all` covers all channels. New channels appear automatically
in Jellyfin without re-registration.

### JellyfinClient Methods (`app/integrations/jellyfin.py`)
- `ensure_user_id()` — Auto-detect and cache user ID
- `get_current_user()` — First user info
- `get_libraries()` — All user views (returns list with `Id`, `Name`, `CollectionType`)
- `get_genres(library_id)` — Sorted list of genre names present in a library
- `get_library_items(...)` — Paginated/sorted items
- `get_item_info(item_id)` — Item metadata
- `get_stream_url(item_id)` — `{base_url}/Videos/{item_id}/stream?api_key={key}`
- `get_boxsets()` — All Jellyfin boxset collections
- `browse_items(parent_id, include_types, fields, search_term, start_year, end_year, limit, start_index, recursive)` — Admin `/Items` endpoint browse
- `get_item_image(item_id, image_type, max_width) -> tuple[bytes, str]` — Raw image bytes for proxying
- `register_tuner_host(url, friendly_name, ...)` — Register M3U tuner in Jellyfin Live TV
- `unregister_tuner_host(tuner_host_id)`
- `register_listing_provider(type, xmltv_url, friendly_name)` — Register EPG
- `unregister_listing_provider(provider_id)`

## Configuration (`.env`)

```env
JELLYFIN_URL=http://your-server:8096
JELLYFIN_API_KEY=your-api-key          # Admin key recommended (needed for Path field)
JELLYFIN_USER_ID=                      # Optional, auto-detected
JELLYFIN_CLIENT_NAME=JellyStream
JELLYFIN_DEVICE_NAME=JellyStream Server
JELLYFIN_DEVICE_ID=                    # Optional, auto-generated

# Keep HOST=0.0.0.0 (all interfaces) — binds to BOTH localhost (for PHP→API calls)
# AND the network IP (for Jellyfin→API). Setting a specific IP breaks PHP→API.
HOST=0.0.0.0
PORT=8000

# Network-accessible IP/hostname used in M3U stream URLs and XMLTV icon URLs so
# Jellyfin can reach JellyStream from a different machine. Must NOT be localhost.
# This is separate from HOST — HOST controls what to bind to; this controls what
# URL to advertise to external clients.
JELLYSTREAM_PUBLIC_URL=http://192.168.1.100:8000

# Preferred audio language (ISO 639-2 code, e.g. eng, jpn, fra)
PREFERRED_AUDIO_LANGUAGE=eng

# Path prefix rewrite: /jellyfin/prefix:/local/prefix
# Leave blank when JellyStream and Jellyfin share the same mount point.
MEDIA_PATH_MAP=

LOG_LEVEL=INFO
LOG_TO_FILE=true
LOG_FILE_PATH=./logs
LOG_FILE_MAX_BYTES=10485760
LOG_FILE_BACKUP_COUNT=5
LOG_RETENTION_DAYS=30

COMMERCIALS_PATH=./data/commercials
LOGOS_PATH=./data/logos
SCHEDULER_ENABLED=true

# Which branch the web UI's "check for updates" compares against and
# ./update.sh pulls from by default. "main" (stable) | "nightly" (latest).
UPDATE_CHANNEL=main
```

## PHP Frontend (`app/web/php/`)

### API Contract
- **All POST/PUT** send `Content-Type: application/json` with `JSON.stringify(data)` body
- **Never use** `URLSearchParams` as body for POST/PUT
- `api_client.php` uses `getApiBaseUrl()` for server-side PHP calls (localhost is fine)
- **Client-side JS** must use `getClientApiBaseUrl()` — uses `$_SERVER['HTTP_HOST']` so
  the URL resolves correctly from remote browsers, not just from the server itself
- `healthCheck()` calls `/health` (root), not `/api/health` — strips `/api` suffix from base URL

### Port Configuration (`config/ports.php`)
Two functions for different call contexts:
- `getApiBaseUrl()` — server-side PHP (api_client.php); uses `localhost` or `JELLYSTREAM_API_HOST`
- `getClientApiBaseUrl()` — embedded in page JavaScript; uses `$_SERVER['HTTP_HOST']` host portion
  so remote browsers hit the correct IP (not localhost on their own machine)
- All pages use `getClientApiBaseUrl()` in `const API_BASE = '...'` JS declarations
- All browser-rendered `href` links to the API also use `getClientApiBaseUrl()`

### Shared CSS (`static/css/style.css`)
Single stylesheet linked by all pages via `<link rel="stylesheet" href="/static/css/style.css">`.
Contains: body/container, `.card`, `.btn` variants, form inputs, tables, `.badge` variants,
`.modal`, `.toggle-row`/`.switch`, `.links`/`.link-btn`, status messages, empty state, form-actions.
Page-specific layout (grids, panels, drill-down) stays in inline `<style>` blocks only.

### Key PHP Files
- `includes/api_client.php` — HTTP client with all endpoint wrappers (channels, collections, jellyfin)
- `config/config.php` — Constants: `API_BASE_URL`, `APP_NAME`, `API_TIMEOUT`
- `config/ports.php` — `getApiBaseUrl()` + `getClientApiBaseUrl()` (no hardcoded IPs)
- `index.php` — Dashboard: channels overview, what's playing now, Collections quick link
- `pages/channels.php` — Channel management list
- `pages/channel_edit.php` — Channel editor with:
  - Library multi-select (add multiple Jellyfin libraries)
  - Genre filter list with include/exclude and content type
  - Schedule type toggle (Manual vs Auto/Genre)
  - Regenerate Schedule button (`reset=true` — wipes and rebuilds from now)
  - Register/Unregister with Jellyfin Live TV
  - Localhost warning banner when public URL resolves to local address
- `pages/collections.php` — Collection list: table with Name/Source/Items/Actions,
  inline verify results per row, Import Jellyfin Boxset modal
- `pages/collection_edit.php` — Two-column browse + cart + save:
  - Left: library picker + 📦 Collections toggle; sub-tabs (Movies/Series) auto-shown
    only for `mixed`/`boxsets` libraries; library type auto-detected from `data-type` attribute
  - Browse modes: Jellyfin grid (movies/series/seasons/episodes drill-down) or internal collections list
  - Right: sticky cart panel with type-badges, thumbnails, remove buttons; name/description; Save
  - Collection items show `📦` icon; `item_type="Collection"` stores sub-collection ID
- `setup.php` — Config wizard (writes `.env`)

### collection_edit.php JS Architecture
```javascript
const cart = new Map();        // media_item_id (string) → item data
let browseState = {
    libraryId, type,           // type: 'Movie' | 'Series' | 'Collection'
    search, yearFrom, yearTo,
    page, limit, totalItems,
    mode,                      // 'browse' | 'seasons' | 'episodes'
    seriesId, seriesTitle, seasonId, seasonTitle, seasonNumber, seriesLibraryId,
};
// Key functions: onLibraryChange(), setType('Collection'), setSubType('Movie'|'Series'),
// browse(), drillSeries(), drillSeason(), browseCollections(), renderCollectionList(),
// toggleCollectionInCart(), renderCart(), saveCollection()
```

`renderCart()` always does `container.innerHTML = ''` first (never uses `getElementById`
on elements it may have already destroyed).

## Current Status

### ✅ Phase 1 Complete
- Channel model with multi-library + genre filter support
- Genre-based auto-schedule generation (7-day fill, daily APScheduler extension)
- ffmpeg stream proxy: H.264 1080p / AAC stereo, time-offset seeking
- Direct file access (faster seek), HTTP fallback
- Kodi `.nfo` + `.jpg` sidecar parsing → stored in `ScheduleEntry`
- XMLTV: `<title>` = series name, `<sub-title>` = episode title for TV episodes
- XMLTV enriched with `<desc>`, `<icon>`, `<date>`, `<rating>`
- Thumbnail serving endpoint (`/api/livetv/thumbnail/{entry_id}`)
- HEAD probe endpoint for Jellyfin stream compatibility
- M3U uses `tvg-chno` (correct Jellyfin channel number attribute)
- One-click Jellyfin Live TV registration (global M3U + XMLTV)
- `JELLYSTREAM_PUBLIC_URL` used in all M3U stream + XMLTV icon URLs
- Logging in all modules

### ✅ Phase 1.5 — Collections (complete)
- `Collection` + `CollectionItem` models (new DB tables, no migrations needed)
- Full collection CRUD API (`/api/collections/`)
- Jellyfin boxset import: fetches items via admin `/Items`, enriches with NFO/thumbnails
- Browse UI: library picker auto-detects content type from `CollectionType`; sub-tabs only for mixed
- Series → Season → Episode drill-down with per-level add buttons and "Add whole season"
- Collections-in-Collections: `item_type="Collection"` references another collection by ID
- File verification: checks local path, re-queries Jellyfin if missing, reports moved/deleted
- Image proxy endpoint (`/api/jellyfin/items/{id}/image`) keeps Jellyfin API key server-side
- Shared `static/css/style.css` stylesheet
- `getClientApiBaseUrl()` fixes JS fetch from remote browsers (HTTP_HOST-based, not localhost)
- Both frontend servers bind to `0.0.0.0` for network access

### ✅ Phase 2 — Collections as Channel Source (complete)
- `ChannelCollectionSource` join table — channels reference JellyStream collections as content sources
- `collection_sources` field added to `CreateChannelRequest` / `UpdateChannelRequest`; `libraries` now optional
- Channel editor UI: "Collection Sources" section with picker and add/remove buttons
- `_resolve_collection_to_items()`: Movie/Episode→direct, Series/Season→Jellyfin expand, BoxSet→expand to its movies, Collection→recursive
- `_get_collection_pool()`: deduplicates across sources, applies same include/exclude genre filters
- Items with missing stored duration are batch-fetched from Jellyfin in one call before scheduling
- Genre include filter passes through items with no stored genres (manually curated items)
- Fill loop has consecutive_skips guard to prevent infinite loop on all-no-duration pools
- Regenerate Schedule button uses `${API_BASE}` (client-side URL) not `<?php echo API_BASE_URL; ?>` (localhost)

### ✅ Phase 2.5 — On-Screen Graphic / Channel Bug (complete)
- `Channel` gains `bug_image_path`, `bug_enabled`, `bug_position`, `bug_interval_seconds`,
  `bug_duration_seconds`, `bug_scale_percent` columns (safe `ALTER TABLE` migrations)
- `POST`/`GET`/`DELETE /api/channels/{id}/bug-image` — upload (multipart, ≤5MB,
  png/jpg/jpeg/gif/webp/bmp), preview, and remove the overlay image. Upload is rejected
  with 400 unless `ffprobe` confirms the file decodes with real (non-zero) width/height —
  a corrupt file can still be demuxed by its extension and exit 0 with `width=0,height=0`,
  which a bare `returncode == 0` check would wrongly accept
- `_build_ffmpeg_cmd()` (`stream_proxy.py`) builds a `scale2ref`+`overlay` `-filter_complex`
  graph when a bug is active, instead of the plain `-vf` chain used otherwise (see Phase 2.7
  for the current full expression, which adds a height cap and opacity)
- The bug image is loaded with `-loop 1`; because a looping image input never reaches EOF,
  `-shortest` is mandatory whenever the bug is active — omitting it hangs ffmpeg indefinitely
  past the source's actual length
- Periodic flashing uses `enable='lt(mod(t\,{interval}),{duration})'` on the overlay filter;
  `interval=0` means always-on (no `enable` clause at all)
- A missing/unreadable image file on disk falls back completely to the no-overlay code path
  (no `-loop`, no `-filter_complex`) — a bad path can never break playback
- `_TranscodeSettings` reads the bug fields fresh per schedule entry (same as hwaccel/preset),
  gated on `bug_enabled` — toggling it takes effect on the next segment, not just at hub startup
- PHP "On-Screen Graphic" section in `channel_edit.php`: enable toggle, corner picker,
  size/interval/duration fields, and an upload/preview/remove control (plain `fetch` +
  `FormData`, no library) wired to the three endpoints above

### ✅ Phase 2.6 — GitHub Self-Update + Service-First Setup (complete)
- `./update.sh` pulls from `https://github.com/oarko/jellystream` on a selectable channel
  (`main` = stable, `nightly` = latest, saved as `UPDATE_CHANNEL` in `.env`): `git fetch` then
  `git merge --ff-only` (never force-resets — a diverged branch aborts with instructions instead
  of discarding anything), reinstalls `requirements.txt` only if it actually changed between the
  old and new commit, and restarts `jellystream-api`/`jellystream-web` if those units exist
- Refuses to run on a dirty working tree (`git status --porcelain`) rather than auto-stashing —
  a silent stash could bury someone's in-progress local edits
- **Deliberately a script, not a web endpoint**: the service account's own code tree is read-only
  by design (see "Permissions model" in `deploy/README.md`), so the running app can't pull its own
  updates without weakening that hardening. `app/api/system.py` only *checks* — `GET
  /api/system/version` (local git state) and `GET /api/system/update-check` (latest commit on the
  selected branch, via GitHub's public REST API — no local git fetch, so no write access needed) —
  and the PHP "Updates" page (`pages/system.php`) surfaces that plus a channel picker, but applying
  an update always means running `./update.sh` yourself
- `PUT /api/system/update-channel` persists the choice to `.env` via a targeted single-line
  edit (same approach as `setup.sh`'s `_env_set` — never a full-file rewrite) and updates an
  in-memory override so it's reflected immediately without a restart
- `setup.sh` now offers to install, enable, and start both systemd services itself (default Y),
  rendering `deploy/systemd/*.service` for the actual install path and run-as user instead of the
  hardcoded `/home/oarko/jellystream` template values, then health-checks `/health` a few times
  to confirm it actually came up. Declining falls back to the previous command-line flow
  (`./start.sh` / `./start-php.sh` / `./start-lighttpd.sh`), which still works unchanged

### ✅ Phase 2.7 — Channel Logo + Bug Size Cap / Opacity (complete)
- `Channel` gains `logo_image_path`, `logo_use_bug_image`, `bug_max_height_percent`,
  `bug_opacity_percent` columns (safe `ALTER TABLE` migrations)
- **Channel logo** (shown in the Jellyfin/IPTV guide — M3U `tvg-logo`, XMLTV `<icon>` — not on
  the video): a dedicated upload via `POST`/`GET`/`DELETE /api/channels/{id}/logo-image`
  (same validation as bug-image), **or** `logo_use_bug_image=true` to reuse the on-screen
  graphic image as the logo too, one upload serving both purposes. The GET endpoint resolves
  the effective path server-side (bug image if the flag is set, else the dedicated upload) so
  `_m3u_line()`/`_xmltv_channel()` in `livetv.py` can always point at the same URL regardless
  of which source is actually in effect. Toggling the flag off never deletes the dedicated
  upload — it's just not served while the flag is on, and reappears when it's turned off
- `app/api/livetv.py` `_channel_logo_url()`: emits the URL only if an effective path is set
  (mirrors the existing thumbnail pattern — the serving endpoint 404s if the file's since gone
  missing, rather than this helper checking disk itself)
- **Bug height cap** (`bug_max_height_percent`, default 30): constrains the on-screen graphic's
  height independently of `bug_scale_percent`'s width — whichever bound is more restrictive
  wins, aspect ratio always preserved. Implemented as
  `scale2ref=w=min(iw*{scale_pct}\,ih*{max_h_pct}*mdar):h=ow/mdar` — **the variable semantics
  here are the opposite of what the `scale` filter's own docs describe**: empirically verified
  (four independent real-ffmpeg tests, varying only one dimension at a time) that within this
  expression `iw`/`ih` are the *reference* stream's (the video's) width/height, `main_w`/`main_h`
  are the bug image's *own* original width/height, and `mdar` is the bug's own aspect ratio.
  Confirmed pixel-exact end to end: a 200×600 portrait image at `scale_pct=50`,
  `max_h_pct=20` against a 1280×720 video correctly capped to 48×144 (not the uncapped
  640×1920) with the background visible immediately past the capped edge
- **Bug opacity** (`bug_opacity_percent`, default 100 = fully opaque): below 100, inserts
  `[wm]format=rgba,colorchannelmixer=aa={opacity}[wmt]` between the scale2ref and the overlay —
  `format=rgba` guarantees an alpha channel exists even for an opaque source, then
  `colorchannelmixer` multiplies whatever alpha is already there, so a PNG with its own partial
  transparency gets proportionally *more* transparent rather than having its alpha overwritten.
  Verified via raw pixel extraction: 60% opacity red over a blue background produced
  (152,0,99) against a (153,0,102) exact-blend prediction (the ~1-unit difference is normal
  libx264 lossy-encode rounding, not a logic error). At `opacity=100` the `colorchannelmixer`
  stage is skipped entirely — command is byte-for-byte identical to the pre-Phase-2.7 output,
  confirmed by diffing the generated argv
- PHP: new "Channel Logo" section in `channel_edit.php` (toggle + dedicated upload/preview/
  remove, all wired to the endpoints above) and two new fields in "On-Screen Graphic" (Max
  Height %, Opacity %)

### ✅ Phase 2.8 — Colour Tag Check + Fixed Output Format (complete)
- **Colour tag check** (always on): `_probe_media()` reads the source's `pix_fmt`/`color_space`;
  YUV pixels tagged `gbr` are contradictory (seen on South Park files) and play back green in
  clients that honour the tag. `_color_tag_filter()` relabels them with `setparams` (bt709 for
  HD, smpte170m for SD) and the file path is logged as a WARNING. Correct tags are left alone
- **Fixed output format** (was optional here, permanent since Phase 3.0): converts every entry to
  one canvas (16:9, or 4:3 since Phase 3.1) and constant `output_fps`. Letterboxes, never stretches (`dar` handles
  anamorphic sources)
- Unlabelled sources are given a colour matrix before the bt709 conversion — `scale` assumes
  bt601 for unlabelled input, which would shift the colours of HD files
- `_ContinuityFixer` (always on) renumbers MPEG-TS continuity counters in `_broadcast()`, since
  each entry's ffmpeg restarts them at 0, which clients see as packet loss at every boundary

### ✅ Phase 2.9 — Multi-Part Episodes + In-Order Series (complete)
- All rules live in `app/services/episode_order.py`: no I/O, and nothing Jellyfin-specific beyond
  `episode_from_item()` (Emby uses the same field names; Plex needs its own adapter). Checked
  against a real 7,300-episode library — most rules exist because of a file found there
- **Multi-part** (`keep_parts_together`, default on): a "(1)" is joined to the *adjacent* "(2)",
  including season finale → next opener. Titles needn't match ("Improbable Cause (1)" →
  "The Die Is Cast (2)"), and an unnumbered first half counts if the titles do ("My Finale" →
  "My Finale: Part 2"). Same-titled parts that aren't adjacent are deliberately not joined
- **Combined files**: the range comes from the filename first, then `IndexNumberEnd`, which is
  only believed if the runtime fits — Jellyfin reads "S08E01 - x265" as episodes 1-265. Episodes
  inside a combined file are not scheduled separately. A "(1)" running ≥1.6x its "(2)" is treated
  as already containing it (seen on TNG's "The Best of Both Worlds")
- **In order** (`episode_order`): shows stay mixed; when the shuffle lands on an in-order show its
  *next* episode is used. Specials go last; the show wraps after its final episode
- **Position** comes from the last `schedule_entries` row with that `series_key`. A reset deletes
  those rows, so `save_series_progress()` first stores the last *fully aired* episode in
  `channel_series_progress`

### ✅ Phase 3.0 — One Fixed Format per Channel, 5.1, HDR (complete)
- The fixed output format is no longer optional: long-running tests showed playback stops at
  format changes on channels without it and never on channels with it. "Max Resolution" became
  "Channel Resolution" (same `transcode_max_height` column, now an exact size)
- `output_audio`: `-ac 2`/`-ac 6` — ffmpeg downmixes surround, and puts stereo on FL/FR only
- **HDR conversion uses the GPU unless `allow_cpu_hdr` is on**: many CPUs can't convert 4K HDR in real
  time, so it's opt-in (zscale + libx264/libx265). `libplacebo` (Vulkan) scales and converts in
  one pass, in either direction, taking/returning system-memory frames, so padding and the bug
  overlay are unchanged. Its Vulkan device is *derived* from the VAAPI/CUDA one: same GPU as the
  encoder, and a clean failure instead of silently using a software Vulkan driver
- `_filter_by_range()` (schedule_generator): channels with neither `hwaccel` nor `allow_cpu_hdr` leave HDR titles out;
  `hdr_only` keeps only them. If the GPU fails mid-play on an SDR channel, the libx264 tier
  tone-maps with zscale (right colours, probably too slow for 4K)
- **HDR channels** (`output_range="hdr"`): HEVC Main10 PQ for everything. Software tier only with `allow_cpu_hdr`. The bug
  image is mapped to PQ (`_pq_from_sdr`), otherwise white would show at peak HDR brightness
- Needs `mesa-vulkan-drivers` (Intel/AMD) and render-node access for the service user. In an LXC
  container the device's gid must match the container's `render` group
- `_MAX_FAILED_ENTRIES`: 5 entries in a row with no output stops the channel, instead of racing
  through the schedule. Bitrate cap depends on output (`_video_bitrate`): 8 Mb/s, more for 4K

### ✅ Phase 3.1 — Performance Test, 4:3 Output, CPU HDR (complete)
- `app/services/benchmark.py` + `pages/performance.php`: detects encoders (explaining any GPU the
  service user can't open) and measures how many channels each can stream. Runs the real
  `_build_ffmpeg_cmd()` output without `-re`, first one copy, then several together, since one
  stream rarely fills a machine. Estimate = total speed × 0.8, capped by free memory
- No settings: `_plan()` tests every encoder × preset × decoder for each output and source, and
  `_TooSlow` skips anything harder than what already failed. The page then picks the setup with the most
  channels, and lists the most channels for every encode/decode pairing
- `static/js/capacity.js` (`CapacityPlanner`, no DOM) answers "do these channels fit, and what else would?"
  from the report: each stream costs 1/speed of every GPU it uses, a CPU share, and memory
- Pauses while someone is watching, and repeats a run that a viewer interrupted. Clips and the last report live in
  `data/benchmark/` (git-ignored, otherwise `update.sh` would see a dirty tree)
- `output_aspect`: `_canvas()` gives square-pixel 4:3 or 16:9; other shapes get bars, never cropped

### ✅ Phase 3.2 — GPU Decoding, Separate Decode/Encode GPUs (complete)
- `decode_hwaccel`/`decode_device` are independent of `hwaccel`/`hwaccel_device`: decoded frames always
  return to system memory. `_download_filters()` shrinks on the decoding GPU first, because the copy is
  the slow part; ffmpeg's automatic download (no `-hwaccel_output_format`) measured ~3x slower
- `-filter_hw_device` must name the encoder's device, otherwise ffmpeg uses the last one opened and the
  encode silently moves to the decoding GPU
- `-noautoscale`: after a mid-file format change ffmpeg inserts a scaler that can't take GPU frames,
  which killed every hardware encode of such files
- GPU decoding usually helps with 4K sources and can be slower for 1080p ones (copying costs more than
  the decoding saved), hence `decode_4k_only` (`_is_4k()`). The performance test shows both, and compares GPU with CPU frames (PSNR) on the
  test clips and random scheduled files
- GPU names come from the driver (via ffmpeg's log), so they also work in containers without `pci.ids`

### ✅ Phase 3.3 — Sub-Channels, Remote Limit, Renumbering (complete)
- `SubChannel`: another version of a channel's stream. No schedule of its own; `_TranscodeSettings(channel,
  sub, limit)` puts its non-NULL settings over the channel's. Hubs are keyed `(channel_id, sub_id)`, so
  versions are separate encodes and can be a few seconds apart
- Streams at `/api/livetv/stream/{channel}/{sub}`. Jellyfin identifies M3U channels by stream URL, so
  renumbering keeps favourites. Guide id `{channel}-sub{sub}`: a plain number could be taken for a channel number
- `max_bitrate_kbps` covers the whole stream. `split_bitrate()`'s overhead was measured with VAAPI
- `follow_remote_limit`: `remote_limit.py` reads the server's and each user's limit (a user's own one wins,
  as in Jellyfin). Bitrate follows at the next entry, but the picture size is fixed while the hub runs.
  `last_limit_kbps` is used while the server can't be reached. The quality set inside a player app can't be read
- `choose_version()` (`GET /api/livetv/versions/{id}`) is the one place that decides which version suits a viewer.
  Media server plugins are optional connectors that call it; everything must work without them

### ✅ Phase 3.4 — Closed Captions (complete)
- `captions.py`: `choose_subtitle()` takes the wanted language or an unlabelled one, never another; skips forced and
  commentary tracks. Reading an embedded track means reading the whole file (minutes for a large movie), so a
  `CaptionTrack` is usable while it's being read, and the next entry's is read ahead at 10x speed
- **Burned in**: text is drawn with `subtitles` after `_output_filters`; its clock is the file's, hence the `setpts` pair. If
  too little has been read yet, the `_Segment` stops early (`play_seconds`) and the same entry continues in another one
  (`continues_at`). Image subtitles use `overlay` with `fps=8`: ffmpeg repeats the image for every frame, which halved the speed
- **HLS**: `HlsSession` is one more viewer of the hub and cuts its MPEG-TS at keyframes, so there's no second encode.
  `_ChannelHub.clocks` says which program time a timestamp is. Caption times *are* the video's timestamps, as
  ffmpeg-based players ignore `X-TIMESTAMP-MAP`. Each caption is listed once, two pieces before it shows: VLC drops
  captions that arrive just in time, and ffmpeg-based players show repeated ones stacked.
  VLC misses captions for the first seconds after tuning in, also with HLS made by ffmpeg
- The master playlist needs full addresses: for external players Jellyfin passes its text on from its own address. The HLS
  address works with every `captions` setting, as media servers remember it
- Jellyfin's own player can't show HLS captions (tested by the project owner, December 2026): use burned in for it.
  Jellyfin leaves subtitles out of a live channel's track list, so apps that go by that list (Moonfin 3.2) can't offer them.
  `CLOSED-CAPTIONS=NONE` keeps Android's Media3 from offering an empty "CC1" track instead
- `_probe_media()` uses the length of the video and audio: a file with subtitles that run on is "longer", which left a hole
  in the timestamps at the end of the entry
- No CEA-608/708 or DVB captions (decided): ffmpeg can't make them from text

### 🚧 Planned (Phase 3+)
- Optional Jellyfin plugin: reads the app's bitrate limit and capabilities at playback start and plays
  the version chosen by `choose_version()`. Emby could get its own; Plex needs numbered sub-channels
- Web interface redesign
- Channel dashboard with "now playing" and "up next"
- Episode/movie deselection per channel
- Filler content: commercials, bumpers, static image, next-show-immediate
- Holiday schedules by date
- Multi-stream dashboard
- User authentication

## Known Issues / Design Decisions

### Route Ordering
FastAPI matches routes in registration order. Always register literal routes BEFORE
parameterised routes. Critical cases:
- `livetv.py`: `/m3u/all`, `/xmltv/all`, `/thumbnail/{id}` BEFORE `/{channel_id}` variants
- `collections.py`: `/thumbnail/{item_id}` BEFORE `/{collection_id}`

### XMLTV Title Format
TV episodes: `<title>` carries the **series name**, `<sub-title>` carries the episode title.
Movies: `<title>` only. This matches the XMLTV spec and Jellyfin's guide display.

### getClientApiBaseUrl() vs getApiBaseUrl()
PHP server-side calls use `getApiBaseUrl()` (localhost). Browser JS must use
`getClientApiBaseUrl()` which extracts the host from `$_SERVER['HTTP_HOST']` so
remote browsers call the server's IP, not their own localhost. Set
`JELLYSTREAM_API_HOST` env var to override both (for reverse-proxy setups).

### Jellyfin Library Views — Key Name
`GET /Users/{id}/Views` returns items with key `Id` (not `ItemId`).
PHP must use `$lib['Id']` when reading library ID from the API response.

### PHP Frontend Server Binding
Both `start-php.sh` and `start-lighttpd.sh` must bind to `0.0.0.0` (not `localhost`)
to be accessible from other machines on the network.
- `start-php.sh`: `PHP_HOST="0.0.0.0"` → `php -S 0.0.0.0:8080`
- `start-lighttpd.sh`: `server.bind = "0.0.0.0"` in generated config

### Collections-in-Collections
`item_type="Collection"` items store the referenced collection's integer ID as a
string in `media_item_id`, and `library_id=""`. The `verify_collection` service
returns `status="no_path"` for these (no file to check) — this is expected.

### renderCart() DOM Safety
`renderCart()` always resets `container.innerHTML = ''` first, then repopulates.
It never relies on `getElementById` for elements that were children of the container
(they get destroyed by the innerHTML reset). The empty-state message is recreated
inline (`container.innerHTML = '<div class="cart-empty">...'`) rather than toggled.

### ffmpeg Stream Proxy
Built by `_build_ffmpeg_cmd` (software path shown; VAAPI/QSV/NVENC swap the codec and add
`hwupload`, decode stays in software):
```
ffmpeg -ss {offset} -re -probesize 262144 -analyzeduration 1000000 -fflags nobuffer
       -i {source} -map 0:v:0 -map 0:a:0
       -vf {_output_filters: fps, scale, pad, format, bt709 tags} -c:v libx264 -preset {preset} -tune zerolatency
       -crf 20 -force_key_frames expr:gte(t,n_forced*2) -maxrate 8000k -bufsize 4000k
       -c:a aac -b:a 192k -ac 2 -ar 48000        # 384k / -ac 6 for 5.1
       [-output_ts_offset {seconds}] -f mpegts -loglevel warning pipe:1
```
`-re` is essential: without it ffmpeg encodes as fast as the hardware allows and only
TCP backpressure slows it, so a client that buffers ahead lets a whole movie finish in
minutes and the schedule "jumps ahead". Transcode settings (max_height/preset/hwaccel)
are per-channel columns on `Channel`.

### HTTP Header Encoding
Starlette encodes response headers as latin-1. Titles with non-ASCII characters
must be ASCII-encoded before use in `X-Entry-Title` header:
```python
entry.title.encode("ascii", errors="replace").decode("ascii")
```

### Schedule Generation Items Endpoint
Uses `/Items` (admin endpoint) instead of `/Users/{id}/Items` so that the `Path`
field is returned regardless of the configured user's permission level.

### Jellyfin EPG Refresh
The "Refresh Guide Data" button processes cached data.
To force a re-download: Dashboard → Scheduled Tasks → **Refresh Guide** → Run.
XMLTV responses include `Cache-Control: no-cache` headers.

### Schedule Reset vs Append
`generate-schedule?reset=true` deletes all existing entries before generating.
Without `reset`, new entries are appended from `schedule_generated_through`.
The UI "Regenerate Schedule" button always passes `reset=true`.

### Why Updates Are Script-Only, Not a Web Button
`deploy/README.md`'s "Permissions model" deliberately gives the systemd service account
read+execute (`g+rX`) on the whole project tree but write only on `data/`, `logs/`, `.env`, and
`app/web/php/.phpconfig` — the running service can't modify its own code. That's intentional
defense-in-depth: a bug or unauthorized request to a web-exposed "apply update" endpoint
couldn't rewrite the app's own source or trigger a restart. `app/api/system.py` therefore only
reports (local git state, and the latest commit on GitHub via its public REST API — never a
local `git fetch`, which would need write access to `.git`); `./update.sh` is what actually
pulls, run directly by the admin as themselves (not via `sudo` — see below).

### `update.sh` Must Be Run Without `sudo`
It escalates internally, via its own `sudo`, only for the one step that needs root (the final
`systemctl restart`). Running the whole script as `sudo ./update.sh` instead makes every `git`
command inside it run as root against a checkout root doesn't own — which can make
`git status --porcelain` misreport the tree as dirty even though a plain `git pull` as the
owning user succeeds cleanly (observed in production: `sudo ./update.sh` refused with "Local
changes detected" while `git pull` immediately after, unprivileged, fast-forwarded without any
complaint). `update.sh` now refuses to run as root at all (checks `id -u`, overridable via
`JELLYSTREAM_ALLOW_ROOT=1` for anyone with an unusual reason to need it) and — separately — the
dirty-tree refusal now prints `git status --short` output directly in the error, so it's never
ambiguous which file triggered it.

## Development Environment

- **OS**: Kubuntu 25.10 / Debian testing
- **Python**: 3.13
- **User**: oarko
- **Virtual env**: `venv/` (required on Debian/Ubuntu due to PEP 668)
- **Database**: `data/database/jellystream.db` (auto-created)
- **Config**: `.env` (not committed to git)
- **Logs**: `logs/` (auto-created)

## Running the Application

`./setup.sh` now installs, enables, and starts both systemd services by default (prompts to
skip in favor of the command-line flow below — see `deploy/README.md`). Either way:

```bash
# Backend
source venv/bin/activate
python run.py
# API: http://localhost:8000  |  Docs: http://localhost:8000/docs

# Frontend (dev)
./start-php.sh        # PHP built-in server, port 8080, binds 0.0.0.0

# Frontend (production)
./start-lighttpd.sh   # Lighttpd + FastCGI, port 8080, binds 0.0.0.0

# Web UI: http://<server-ip>:8080
# M3U:    http://<server-ip>:8000/api/livetv/m3u/all
# XMLTV:  http://<server-ip>:8000/api/livetv/xmltv/all

# Update from GitHub (main = stable, nightly = latest)
./update.sh            # uses UPDATE_CHANNEL from .env (default: main)
./update.sh nightly    # switch channel and update in one step
```

## References

- [Jellyfin API Documentation](https://api.jellyfin.org/)
- [Jellyfin Live TV Documentation](https://jellyfin.org/docs/general/server/live-tv/)
- [M3U Playlist Format](https://en.wikipedia.org/wiki/M3U)
- [XMLTV EPG Format](http://wiki.xmltv.org/index.php/XMLTVFormat)
- [FastAPI Documentation](https://fastapi.tiangolo.com/)
- [APScheduler Documentation](https://apscheduler.readthedocs.io/)
- [ffmpeg Documentation](https://ffmpeg.org/documentation.html)
- [SQLAlchemy Documentation](https://docs.sqlalchemy.org/)

---

*Last Updated: 2026-10-07*
*Version: 0.9.0*
*Status: Phase 1 + Collections (1.5) + Collections-as-Channel-Source (2.0) + On-Screen Graphic (2.5) + Self-Update/Service-First Setup (2.6) + Channel Logo/Bug Size+Opacity (2.7) complete*

### Jellyfin BoxSets in Collections
Jellyfin can return a whole boxset in place of its movies in library listings (its "group movies
into collections" setting), so a boxset appears as ONE card. The editor stores it as
`item_type="BoxSet"` (media_item_id = the boxset's Jellyfin id, no duration/file_path) and the
card has a "▶ Movies" button to drill in and pick single movies. A boxset has no runtime or file,
so it can't be scheduled itself: `_expand_boxset()` replaces it with the movies inside
(`/Items?ParentId=<id>&CollapseBoxSetItems=false`). Older rows saved a boxset as `"Movie"`; those
are recognised at schedule time (no runtime + Jellyfin reports Type=BoxSet) and expanded too.
Existing schedules need "Regenerate Schedule" to pick the expanded movies up.
