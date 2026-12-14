// Offline DOM smoke test using the app's existing jsdom dependency.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const [report, repo] = process.argv.slice(2);
assert(report && repo, "usage: node test_dom.mjs REPORT.html REPO_ROOT");
const require = createRequire(resolve(repo, "package.json"));
const { JSDOM, VirtualConsole } = require("jsdom");
const errors = [];
const consoleEvents = new VirtualConsole();
consoleEvents.on("jsdomError", (error) => errors.push(error.message));
const dom = new JSDOM(readFileSync(report, "utf8"), { runScripts: "dangerously", virtualConsole: consoleEvents });
const { window } = dom;
const get = (id) => window.document.getElementById(id);
function input(id, value, event = "input") {
  const target = get(id);
  target.value = value;
  target.dispatchEvent(new window.Event(event, { bubbles: true }));
}
input("text-search", "onerror");
assert.equal(get("text-count").value, "1 shown");
input("text-locale", "fr", "change");
input("text-basis", "candidate", "change");
assert.equal(get("text-count").value, "0 shown");
input("text-basis", "locale", "change");
assert.equal(get("text-count").value, "1 shown");
const groups = [...window.document.querySelectorAll(".platform-group")];
assert.equal(groups.length, 2);
assert.deepEqual(groups.map(g => g.dataset.platformGroup), ["ios", "android"]);
assert(groups[0].contains(get("media-before")) && groups[0].contains(get("media-after")));
assert(groups[1].contains(get("media-demo")));
assert(groups[0].contains(window.document.querySelector(".comparison")));
assert.equal(groups[0].querySelector(".platform-count").textContent, "2 assets");
assert.equal(groups[1].querySelector(".platform-count").textContent, "1 asset");
input("media-platform", "android", "change");
assert(groups[0].hidden && !groups[1].hidden);
assert(get("media-before").hidden);
assert(!get("media-demo").hidden);
input("media-locale", "en", "change");
assert(!get("media-empty").hidden);
assert(groups.every(g => g.hidden));
input("media-platform", "ios", "change");
assert(!groups[0].hidden && groups[1].hidden);
const pair = window.document.querySelector(".comparison");
assert(!pair.hidden);
assert.equal(pair.querySelectorAll("img").length, 2);
input("media-locale", "", "change");
input("media-platform", "", "change");
assert(groups.every(g => !g.hidden));
assert.equal(get("media-size").value, "400");
for (const size of ["280", "640", "400"]) {
  input("media-size", size, "change");
  assert.equal(window.document.documentElement.style.getPropertyValue("--screenshot-height"), size + "px");
}
for (const image of window.document.querySelectorAll(".viewport img")) {
  const style = window.getComputedStyle(image.parentElement);
  assert.notEqual(style.overflow, "auto");
  assert.notEqual(style.overflow, "scroll");
  assert.equal(window.getComputedStyle(image).maxWidth, "100%");
}
assert.equal(window.injected, undefined);
assert.equal(window.document.querySelectorAll("script").length, 1);
assert.deepEqual(errors, []);
console.log("Offline DOM checks passed");
