import {deliver, facebookPermissions} from "./links.js";

const code = document.querySelector("#code");
const connect = document.querySelector("#connect");
const disconnect = document.querySelector("#disconnect");
const status = document.querySelector("#status");

async function render() {
  const {pairingKey} = await chrome.storage.local.get("pairingKey");
  disconnect.hidden = !pairingKey;
  status.textContent = pairingKey
    ? "Paired. Keep CarScout open and open a Marketplace item."
    : "Open CarScout → Import a listing → Set up Marketplace auto-detect.";
}
connect.addEventListener("click", async () => {
  const key = code.value.trim();
  if (!/^[-_A-Za-z0-9]{32}$/.test(key)) {
    status.textContent = "Paste the pairing code from CarScout.";
    return;
  }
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
  } finally { connect.disabled = false; }
});
disconnect.addEventListener("click", async () => {
  await chrome.storage.local.remove("pairingKey");
  await chrome.permissions.remove({origins: facebookPermissions});
  code.value = "";
  await render();
});
void render();
