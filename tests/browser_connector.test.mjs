import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import test from "node:test";

const folder = new URL("../browser-connector/", import.meta.url);
const load = name => readFile(new URL(name, folder), "utf8");
const dataUrl = text => "data:text/javascript;base64," + Buffer.from(text).toString("base64");
const linkModule = dataUrl(await load("links.js"));
const {listingUrl, deliver, readListing} = await import(linkModule);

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

test("manifest injects the reader only on demand and has no cookie or history permission", async () => {
  const manifest = JSON.parse(await load("manifest.json"));
  assert.equal(manifest.content_scripts, undefined);
  assert.deepEqual(manifest.permissions, ["storage", "alarms", "scripting"]);
  assert.deepEqual(manifest.host_permissions, ["http://127.0.0.1/*"]);
  assert.equal(manifest.optional_host_permissions.length, 3);
  assert.match(await load("content.js"), /innerText/);
});

test("only active non-private listing tabs are forwarded, deduplicated and opt-in", async () => {
  const handlers = {};
  const events = name => ({ addListener: fn => { handlers[name] = fn; } });
  const sent = [];
  let pairingKey;
  globalThis.chrome = {
    storage: {local:{get: async () => ({pairingKey})}},
    permissions: {contains: async () => true},
    scripting: {executeScript: async () => [{result: {text: "2020 Toyota Camry\n$18,000\nSeller's description\nClean title"}}]},
    tabs: {onUpdated: events("updated"), onActivated:events("activated")},
    windows: {onFocusChanged:events("focus")},
    runtime: {onMessage:events("message")},
    alarms: {onAlarm:events("alarm"), clear:async()=>true, create:async()=>{}}
  };
  globalThis.fetch = async (url, opts) => {
    sent.push({url, opts});
    return {status:204};
  };
  const drain = () => new Promise(resolve => setImmediate(resolve));
  await import(dataUrl((await load("worker.js")).replace('"./links.js"', JSON.stringify(linkModule))));
  const url = "https://www.facebook.com/marketplace/item/42/#private";
  handlers.updated(1, {url}, {url, active:true, status:"loading"});
  await drain();
  assert.equal(sent.length, 0);
  pairingKey = "a".repeat(32);
  handlers.updated(1, {url}, {url, active:true, status:"complete"});
  await drain();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].url, "http://127.0.0.1:43691/marketplace");
  assert.deepEqual(JSON.parse(sent[0].opts.body), {
    url:"https://www.facebook.com/marketplace/item/42/",
    text:"2020 Toyota Camry\n$18,000\nSeller's description\nClean title"
  });
  assert.equal(sent[0].opts.credentials, "omit");
  // Duplicate complete events and non-listing, background or private tabs are ignored.
  handlers.updated(1, {status:"complete"}, {url, active:true, status:"complete"});
  handlers.updated(1, {url}, {url, active:false, status:"complete"});
  handlers.updated(1, {url}, {url, active:true, incognito:true, status:"complete"});
  handlers.updated(1, {url:"https://facebook.com/marketplace/"}, {url:"https://facebook.com/marketplace/", active:true, status:"complete"});
  await drain();
  assert.equal(sent.length, 1);
  assert.equal(await readListing(1), "2020 Toyota Camry\n$18,000\nSeller's description\nClean title");
  assert.equal(await deliver("https://facebook.com", pairingKey), false);
});

test("popup reports an offline pair and offers explicit send when online", async () => {
  const pairingKey = "b".repeat(32);
  const tab = {id: 7, active: true, url: "https://www.facebook.com/marketplace/item/24/?context=secret"};
  const drain = () => new Promise(resolve => setImmediate(resolve));
  let online = false;
  let nodes;
  const sent = [];
  globalThis.chrome = {
    storage: {local:{get: async () => ({pairingKey})}},
    permissions: {contains: async () => true},
    scripting: {executeScript: async () => [{result: {text: "2020 Toyota Camry\n$18,000"}}]},
    tabs: {query: async () => [tab]}
  };
  globalThis.fetch = async (url, opts) => {
    sent.push({url, opts});
    return {status:online ? 204 : 503};
  };
  const source = (await load("popup.js")).replace('"./links.js"', JSON.stringify(linkModule));
  async function popup(revision) {
    nodes = Object.fromEntries(["code","connect","disconnect","sendCurrent","status"].map(name =>
      [name, {listeners:{}, addEventListener(event, fn) { this.listeners[event] = fn; }}]));
    globalThis.document = {querySelector: selector => nodes[selector.slice(1)]};
    await import(dataUrl(source + "\n// test popup " + revision));
    await drain();
  }
  await popup(1);
  assert.match(nodes.status.textContent, /isn’t reachable/);
  assert.equal(nodes.sendCurrent.disabled, true);
  online = true;
  await popup(2);
  assert.match(nodes.status.textContent, /Connected/);
  assert.equal(nodes.sendCurrent.disabled, false);
  await nodes.sendCurrent.listeners.click();
  assert.deepEqual(JSON.parse(sent.at(-1).opts.body), {
    url:"https://www.facebook.com/marketplace/item/24/",
    text:"2020 Toyota Camry\n$18,000"
  });
  assert.match(nodes.status.textContent, /Listing sent/);
});

test("offline handoff retries the current listing, stops after three attempts, and honors disconnect", async () => {
  const handlers = {}, alarms = new Map(), sent = [];
  const event = name => ({addListener: fn => {handlers[name] = fn;}});
  let pairingKey = "c".repeat(32), online = false;
  let tab = {active:true, status:"complete", url:"https://www.facebook.com/marketplace/item/101/"};
  globalThis.chrome = {
    storage:{local:{get:async()=>({pairingKey})}},
    permissions:{contains:async()=>true},
    scripting:{executeScript:async()=>[{result:{text:""}}]},
    tabs:{onUpdated:event("updated"),onActivated:event("activated"),query:async()=>[tab]},
    windows:{onFocusChanged:event("focus")},runtime:{onMessage:event("message")},
    alarms:{onAlarm:event("alarm"),clear:async name=>alarms.delete(name),
      create:async(name,options)=>alarms.set(name,options)}
  };
  globalThis.fetch = async (_url, opts) => {sent.push(JSON.parse(opts.body).url);return {status:online?204:503};};
  const drain = () => new Promise(resolve=>setImmediate(resolve));
  await import(dataUrl((await load("worker.js")).replace('"./links.js"', JSON.stringify(linkModule)) + "\n// retry test"));
  async function fire() {
    const name = [...alarms.keys()][0];
    assert.ok(name);
    assert.equal(alarms.get(name).delayInMinutes,.5);
    alarms.delete(name);
    handlers.alarm({name});
    await drain();
  }
  handlers.updated(1,{url:tab.url},tab);
  await drain();
  assert.equal(sent.length,1);
  tab = {active:true,status:"complete",url:"https://www.facebook.com/marketplace/item/102/"};
  await fire();
  assert.equal(sent.at(-1),tab.url);
  await fire(); await fire();
  assert.equal(sent.length,4);
  assert.equal(alarms.size,0);
  handlers.updated(1,{url:tab.url},tab);
  await drain();
  online=true;
  await fire();
  assert.equal(alarms.size,0);
  tab={active:true,status:"complete",url:"https://www.facebook.com/marketplace/item/103/"};
  online=false;
  handlers.updated(1,{url:tab.url},tab);
  await drain();
  pairingKey=undefined;
  const before=sent.length;
  handlers.message("disconnected");
  await drain();
  assert.equal(alarms.size,0);
  handlers.alarm({name:"carscout-marketplace-retry-1"});
  await drain();
  assert.equal(sent.length,before);
});
