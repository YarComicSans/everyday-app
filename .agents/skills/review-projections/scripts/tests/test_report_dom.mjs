// Offline DOM interaction smoke test using the app's existing jsdom dependency.
// Rendering geometry and native events remain the responsibility of test_navigation.mjs.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { execFileSync } from "node:child_process";

const [, , report, fixtureRepo, dependencyRepo] = process.argv;
const require = createRequire(resolve(dependencyRepo, "package.json"));
let jsdom;
try { jsdom = require("jsdom"); } catch (err) {
  if (err.code !== "MODULE_NOT_FOUND") throw err;
  console.log(JSON.stringify({status: "skipped", reason: "existing jsdom dependency unavailable"}));
  process.exit(0);
}
const { JSDOM, VirtualConsole } = jsdom;
const errors = [];
const consoleEvents = new VirtualConsole();
consoleEvents.on("jsdomError", (err) => errors.push(String(err)));
const dom = new JSDOM(readFileSync(report, "utf8"), {
  runScripts: "dangerously",
  virtualConsole: consoleEvents,
  beforeParse(window) {
    // jsdom omits these browser utilities.
    window.matchMedia = () => ({matches: false});
    window.Element.prototype.scrollIntoView ||= () => {};
    window.CSS ||= {};
    window.CSS.escape ||= (s) => s.replace(/[^\w-]/g, "\\$&");
  },
});
const { window } = dom;
const doc = window.document;
const $ = (selector) => doc.querySelector(selector);
const trigger = (node) => node.dispatchEvent(new window.Event("input", { bubbles: true }));
const data = JSON.parse($("#rp-data").textContent);
const graph = $("#p-depends");
const canvas = graph.querySelector(".stage2-canvas");
const mode = graph.querySelector(".compare-mode");
const node = canvas.querySelector('g[data-ref="depends/e/0"]');
assert(window.reviewProjections, "embedded engine failed to load");
node.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
const panel = $("#source-panel");
assert.equal(panel.dataset.ref, "depends/e/0");
assert.equal(panel.querySelectorAll(".source").length, 2);
assert.equal(panel.querySelector(".related-link").textContent, "Model");
for (const source of panel.querySelectorAll(".source")) {
  const loc = source.querySelector(".loc");
  const text = source.querySelector(".hl").textContent.slice(source.querySelector(".hl .ln").textContent.length);
  const git = execFileSync("git", ["-C", fixtureRepo, "show", source.dataset.revision + ":" + loc.dataset.file],
    { encoding: "utf8" }).split("\n");
  assert.equal(text, git[Number(loc.dataset.line) - 1]);
}
panel.querySelector(".related-link").click();
assert.equal(panel.dataset.ref, "behavior/e/0");
assert.equal($("#p-behavior .compare-mode").value, "head");
assert.equal(panel.querySelector(".source").dataset.revision, data.head.sha);
const query = graph.querySelector(".projection-search");
query.value = "no-such-ref"; trigger(query);
assert(canvas.querySelectorAll("g[data-ref]:not([hidden])").length === 0);
query.value = ""; trigger(query);
assert(canvas.querySelectorAll("g[data-ref]:not([hidden])").length > 0);
mode.value = "base"; trigger(mode);
assert.equal(canvas.dataset.view, "base-0");
const full = graph.querySelector(".stage2-all");
full.checked = true; trigger(full);
assert.equal(canvas.dataset.view, "base-1");
const file = $(".file-search");
file.value = "missing"; trigger(file);
assert.equal($("#file-result").textContent, "0 matching files");
file.value = "rules"; trigger(file);
assert.equal($("#file-result").textContent, "1 matching files");
$(".file-row:not([hidden]) button").click();
assert.equal(panel.querySelector("a").title, data.base.sha);
// The visual cutoff previews eligible scores without rewriting the stored selection.
const cutoff = $("#relevance-cutoff");
assert($("#code-statistics").nextElementSibling === $("#review-relevance"));
assert.equal(doc.querySelectorAll(".relevance-bar-row").length, 10);
const recorded = doc.querySelector("#review-relevance tbody").textContent;
const initialCutoff = cutoff.value;
for (const value of [0, 100, 60]) {
  cutoff.value = String(value); trigger(cutoff);
  const expected = data.relevance.dimensions.filter(r => r.override ||
    (r.applicability === "applicable" && r.score !== null && r.score > 0 && r.score >= value));
  assert.equal($("#relevance-cutoff-value").textContent, value + "/100");
  assert.equal(doc.querySelectorAll(".relevance-bar-row.is-match").length, expected.length);
  assert.equal(parseInt($("#relevance-count").textContent), expected.length);
  for (const row of data.relevance.dimensions) {
    const bar = $(`[data-relevance-bar="${row.dimension}"]`);
    assert.equal(bar.classList.contains("is-match"), expected.includes(row));
    if (row.score === null) assert.equal(bar.querySelector(".relevance-score").textContent, "—");
  }
  assert.equal(doc.querySelector("#review-relevance tbody").textContent, recorded);
}
$("#relevance-reset").click();
assert.equal(cutoff.value, initialCutoff);
$("[data-relevance-detail=dependencies]").click();
assert($("#relevance-details").open);
assert($('[data-dimension="dependencies"] details').open);
const threshold = $("[data-threshold=essential]");
threshold.value = "1"; trigger(threshold);
assert.match($("#threshold-feedback").textContent, /descending order/);
threshold.value = "90"; trigger(threshold);
assert.match($("#threshold-feedback").textContent, /stay fixed/);
assert.equal($('[data-dimension="dependencies"] .preview').textContent, "essential");
$(".scenario-step").click();
assert.match($(".scenario-result").textContent, /idle → active/);
$(".scenario-result button").click();
assert.match(panel.dataset.ref, /^showcase\/e\//);
assert.deepEqual(errors, []);
window.close();
console.log(JSON.stringify({status: "passed", interactions: 13, network: "offline DOM harness"}));
