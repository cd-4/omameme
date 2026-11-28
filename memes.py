#!/usr/bin/env python3
"""Index backend for Omameme, the cd-4.omameme Omarchy shell plugin.

Keeps a SQLite index of meme files (content hash, path, tags), renames, moves,
and trashes them with undo, imports them from the clipboard or a link, and
repairs paths of files moved behind the plugin's back by walking the base
directory and matching content hashes.

Every command prints one JSON document on stdout. Standard library only.
"""

import argparse
import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.parse

APP = "omameme"

IMAGE_EXTS = {
    "png", "jpg", "jpeg", "jpe", "jfif", "gif", "webp", "bmp", "tif", "tiff",
    "svg", "avif", "heic", "heif", "jxl",
}
VIDEO_EXTS = {
    "mp4", "m4v", "mov", "webm", "mkv", "avi", "wmv", "flv", "mpg", "mpeg",
    "ogv", "3gp", "gifv",
}
# Shown through AnimatedImage rather than Image.
ANIMATED_EXTS = {"gif", "webp"}
# Images Qt has no decoder for here; the UI shows a converted PNG instead.
PROXY_EXTS = {"avif", "heic", "heif", "jxl"}

DEFAULT_CONFIG = {
    "base_dir": "~/Memes",
    "repair_enabled": True,
    "repair_interval_hours": 6,
    "confirm_delete": True,
    "popout_corner": "top-right",
}
CORNERS = ("top-right", "top-left", "bottom-right", "bottom-left")
MIN_INTERVAL_HOURS = 1
MAX_INTERVAL_HOURS = 168

MAX_NAME_BYTES = 255
MAX_TAG_LEN = 48
MAX_LIST = 20000
THUMB_SIZE = 384
PROXY_SIZE = 2048
THUMB_TIMEOUT = 20
# Thumbnails made per scan, so one scan of a large new folder stays short.
THUMB_BUDGET = 200
# Undo steps kept.
HISTORY_LIMIT = 200
# Largest file taken from the clipboard or a link.
MAX_IMPORT_BYTES = 200 * 1024 * 1024
DOWNLOAD_TIMEOUT = 20
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) Omameme/1.1"
# Extensions that name the same container, so a link's own extension is kept.
EXT_GROUPS = (
    {"jpg", "jpeg", "jpe", "jfif"}, {"tif", "tiff"}, {"heic", "heif"},
    {"mp4", "m4v", "mov", "3gp", "gifv"}, {"webm", "mkv"}, {"mpg", "mpeg"},
)
# A row that is on disk where the index says, and not in the Trash.
LIVE = "missing = 0 AND trashed_from IS NULL"

SCHEMA = """
CREATE TABLE IF NOT EXISTS memes (
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,
  hash TEXT NOT NULL,
  kind TEXT NOT NULL,
  size INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL,
  missing INTEGER NOT NULL DEFAULT 0,
  added_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  uses INTEGER NOT NULL DEFAULT 0,
  last_used INTEGER NOT NULL DEFAULT 0,
  trashed_from TEXT,
  trash_info TEXT
);
CREATE INDEX IF NOT EXISTS memes_hash ON memes(hash);
CREATE TABLE IF NOT EXISTS tags (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  last_used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meme_tags (
  meme_id INTEGER NOT NULL REFERENCES memes(id) ON DELETE CASCADE,
  tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
  PRIMARY KEY (meme_id, tag_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS history (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,
  meme_id INTEGER NOT NULL,
  before TEXT NOT NULL,
  after TEXT NOT NULL,
  undone INTEGER NOT NULL DEFAULT 0,
  at INTEGER NOT NULL
);
"""

# Columns added since 1.0, for an index created by it.
ADDED_COLUMNS = (
    ("uses", "INTEGER NOT NULL DEFAULT 0"),
    ("last_used", "INTEGER NOT NULL DEFAULT 0"),
    ("trashed_from", "TEXT"),
    ("trash_info", "TEXT"),
)


class Failure(Exception):
    """An expected failure, reported to the caller as {"ok": false}."""


# --- locations ---------------------------------------------------------------

def xdg_root(var, fallback):
    value = os.environ.get(var, "")
    return value if os.path.isabs(value) else os.path.join(os.path.expanduser("~"), fallback)


def xdg(var, fallback):
    return os.path.join(xdg_root(var, fallback), APP)


def trash_root():
    """The desktop's own Trash, so a deleted meme shows up in the file manager."""
    return os.path.join(xdg_root("XDG_DATA_HOME", ".local/share"), "Trash")


def config_path():
    return os.path.join(xdg("XDG_CONFIG_HOME", ".config"), "config.json")


def db_path():
    return os.path.join(xdg("XDG_DATA_HOME", ".local/share"), "memes.db")


def thumb_dir():
    return os.path.join(xdg("XDG_CACHE_HOME", ".cache"), "thumbs")


def lock_path():
    return os.path.join(xdg("XDG_DATA_HOME", ".local/share"), "scan.lock")


# --- config ------------------------------------------------------------------

def clamp_interval(value):
    try:
        hours = int(value)
    except (TypeError, ValueError):
        raise Failure("The interval must be a whole number of hours")
    return max(MIN_INTERVAL_HOURS, min(MAX_INTERVAL_HOURS, hours))


def load_config():
    config = dict(DEFAULT_CONFIG)
    try:
        with open(config_path(), encoding="utf-8") as handle:
            saved = json.load(handle)
    except (OSError, ValueError):
        saved = {}
    if isinstance(saved, dict):
        if isinstance(saved.get("base_dir"), str) and saved["base_dir"].strip():
            config["base_dir"] = saved["base_dir"].strip()
        for key in ("repair_enabled", "confirm_delete"):
            if isinstance(saved.get(key), bool):
                config[key] = saved[key]
        if saved.get("popout_corner") in CORNERS:
            config["popout_corner"] = saved["popout_corner"]
        try:
            config["repair_interval_hours"] = clamp_interval(saved.get("repair_interval_hours", 6))
        except Failure:
            pass
    return config


def save_config(config):
    path = config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(config, handle, indent=2)
        handle.write("\n")
    os.replace(temp, path)


def resolve_dir(text):
    path = os.path.expanduser(str(text).strip())
    if not os.path.isabs(path):
        raise Failure("Use an absolute path, or one starting with ~")
    return os.path.normpath(path)


def base_dir(config, create=True):
    path = resolve_dir(config["base_dir"])
    if create:
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as error:
            raise Failure("Cannot create %s: %s" % (path, error.strerror))
    return path


def inside(path, base):
    return path == base or path.startswith(base.rstrip("/") + "/")


def public_config(config):
    out = dict(config)
    out["base_dir_resolved"] = base_dir(config, create=False)
    return out


# --- database ----------------------------------------------------------------

def connect():
    path = db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    have = {row["name"] for row in db.execute("PRAGMA table_info(memes)")}
    for name, ddl in ADDED_COLUMNS:
        if name not in have:
            db.execute("ALTER TABLE memes ADD COLUMN %s %s" % (name, ddl))
    return db


def meta_get(db, key, fallback=""):
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else fallback


def meta_set(db, key, value):
    db.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


# --- files -------------------------------------------------------------------

def extension(name):
    dot = name.rfind(".")
    return name[dot + 1:].lower() if dot > 0 else ""


def kind_of(name):
    ext = extension(name)
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    return ""


def file_hash(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def encodable(text):
    """False for a name that is not valid UTF-8, which neither SQLite nor JSON
    can carry; such files are left alone."""
    try:
        text.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def walk_media(base):
    """Every media file under base as {path: stat}. Hidden entries and
    symlinked directories are skipped, so a link cannot lead the walk out."""
    found = {}
    for root, dirs, files in os.walk(base, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in files:
            if name.startswith(".") or not kind_of(name):
                continue
            path = os.path.join(root, name)
            if not encodable(path):
                continue
            try:
                info = os.stat(path)
            except OSError:
                continue
            if os.path.isfile(path):
                found[path] = info
    return found


def thumb_path(digest):
    return os.path.join(thumb_dir(), digest + ".jpg")


def proxy_path(digest):
    return os.path.join(thumb_dir(), digest + ".png")


def run_quiet(argv):
    try:
        done = subprocess.run(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=THUMB_TIMEOUT, check=False,
        )
        return done.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def make_preview(path, digest, kind):
    """A still for a video, or a PNG stand-in for an image Qt cannot decode."""
    os.makedirs(thumb_dir(), exist_ok=True)
    if kind == "video":
        target = thumb_path(digest)
        if os.path.exists(target):
            return True
        temp = target + ".tmp.jpg"
        ok = False
        if shutil.which("ffmpegthumbnailer"):
            ok = run_quiet(["ffmpegthumbnailer", "-i", path, "-o", temp,
                            "-s", str(THUMB_SIZE), "-q", "7"])
        if not ok and shutil.which("ffmpeg"):
            ok = run_quiet(["ffmpeg", "-y", "-loglevel", "error", "-i", path,
                            "-frames:v", "1", "-vf",
                            "scale=%d:-2" % THUMB_SIZE, temp])
    else:
        target = proxy_path(digest)
        if os.path.exists(target):
            return True
        temp = target + ".tmp.png"
        ok = False
        if shutil.which("magick"):
            ok = run_quiet(["magick", path + "[0]", "-auto-orient", "-resize",
                            "%dx%d>" % (PROXY_SIZE, PROXY_SIZE), temp])
        if not ok and shutil.which("ffmpeg"):
            ok = run_quiet(["ffmpeg", "-y", "-loglevel", "error", "-i", path,
                            "-frames:v", "1", temp])
    if ok and os.path.exists(temp) and os.path.getsize(temp) > 0:
        os.replace(temp, target)
        return True
    try:
        os.remove(temp)
    except OSError:
        pass
    return False


def preview_for(row):
    ext = extension(row["path"])
    if row["kind"] == "video":
        path = thumb_path(row["hash"])
    elif ext in PROXY_EXTS:
        path = proxy_path(row["hash"])
    else:
        return ""
    return path if os.path.exists(path) else ""


# --- scan --------------------------------------------------------------------

def scan(db, config, job=False):
    """Bring the index in line with the disk.

    New files under the base directory are hashed and added. An indexed file
    that is gone is looked for among the unindexed files under the base
    directory by size, then by hash; found, its row follows it to the new
    path and keeps its tags. Not found, the row is kept and marked missing,
    so its tags return if the file ever does.
    """
    base = base_dir(config)
    os.makedirs(os.path.dirname(lock_path()), exist_ok=True)
    lock = open(lock_path(), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return {"ok": True, "busy": True}

    try:
        now = int(time.time())
        disk = walk_media(base)
        rows = db.execute("SELECT * FROM memes WHERE trashed_from IS NULL").fetchall()
        # A trashed meme whose file has left the Trash is gone for good.
        emptied = [row["id"] for row in db.execute("SELECT id, path FROM memes WHERE trashed_from IS NOT NULL")
                   if not os.path.isfile(row["path"])]
        hashes = {}

        def hash_of(path):
            if path not in hashes:
                hashes[path] = file_hash(path)
            return hashes[path]

        updates = []      # (hash, size, mtime_ns, id): content changed in place
        restored = []     # ids found again at their recorded path
        gone = []         # rows whose file is not where the index says
        known = set()

        for row in rows:
            path = row["path"]
            info = disk.get(path)
            if info is None and not inside(path, base):
                # Outside the base directory: checked where it was left, never
                # searched for.
                try:
                    info = os.stat(path) if os.path.isfile(path) else None
                except OSError:
                    info = None
            if info is None:
                gone.append(row)
                continue
            known.add(path)
            if info.st_size != row["size"] or info.st_mtime_ns != row["mtime_ns"]:
                try:
                    updates.append((hash_of(path), info.st_size, info.st_mtime_ns, row["id"]))
                except OSError:
                    gone.append(row)
                    known.discard(path)
                    continue
            if row["missing"]:
                restored.append(row["id"])

        fresh = {path: info for path, info in disk.items() if path not in known}
        by_size = {}
        for path, info in fresh.items():
            by_size.setdefault(info.st_size, []).append(path)

        moved = []        # (new path, mtime_ns, id)
        still_gone = []
        for row in gone:
            match = None
            for candidate in sorted(by_size.get(row["size"], [])):
                if candidate not in fresh:
                    continue
                try:
                    if hash_of(candidate) == row["hash"]:
                        match = candidate
                        break
                except OSError:
                    continue
            if match:
                moved.append((match, fresh[match].st_mtime_ns, row["id"]))
                del fresh[match]
            else:
                still_gone.append(row["id"])

        added = []
        for path in sorted(fresh):
            info = fresh[path]
            try:
                added.append((path, hash_of(path), kind_of(path), info.st_size, info.st_mtime_ns))
            except OSError:
                continue

        newly_missing = 0
        with db:
            for meme_id in emptied:
                db.execute("DELETE FROM history WHERE meme_id = ?", (meme_id,))
                db.execute("DELETE FROM memes WHERE id = ?", (meme_id,))
            for digest, size, mtime_ns, meme_id in updates:
                db.execute(
                    "UPDATE memes SET hash = ?, size = ?, mtime_ns = ?, updated_at = ? WHERE id = ?",
                    (digest, size, mtime_ns, now, meme_id))
            for meme_id in restored:
                db.execute("UPDATE memes SET missing = 0, updated_at = ? WHERE id = ?", (now, meme_id))
            for path, mtime_ns, meme_id in moved:
                db.execute(
                    "UPDATE memes SET path = ?, mtime_ns = ?, missing = 0, updated_at = ? WHERE id = ?",
                    (path, mtime_ns, now, meme_id))
            for meme_id in still_gone:
                cursor = db.execute(
                    "UPDATE memes SET missing = 1, updated_at = ? WHERE id = ? AND missing = 0",
                    (now, meme_id))
                newly_missing += cursor.rowcount
            for path, digest, kind, size, mtime_ns in added:
                db.execute(
                    "INSERT INTO memes (path, hash, kind, size, mtime_ns, added_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (path, digest, kind, size, mtime_ns, now, now))
            meta_set(db, "last_scan", now)
            if job:
                meta_set(db, "last_job_run", now)

        previews = make_previews(db)
        prune_previews(db)
        missing = db.execute(
            "SELECT COUNT(*) FROM memes WHERE missing = 1 AND trashed_from IS NULL").fetchone()[0]
        total = db.execute("SELECT COUNT(*) FROM memes WHERE " + LIVE).fetchone()[0]
        return {
            "ok": True, "busy": False,
            "added": len(added), "moved": len(moved), "updated": len(updates),
            "restored": len(restored), "newly_missing": newly_missing,
            "missing": missing, "total": total, "previews": previews,
            "changed": bool(added or moved or updates or restored or newly_missing or previews),
        }
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def make_previews(db):
    made = 0
    rows = db.execute("SELECT path, hash, kind FROM memes WHERE " + LIVE).fetchall()
    for row in rows:
        if made >= THUMB_BUDGET:
            break
        needs = row["kind"] == "video" or extension(row["path"]) in PROXY_EXTS
        if not needs or preview_for(row):
            continue
        if make_preview(row["path"], row["hash"], row["kind"]):
            made += 1
    return made


def prune_previews(db):
    try:
        names = os.listdir(thumb_dir())
    except OSError:
        return
    live = {row["hash"] for row in db.execute("SELECT hash FROM memes")}
    for name in names:
        if name.split(".")[0] not in live:
            try:
                os.remove(os.path.join(thumb_dir(), name))
            except OSError:
                pass


# --- listing -----------------------------------------------------------------

def tags_by_meme(db):
    out = {}
    query = ("SELECT mt.meme_id AS meme_id, t.name AS name FROM meme_tags mt "
             "JOIN tags t ON t.id = mt.tag_id ORDER BY t.name")
    for row in db.execute(query):
        out.setdefault(row["meme_id"], []).append(row["name"])
    return out


def copies_by_hash(db):
    """How many live memes share each content hash, for those that do."""
    query = "SELECT hash, COUNT(*) AS n FROM memes WHERE " + LIVE + " GROUP BY hash HAVING n > 1"
    return {row["hash"]: row["n"] for row in db.execute(query)}


def meme_json(row, tags, base, copies=1):
    path = row["path"]
    folder = os.path.dirname(path)
    in_base = inside(path, base)
    if in_base:
        shown = os.path.relpath(folder, base)
        shown = "" if shown == "." else shown
    else:
        shown = folder
    return {
        "id": row["id"],
        "path": path,
        "name": os.path.basename(path),
        "dir": shown,
        "in_base": in_base,
        "kind": row["kind"],
        "animated": extension(path) in ANIMATED_EXTS,
        "size": row["size"],
        "hash": row["hash"],
        "tags": tags,
        "preview": preview_for(row),
        "uses": row["uses"],
        "last_used": row["last_used"],
        "copies": copies,
    }


def all_tags(db):
    query = ("SELECT t.name AS name, COUNT(m.id) AS uses, t.last_used AS last_used "
             "FROM tags t LEFT JOIN meme_tags mt ON mt.tag_id = t.id "
             "LEFT JOIN memes m ON m.id = mt.meme_id AND m.missing = 0 AND m.trashed_from IS NULL "
             "GROUP BY t.id ORDER BY uses DESC, t.last_used DESC, t.name")
    return [{"name": row["name"], "count": row["uses"]} for row in db.execute(query)]


def listing(db, config):
    base = base_dir(config)
    tags = tags_by_meme(db)
    copies = copies_by_hash(db)
    rows = db.execute("SELECT * FROM memes WHERE " + LIVE).fetchall()
    memes = [meme_json(row, tags.get(row["id"], []), base, copies.get(row["hash"], 1)) for row in rows]
    # Loose files in the base directory first: those are the ones left to sort.
    memes.sort(key=lambda m: (not m["in_base"], m["dir"].lower(), m["name"].lower()))
    missing = db.execute(
        "SELECT COUNT(*) FROM memes WHERE missing = 1 AND trashed_from IS NULL").fetchone()[0]
    return {
        "ok": True,
        "base_dir": base,
        "memes": memes[:MAX_LIST],
        "tags": all_tags(db),
        "missing": missing,
        "duplicates": sum(copies.values()),
        "can_undo": db.execute("SELECT COUNT(*) FROM history WHERE undone = 0").fetchone()[0] > 0,
        "can_redo": db.execute("SELECT COUNT(*) FROM history WHERE undone = 1").fetchone()[0] > 0,
        "config": public_config(config),
    }


def one(db, config, meme_id):
    row = db.execute("SELECT * FROM memes WHERE id = ?", (meme_id,)).fetchone()
    if not row:
        raise Failure("That meme is no longer in the index")
    return row


def live(db, config, meme_id):
    row = one(db, config, meme_id)
    if row["trashed_from"]:
        raise Failure("That meme is in the Trash")
    return row


def one_json(db, config, meme_id):
    row = one(db, config, meme_id)
    if row["trashed_from"]:
        return None
    tags = tags_by_meme(db).get(row["id"], [])
    copies = db.execute("SELECT COUNT(*) FROM memes WHERE hash = ? AND " + LIVE, (row["hash"],)).fetchone()[0]
    return meme_json(row, tags, base_dir(config), max(1, copies))


# --- changes -----------------------------------------------------------------

def check_name(name, what):
    if not name or name in (".", ".."):
        raise Failure("%s cannot be empty" % what)
    if "/" in name or "\0" in name:
        raise Failure("%s cannot contain a slash" % what)
    if any(ord(ch) < 32 for ch in name):
        raise Failure("%s cannot contain control characters" % what)
    if len(name.encode("utf-8", "surrogateescape")) > MAX_NAME_BYTES:
        raise Failure("%s is too long" % what)


def rename(db, config, meme_id, text):
    row = live(db, config, meme_id)
    old = row["path"]
    if not os.path.isfile(old):
        raise Failure("The file is missing; rescan and try again")
    old_name = os.path.basename(old)
    dot = old_name.rfind(".")
    ext = old_name[dot:] if dot > 0 else ""
    stem = str(text).strip()
    # The extension is kept as it is; typing it again is harmless.
    if ext and stem.lower().endswith(ext.lower()):
        stem = stem[:len(stem) - len(ext)].rstrip()
    new_name = stem + ext
    check_name(stem, "The name")
    check_name(new_name, "The name")
    new = os.path.join(os.path.dirname(old), new_name)
    if new != old:
        if os.path.lexists(new):
            raise Failure("%s already exists here" % new_name)
        try:
            os.rename(old, new)
        except OSError as error:
            raise Failure("Cannot rename: %s" % error.strerror)
        with db:
            db.execute("UPDATE memes SET path = ?, updated_at = ? WHERE id = ?",
                       (new, int(time.time()), meme_id))
            record(db, "rename", meme_id, {"path": old}, {"path": new})
    return {"ok": True, "meme": one_json(db, config, meme_id)}


def normalize_tags(text):
    out = []
    for part in str(text).replace("\n", ",").split(","):
        tag = "-".join(part.strip().lstrip("#").lower().split())
        tag = "".join(ch for ch in tag if ord(ch) >= 32 and ch not in "<>&\"'")
        if tag and len(tag) <= MAX_TAG_LEN and tag not in out:
            out.append(tag)
    return out


def add_tags(db, meme_id, names):
    """Put tags on a meme; returns the ones it did not already have."""
    now = int(time.time())
    added = []
    for name in names:
        db.execute(
            "INSERT INTO tags (name, last_used) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET last_used = excluded.last_used",
            (name, now))
        tag_id = db.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()["id"]
        cursor = db.execute("INSERT OR IGNORE INTO meme_tags (meme_id, tag_id) VALUES (?, ?)",
                            (meme_id, tag_id))
        if cursor.rowcount:
            added.append(name)
    return added


def remove_tags(db, meme_id, names):
    """Take tags off a meme; returns the ones it had."""
    removed = []
    for name in names:
        cursor = db.execute(
            "DELETE FROM meme_tags WHERE meme_id = ? AND tag_id = "
            "(SELECT id FROM tags WHERE name = ?)", (meme_id, name))
        if cursor.rowcount:
            removed.append(name)
    return removed


def tag(db, config, meme_id, text):
    live(db, config, meme_id)
    names = normalize_tags(text)
    if not names:
        raise Failure("A tag needs at least one letter (up to %d)" % MAX_TAG_LEN)
    with db:
        added = add_tags(db, meme_id, names)
        if added:
            record(db, "tag", meme_id, {}, {"tags": added})
    return {"ok": True, "meme": one_json(db, config, meme_id), "tags": all_tags(db)}


def untag(db, config, meme_id, text):
    live(db, config, meme_id)
    with db:
        removed = remove_tags(db, meme_id, normalize_tags(text))
        if removed:
            record(db, "untag", meme_id, {"tags": removed}, {})
    return {"ok": True, "meme": one_json(db, config, meme_id), "tags": all_tags(db)}


def move_file(src, dst):
    try:
        os.rename(src, dst)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise Failure("Cannot move the file: %s" % error.strerror)
        try:
            shutil.move(src, dst)
        except (OSError, shutil.Error) as copy_error:
            raise Failure("Cannot move the file: %s" % copy_error)


def move(db, config, meme_id, dest):
    row = live(db, config, meme_id)
    old = row["path"]
    if not os.path.isfile(old):
        raise Failure("The file is missing; rescan and try again")
    target_dir = resolve_dir(dest)
    if not os.path.isdir(target_dir):
        raise Failure("%s is not a folder" % target_dir)
    new = os.path.join(target_dir, os.path.basename(old))
    if new != old:
        if os.path.lexists(new):
            raise Failure("%s already exists in that folder" % os.path.basename(old))
        move_file(old, new)
        info = os.stat(new)
        with db:
            db.execute("UPDATE memes SET path = ?, mtime_ns = ?, updated_at = ? WHERE id = ?",
                       (new, info.st_mtime_ns, int(time.time()), meme_id))
            record(db, "move", meme_id, {"path": old}, {"path": new})
    return {"ok": True, "meme": one_json(db, config, meme_id),
            "outside_base": not inside(new, base_dir(config))}


def list_dirs(config, where):
    base = base_dir(config)
    path = resolve_dir(where) if str(where).strip() else base
    if not os.path.isdir(path):
        path = base
    names = []
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                if entry.name.startswith(".") or not encodable(entry.name):
                    continue
                try:
                    if entry.is_dir():
                        names.append(entry.name)
                except OSError:
                    continue
    except OSError as error:
        raise Failure("Cannot read %s: %s" % (path, error.strerror))
    names.sort(key=str.lower)
    parent = os.path.dirname(path)
    return {
        "ok": True,
        "path": path,
        "parent": "" if parent == path else parent,
        "base_dir": base,
        "in_base": inside(path, base),
        "dirs": [{"name": name, "path": os.path.join(path, name)} for name in names[:2000]],
    }


def make_dir(config, parent, name):
    base_dir(config)
    where = resolve_dir(parent)
    if not os.path.isdir(where):
        raise Failure("%s is not a folder" % where)
    name = str(name).strip()
    check_name(name, "The folder name")
    path = os.path.join(where, name)
    if os.path.lexists(path):
        raise Failure("%s already exists" % name)
    try:
        os.mkdir(path)
    except OSError as error:
        raise Failure("Cannot create the folder: %s" % error.strerror)
    return {"ok": True, "path": path, "name": name}


def set_config(config, key, value):
    if key == "base_dir":
        path = resolve_dir(value)
        if path == "/":
            raise Failure("The whole filesystem cannot be the meme folder")
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as error:
            raise Failure("Cannot create %s: %s" % (path, error.strerror))
        home = os.path.expanduser("~")
        config["base_dir"] = "~" + path[len(home):] if inside(path, home) else path
    elif key in ("repair_enabled", "confirm_delete"):
        text = str(value).strip().lower()
        if text not in ("true", "false", "on", "off", "1", "0", "yes", "no"):
            raise Failure("Use on or off")
        config[key] = text in ("true", "on", "1", "yes")
    elif key == "popout_corner":
        text = str(value).strip().lower()
        if text not in CORNERS:
            raise Failure("Use one of: %s" % ", ".join(CORNERS))
        config["popout_corner"] = text
    elif key == "repair_interval_hours":
        config["repair_interval_hours"] = clamp_interval(value)
    else:
        raise Failure("Unknown setting: %s" % key)
    save_config(config)
    return {"ok": True, "config": public_config(config)}


def job_status(db, config):
    interval = config["repair_interval_hours"] * 3600
    try:
        last = int(meta_get(db, "last_job_run", "0"))
    except ValueError:
        last = 0
    now = int(time.time())
    due_in = 0 if last <= 0 or last > now else max(0, last + interval - now)
    return {
        "ok": True,
        "enabled": config["repair_enabled"],
        "interval_hours": config["repair_interval_hours"],
        "last_run": last,
        "due_in_sec": due_in,
    }


def prune(db):
    with db:
        cursor = db.execute("DELETE FROM memes WHERE missing = 1 AND trashed_from IS NULL")
        db.execute("DELETE FROM history WHERE meme_id NOT IN (SELECT id FROM memes)")
    prune_previews(db)
    return {"ok": True, "removed": cursor.rowcount}


# --- trash -------------------------------------------------------------------

def trash_file(path):
    """Move a file into the desktop Trash (the freedesktop.org layout), so it can
    be restored from the file manager as well as by undo. Returns where the
    file and its .trashinfo record ended up."""
    files = os.path.join(trash_root(), "files")
    info = os.path.join(trash_root(), "info")
    try:
        os.makedirs(files, mode=0o700, exist_ok=True)
        os.makedirs(info, mode=0o700, exist_ok=True)
    except OSError as error:
        raise Failure("Cannot use the Trash: %s" % error.strerror)
    stem, ext = os.path.splitext(os.path.basename(path))
    number = 1
    while True:
        name = stem + ext if number == 1 else "%s.%d%s" % (stem, number, ext)
        info_path = os.path.join(info, name + ".trashinfo")
        target = os.path.join(files, name)
        number += 1
        if os.path.lexists(target):
            continue
        try:
            # Created exclusively: the record is what reserves the name.
            handle = os.open(info_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        except OSError as error:
            raise Failure("Cannot use the Trash: %s" % error.strerror)
        break
    with os.fdopen(handle, "w", encoding="utf-8") as record_file:
        record_file.write("[Trash Info]\nPath=%s\nDeletionDate=%s\n" % (
            urllib.parse.quote(path), time.strftime("%Y-%m-%dT%H:%M:%S")))
    try:
        move_file(path, target)
    except Failure:
        os.remove(info_path)
        raise
    return target, info_path


def trash_meme(db, config, meme_id, merge=True):
    """Trash a meme's file and hide its row. A meme with identical copies hands
    its tags to them first, so nothing said about the picture is lost; what
    each copy gained is returned so undo can take it back."""
    row = live(db, config, meme_id)
    origin = row["path"]
    if not os.path.isfile(origin):
        raise Failure("The file is missing; rescan and try again")
    target, info_path = trash_file(origin)
    merged = {}
    with db:
        if merge:
            mine = tags_by_meme(db).get(meme_id, [])
            twins = db.execute("SELECT id FROM memes WHERE hash = ? AND id != ? AND " + LIVE,
                               (row["hash"], meme_id)).fetchall()
            for twin in twins:
                gained = add_tags(db, twin["id"], mine)
                if gained:
                    merged[str(twin["id"])] = gained
        db.execute(
            "UPDATE memes SET path = ?, trashed_from = ?, trash_info = ?, updated_at = ? WHERE id = ?",
            (target, origin, info_path, int(time.time()), meme_id))
    return {"from": origin, "merged": merged}


def restore_meme(db, config, meme_id, merged=None):
    row = one(db, config, meme_id)
    origin = row["trashed_from"]
    if not origin:
        raise Failure("That meme is not in the Trash")
    if not os.path.isfile(row["path"]):
        raise Failure("It is no longer in the Trash")
    if os.path.lexists(origin):
        raise Failure("Something else is at %s now" % origin)
    try:
        os.makedirs(os.path.dirname(origin), exist_ok=True)
    except OSError as error:
        raise Failure("Cannot restore: %s" % error.strerror)
    move_file(row["path"], origin)
    if row["trash_info"]:
        try:
            os.remove(row["trash_info"])
        except OSError:
            pass
    info = os.stat(origin)
    with db:
        db.execute(
            "UPDATE memes SET path = ?, trashed_from = NULL, trash_info = NULL, missing = 0, "
            "mtime_ns = ?, updated_at = ? WHERE id = ?",
            (origin, info.st_mtime_ns, int(time.time()), meme_id))
        for twin_id, names in (merged or {}).items():
            remove_tags(db, int(twin_id), names)


def trash(db, config, meme_id):
    result = trash_meme(db, config, meme_id)
    with db:
        record(db, "delete", meme_id, {"path": result["from"]}, {"merged": result["merged"]})
    return {"ok": True, "name": os.path.basename(result["from"]),
            "merged": bool(result["merged"]), "tags": all_tags(db)}


# --- undo and redo -----------------------------------------------------------

def record(db, kind, meme_id, before, after):
    """Remember a change so it can be undone. A new change ends the redo line."""
    db.execute("DELETE FROM history WHERE undone = 1")
    db.execute("INSERT INTO history (kind, meme_id, before, after, at) VALUES (?, ?, ?, ?, ?)",
               (kind, meme_id, json.dumps(before), json.dumps(after), int(time.time())))
    db.execute("DELETE FROM history WHERE id NOT IN (SELECT id FROM history ORDER BY id DESC LIMIT ?)",
               (HISTORY_LIMIT,))


def relocate(db, config, meme_id, source, target):
    row = live(db, config, meme_id)
    if row["path"] != source or not os.path.isfile(source):
        raise Failure("%s has been moved since" % os.path.basename(source))
    if os.path.lexists(target):
        raise Failure("Something else is at %s now" % target)
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
    except OSError as error:
        raise Failure(error.strerror)
    move_file(source, target)
    info = os.stat(target)
    with db:
        db.execute("UPDATE memes SET path = ?, mtime_ns = ?, updated_at = ? WHERE id = ?",
                   (target, info.st_mtime_ns, int(time.time()), meme_id))


def replay(db, config, entry, forward):
    """Apply one history entry again (forward) or take it back."""
    kind = entry["kind"]
    meme_id = entry["meme_id"]
    before = json.loads(entry["before"])
    after = json.loads(entry["after"])
    if kind in ("rename", "move"):
        if forward:
            relocate(db, config, meme_id, before["path"], after["path"])
        else:
            relocate(db, config, meme_id, after["path"], before["path"])
    elif kind in ("tag", "untag"):
        live(db, config, meme_id)
        names = after.get("tags") or before.get("tags") or []
        with db:
            if (kind == "tag") == forward:
                add_tags(db, meme_id, names)
            else:
                remove_tags(db, meme_id, names)
    elif kind == "delete":
        if forward:
            result = trash_meme(db, config, meme_id)
            with db:
                db.execute("UPDATE history SET after = ? WHERE id = ?",
                           (json.dumps({"merged": result["merged"]}), entry["id"]))
        else:
            restore_meme(db, config, meme_id, after.get("merged"))
    elif kind == "import":
        if forward:
            restore_meme(db, config, meme_id)
        else:
            trash_meme(db, config, meme_id, merge=False)
    else:
        raise Failure("Unknown change")
    path = after.get("path") or before.get("path") or one(db, config, meme_id)["path"]
    return os.path.basename(path)


def step(db, config, forward):
    direction = "redo" if forward else "undo"
    if forward:
        entry = db.execute("SELECT * FROM history WHERE undone = 1 ORDER BY id ASC LIMIT 1").fetchone()
    else:
        entry = db.execute("SELECT * FROM history WHERE undone = 0 ORDER BY id DESC LIMIT 1").fetchone()
    if not entry:
        return {"ok": True, "nothing": True, "direction": direction}
    try:
        name = replay(db, config, entry, forward)
    except Failure as failure:
        # A change that can no longer be replayed would block everything
        # behind it, so it is dropped.
        with db:
            db.execute("DELETE FROM history WHERE id = ?", (entry["id"],))
        raise Failure("Cannot %s that: %s" % (direction, failure))
    with db:
        db.execute("UPDATE history SET undone = ? WHERE id = ?", (0 if forward else 1, entry["id"]))
    return {"ok": True, "nothing": False, "direction": direction, "action": entry["kind"],
            "name": name, "meme": one_json(db, config, entry["meme_id"]), "tags": all_tags(db)}


def undo(db, config):
    return step(db, config, False)


def redo(db, config):
    return step(db, config, True)


# --- use and copy ------------------------------------------------------------

def use(db, config, meme_id):
    """Count a meme as used: the search popout lists recently used ones first."""
    live(db, config, meme_id)
    with db:
        db.execute("UPDATE memes SET uses = uses + 1, last_used = ? WHERE id = ?",
                   (int(time.time()), meme_id))
    return {"ok": True, "meme": one_json(db, config, meme_id)}


def copy(db, config, meme_id):
    """Put a meme on the clipboard. A still goes as PNG image data, which chat
    apps and browsers paste directly; a GIF or video goes as a file, since
    pasted image data would lose its animation."""
    row = live(db, config, meme_id)
    path = row["path"]
    if not os.path.isfile(path):
        raise Failure("The file is missing; rescan and try again")
    if not shutil.which("wl-copy"):
        raise Failure("wl-copy is not installed")
    data = None
    if row["kind"] == "image" and extension(path) != "gif":
        if extension(path) == "png":
            with open(path, "rb") as handle:
                data = handle.read()
        elif shutil.which("magick"):
            try:
                done = subprocess.run(["magick", path + "[0]", "png:-"], stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      timeout=THUMB_TIMEOUT, check=False)
                if done.returncode == 0 and done.stdout:
                    data = done.stdout
            except (OSError, subprocess.SubprocessError):
                data = None
    if data:
        argv, payload, mode = ["wl-copy", "--type", "image/png"], data, "image"
    else:
        uri = "file://" + urllib.parse.quote(path)
        argv, payload, mode = ["wl-copy", "--type", "text/uri-list"], (uri + "\r\n").encode(), "file"
    try:
        done = subprocess.run(argv, input=payload, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise Failure("Cannot reach the clipboard: %s" % error)
    if done.returncode != 0:
        raise Failure("Cannot reach the clipboard")
    use(db, config, meme_id)
    return {"ok": True, "mode": mode, "meme": one_json(db, config, meme_id)}


# --- import ------------------------------------------------------------------

def sniff(head):
    """The extension a file's first bytes call for, or "" for anything that is
    not a picture or video this plugin keeps. What a link or the clipboard
    claims to hold is never taken on trust."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    if head[:2] == b"BM" and head[6:10] == b"\x00\x00\x00\x00":
        return "bmp"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"avif", b"avis"):
            return "avif"
        if brand in (b"heic", b"heix", b"hevc", b"mif1", b"msf1"):
            return "heic"
        if brand == b"qt  ":
            return "mov"
        if brand.startswith(b"3gp"):
            return "3gp"
        return "mp4"
    if head[:4] == b"\x1aE\xdf\xa3":
        return "mkv" if b"matroska" in head[:64] else "webm"
    if head[:4] == b"OggS":
        return "ogv"
    if head[:3] == b"FLV":
        return "flv"
    if head[:4] == b"\x30\x26\xb2\x75":
        return "wmv"
    if head[:4] in (b"\x00\x00\x01\xba", b"\x00\x00\x01\xb3"):
        return "mpg"
    if head[:2] == b"\xff\x0a" or head[:12] == b"\x00\x00\x00\x0cJXL \r\n\x87\n":
        return "jxl"
    text = head.lstrip().lower()
    if text.startswith(b"<svg") or (text.startswith(b"<?xml") and b"<svg" in text):
        return "svg"
    return ""


def same_container(left, right):
    return left == right or any(left in group and right in group for group in EXT_GROUPS)


def clean_name(suggested, ext):
    """A safe file name from whatever a link or another program suggested,
    carrying the extension the content calls for."""
    name = os.path.basename(str(suggested).replace("\\", "/"))
    name = "".join(ch for ch in name if ord(ch) >= 32 and ch not in '<>:"|?*').strip().lstrip(".")
    stem, dot, tail = name.rpartition(".")
    if dot and stem and same_container(tail.lower(), ext):
        ext = tail.lower()
    elif not (dot and stem and kind_of(name)):
        stem = name
    stem = stem.strip(" .")[:120] or time.strftime("meme-%Y%m%d-%H%M%S")
    return "%s.%s" % (stem, ext)


def unique_path(folder, name):
    stem, ext = os.path.splitext(name)
    candidate = os.path.join(folder, name)
    number = 2
    while os.path.lexists(candidate):
        candidate = os.path.join(folder, "%s-%d%s" % (stem, number, ext))
        number += 1
    return candidate


def import_stream(db, config, reader, suggested):
    """Save what `reader` yields into the meme folder and index it.

    The bytes go to a hidden temporary file there first, are checked to be a
    picture or video, and are hashed on the way; content the index already
    has is not saved a second time."""
    base = base_dir(config)
    handle, temp = tempfile.mkstemp(prefix=".omameme-", suffix=".part", dir=base)
    keep = False
    try:
        digest = hashlib.sha256()
        size = 0
        head = b""
        with os.fdopen(handle, "wb") as out:
            while True:
                chunk = reader.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_IMPORT_BYTES:
                    raise Failure("That is larger than %d MB" % (MAX_IMPORT_BYTES // 1024 // 1024))
                if len(head) < 4096:
                    head += chunk[:4096 - len(head)]
                digest.update(chunk)
                out.write(chunk)
        if size == 0:
            raise Failure("There was nothing to save")
        ext = sniff(head)
        if not ext:
            raise Failure("That is not a picture or video")
        twin = db.execute("SELECT id FROM memes WHERE hash = ? AND " + LIVE + " LIMIT 1",
                          (digest.hexdigest(),)).fetchone()
        if twin:
            return {"ok": True, "added": 0, "duplicate": True, "meme": one_json(db, config, twin["id"])}
        target = unique_path(base, clean_name(suggested, ext))
        check_name(os.path.basename(target), "The name")
        os.chmod(temp, 0o644)
        os.rename(temp, target)
        keep = True
    finally:
        if not keep:
            try:
                os.remove(temp)
            except OSError:
                pass
    info = os.stat(target)
    now = int(time.time())
    with db:
        cursor = db.execute(
            "INSERT INTO memes (path, hash, kind, size, mtime_ns, added_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (target, digest.hexdigest(), kind_of(target), info.st_size, info.st_mtime_ns, now, now))
        meme_id = cursor.lastrowid
        record(db, "import", meme_id, {}, {"path": target})
    if kind_of(target) == "video" or extension(target) in PROXY_EXTS:
        make_preview(target, digest.hexdigest(), kind_of(target))
    return {"ok": True, "added": 1, "duplicate": False, "meme": one_json(db, config, meme_id)}


def find_url(text):
    match = re.search(r"https?://[^\s<>\"'`]+", str(text))
    return match.group(0).rstrip(").,;:!?]}") if match else ""


def import_url(db, config, url):
    """Download a direct link to a picture or video. Only http and https are
    followed, with a timeout and a size cap, and the result is kept only if
    its content really is a picture or video."""
    import urllib.error
    import urllib.request

    url = str(url).strip()
    if not re.match(r"^https?://[^\s]+$", url, re.IGNORECASE):
        raise Failure("That is not a web link")

    class OnlyWeb(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not re.match(r"^https?://", newurl, re.IGNORECASE):
                raise Failure("That link leads somewhere that is not a web address")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    request = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT, "Accept": "image/*,video/*;q=0.9,*/*;q=0.5"})
    try:
        with urllib.request.build_opener(OnlyWeb).open(request, timeout=DOWNLOAD_TIMEOUT) as response:
            declared = response.headers.get("Content-Length", "")
            if declared.isdigit() and int(declared) > MAX_IMPORT_BYTES:
                raise Failure("That is larger than %d MB" % (MAX_IMPORT_BYTES // 1024 // 1024))
            name = response.headers.get_filename() or urllib.parse.unquote(
                urllib.parse.urlsplit(response.geturl()).path.rsplit("/", 1)[-1])
            try:
                return import_stream(db, config, response, name)
            except Failure as failure:
                if str(failure) == "That is not a picture or video":
                    raise Failure("That link is a web page, not a picture or video")
                raise
    except urllib.error.HTTPError as error:
        raise Failure("The site answered %d" % error.code)
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise Failure("Could not download it: %s" % getattr(error, "reason", error))


def import_files(db, config, paths):
    """Copy files from elsewhere into the meme folder."""
    base = base_dir(config)
    added = 0
    duplicates = 0
    last = None
    for raw in paths:
        source = os.path.abspath(os.path.expanduser(str(raw)))
        if not os.path.isfile(source):
            raise Failure("%s is not a file" % os.path.basename(source))
        if inside(source, base):
            # Already where memes live; a rescan is all it needs.
            scan(db, config)
            row = db.execute("SELECT id FROM memes WHERE path = ?", (source,)).fetchone()
            if row:
                duplicates += 1
                last = one_json(db, config, row["id"])
            continue
        with open(source, "rb") as handle:
            result = import_stream(db, config, handle, os.path.basename(source))
        added += result["added"]
        duplicates += 1 if result["duplicate"] else 0
        last = result["meme"]
    return {"ok": True, "added": added, "duplicate": added == 0 and duplicates > 0,
            "duplicates": duplicates, "meme": last}


def clipboard(args, limit=MAX_IMPORT_BYTES):
    """Read from the Wayland clipboard with wl-paste; b"" when it has nothing."""
    if not shutil.which("wl-paste"):
        raise Failure("wl-paste is not installed")
    try:
        done = subprocess.run(["wl-paste"] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        raise Failure("Cannot reach the clipboard")
    if done.returncode != 0:
        return b""
    if len(done.stdout) > limit:
        raise Failure("That is larger than %d MB" % (MAX_IMPORT_BYTES // 1024 // 1024))
    return done.stdout


def import_bytes(db, config, data, name):
    import io
    return import_stream(db, config, io.BytesIO(data), name)


def import_clipboard(db, config):
    """Save whatever is on the clipboard: files copied in a file manager, a
    copied picture, or a copied link, in that order."""
    types = clipboard(["--list-types"]).decode("utf-8", "replace").split()
    if "text/uri-list" in types:
        listed = clipboard(["--no-newline", "--type", "text/uri-list"]).decode("utf-8", "replace")
        files = [urllib.parse.unquote(urllib.parse.urlsplit(line.strip()).path)
                 for line in listed.splitlines() if line.strip().lower().startswith("file://")]
        if files:
            return import_files(db, config, files)
    pictures = [t for t in ("image/png", "image/jpeg", "image/gif", "image/webp", "image/avif",
                            "image/bmp", "image/tiff", "image/svg+xml") if t in types]
    if "text/html" in types and pictures:
        # A browser's "Copy image" hands over a still. For something that
        # moves, the page's own address for it is the real thing; try that
        # first and fall back to the still.
        html = clipboard(["--no-newline", "--type", "text/html"], 1024 * 1024).decode("utf-8", "replace")
        source = re.search(r"<img[^>]+src=[\"'](https?://[^\"']+)[\"']", html, re.IGNORECASE)
        if source and extension(urllib.parse.urlsplit(source.group(1)).path) in ("gif", "webp", "apng"):
            try:
                return import_url(db, config, source.group(1).replace("&amp;", "&"))
            except Failure:
                pass
    if pictures:
        data = clipboard(["--type", pictures[0]])
        if data:
            return import_bytes(db, config, data, time.strftime("pasted-%Y%m%d-%H%M%S"))
    if any(t.startswith("text/") or t in ("STRING", "UTF8_STRING", "TEXT") for t in types):
        text = clipboard(["--no-newline", "--type", "text/plain"], 64 * 1024).decode("utf-8", "replace")
        url = find_url(text)
        if url:
            return import_url(db, config, url)
    raise Failure("The clipboard has no picture, file, or link")


def import_selection(db, config):
    """Download the link in the text that is highlighted right now."""
    text = clipboard(["--primary", "--no-newline", "--type", "text/plain"], 64 * 1024)
    url = find_url(text.decode("utf-8", "replace"))
    if not url:
        raise Failure("No link is highlighted")
    return import_url(db, config, url)


# --- entry point -------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(prog="memes.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    scan_cmd = sub.add_parser("scan", help="index new files and repair moved ones")
    scan_cmd.add_argument("--job", action="store_true",
                          help="run as the background job; does nothing while it is turned off")
    sub.add_parser("list", help="every indexed meme, with tags")
    sub.add_parser("sync", help="scan, then list")

    rename_cmd = sub.add_parser("rename", help="rename a meme's file, keeping its extension")
    rename_cmd.add_argument("id", type=int)
    rename_cmd.add_argument("name")

    for name in ("tag", "untag"):
        tag_cmd = sub.add_parser(name, help="%s a meme (comma-separated tags)" % name)
        tag_cmd.add_argument("id", type=int)
        tag_cmd.add_argument("tags")

    move_cmd = sub.add_parser("move", help="move a meme's file into a folder")
    move_cmd.add_argument("id", type=int)
    move_cmd.add_argument("dir")

    dirs_cmd = sub.add_parser("dirs", help="list the folders inside a folder")
    dirs_cmd.add_argument("path", nargs="?", default="")

    mkdir_cmd = sub.add_parser("mkdir", help="create a folder")
    mkdir_cmd.add_argument("parent")
    mkdir_cmd.add_argument("name")

    config_cmd = sub.add_parser("config", help="show or change settings")
    config_sub = config_cmd.add_subparsers(dest="action", required=True)
    config_sub.add_parser("get")
    set_cmd = config_sub.add_parser("set")
    set_cmd.add_argument("key", choices=sorted(DEFAULT_CONFIG))
    set_cmd.add_argument("value")

    sub.add_parser("job-status", help="when the background job is next due")
    sub.add_parser("prune", help="forget memes whose files are gone for good")

    for name, text in (("trash", "move a meme's file to the Trash"),
                       ("use", "count a meme as used, for ordering"),
                       ("copy", "put a meme on the clipboard")):
        id_cmd = sub.add_parser(name, help=text)
        id_cmd.add_argument("id", type=int)
    sub.add_parser("undo", help="take back the last change")
    sub.add_parser("redo", help="redo the change last undone")

    url_cmd = sub.add_parser("import-url", help="download a picture or video into the meme folder")
    url_cmd.add_argument("url")
    file_cmd = sub.add_parser("import-file", help="copy files into the meme folder")
    file_cmd.add_argument("paths", nargs="+")
    data_cmd = sub.add_parser("import-data", help="save a picture or video read from stdin")
    data_cmd.add_argument("name", nargs="?", default="")
    sub.add_parser("import-clipboard", help="save the picture, file, or link on the clipboard")
    sub.add_parser("import-selection", help="download the link that is highlighted")
    return parser


def dispatch(args):
    config = load_config()
    if not os.path.exists(config_path()):
        # Written out once so the settings are there to read, edit, and watch.
        try:
            save_config(config)
        except OSError:
            pass
    if args.command == "config":
        if args.action == "get":
            return {"ok": True, "config": public_config(config)}
        return set_config(config, args.key, args.value)
    if args.command == "dirs":
        return list_dirs(config, args.path)
    if args.command == "mkdir":
        return make_dir(config, args.parent, args.name)

    db = connect()
    try:
        if args.command == "scan":
            if args.job and not config["repair_enabled"]:
                return {"ok": True, "busy": False, "skipped": True, "changed": False}
            return scan(db, config, job=args.job)
        if args.command == "list":
            return listing(db, config)
        if args.command == "sync":
            summary = scan(db, config)
            result = listing(db, config)
            result["scan"] = summary
            return result
        if args.command == "rename":
            return rename(db, config, args.id, args.name)
        if args.command == "tag":
            return tag(db, config, args.id, args.tags)
        if args.command == "untag":
            return untag(db, config, args.id, args.tags)
        if args.command == "move":
            return move(db, config, args.id, args.dir)
        if args.command == "job-status":
            return job_status(db, config)
        if args.command == "prune":
            return prune(db)
        if args.command == "trash":
            return trash(db, config, args.id)
        if args.command == "undo":
            return undo(db, config)
        if args.command == "redo":
            return redo(db, config)
        if args.command == "use":
            return use(db, config, args.id)
        if args.command == "copy":
            return copy(db, config, args.id)
        if args.command == "import-url":
            return import_url(db, config, args.url)
        if args.command == "import-file":
            return import_files(db, config, args.paths)
        if args.command == "import-data":
            return import_stream(db, config, sys.stdin.buffer, args.name or "saved")
        if args.command == "import-clipboard":
            return import_clipboard(db, config)
        if args.command == "import-selection":
            return import_selection(db, config)
    finally:
        db.close()
    raise Failure("Unknown command")


def main(argv):
    sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    try:
        result = dispatch(args)
    except Failure as failure:
        result = {"ok": False, "error": str(failure)}
    except sqlite3.Error as error:
        result = {"ok": False, "error": "Index error: %s" % error}
    json.dump(result, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
