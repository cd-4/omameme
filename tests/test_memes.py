#!/usr/bin/env python3
"""Tests for memes.py, run against throwaway XDG directories.

    python3 tests/test_memes.py
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "memes.py")

# The smallest valid PNG and GIF; contents only need to differ per file.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")


GIF = b"GIF89a\x01\x00\x01\x00\x00\x00\x00;"

FAKE_WL_PASTE = """#!/bin/sh
dir="$FAKE_CLIP/clipboard"; list=0; type=text/plain
while [ $# -gt 0 ]; do
  case "$1" in
    --primary) dir="$FAKE_CLIP/primary" ;;
    --list-types) list=1 ;;
    --type) shift; type="$1" ;;
  esac
  shift
done
[ -d "$dir" ] || exit 1
if [ "$list" = 1 ]; then ls "$dir" | tr '!' '/'; exit 0; fi
file="$dir/$(printf %s "$type" | tr '/' '!')"
[ -f "$file" ] || exit 1
cat "$file"
"""

FAKE_WL_COPY = """#!/bin/sh
mkdir -p "$FAKE_CLIP"
printf '%s' "$*" > "$FAKE_CLIP/copied.args"
cat > "$FAKE_CLIP/copied"
"""


class Site:
    """A throwaway web server on localhost for the download tests."""

    def __init__(self, pages):
        import http.server
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(handler):
                status, headers, body = pages.get(handler.path, (404, {}, b"gone"))
                handler.send_response(status)
                for key, value in headers.items():
                    handler.send_header(key, value)
                handler.send_header("Content-Length", str(len(body)))
                handler.end_headers()
                handler.wfile.write(body)

            def log_message(handler, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class MemesTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="memes-test-")
        self.base = os.path.join(self.root, "Memes")
        self.env = dict(os.environ)
        self.env["HOME"] = self.root
        self.env["XDG_CONFIG_HOME"] = os.path.join(self.root, "config")
        self.env["XDG_DATA_HOME"] = os.path.join(self.root, "data")
        self.env["XDG_CACHE_HOME"] = os.path.join(self.root, "cache")
        # Stand-ins for the clipboard tools come first on PATH, so no test can
        # read or replace the real clipboard. They serve files from self.clip.
        self.clip = os.path.join(self.root, "clip")
        fakes = os.path.join(self.root, "bin")
        os.makedirs(fakes)
        self.write_script(os.path.join(fakes, "wl-paste"), FAKE_WL_PASTE)
        self.write_script(os.path.join(fakes, "wl-copy"), FAKE_WL_COPY)
        self.write_script(os.path.join(fakes, "notify-send"),
                          '#!/bin/sh\nprintf "%s\\n" "$*" >> "$FAKE_CLIP.notified"\n')
        self.env["FAKE_CLIP"] = self.clip
        self.env["PATH"] = fakes + os.pathsep + os.path.dirname(sys.executable)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    @staticmethod
    def write_script(path, text):
        with open(path, "w") as handle:
            handle.write(text)
        os.chmod(path, 0o755)

    def set_clip(self, which, contents):
        """Fill the stand-in clipboard ("clipboard" or "primary"): {mime: bytes}."""
        folder = os.path.join(self.clip, which)
        shutil.rmtree(folder, ignore_errors=True)
        os.makedirs(folder)
        for mime, data in contents.items():
            with open(os.path.join(folder, mime.replace("/", "!")), "wb") as handle:
                handle.write(data)

    def run_cli(self, *args, ok=True, stdin=None):
        done = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", SCRIPT] + [str(a) for a in args],
            env=self.env, capture_output=True, input=stdin)
        result = json.loads(done.stdout.decode("utf-8"))
        self.assertEqual(result.get("ok"), ok, (done.stdout + done.stderr).decode("utf-8", "replace"))
        return result

    def put(self, relative, salt=b""):
        path = os.path.join(self.base, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(PNG + salt)
        return path

    def memes(self):
        return self.run_cli("list")["memes"]

    def test_base_directory_is_created_and_defaults_to_memes(self):
        result = self.run_cli("list")
        self.assertEqual(result["base_dir"], self.base)
        self.assertTrue(os.path.isdir(self.base))
        self.assertEqual(result["memes"], [])

    def test_scan_indexes_images_and_videos_only(self):
        self.put("a.png", b"a")
        self.put("clip.MP4", b"b")
        self.put("notes.txt", b"c")
        self.put(".hidden.png", b"d")
        self.put(".cache/skip.png", b"e")
        summary = self.run_cli("scan")
        self.assertEqual(summary["added"], 2)
        kinds = {m["name"]: m["kind"] for m in self.memes()}
        self.assertEqual(kinds, {"a.png": "image", "clip.MP4": "video"})

    def test_hash_is_sha256_of_content(self):
        import hashlib
        self.put("a.png", b"xyz")
        self.run_cli("scan")
        self.assertEqual(self.memes()[0]["hash"], hashlib.sha256(PNG + b"xyz").hexdigest())

    def test_tags_are_lowercased_and_reused(self):
        self.put("a.png", b"a")
        self.put("b.png", b"b")
        self.run_cli("scan")
        first, second = self.memes()
        result = self.run_cli("tag", first["id"], "  Reaction ,#Cat Pics")
        self.assertEqual(result["meme"]["tags"], ["cat-pics", "reaction"])
        self.run_cli("tag", second["id"], "REACTION")
        tags = {t["name"]: t["count"] for t in self.run_cli("list")["tags"]}
        self.assertEqual(tags, {"reaction": 2, "cat-pics": 1})
        result = self.run_cli("untag", first["id"], "Reaction")
        self.assertEqual(result["meme"]["tags"], ["cat-pics"])
        # A tag nothing wears any more is still offered next time.
        self.run_cli("untag", second["id"], "reaction")
        self.assertIn("reaction", [t["name"] for t in self.run_cli("list")["tags"]])

    def test_markup_is_stripped_from_tags(self):
        self.put("a.png")
        self.run_cli("scan")
        result = self.run_cli("tag", self.memes()[0]["id"], '<img src="https://example.invalid/t">')
        for name in result["meme"]["tags"]:
            self.assertNotRegex(name, r"[<>&\"']")

    def test_empty_tag_is_refused(self):
        self.put("a.png")
        self.run_cli("scan")
        self.run_cli("tag", self.memes()[0]["id"], " , # ", ok=False)

    def test_rename_keeps_extension_and_tags(self):
        self.put("old name.png")
        self.run_cli("scan")
        meme = self.memes()[0]
        self.run_cli("tag", meme["id"], "keep")
        result = self.run_cli("rename", meme["id"], "new name")
        self.assertEqual(result["meme"]["name"], "new name.png")
        self.assertEqual(result["meme"]["tags"], ["keep"])
        self.assertTrue(os.path.exists(os.path.join(self.base, "new name.png")))
        self.assertFalse(os.path.exists(os.path.join(self.base, "old name.png")))
        # Typing the extension again does not double it.
        result = self.run_cli("rename", meme["id"], "again.PNG")
        self.assertEqual(result["meme"]["name"], "again.png")

    def test_rename_refuses_slashes_and_collisions(self):
        self.put("a.png", b"a")
        self.put("b.png", b"b")
        self.run_cli("scan")
        meme = [m for m in self.memes() if m["name"] == "a.png"][0]
        self.run_cli("rename", meme["id"], "../escape", ok=False)
        self.run_cli("rename", meme["id"], "b", ok=False)
        self.run_cli("rename", meme["id"], "   ", ok=False)
        self.assertTrue(os.path.exists(os.path.join(self.base, "a.png")))

    def test_move_into_folder_and_outside_base(self):
        self.put("a.png")
        self.run_cli("scan")
        meme = self.memes()[0]
        folder = self.run_cli("mkdir", self.base, "cats")["path"]
        result = self.run_cli("move", meme["id"], folder)
        self.assertEqual(result["meme"]["dir"], "cats")
        self.assertFalse(result["outside_base"])
        outside = os.path.join(self.root, "elsewhere")
        os.makedirs(outside)
        result = self.run_cli("move", meme["id"], outside)
        self.assertTrue(result["outside_base"])
        self.assertFalse(result["meme"]["in_base"])
        self.assertTrue(os.path.exists(os.path.join(outside, "a.png")))

    def test_move_refuses_to_overwrite(self):
        self.put("a.png", b"a")
        self.put("cats/a.png", b"b")
        self.run_cli("scan")
        loose = [m for m in self.memes() if m["dir"] == ""][0]
        self.run_cli("move", loose["id"], os.path.join(self.base, "cats"), ok=False)
        self.assertTrue(os.path.exists(os.path.join(self.base, "a.png")))

    def test_file_moved_outside_the_plugin_is_found_again(self):
        self.put("a.png", b"a")
        self.put("b.png", b"b")
        self.run_cli("scan")
        meme = [m for m in self.memes() if m["name"] == "a.png"][0]
        self.run_cli("tag", meme["id"], "followed")
        os.makedirs(os.path.join(self.base, "deep", "er"))
        os.rename(os.path.join(self.base, "a.png"),
                  os.path.join(self.base, "deep", "er", "renamed.png"))
        summary = self.run_cli("scan")
        self.assertEqual(summary["moved"], 1)
        self.assertEqual(summary["added"], 0)
        self.assertEqual(summary["missing"], 0)
        found = [m for m in self.memes() if m["id"] == meme["id"]][0]
        self.assertEqual(found["name"], "renamed.png")
        self.assertEqual(found["dir"], os.path.join("deep", "er"))
        self.assertEqual(found["tags"], ["followed"])

    def test_missing_file_is_kept_and_restored_with_tags(self):
        path = self.put("a.png", b"a")
        self.run_cli("scan")
        meme = self.memes()[0]
        self.run_cli("tag", meme["id"], "survivor")
        parked = os.path.join(self.root, "parked.png")
        os.rename(path, parked)
        summary = self.run_cli("scan")
        self.assertEqual(summary["missing"], 1)
        self.assertEqual(self.memes(), [])
        os.rename(parked, os.path.join(self.base, "back.png"))
        summary = self.run_cli("scan")
        self.assertEqual(summary["missing"], 0)
        back = self.memes()[0]
        self.assertEqual((back["id"], back["name"], back["tags"]),
                         (meme["id"], "back.png", ["survivor"]))

    def test_file_moved_outside_base_is_not_searched_for(self):
        self.put("a.png", b"a")
        self.run_cli("scan")
        meme = self.memes()[0]
        outside = os.path.join(self.root, "elsewhere")
        os.makedirs(os.path.join(outside, "sub"))
        self.run_cli("move", meme["id"], outside)
        self.assertEqual(self.run_cli("scan")["missing"], 0)
        os.rename(os.path.join(outside, "a.png"), os.path.join(outside, "sub", "a.png"))
        self.assertEqual(self.run_cli("scan")["missing"], 1)

    def test_edited_file_is_rehashed(self):
        path = self.put("a.png", b"a")
        self.run_cli("scan")
        before = self.memes()[0]
        with open(path, "ab") as handle:
            handle.write(b"more")
        self.assertEqual(self.run_cli("scan")["updated"], 1)
        after = self.memes()[0]
        self.assertEqual(after["id"], before["id"])
        self.assertNotEqual(after["hash"], before["hash"])

    def test_duplicates_are_separate_memes(self):
        self.put("a.png", b"same")
        self.put("b.png", b"same")
        self.run_cli("scan")
        self.assertEqual(len(self.memes()), 2)

    def test_dirs_and_mkdir(self):
        self.run_cli("mkdir", self.base, "Zebra")
        self.run_cli("mkdir", self.base, "apple")
        os.makedirs(os.path.join(self.base, ".git"))
        listing = self.run_cli("dirs")
        self.assertEqual([d["name"] for d in listing["dirs"]], ["apple", "Zebra"])
        self.assertTrue(listing["in_base"])
        self.assertFalse(self.run_cli("dirs", self.root)["in_base"])
        self.run_cli("mkdir", self.base, "a/b", ok=False)
        self.run_cli("mkdir", self.base, "apple", ok=False)

    def test_config(self):
        config = self.run_cli("config", "get")["config"]
        self.assertEqual((config["base_dir"], config["repair_enabled"], config["repair_interval_hours"]),
                         ("~/Memes", True, 6))
        other = os.path.join(self.root, "Other")
        config = self.run_cli("config", "set", "base_dir", other)["config"]
        self.assertEqual(config["base_dir"], "~/Other")
        self.assertTrue(os.path.isdir(other))
        self.run_cli("config", "set", "base_dir", "relative/path", ok=False)
        self.run_cli("config", "set", "base_dir", "/", ok=False)
        self.assertEqual(self.run_cli("config", "set", "repair_interval_hours", "9999")["config"]
                         ["repair_interval_hours"], 168)
        self.assertFalse(self.run_cli("config", "set", "repair_enabled", "off")["config"]["repair_enabled"])

    def test_background_job_respects_the_switch_and_interval(self):
        self.put("a.png")
        self.assertEqual(self.run_cli("job-status")["due_in_sec"], 0)
        self.run_cli("config", "set", "repair_enabled", "off")
        self.assertTrue(self.run_cli("scan", "--job")["skipped"])
        self.assertEqual(self.memes(), [])
        self.run_cli("config", "set", "repair_enabled", "on")
        self.assertEqual(self.run_cli("scan", "--job")["added"], 1)
        status = self.run_cli("job-status")
        self.assertTrue(status["enabled"])
        self.assertGreater(status["due_in_sec"], 6 * 3600 - 60)

    def test_prune_forgets_missing(self):
        path = self.put("a.png")
        self.run_cli("scan")
        os.remove(path)
        self.run_cli("scan")
        self.assertEqual(self.run_cli("prune")["removed"], 1)
        self.assertEqual(self.run_cli("list")["missing"], 0)

    def test_sync_scans_then_lists(self):
        self.put("a.png")
        result = self.run_cli("sync")
        self.assertEqual(len(result["memes"]), 1)
        self.assertEqual(result["scan"]["added"], 1)


    # --- 1.1: trash, undo, use, duplicates, import ---------------------------

    def only(self, name):
        return [m for m in self.memes() if m["name"] == name][0]

    def trash_files(self):
        folder = os.path.join(self.env["XDG_DATA_HOME"], "Trash", "files")
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    def test_delete_goes_to_the_trash_and_undo_brings_it_back(self):
        path = self.put("cats/a.png", b"a")
        self.run_cli("scan")
        meme = self.memes()[0]
        self.run_cli("tag", meme["id"], "keep")
        result = self.run_cli("trash", meme["id"])
        self.assertEqual(result["name"], "a.png")
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.trash_files(), ["a.png"])
        info = os.path.join(self.env["XDG_DATA_HOME"], "Trash", "info", "a.png.trashinfo")
        with open(info) as handle:
            self.assertIn("Path=" + path, handle.read())
        self.assertEqual(self.memes(), [])
        # A rescan neither reports it missing nor forgets it.
        self.assertEqual(self.run_cli("scan")["missing"], 0)
        undone = self.run_cli("undo")
        self.assertEqual((undone["action"], undone["direction"]), ("delete", "undo"))
        self.assertTrue(os.path.exists(path))
        self.assertFalse(os.path.exists(info))
        back = self.memes()[0]
        self.assertEqual((back["id"], back["dir"], back["tags"]), (meme["id"], "cats", ["keep"]))
        self.run_cli("redo")
        self.assertEqual(self.memes(), [])
        self.assertEqual(self.trash_files(), ["a.png"])

    def test_emptying_the_trash_forgets_the_meme(self):
        self.put("a.png", b"a")
        self.run_cli("scan")
        self.run_cli("trash", self.memes()[0]["id"])
        shutil.rmtree(os.path.join(self.env["XDG_DATA_HOME"], "Trash"))
        self.run_cli("scan")
        self.assertTrue(self.run_cli("undo")["nothing"])

    def test_undo_and_redo_walk_back_through_every_kind_of_change(self):
        self.put("a.png", b"a")
        self.run_cli("scan")
        meme_id = self.memes()[0]["id"]
        folder = self.run_cli("mkdir", self.base, "sorted")["path"]
        self.run_cli("rename", meme_id, "b")
        self.run_cli("tag", meme_id, "one, two")
        self.run_cli("untag", meme_id, "one")
        self.run_cli("move", meme_id, folder)
        state = lambda: [(m["name"], m["dir"], m["tags"]) for m in self.memes()]
        self.assertEqual(state(), [("b.png", "sorted", ["two"])])
        self.assertEqual(self.run_cli("undo")["action"], "move")
        self.assertEqual(state(), [("b.png", "", ["two"])])
        self.assertEqual(self.run_cli("undo")["action"], "untag")
        self.assertEqual(state(), [("b.png", "", ["one", "two"])])
        self.assertEqual(self.run_cli("undo")["action"], "tag")
        self.assertEqual(state(), [("b.png", "", [])])
        self.assertEqual(self.run_cli("undo")["action"], "rename")
        self.assertEqual(state(), [("a.png", "", [])])
        self.assertTrue(self.run_cli("undo")["nothing"])
        for expected in ("rename", "tag", "untag", "move"):
            self.assertEqual(self.run_cli("redo")["action"], expected)
        self.assertEqual(state(), [("b.png", "sorted", ["two"])])
        self.assertTrue(self.run_cli("redo")["nothing"])
        listing = self.run_cli("list")
        self.assertEqual((listing["can_undo"], listing["can_redo"]), (True, False))

    def test_a_new_change_ends_the_redo_line(self):
        self.put("a.png", b"a")
        self.run_cli("scan")
        meme_id = self.memes()[0]["id"]
        self.run_cli("rename", meme_id, "b")
        self.run_cli("undo")
        self.run_cli("tag", meme_id, "fresh")
        self.assertTrue(self.run_cli("redo")["nothing"])
        self.assertEqual(self.memes()[0]["name"], "a.png")

    def test_undo_that_can_no_longer_apply_is_dropped_with_a_reason(self):
        self.put("a.png", b"a")
        self.run_cli("scan")
        meme_id = self.memes()[0]["id"]
        self.run_cli("tag", meme_id, "first")
        self.run_cli("rename", meme_id, "b")
        self.put("a.png", b"squatter")
        result = self.run_cli("undo", ok=False)
        self.assertIn("Cannot undo", result["error"])
        # The change behind it is still reachable.
        self.assertEqual(self.run_cli("undo")["action"], "tag")

    def test_use_is_counted(self):
        self.put("a.png", b"a")
        self.run_cli("scan")
        meme = self.memes()[0]
        self.assertEqual((meme["uses"], meme["last_used"]), (0, 0))
        self.run_cli("use", meme["id"])
        used = self.run_cli("use", meme["id"])["meme"]
        self.assertEqual(used["uses"], 2)
        self.assertGreater(used["last_used"], 0)

    def test_duplicates_are_counted_and_deleting_one_keeps_its_tags(self):
        self.put("a.png", b"same")
        self.put("b.png", b"same")
        self.put("c.png", b"other")
        self.run_cli("scan")
        listing = self.run_cli("list")
        self.assertEqual(listing["duplicates"], 2)
        self.assertEqual({m["name"]: m["copies"] for m in listing["memes"]},
                         {"a.png": 2, "b.png": 2, "c.png": 1})
        self.run_cli("tag", self.only("a.png")["id"], "from-a")
        self.run_cli("tag", self.only("b.png")["id"], "from-b")
        result = self.run_cli("trash", self.only("a.png")["id"])
        self.assertTrue(result["merged"])
        kept = self.only("b.png")
        self.assertEqual((kept["tags"], kept["copies"]), (["from-a", "from-b"], 1))
        self.run_cli("undo")
        self.assertEqual(self.only("b.png")["tags"], ["from-b"])
        self.assertEqual(self.only("a.png")["tags"], ["from-a"])

    def test_import_file_copies_in_and_skips_what_it_already_has(self):
        outside = os.path.join(self.root, "Downloads")
        os.makedirs(outside)
        source = os.path.join(outside, "funny.png")
        with open(source, "wb") as handle:
            handle.write(PNG + b"x")
        result = self.run_cli("import-file", source)
        self.assertEqual((result["added"], result["duplicate"]), (1, False))
        self.assertTrue(os.path.exists(source))
        self.assertTrue(os.path.exists(os.path.join(self.base, "funny.png")))
        again = self.run_cli("import-file", source)
        self.assertEqual((again["added"], again["duplicate"]), (0, True))
        self.assertEqual(again["meme"]["id"], result["meme"]["id"])
        self.assertEqual(len(self.memes()), 1)
        # Undoing an import takes the copy back out; redo returns it.
        self.assertEqual(self.run_cli("undo")["action"], "import")
        self.assertEqual(self.memes(), [])
        self.run_cli("redo")
        self.assertEqual(len(self.memes()), 1)

    def test_import_gives_a_free_name_and_the_right_extension(self):
        self.put("shot.png", b"first")
        self.run_cli("scan")
        result = self.run_cli("import-data", "shot.png", stdin=PNG + b"second")
        self.assertEqual(result["meme"]["name"], "shot-2.png")
        # The content decides the extension, whatever the name claimed.
        result = self.run_cli("import-data", "really-a-gif.jpg", stdin=GIF)
        self.assertEqual(result["meme"]["name"], "really-a-gif.gif")
        result = self.run_cli("import-data", "../../escape", stdin=PNG + b"third")
        self.assertEqual(result["meme"]["dir"], "")
        self.assertEqual(result["meme"]["name"], "escape.png")

    def test_import_refuses_what_is_not_a_picture_or_video(self):
        self.run_cli("import-data", "page.png", stdin=b"<html><body>hello</body></html>", ok=False)
        self.run_cli("import-data", "empty.png", stdin=b"", ok=False)
        self.run_cli("list")
        self.assertEqual(os.listdir(self.base), [])

    def test_import_url(self):
        site = Site({
            "/cats/jump.gif?size=big": (200, {"Content-Type": "image/gif"}, GIF),
            "/go": (302, {"Location": "/cats/jump.gif?size=big"}, b""),
            "/page": (200, {"Content-Type": "text/html"}, b"<html>a page</html>"),
            "/named": (200, {"Content-Disposition": 'attachment; filename="Proper Name.png"'}, PNG + b"n"),
        })
        try:
            result = self.run_cli("import-url", site.url + "/go")
            self.assertEqual((result["added"], result["meme"]["name"]), (1, "jump.gif"))
            self.assertTrue(self.run_cli("import-url", site.url + "/cats/jump.gif?size=big")["duplicate"])
            self.assertEqual(self.run_cli("import-url", site.url + "/named")["meme"]["name"], "Proper Name.png")
            error = self.run_cli("import-url", site.url + "/page", ok=False)["error"]
            self.assertIn("web page", error)
            self.assertIn("404", self.run_cli("import-url", site.url + "/nope", ok=False)["error"])
        finally:
            site.close()
        self.run_cli("import-url", "file:///etc/passwd", ok=False)
        self.run_cli("import-url", "ftp://example.invalid/a.png", ok=False)
        self.assertEqual(sorted(os.listdir(self.base)), ["Proper Name.png", "jump.gif"])

    def test_import_clipboard_picture(self):
        self.set_clip("clipboard", {"image/png": PNG + b"clip", "text/html": b'<img src="https://example.invalid/a.png">'})
        result = self.run_cli("import-clipboard")
        self.assertEqual(result["added"], 1)
        self.assertRegex(result["meme"]["name"], r"^pasted-\d{8}-\d{6}\.png$")
        self.assertTrue(self.run_cli("import-clipboard")["duplicate"])

    def test_import_clipboard_files_and_links(self):
        outside = os.path.join(self.root, "Downloads")
        os.makedirs(outside)
        source = os.path.join(outside, "with space.png")
        with open(source, "wb") as handle:
            handle.write(PNG + b"f")
        self.set_clip("clipboard", {"text/uri-list": ("file://" + source.replace(" ", "%20") + "\r\n").encode()})
        self.assertEqual(self.run_cli("import-clipboard")["meme"]["name"], "with space.png")
        site = Site({"/a.gif": (200, {}, GIF)})
        try:
            self.set_clip("clipboard", {"text/plain": ("look at " + site.url + "/a.gif.").encode()})
            self.assertEqual(self.run_cli("import-clipboard")["meme"]["name"], "a.gif")
        finally:
            site.close()
        self.set_clip("clipboard", {"text/plain": b"just words"})
        self.assertIn("no picture", self.run_cli("import-clipboard", ok=False)["error"])

    def test_import_clipboard_prefers_the_original_of_a_copied_gif(self):
        site = Site({"/moving.gif": (200, {}, GIF)})
        try:
            html = '<meta charset="utf-8"><img alt="x" src="%s/moving.gif">' % site.url
            self.set_clip("clipboard", {"image/png": PNG + b"still", "text/html": html.encode()})
            self.assertEqual(self.run_cli("import-clipboard")["meme"]["name"], "moving.gif")
        finally:
            site.close()

    def test_import_selection_takes_the_highlighted_link(self):
        site = Site({"/h.png": (200, {}, PNG + b"h")})
        try:
            self.set_clip("primary", {"text/plain": ("  " + site.url + "/h.png\n").encode()})
            self.set_clip("clipboard", {"text/plain": b"not this"})
            self.assertEqual(self.run_cli("import-selection")["meme"]["name"], "h.png")
        finally:
            site.close()
        self.set_clip("primary", {"text/plain": b"no link here"})
        self.assertIn("No link", self.run_cli("import-selection", ok=False)["error"])

    def test_copy_puts_a_still_on_the_clipboard_as_png_and_a_gif_as_a_file(self):
        self.put("a.png", b"a")
        path = os.path.join(self.base, "b.gif")
        with open(path, "wb") as handle:
            handle.write(GIF)
        self.run_cli("scan")
        still = self.run_cli("copy", self.only("a.png")["id"])
        self.assertEqual((still["mode"], still["meme"]["uses"]), ("image", 1))
        with open(os.path.join(self.clip, "copied"), "rb") as handle:
            self.assertEqual(handle.read(), PNG + b"a")
        with open(os.path.join(self.clip, "copied.args")) as handle:
            self.assertEqual(handle.read(), "--type image/png")
        moving = self.run_cli("copy", self.only("b.gif")["id"])
        self.assertEqual(moving["mode"], "file")
        with open(os.path.join(self.clip, "copied"), "rb") as handle:
            self.assertEqual(handle.read(), ("file://" + path + "\r\n").encode())

    def host(self, message):
        """Send one message to the browser extension's helper, as a browser would."""
        import struct
        script = os.path.join(os.path.dirname(SCRIPT), "browser", "omameme-host")
        raw = json.dumps(message).encode()
        done = subprocess.run([sys.executable, script], input=struct.pack("=I", len(raw)) + raw,
                              env=self.env, capture_output=True)
        (length,) = struct.unpack("=I", done.stdout[:4])
        return json.loads(done.stdout[4:4 + length])

    def test_browser_helper_saves_what_the_extension_sends(self):
        import base64
        sent = {"url": "", "name": "<b>from the web<b>.png", "data": base64.b64encode(PNG + b"web").decode()}
        self.assertEqual(self.host(sent), {"ok": True, "message": "Saved to Omameme", "name": "bfrom the webb.png"})
        self.assertEqual(self.host(sent)["message"], "Already in Omameme")
        self.assertFalse(self.host({"url": "blob:https://example.invalid/1", "name": "x"})["ok"])
        self.assertFalse(self.host({"url": "", "data": "not base64!"})["ok"])
        site = Site({"/w.gif": (200, {}, GIF)})
        try:
            # What the browser fetched was a login page; the address still works.
            page = base64.b64encode(b"<html>sign in</html>").decode()
            self.assertEqual(self.host({"url": site.url + "/w.gif", "name": "w.gif", "data": page})["name"], "w.gif")
        finally:
            site.close()
        with open(self.clip + ".notified") as handle:
            lines = handle.read().splitlines()
        self.assertEqual(len(lines), 5)
        self.assertTrue(all("<" not in line for line in lines))

    def test_new_settings(self):
        config = self.run_cli("config", "get")["config"]
        self.assertEqual((config["confirm_delete"], config["popout_corner"]), (True, "top-right"))
        self.assertFalse(self.run_cli("config", "set", "confirm_delete", "off")["config"]["confirm_delete"])
        self.assertEqual(self.run_cli("config", "set", "popout_corner", "bottom-left")["config"]
                         ["popout_corner"], "bottom-left")
        self.run_cli("config", "set", "popout_corner", "middle", ok=False)

    def test_an_index_from_1_0_is_upgraded_in_place(self):
        import sqlite3
        path = self.put("old.png", b"old")
        data = os.path.join(self.env["XDG_DATA_HOME"], "omameme")
        os.makedirs(data)
        db = sqlite3.connect(os.path.join(data, "memes.db"))
        db.executescript("""
            CREATE TABLE memes (id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, hash TEXT NOT NULL,
              kind TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
              missing INTEGER NOT NULL DEFAULT 0, added_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
            CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, last_used INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE meme_tags (meme_id INTEGER NOT NULL, tag_id INTEGER NOT NULL, PRIMARY KEY (meme_id, tag_id)) WITHOUT ROWID;
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        """)
        info = os.stat(path)
        import hashlib
        db.execute("INSERT INTO memes (path, hash, kind, size, mtime_ns, added_at, updated_at) VALUES (?,?,?,?,?,1,1)",
                   (path, hashlib.sha256(PNG + b"old").hexdigest(), "image", info.st_size, info.st_mtime_ns))
        db.execute("INSERT INTO tags (name) VALUES ('vintage')")
        db.execute("INSERT INTO meme_tags VALUES (1, 1)")
        db.commit()
        db.close()
        meme = self.run_cli("sync")["memes"][0]
        self.assertEqual((meme["name"], meme["tags"], meme["uses"], meme["copies"]), ("old.png", ["vintage"], 0, 1))
        self.run_cli("trash", meme["id"])
        self.run_cli("undo")
        self.assertEqual(self.memes()[0]["tags"], ["vintage"])


if __name__ == "__main__":
    unittest.main()
