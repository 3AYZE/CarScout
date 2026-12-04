import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import test from "node:test";

const folder = new URL("../browser-connector/", import.meta.url);
const load = name => readFile(new URL(name, folder), "utf8");
const dataUrl = text => "data:text/javascript;base64," + Buffer.from(text).toString("base64");
const linkModule = dataUrl(await load("links.js"));
const {listingUrl, deliver} = await import(linkModule);

test("only canonical individual Marketplace URLs survive; tracking is removed", () => {
  assert.equal(listingUrl("https://m.facebook.com/marketplace/item/123/?tracking=secret#foo"),
    "https://www.facebook.com/marketplace/item/123/");
  for (const url of [
    "https://www.facebook.com/marketplace", "https://www.facebook.com/marketplace/category/cars/",
    "https://www.facebook.com/messages", "https://example.com/marketplace/item/123/",
    "https://facebook.com.attacker.invalid/marketplace/item/123/",
    "http://facebook.com/marketplace/item/123/", "https://user@facebook.com/marketplace/item/123/"
  ]) assert.equal(listingUrl(url), null);
});

test("manifest has no page access scripts, tab history or cookie permission", async () => {
  const manifest = JSON.parse(await load("manifest.json"));
  assert.equal(manifest.content_scripts, undefined);
  assert.deepEqual(manifest.permissions, ["storage"]);
  assert.deepEqual(manifest.host_permissions, ["http://127.0.0.1/*"]);
  assert.equal(manifest.optional_host_permissions.length, 3);
});

test("only active non-private listing tabs are forwarded, deduplicated and opt-in", async () => {
  const handlers = {};
  const events = name => ({ addListener: fn => { handlers[name] = fn; } });
  const sent = [];
  let pairingKey;
  globalThis.chrome = {
    storage: {local:{get: async () => ({pairingKey})}},
    tabs: {onUpdated: events("updated"), onActivated:events("activated")},
    windows: {onFocusChanged:events("focus")},
    runtime: {onMessage:events("message")}
  };
  globalThis.fetch = async (url, opts) => {
    sent.push({url, opts});
    return {status:204};
  };
  const drain = () => new Promise(resolve => setImmediate(resolve));
  await import(dataUrl((await load("worker.js")).replace('"./links.js"', JSON.stringify(linkModule))));
  const url = "https://www.facebook.com/marketplace/item/42/#private";
  handlers.updated(1, {url}, {url, active:true});
  await drain();
  assert.equal(sent.length, 0);
  pairingKey = "a".repeat(32);
  handlers.updated(1, {url}, {url, active:false});
  handlers.updated(1, {url}, {url, active:true, incognito:true});
  handlers.updated(1, {url:"https://facebook.com/marketplace/"}, {url:"https://facebook.com/marketplace/", active:true});
  await drain();
  assert.equal(sent.length, 0);
  handlers.updated(1, {url}, {url, active:true});
  await drain();
  handlers.updated(1, {status:"complete"}, {url, active:true});
  await drain();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].url, "http://127.0.0.1:43691/marketplace");
  assert.deepEqual(JSON.parse(sent[0].opts.body), {url:"https://www.facebook.com/marketplace/item/42/"});
  assert.equal(sent[0].opts.credentials, "omit");
  assert.equal(await deliver("https://facebook.com", pairingKey), false);
});
