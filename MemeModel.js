.pragma library

// Pure helpers shared by the search panel and the manager. No QML types, so
// tests/test_model.js can run them under plain node.

var MAX_TAG_LENGTH = 48

function tokens(query) {
  return String(query || "").toLowerCase().split(/\s+/).filter(function(t) { return t !== "" && t !== "#" })
}

// The filter words that ask a question about a meme instead of matching its
// text: ":dupes" and ":untagged". Any unambiguous start of one works (":du").
function keyword(word) {
  if (word.charAt(0) !== ":" || word.length < 2) return ""
  if (":dupes".indexOf(word) === 0 || ":duplicates".indexOf(word) === 0) return "dupes"
  if (":untagged".indexOf(word) === 0) return "untagged"
  return ""
}

function asksForDupes(words) {
  for (var i = 0; i < words.length; i++) if (keyword(words[i]) === "dupes") return true
  return false
}

// Every word must match. A word matches a file name, its folder, or a tag;
// one starting with # matches tags only.
function matches(meme, words) {
  var name = String(meme.name || "").toLowerCase()
  var dir = String(meme.dir || "").toLowerCase()
  var tags = meme.tags || []
  for (var i = 0; i < words.length; i++) {
    var word = words[i]
    var asks = keyword(word)
    if (asks === "dupes") {
      if (!(meme.copies > 1)) return false
      continue
    }
    if (asks === "untagged") {
      if (tags.length > 0) return false
      continue
    }
    var tagOnly = word.charAt(0) === "#"
    if (tagOnly) word = word.slice(1)
    var hit = false
    for (var t = 0; t < tags.length && !hit; t++) hit = String(tags[t]).indexOf(word) !== -1
    if (!hit && !tagOnly) hit = name.indexOf(word) !== -1 || dir.indexOf(word) !== -1
    if (!hit) return false
  }
  return true
}

function filter(memes, query, limit) {
  var words = tokens(query)
  var out = []
  var max = limit > 0 ? limit : memes.length
  for (var i = 0; i < memes.length && out.length < max; i++) {
    if (words.length === 0 || matches(memes[i], words)) out.push(memes[i])
  }
  // Copies of the same picture next to each other, to compare and cull.
  if (asksForDupes(words)) {
    out.sort(function(a, b) {
      if (a.hash !== b.hash) return a.hash < b.hash ? -1 : 1
      return a.path < b.path ? -1 : (a.path > b.path ? 1 : 0)
    })
  }
  return out
}

// For picking a meme to send: the ones used most recently first, then the
// rest in their usual order.
function byUse(memes) {
  var used = []
  var rest = []
  for (var i = 0; i < memes.length; i++) (memes[i].lastUsed > 0 ? used : rest).push(memes[i])
  used.sort(function(a, b) {
    if (a.lastUsed !== b.lastUsed) return b.lastUsed - a.lastUsed
    return b.uses - a.uses
  })
  return used.concat(rest)
}

// Text bound for a desktop notification, whose body a notification daemon may
// read as markup. A file name taken from a link must stay text.
function escapeMarkup(text) {
  return String(text === undefined || text === null ? "" : text)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
}

// What memes.py will store for a typed tag: lowercase, dashes for spaces.
function normalizeTag(text) {
  var tag = String(text || "").trim().replace(/^#+/, "").toLowerCase().split(/\s+/).join("-")
  tag = tag.replace(/[<>&"'\u0000-\u001f]/g, "")
  return tag.length > MAX_TAG_LENGTH ? "" : tag
}

// Known tags to offer for what has been typed: those starting with it, then
// those containing it, most used first, without the ones already on the meme.
function suggestions(allTags, typed, existing, limit) {
  var needle = normalizeTag(typed)
  var have = {}
  for (var e = 0; e < (existing || []).length; e++) have[existing[e]] = true
  var starts = []
  var contains = []
  for (var i = 0; i < (allTags || []).length; i++) {
    var name = String(allTags[i].name || "")
    if (!name || have[name]) continue
    var at = needle === "" ? 0 : name.indexOf(needle)
    if (at === 0) starts.push(name)
    else if (at > 0) contains.push(name)
  }
  return starts.concat(contains).slice(0, limit > 0 ? limit : 8)
}

function stem(name) {
  var text = String(name || "")
  var dot = text.lastIndexOf(".")
  return dot > 0 ? text.slice(0, dot) : text
}

function extension(name) {
  var text = String(name || "")
  var dot = text.lastIndexOf(".")
  return dot > 0 ? text.slice(dot) : ""
}

function indexOfId(memes, id) {
  for (var i = 0; i < memes.length; i++) if (memes[i].id === id) return i
  return -1
}

// The order memes.py lists in: loose files in the meme folder first, then by
// folder and name.
function sortMemes(memes) {
  function key(m) { return (m.inBase ? "0" : "1") + "\u0000" + m.dir.toLowerCase() + "\u0000" + m.name.toLowerCase() }
  return memes.slice().sort(function(a, b) {
    var ka = key(a), kb = key(b)
    return ka < kb ? -1 : (ka > kb ? 1 : 0)
  })
}

// memes with one of them replaced by its updated self (or added), in order.
function withMeme(memes, meme) {
  var out = []
  var found = false
  for (var i = 0; i < memes.length; i++) {
    if (memes[i].id === meme.id) { out.push(meme); found = true }
    else out.push(memes[i])
  }
  if (!found) out.push(meme)
  return sortMemes(out)
}

function sanitizeOne(raw) {
  var list = sanitize({ memes: [raw] }).memes
  return list.length > 0 ? list[0] : null
}

function fileUrl(path) {
  if (!path) return ""
  return "file://" + String(path).split("/").map(encodeURIComponent).join("/")
}

function formatSize(bytes) {
  var n = Number(bytes) || 0
  if (n < 1024) return n + " B"
  if (n < 1024 * 1024) return (n / 1024).toFixed(0) + " KB"
  if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + " MB"
  return (n / 1024 / 1024 / 1024).toFixed(2) + " GB"
}

function formatTime(ms) {
  var total = Math.max(0, Math.floor((Number(ms) || 0) / 1000))
  var minutes = Math.floor(total / 60)
  var seconds = total % 60
  return minutes + ":" + (seconds < 10 ? "0" : "") + seconds
}

// Keep only what the UI shows, with types and lengths it can rely on.
function sanitize(result) {
  var memes = []
  var raw = result && Array.isArray(result.memes) ? result.memes : []
  for (var i = 0; i < raw.length && memes.length < 20000; i++) {
    var m = raw[i]
    if (!m || typeof m.path !== "string" || m.path.charAt(0) !== "/") continue
    var tags = []
    var rawTags = Array.isArray(m.tags) ? m.tags : []
    for (var t = 0; t < rawTags.length && tags.length < 64; t++) {
      var tag = String(rawTags[t]).slice(0, MAX_TAG_LENGTH)
      if (tag) tags.push(tag)
    }
    memes.push({
      id: Number(m.id) || 0,
      path: m.path,
      name: String(m.name || "").slice(0, 255),
      dir: String(m.dir || "").slice(0, 4096),
      inBase: m.in_base === true,
      kind: m.kind === "video" ? "video" : "image",
      animated: m.animated === true,
      size: Number(m.size) || 0,
      hash: String(m.hash || "").slice(0, 64),
      tags: tags,
      preview: typeof m.preview === "string" && m.preview.charAt(0) === "/" ? m.preview : "",
      uses: Math.max(0, Number(m.uses) || 0),
      lastUsed: Math.max(0, Number(m.last_used) || 0),
      copies: Math.max(1, Number(m.copies) || 1)
    })
  }
  var allTags = []
  var rawAll = result && Array.isArray(result.tags) ? result.tags : []
  for (var a = 0; a < rawAll.length && allTags.length < 5000; a++) {
    var name = String(rawAll[a] && rawAll[a].name || "").slice(0, MAX_TAG_LENGTH)
    if (name) allTags.push({ name: name, count: Number(rawAll[a].count) || 0 })
  }
  return {
    memes: memes,
    tags: allTags,
    baseDir: String(result && result.base_dir || ""),
    missing: Number(result && result.missing) || 0,
    duplicates: Number(result && result.duplicates) || 0
  }
}

if (typeof module !== "undefined") {
  module.exports = {
    tokens: tokens, matches: matches, filter: filter, normalizeTag: normalizeTag,
    suggestions: suggestions, stem: stem, extension: extension, indexOfId: indexOfId,
    fileUrl: fileUrl, byUse: byUse, escapeMarkup: escapeMarkup, keyword: keyword, sortMemes: sortMemes, withMeme: withMeme, sanitizeOne: sanitizeOne, formatSize: formatSize, formatTime: formatTime, sanitize: sanitize
  }
}
