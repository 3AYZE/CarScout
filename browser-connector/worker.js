import {deliver, listingUrl} from "./links.js";

let last = null;
let inFlight = null;

async function consider(tab) {
  if (!tab?.active || tab.incognito) return;
  const url = listingUrl(tab.url);
  if (!url || inFlight === url || (last?.url === url && Date.now() - last.when < 3500)) return;
  const {pairingKey} = await chrome.storage.local.get("pairingKey");
  if (!pairingKey || inFlight === url) return;
  inFlight = url;
  try {
    if (await deliver("/marketplace", pairingKey, {url})) last = {url, when: Date.now()};
  } finally {
    if (inFlight === url) inFlight = null;
  }
}

async function considerActive() {
  const [tab] = await chrome.tabs.query({active: true, lastFocusedWindow: true});
  await consider(tab);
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
});
