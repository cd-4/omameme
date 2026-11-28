#!/usr/bin/env python3
"""Index backend for Omameme, the cd-4.omameme Omarchy shell plugin.

Keeps a SQLite index of meme files (content hash, path, tags), renames and
moves them, and repairs paths of files moved behind the plugin's back by
walking the base directory and matching content hashes.

Every command prints one JSON document on stdout. Standard library only.
"""

import argparse
import errno
import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time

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
}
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
  updated_at INTEGER NOT NULL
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
"""


class Failure(Exception):
    """An expected failure, reported to the caller as {"ok": false}."""


# --- locations ---------------------------------------------------------------

def xdg(var, fallback):
    value = os.environ.get(var, "")
    root = value if os.path.isabs(value) else os.path.join(os.path.expanduser("~"), fallback)
    return os.path.join(root, APP)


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
        if isinstance(saved.get("repair_enabled"), bool):
            config["repair_enabled"] = saved["repair_enabled"]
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
        rows = db.execute("SELECT * FROM memes").fetchall()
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
        missing = db.execute("SELECT COUNT(*) FROM memes WHERE missing = 1").fetchone()[0]
        total = db.execute("SELECT COUNT(*) FROM memes WHERE missing = 0").fetchone()[0]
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
    rows = db.execute("SELECT path, hash, kind FROM memes WHERE missing = 0").fetchall()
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


def meme_json(row, tags, base):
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
    }


def all_tags(db):
    query = ("SELECT t.name AS name, COUNT(m.id) AS uses, t.last_used AS last_used "
             "FROM tags t LEFT JOIN meme_tags mt ON mt.tag_id = t.id "
             "LEFT JOIN memes m ON m.id = mt.meme_id AND m.missing = 0 "
             "GROUP BY t.id ORDER BY uses DESC, t.last_used DESC, t.name")
    return [{"name": row["name"], "count": row["uses"]} for row in db.execute(query)]


def listing(db, config):
    base = base_dir(config)
    tags = tags_by_meme(db)
    rows = db.execute("SELECT * FROM memes WHERE missing = 0").fetchall()
    memes = [meme_json(row, tags.get(row["id"], []), base) for row in rows]
    # Loose files in the base directory first: those are the ones left to sort.
    memes.sort(key=lambda m: (not m["in_base"], m["dir"].lower(), m["name"].lower()))
    missing = db.execute("SELECT COUNT(*) FROM memes WHERE missing = 1").fetchone()[0]
    return {
        "ok": True,
        "base_dir": base,
        "memes": memes[:MAX_LIST],
        "tags": all_tags(db),
        "missing": missing,
        "config": public_config(config),
    }


def one(db, config, meme_id):
    row = db.execute("SELECT * FROM memes WHERE id = ?", (meme_id,)).fetchone()
    if not row:
        raise Failure("That meme is no longer in the index")
    return row


def one_json(db, config, meme_id):
    row = one(db, config, meme_id)
    tags = tags_by_meme(db).get(row["id"], [])
    return meme_json(row, tags, base_dir(config))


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
    row = one(db, config, meme_id)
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
    return {"ok": True, "meme": one_json(db, config, meme_id)}


def normalize_tags(text):
    out = []
    for part in str(text).replace("\n", ",").split(","):
        tag = "-".join(part.strip().lstrip("#").lower().split())
        tag = "".join(ch for ch in tag if ord(ch) >= 32 and ch not in "<>&\"'")
        if tag and len(tag) <= MAX_TAG_LEN and tag not in out:
            out.append(tag)
    return out


def tag(db, config, meme_id, text):
    one(db, config, meme_id)
    names = normalize_tags(text)
    if not names:
        raise Failure("A tag needs at least one letter (up to %d)" % MAX_TAG_LEN)
    now = int(time.time())
    with db:
        for name in names:
            db.execute(
                "INSERT INTO tags (name, last_used) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET last_used = excluded.last_used",
                (name, now))
            tag_id = db.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()["id"]
            db.execute("INSERT OR IGNORE INTO meme_tags (meme_id, tag_id) VALUES (?, ?)",
                       (meme_id, tag_id))
    return {"ok": True, "meme": one_json(db, config, meme_id), "tags": all_tags(db)}


def untag(db, config, meme_id, text):
    one(db, config, meme_id)
    with db:
        for name in normalize_tags(text):
            db.execute(
                "DELETE FROM meme_tags WHERE meme_id = ? AND tag_id = "
                "(SELECT id FROM tags WHERE name = ?)", (meme_id, name))
    return {"ok": True, "meme": one_json(db, config, meme_id), "tags": all_tags(db)}


def move(db, config, meme_id, dest):
    row = one(db, config, meme_id)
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
        try:
            os.rename(old, new)
        except OSError as error:
            if error.errno != errno.EXDEV:
                raise Failure("Cannot move: %s" % error.strerror)
            try:
                shutil.move(old, new)
            except (OSError, shutil.Error) as copy_error:
                raise Failure("Cannot move: %s" % copy_error)
        info = os.stat(new)
        with db:
            db.execute("UPDATE memes SET path = ?, mtime_ns = ?, updated_at = ? WHERE id = ?",
                       (new, info.st_mtime_ns, int(time.time()), meme_id))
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
    elif key == "repair_enabled":
        text = str(value).strip().lower()
        if text not in ("true", "false", "on", "off", "1", "0", "yes", "no"):
            raise Failure("Use on or off")
        config["repair_enabled"] = text in ("true", "on", "1", "yes")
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
        cursor = db.execute("DELETE FROM memes WHERE missing = 1")
    prune_previews(db)
    return {"ok": True, "removed": cursor.rowcount}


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
