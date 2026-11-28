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


class MemesTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="memes-test-")
        self.base = os.path.join(self.root, "Memes")
        self.env = dict(os.environ)
        self.env["HOME"] = self.root
        self.env["XDG_CONFIG_HOME"] = os.path.join(self.root, "config")
        self.env["XDG_DATA_HOME"] = os.path.join(self.root, "data")
        self.env["XDG_CACHE_HOME"] = os.path.join(self.root, "cache")
        # No thumbnailers: scans stay fast and need nothing installed.
        self.env["PATH"] = os.path.dirname(sys.executable)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run_cli(self, *args, ok=True):
        done = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", SCRIPT] + [str(a) for a in args],
            env=self.env, capture_output=True, text=True, encoding="utf-8")
        result = json.loads(done.stdout)
        self.assertEqual(result.get("ok"), ok, done.stdout + done.stderr)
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


if __name__ == "__main__":
    unittest.main()
