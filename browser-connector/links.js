export const facebookPermissions = [
  "https://facebook.com/*", "https://www.facebook.com/*", "https://m.facebook.com/*"
];
const hosts = new Set(["facebook.com", "www.facebook.com", "m.facebook.com"]);
export function listingUrl(raw) {
  if (typeof raw !== "string" || raw.length > 4096) return null;
  let url;
  try { url = new URL(raw); } catch { return null; }
  if (url.protocol !== "https:" || !hosts.has(url.host) || url.username || url.password) return null;
  const item = /^\/marketplace\/item\/([0-9]{1,30})\/?$/.exec(url.pathname);
  return item ? `https://www.facebook.com/marketplace/item/${item[1]}/` : null;
}
export async function readListing(tabId) {
  try {
    const [frame] = await chrome.scripting.executeScript({target: {tabId}, files: ["content.js"]});
    const text = frame?.result?.text;
    return typeof text === "string" ? text.slice(0, 60000) : "";
  } catch { return ""; }
}
export async function deliver(path, key, data = {}) {
  if (!/^[-_A-Za-z0-9]{32}$/.test(key) || !["/pair", "/marketplace"].includes(path)) return false;
  try {
    const response = await fetch("http://127.0.0.1:43691" + path, {
      method: "POST", headers: {"Content-Type": "application/json", "X-CarScout-Key": key},
      credentials: "omit", redirect: "error", cache: "no-store",
      body: JSON.stringify(data), signal: AbortSignal.timeout(2200)
    });
    return response.status === 204;
  } catch { return false; }
}
