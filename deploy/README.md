# Running JellyStream as a systemd service

Two services, mirroring the two dev scripts:

| Script              | systemd unit               | Does |
|----------------------|-----------------------------|------|
| `start.sh`           | `jellystream-api.service`  | FastAPI backend (`run.py` via the venv) |
| `start-lighttpd.sh`  | `jellystream-web.service`  | PHP frontend (Lighttpd + FastCGI) |

**As of this version, `./setup.sh` installs both of these automatically** —
it's now the default/recommended path, offered right after permissions are
configured, with a prompt to decline if you'd rather run JellyStream
directly from the command line instead (`./start.sh` / `./start-php.sh` /
`./start-lighttpd.sh`). It renders the `.service` files for *this* install
(actual project path, actual run-as user) rather than the raw templates
below, so the manual steps in this doc are for anyone installing by hand,
re-installing after moving the project, or customizing further.

The checked-in templates in `deploy/systemd/` assume the project lives at
`/home/oarko/jellystream` and run as a dedicated **`jellystream` system
user** (no login, no home directory) — `./setup.sh` creates this user
automatically (see below). **Edit `WorkingDirectory=`, `ExecStart=`,
`User=` and `Group=` in both `.service` files first if installing by hand
and the project path differs on this machine, or if you chose not to
create the dedicated user.**

## Prerequisites

- `./setup.sh` has already been run at least once. As of this version, it:
  - creates `venv/`, installs Python deps
  - interactively asks for the handful of `.env` settings every install
    needs (Jellyfin URL/API key, JellyStream's public URL, etc.), with
    examples — no more hand-editing `.env` or relying on the web setup
    wizard for first-time config
  - creates the `jellystream` system user these services run as, and adds
    it to the `render`/`video` groups (whichever exist on this machine) so
    GPU-accelerated transcoding (the channel Hardware Acceleration setting)
    works out of the box
  - sets permissions so `jellystream` can read the whole project tree and
    write `data/` + `logs/` — see "Permissions model" below
  - also adds *you* (whoever ran the script) to the `jellystream` group, so
    you can read logs/the database without `sudo`. **Log out and back in
    (or run `newgrp jellystream`) for that to take effect.**
- For the web service: `lighttpd`, `php-cgi`, `php-sqlite3`, `php-curl`,
  `php-json` are installed (`setup.sh` offers to do this).
- `DEBUG=False` in `.env` — with `DEBUG=True`, `run.py` starts uvicorn with
  auto-reload, which manages its own subprocess and complicates how cleanly
  systemd can stop/restart it. Fine for dev, not for a service.
- If your media library lives outside this project directory (the usual
  case), make sure `jellystream` can actually read it — `setup.sh` can't
  automate this part since it doesn't know your media layout. Add the user
  to whatever group owns those files, or adjust the mount's permissions.
- Re-ran `setup.sh` on a machine where `jellystream` already existed, or
  changed which groups exist (e.g. installed GPU drivers afterward)? It's
  idempotent — safe to run again; it'll pick up the new group and skip
  recreating the user.

## Permissions model

`setup.sh` group-owns the whole project tree by `jellystream` with
**read+execute only** (`chgrp -R` + `chmod -R g+rX`) — it does not change
who *owns* anything, so the account that ran setup keeps full control.
Only `data/` and `logs/` get group **write** too, since those are the only
things the running services actually need to write. Two narrow exceptions:
`.env` and `app/web/php/.phpconfig` also get group write, so the web
frontend's own setup wizard (`setup.php`) — which runs as this same service
user, under lighttpd/PHP-CGI — can still save changes there. Everything
else in the tree (code, the venv) stays read-only for the service user.

## Install

```bash
sudo cp deploy/systemd/jellystream-api.service /etc/systemd/system/
sudo cp deploy/systemd/jellystream-web.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now jellystream-api.service
sudo systemctl enable --now jellystream-web.service
```

Check status and logs:

```bash
systemctl status jellystream-api.service jellystream-web.service
journalctl -u jellystream-api -f      # live-tail the API
journalctl -u jellystream-web -f      # live-tail the frontend
```

The API's own detailed log still lands in `./logs/jellystream_*.log` as
before (see the Logging section below) — the journal is just a convenient
second place to watch it live, and only holds what got sent to stdout.

## Log management

**API backend** — already had this before today: `.env`'s
`LOG_FILE_MAX_BYTES` / `LOG_FILE_BACKUP_COUNT` / `LOG_RETENTION_DAYS` control
size-based rotation and how long rotated files are kept. New: set
`LOG_TO_CONSOLE=False` in `.env` to stop also duplicating every line to
stdout/the journal, if you don't want two copies.

**PHP frontend** — Lighttpd has no built-in size rotation for
`logs/lighttpd-access.log` / `logs/lighttpd-error.log`, so this ships a
`logrotate` rule instead, which is the standard Linux tool for exactly this
(already installed on virtually every Debian/Ubuntu system):

```bash
sudo cp deploy/logrotate/jellystream-web /etc/logrotate.d/jellystream-web
sudo logrotate -d /etc/logrotate.d/jellystream-web   # dry run — shows what it would do
```

It rotates at 10MB or weekly (whichever comes first), keeps 8 rotated
files, and compresses old ones. Edit the paths inside that file first if
JellyStream isn't at `/home/oarko/jellystream` here.

## Stopping / restarting

```bash
sudo systemctl restart jellystream-api.service
sudo systemctl restart jellystream-web.service
sudo systemctl stop jellystream-api.service jellystream-web.service
```

`start-lighttpd.sh` was tweaked to `exec` into `lighttpd` at the end instead
of running it as a child process, so `systemctl stop`/`restart` reliably
stops the actual lighttpd process rather than only the wrapper script.

## Updating

`./update.sh` pulls the latest code from GitHub (`main` = stable, `nightly`
= latest/may be unstable — see `UPDATE_CHANNEL` in `.env`), reinstalls
Python dependencies if `requirements.txt` changed, and restarts these two
services:

```bash
./update.sh              # use the channel saved in .env (default: main)
./update.sh nightly       # switch to (and save) the nightly channel, then update
./update.sh -y            # skip the "restart now?" prompt
```

**Run it as yourself — not with `sudo`.** It's deliberately run by the admin who owns this
checkout, not by the services themselves — their account can only *read* the code tree (see
"Permissions model" above), so a web-triggered self-update isn't possible under this permission
model without weakening it. The script already escalates on its own, via its own `sudo`, for
the one thing that actually needs root (the final `systemctl restart`); running the whole
script with `sudo ./update.sh` instead makes every `git` command run as root against a checkout
`root` doesn't own, which can make `git status` misreport the tree as dirty even when it isn't —
`update.sh` detects this and refuses with a clear message telling you to re-run without sudo.
The web UI's **Updates** page (`pages/system.php`) only *checks* GitHub for the latest commit on
your selected channel (read-only, via GitHub's public API — no local git operation) and shows
the result; actually applying an update is always this script.

`update.sh` refuses to run if files that belong to JellyStream were changed locally (extra
files of your own don't matter), and
only ever fast-forwards (`git merge --ff-only`) — if your local branch has
diverged from `origin/<channel>` (shouldn't happen on a clean deployment),
it stops and tells you how to inspect the difference rather than guessing.
