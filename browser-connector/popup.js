import {deliver, facebookPermissions, listingUrl, readListing} from "./links.js";

const code = document.querySelector("#code");
const connect = document.querySelector("#connect");
const disconnect = document.querySelector("#disconnect");
const sendCurrent = document.querySelector("#sendCurrent");
const status = document.querySelector("#status");
let revision = 0;

async function activeListing() {
  const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
  return tab?.incognito ? null : listingUrl(tab?.url);
}

async function render() {
  const generation = ++revision;
  const {pairingKey} = await chrome.storage.local.get("pairingKey");
  if (generation !== revision) return;
  disconnect.hidden = !pairingKey;
  sendCurrent.hidden = !pairingKey;
  sendCurrent.disabled = true;
  if (!pairingKey) {
    status.textContent = "Open CarScout → Facebook Marketplace → Set up browser auto-detect.";
    return;
  }
  status.textContent = "Checking connection to CarScout…";
  const [permitted, online, url] = await Promise.all([
    chrome.permissions.contains({origins: facebookPermissions}),
    deliver("/pair", pairingKey),
    activeListing()
  ]);
  if (generation !== revision) return;
  sendCurrent.disabled = !(permitted && online && url);
  if (!online) {
    status.textContent = "CarScout isn’t reachable. Open it and check that auto-detect is on.";
  } else if (!permitted) {
    status.textContent = "Connected to CarScout, but Facebook access is off. Reconnect to enable it.";
  } else if (url) {
    status.textContent = "Connected. CarScout can review this listing.";
  } else {
    status.textContent = "Connected. Open an individual Marketplace listing to send its link.";
  }
}

connect.addEventListener("click", async () => {
  const key = code.value.trim();
  if (!/^[-_A-Za-z0-9]{32}$/.test(key)) {
    status.textContent = "Paste the pairing code from CarScout.";
    return;
  }
  ++revision;
  connect.disabled = true;
  try {
    if (!await chrome.permissions.request({origins: facebookPermissions})) {
      status.textContent = "Facebook tab access wasn’t granted.";
      return;
    }
    if (!await deliver("/pair", key)) {
      const {pairingKey} = await chrome.storage.local.get("pairingKey");
      if (!pairingKey) await chrome.permissions.remove({origins: facebookPermissions});
      status.textContent = "Couldn’t connect. Enable detection in CarScout and check the code.";
      return;
    }
    await chrome.storage.local.set({pairingKey: key});
    code.value = "";
    await render();
    void chrome.runtime.sendMessage("paired").catch(() => {});
  } catch {
    status.textContent = "Couldn’t connect. Reopen the connector and try again.";
  } finally { connect.disabled = false; }
});

sendCurrent.addEventListener("click", async () => {
  const generation = ++revision;
  sendCurrent.disabled = true;
  const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
  const [{pairingKey}, url] = await Promise.all([chrome.storage.local.get("pairingKey"), activeListing()]);
  if (generation !== revision) return;
  if (!pairingKey || !url) {
    status.textContent = "Open an individual Marketplace listing first.";
    return;
  }
  const text = await readListing(tab.id);
  if (generation !== revision) return;
  const sent = await deliver("/marketplace", pairingKey, text ? {url, text} : {url});
  if (generation !== revision) return;
  sendCurrent.disabled = false;
  status.textContent = sent
    ? "Listing sent. CarScout opens the import form."
    : "Couldn’t send the link. Check that CarScout is open and auto-detect is on.";
});

disconnect.addEventListener("click", async () => {
  ++revision;
  sendCurrent.disabled = true;
  await chrome.storage.local.remove("pairingKey");
  void chrome.runtime.sendMessage("disconnected").catch(() => {});
  await chrome.permissions.remove({origins: facebookPermissions});
  code.value = "";
  await render();
});
void render().catch(() => { status.textContent = "Couldn’t check the connection. Reopen the connector to retry."; });
