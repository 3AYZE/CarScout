import {deliver, facebookPermissions, listingUrl, readListing} from "./links.js";

// Retry only a currently active listing; never keep a failed listing URL in storage.
const retryPrefix = "carscout-marketplace-retry-";
const maxRetries = 3;
let last = null;
const inFlight = new Set();

async function clearRetries() {
  await Promise.all(Array.from({length:maxRetries}, (_, i) => chrome.alarms.clear(retryPrefix + (i+1))));
}

async function consider(tab, attempt = 0) {
  if (!tab?.active || tab.incognito || tab.status !== "complete") return;
  const url = listingUrl(tab.url);
  if (!url || inFlight.has(url) || (last?.url === url && Date.now() - last.when < 3500)) return;
  inFlight.add(url);
  try {
    const {pairingKey} = await chrome.storage.local.get("pairingKey");
    if (!pairingKey) { await clearRetries(); return; }
    if (!await chrome.permissions.contains({origins: facebookPermissions})) { await clearRetries(); return; }
    const text = await readListing(tab.id);
    if (await deliver("/marketplace", pairingKey, text ? {url, text} : {url})) {
      last = {url, when: Date.now()};
      await clearRetries();
    } else if (attempt < maxRetries) {
      // Alarm state survives service-worker suspension. The retry number is
      // encoded in its name, not a stored browsing record.
      await clearRetries();
      await chrome.alarms.create(retryPrefix + (attempt+1), {delayInMinutes: 0.5});
    }
  } finally {
    inFlight.delete(url);
  }
}

async function considerActive(attempt = 0) {
  const [tab] = await chrome.tabs.query({active: true, lastFocusedWindow: true});
  await consider(tab, attempt);
}

chrome.tabs.onUpdated.addListener((_id, change, tab) => {
  if (change.url || change.status === "complete") void consider(tab).catch(() => {});
});
chrome.tabs.onActivated.addListener(({tabId}) => {
  void chrome.tabs.get(tabId).then(consider).catch(() => {});
});
chrome.windows.onFocusChanged.addListener(id => {
  if (id !== chrome.windows.WINDOW_ID_NONE) void considerActive().catch(() => {});
});
chrome.runtime.onMessage.addListener(msg => {
  if (msg === "paired") void considerActive().catch(() => {});
  if (msg === "disconnected") { last = null; void clearRetries().catch(() => {}); }
});
chrome.alarms.onAlarm.addListener(({name}) => {
  const attempt = Number(name.slice(retryPrefix.length));
  if (name.startsWith(retryPrefix) && Number.isInteger(attempt) && attempt >= 1 && attempt <= maxRetries) {
    void considerActive(attempt).catch(() => {});
  }
});
