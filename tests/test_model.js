#!/usr/bin/env node
// Tests for MemeModel.js under plain node:  node tests/test_model.js
//
// The file is a QML JavaScript library, so its `.pragma` line is dropped
// before it is evaluated.

const assert = require("assert")
const fs = require("fs")
const path = require("path")

const source = fs.readFileSync(path.join(__dirname, "..", "MemeModel.js"), "utf8")
  .replace(/^\.pragma.*$/m, "")
const module_ = { exports: {} }
new Function("module", source)(module_)
const M = module_.exports

const memes = [
  { id: 1, name: "Drake.png", dir: "", inBase: true, tags: ["reaction", "drake"] },
  { id: 2, name: "cat-jump.mp4", dir: "cats", inBase: true, tags: ["cat"] },
  { id: 3, name: "reaction-guy.gif", dir: "people", inBase: true, tags: [] },
  { id: 4, name: "outside.png", dir: "/tmp/elsewhere", inBase: false, tags: ["cat", "reaction"] },
]
const ids = (list) => list.map((m) => m.id)

// Filtering by name, folder, and tag; every word must match.
assert.deepStrictEqual(ids(M.filter(memes, "", 0)), [1, 2, 3, 4])
assert.deepStrictEqual(ids(M.filter(memes, "DRAKE", 0)), [1])
assert.deepStrictEqual(ids(M.filter(memes, "cat", 0)), [2, 4])
assert.deepStrictEqual(ids(M.filter(memes, "reaction", 0)), [1, 3, 4])
assert.deepStrictEqual(ids(M.filter(memes, "#reaction", 0)), [1, 4])
assert.deepStrictEqual(ids(M.filter(memes, "#cat jump", 0)), [2])
assert.deepStrictEqual(ids(M.filter(memes, "#", 0)), [1, 2, 3, 4])
assert.deepStrictEqual(ids(M.filter(memes, "people", 0)), [3])
assert.deepStrictEqual(ids(M.filter(memes, "zzz", 0)), [])
assert.deepStrictEqual(ids(M.filter(memes, "", 2)), [1, 2])

// Tags are lowercase, with dashes for spaces and no markup characters.
assert.strictEqual(M.normalizeTag("  #Hot Take "), "hot-take")
assert.strictEqual(M.normalizeTag('<img src="x">'), "img-src=x")
assert.strictEqual(M.normalizeTag("x".repeat(49)), "")

// Suggestions: prefix matches first, then substring, minus tags already worn.
const known = [{ name: "reaction", count: 9 }, { name: "cat", count: 5 }, { name: "overreaction", count: 2 }, { name: "react", count: 1 }]
assert.deepStrictEqual(M.suggestions(known, "", [], 8), ["reaction", "cat", "overreaction", "react"])
assert.deepStrictEqual(M.suggestions(known, "REA", [], 8), ["reaction", "react", "overreaction"])
assert.deepStrictEqual(M.suggestions(known, "rea", ["reaction"], 8), ["react", "overreaction"])
assert.deepStrictEqual(M.suggestions(known, "", [], 2), ["reaction", "cat"])

// Names.
assert.strictEqual(M.stem("a.b.png"), "a.b")
assert.strictEqual(M.extension("a.b.png"), ".png")
assert.strictEqual(M.stem(".hidden"), ".hidden")
assert.strictEqual(M.fileUrl("/home/me/My Memes/50% #1?.png"), "file:///home/me/My%20Memes/50%25%20%231%3F.png")
assert.strictEqual(M.formatTime(65400), "1:05")

// Loose files in the meme folder sort first, files outside it last.
const sorted = M.sortMemes([memes[3], memes[1], memes[2], memes[0]])
assert.deepStrictEqual(ids(sorted), [1, 2, 3, 4])
const renamed = M.withMeme(memes, { id: 2, name: "a.mp4", dir: "", inBase: true, tags: [] })
assert.deepStrictEqual(ids(renamed), [2, 1, 3, 4])

// What comes back from the backend is treated as untrusted: wrong types and
// relative paths are dropped, long strings are cut, markup stays plain text.
const clean = M.sanitize({
  base_dir: "/home/me/Memes",
  missing: "3",
  memes: [
    { id: 7, path: "/home/me/Memes/<b>x</b>.png", name: "<b>x</b>.png", dir: "", in_base: true,
      kind: "image", tags: ["<img src=x>", "ok"], preview: "relative.png", size: 10, hash: "h" },
    { id: 8, path: "relative/path.png", name: "bad.png" },
    null,
    { id: 9, path: "/v.mp4", name: "n".repeat(999), kind: "video", tags: "nope", preview: "/t.jpg" },
  ],
  tags: [{ name: "ok", count: 2 }, { name: "" }, null],
})
assert.deepStrictEqual(ids(clean.memes), [7, 9])
assert.strictEqual(clean.memes[0].name, "<b>x</b>.png")
assert.strictEqual(clean.memes[0].preview, "")
assert.strictEqual(clean.memes[1].name.length, 255)
assert.strictEqual(clean.memes[1].preview, "/t.jpg")
assert.deepStrictEqual(clean.memes[1].tags, [])
assert.deepStrictEqual(clean.tags, [{ name: "ok", count: 2 }])
assert.strictEqual(clean.missing, 3)
assert.strictEqual(M.sanitizeOne({ id: 1, path: "nope" }), null)

// Recently used memes come first in the popout; the rest keep their order.
const used = [
  { id: 1, lastUsed: 0, uses: 0 }, { id: 2, lastUsed: 50, uses: 1 },
  { id: 3, lastUsed: 0, uses: 0 }, { id: 4, lastUsed: 90, uses: 7 }, { id: 5, lastUsed: 50, uses: 3 },
]
assert.deepStrictEqual(ids(M.byUse(used)), [4, 5, 2, 1, 3])

// :dupes and :untagged ask about the meme rather than match its text.
const pile = [
  { id: 1, name: "a.png", dir: "", path: "/m/a.png", hash: "bb", copies: 2, tags: ["x"] },
  { id: 2, name: "z.png", dir: "", path: "/m/z.png", hash: "aa", copies: 2, tags: [] },
  { id: 3, name: "c.png", dir: "", path: "/m/c.png", hash: "cc", copies: 1, tags: [] },
  { id: 4, name: "b.png", dir: "", path: "/m/b.png", hash: "bb", copies: 2, tags: [] },
  { id: 5, name: "y.png", dir: "", path: "/m/y.png", hash: "aa", copies: 2, tags: ["x"] },
]
assert.deepStrictEqual(ids(M.filter(pile, ":dupes", 0)), [5, 2, 1, 4])
assert.deepStrictEqual(ids(M.filter(pile, ":du", 0)), [5, 2, 1, 4])
assert.deepStrictEqual(ids(M.filter(pile, ":untagged", 0)), [2, 3, 4])
assert.deepStrictEqual(ids(M.filter(pile, ":dupes :untagged", 0)), [2, 4])
assert.deepStrictEqual(ids(M.filter(pile, ":dupes #x", 0)), [5, 1])
assert.deepStrictEqual(ids(M.filter(pile, ":", 0)), [])
assert.strictEqual(M.keyword(":nonsense"), "")

// Markup-shaped names stay text on their way into a notification.
assert.strictEqual(M.escapeMarkup('<img src="https://example.invalid/t">&'),
  '&lt;img src="https://example.invalid/t"&gt;&amp;')
assert.strictEqual(M.escapeMarkup(undefined), "")

// New fields from the backend are typed and bounded like the rest.
const counted = M.sanitize({ duplicates: "2", memes: [
  { id: 1, path: "/a.png", uses: "3", last_used: 99, copies: 2 },
  { id: 2, path: "/b.png", uses: -5, last_used: "junk", copies: 0 },
] })
assert.deepStrictEqual(counted.memes.map((m) => [m.uses, m.lastUsed, m.copies]), [[3, 99, 2], [0, 0, 1]])
assert.strictEqual(counted.duplicates, 2)

console.log("MemeModel.js: all tests passed")
