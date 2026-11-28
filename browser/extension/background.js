// Adds "Add to Omameme" to the right-click menu of pictures, videos, and
// links, and hands what was clicked to the Omameme helper on this computer.
//
// The browser fetches the file itself when it can, so pictures that need the
// page's login or cookies still arrive; otherwise the helper is given the
// address and downloads it. The helper saves it, skips anything already in
// the meme folder, and shows the desktop notification.

const HOST = "io.github.cd_4.omameme";
const MENU = "add-to-omameme";
// Larger files are left for the helper to download by address.
const MAX_INLINE_BYTES = 48 * 1024 * 1024;
const api = typeof browser !== "undefined" ? browser : chrome;

function createMenu() {
  api.contextMenus.removeAll(() => {
    api.contextMenus.create({
      id: MENU,
      title: "Add to Omameme",
      contexts: ["image", "video", "link"],
    });
  });
}

api.runtime.onInstalled.addListener(createMenu);
api.runtime.onStartup.addListener(createMenu);

function nameFrom(url) {
  try {
    const last = new URL(url).pathname.split("/").pop() || "";
    return decodeURIComponent(last).slice(0, 200);
  } catch (error) {
    return "";
  }
}

function toBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(reader.error);
    // A data URL is "data:<type>;base64,<payload>"; only the payload is sent.
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
    reader.readAsDataURL(blob);
  });
}

function send(message) {
  try {
    if (typeof browser !== "undefined") {
      browser.runtime.sendNativeMessage(HOST, message).catch(() => {});
    } else {
      chrome.runtime.sendNativeMessage(HOST, message, () => void chrome.runtime.lastError);
    }
  } catch (error) {
    // The helper is not installed; there is nobody to tell.
  }
}

async function save(url) {
  const message = { url: /^https?:/i.test(url) ? url : "", name: nameFrom(url) };
  try {
    const response = await fetch(url, { credentials: "include" });
    if (response.ok) {
      const blob = await response.blob();
      if (blob.size > 0 && blob.size <= MAX_INLINE_BYTES) message.data = await toBase64(blob);
    }
  } catch (error) {
    // Not reachable from here; the helper tries the address itself.
  }
  if (message.data || message.url) send(message);
}

api.contextMenus.onClicked.addListener((info) => {
  if (info.menuItemId !== MENU) return;
  // On a picture that is also a link, the picture is what was pointed at.
  const url = info.srcUrl || info.linkUrl;
  if (url) save(url);
});
