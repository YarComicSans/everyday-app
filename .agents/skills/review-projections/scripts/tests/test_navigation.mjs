// Headless-browser check of diagram source navigation in a generated report.
//
//   node test_navigation.mjs REPORT.html REPO_ROOT [--all]
//
// Clicks real diagram nodes AND edges (mouse events at their on-screen position), then checks
// that the source panel names the exact base/head commit, file and line, and that the
// highlighted excerpt line equals `git show <commit>:<file>` at that line. Without --all it
// checks the first node and first edge of every diagram; with --all, every drawn item.
// Prints one JSON summary line. Exits 0 with SKIP when no Chromium browser is available.
import { spawn, spawnSync, execFileSync } from "node:child_process";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";

const [report, repo] = [process.argv[2], process.argv[3]];
const all = process.argv.includes("--all");
const stage2 = process.argv.includes("--stage2");
assert(report && repo, "usage: node test_navigation.mjs REPORT.html REPO_ROOT [--all]");
const candidates = process.env.CHROME_PATH
  ? [process.env.CHROME_PATH]
  : ["chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
     "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"];
const browser = candidates.find((p) => spawnSync(p, ["--version"], { stdio: "ignore" }).status === 0);
if (!browser) {
  console.log(JSON.stringify({ status: "skipped", reason: "no Chromium browser; set CHROME_PATH" }));
  process.exit(0);
}
const profile = await mkdtemp(join(tmpdir(), "rp-nav-"));
const chrome = spawn(browser, ["--headless", "--disable-gpu", "--no-first-run", "--remote-debugging-port=0",
  "--user-data-dir=" + profile, "--window-size=1500,1100", "about:blank"], { stdio: "ignore" });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let ws;
const gitLine = new Map();
function lineAt(rev, file, n) {
  const key = rev + ":" + file;
  if (!gitLine.has(key)) gitLine.set(key, execFileSync("git", ["-C", repo, "show", key], { encoding: "utf8" }).split("\n"));
  return gitLine.get(key)[n - 1];
}
try {
  let port;
  for (let i = 0; i < 80 && !port; i++) {
    try { port = (await readFile(join(profile, "DevToolsActivePort"), "utf8")).split("\n")[0]; } catch { await sleep(100); }
  }
  assert(port, "Chrome did not start");
  const tabs = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  ws = new WebSocket(tabs.find((t) => t.type === "page").webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  let serial = 0;
  const pending = new Map();
  ws.onmessage = (e) => {
    const v = JSON.parse(e.data);
    if (pending.has(v.id)) { const [res, rej] = pending.get(v.id); pending.delete(v.id); v.error ? rej(v.error) : res(v.result); }
  };
  const call = (method, params = {}) => new Promise((res, rej) => {
    const id = ++serial; pending.set(id, [res, rej]); ws.send(JSON.stringify({ id, method, params }));
  });
  const evalJS = async (expression) => {
    const r = await call("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw Error(JSON.stringify(r.exceptionDetails));
    return r.result.value;
  };
  await call("Page.enable");
  await call("Network.enable");
  await call("Network.emulateNetworkConditions", { offline: true, latency: 0,
    downloadThroughput: 0, uploadThroughput: 0 });
  await call("Page.navigate", { url: pathToFileURL(resolve(report)).href });
  for (let i = 0; i < 50; i++) {
    if (await evalJS("document.readyState==='complete'&&!!window.reviewProjections")) break;
    await sleep(100);
  }
  const meta = await evalJS(`(() => { const d = JSON.parse(document.getElementById('rp-data').textContent);
    return { base: d.base.sha, head: d.head.sha }; })()`);
  const refs = await evalJS(`[...document.querySelectorAll('.view-default svg [data-ref]')].map(n => ({ref: n.dataset.ref,
    type: n.classList.contains('node') ? 'node' : 'edge', projection: n.closest('svg').dataset.projection}))`);
  let targets = refs;
  if (!all) {
    const seen = new Set();
    targets = refs.filter((r) => { const k = r.projection + r.type; if (seen.has(k)) return false; seen.add(k); return true; });
  }
  if (!stage2) {
    assert(targets.some((t) => t.type === "node"), "no diagram node to click");
    assert(targets.some((t) => t.type === "edge"), "no diagram edge to click");
  }
  const results = [];
  for (const t of targets) {
    // Scroll into view, then click with a real mouse event at a point that hits the element.
    const box = await evalJS(`(() => { const n = document.querySelector('.view-default [data-ref="${t.ref}"]');
      n.scrollIntoView({block: 'center', inline: 'center'});
      const shape = n.querySelector('rect') || n.querySelector('path.hit');
      if (shape.tagName === 'rect') { const r = shape.getBoundingClientRect(); return {x: r.x + 4, y: r.y + r.height / 2}; }
      const len = shape.getTotalLength(); const svg = shape.ownerSVGElement; const m = shape.getScreenCTM();
      for (const f of [0.5, 0.4, 0.6, 0.3, 0.7]) { const p = shape.getPointAtLength(len * f);
        const s = new DOMPoint(p.x, p.y).matrixTransform(m);
        const hit = document.elementFromPoint(s.x, s.y); if (hit && hit.closest('[data-ref]') === n) return {x: s.x, y: s.y}; }
      return null; })()`);
    assert(box, `${t.ref}: not hittable on screen`);
    for (const type of ["mousePressed", "mouseReleased"])
      await call("Input.dispatchMouseEvent", { type, x: box.x, y: box.y, button: "left", clickCount: 1 });
    await sleep(30);
    const panel = await evalJS(`(() => { const p = document.getElementById('source-panel');
      return { ref: p.dataset.ref, title: (p.querySelector('.panel-title') || {}).textContent,
        sources: [...p.querySelectorAll('.source')].map(s => ({ side: s.dataset.side, revision: s.dataset.revision,
          file: s.querySelector('.loc').dataset.file, line: Number(s.querySelector('.loc').dataset.line),
          highlighted: [...s.querySelectorAll('.excerpt .hl')].map(d => ({n: Number(d.dataset.n),
            text: d.textContent.slice(d.querySelector('.ln').textContent.length)}))})) }; })()`);
    assert.equal(panel.ref, t.ref, `${t.ref}: clicking opened ${panel.ref}`);
    assert(panel.sources.length > 0, `${t.ref}: no source shown`);
    for (const s of panel.sources) {
      assert.equal(s.revision, s.side === "base" ? meta.base : meta.head, `${t.ref}: wrong revision`);
      assert(s.highlighted.length > 0 && s.highlighted[0].n === s.line, `${t.ref}: cited line not highlighted`);
      for (const h of s.highlighted) assert.equal(h.text, lineAt(s.revision, s.file, h.n), `${t.ref}: ${s.file}:${h.n} differs from git`);
    }
    results.push({ ref: t.ref, type: t.type, title: panel.title,
      sources: panel.sources.map((s) => `${s.side}@${s.revision.slice(0, 7)}:${s.file}:${s.line}`) });
  }
  // Keyboard: Enter on a focused edge opens it too.
  if (targets.length) {
    const edgeRef = (targets.find((t) => t.type === "edge") || targets[0]).ref;
    await evalJS(`document.getElementById('source-panel').dataset.ref = ''; document.querySelector('.view-default [data-ref="${edgeRef}"]').focus()`);
    await call("Input.dispatchKeyEvent", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 });
    await call("Input.dispatchKeyEvent", { type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 });
    await sleep(30);
    assert.equal(await evalJS("document.getElementById('source-panel').dataset.ref"), edgeRef, "Enter on an edge did not open it");
  }
  // Experimental rows, sequence messages and timeline points use the same exact-source panel.
  const experimentalRefs = await evalJS(`[...document.querySelectorAll('.showcase [data-goto]')].map(n=>n.dataset.goto)`);
  for (const ref of experimentalRefs) {
    const box = await evalJS(`(() => {
      const a=document.querySelector('.showcase [data-goto="'+${JSON.stringify(ref)}+'"]');
      const target=a.querySelector('circle') || a.querySelector('text') || a;
      target.scrollIntoView({block:'center',inline:'center'});
      const r=target.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2}; })()`);
    for (const type of ["mousePressed", "mouseReleased"])
      await call("Input.dispatchMouseEvent", {type,x:box.x,y:box.y,button:"left",clickCount:1});
    const panel = await evalJS(`(() => { const p=document.getElementById('source-panel');
      return {ref:p.dataset.ref,sources:[...p.querySelectorAll('.source')].map(s=>({
        side:s.dataset.side,revision:s.dataset.revision,file:s.querySelector('.loc').dataset.file,
        lines:[...s.querySelectorAll('.excerpt .hl')].map(d=>({n:Number(d.dataset.n),text:d.textContent.slice(d.querySelector('.ln').textContent.length)}))}))}; })()`);
    assert.equal(panel.ref,ref,`${ref}: experimental click opened ${panel.ref}`);
    assert(panel.sources.length,`${ref}: no evidence`);
    for (const s of panel.sources) {
      assert.equal(s.revision,meta[s.side]);
      assert(s.lines.length);
      for (const h of s.lines) assert.equal(h.text,lineAt(s.revision,s.file,h.n));
    }
  }
  // Narrow viewport: the scrollable experiment containers must not widen the whole report.
  if (experimentalRefs.length || stage2) {
    await call("Emulation.setDeviceMetricsOverride",{width:390,height:844,deviceScaleFactor:1,mobile:false});
    const overflow=await evalJS(`({width:innerWidth,scroll:document.documentElement.scrollWidth,
      elements:[...document.querySelectorAll('body *')].filter(e=>e.getBoundingClientRect().right>innerWidth+1&&!e.closest('.canvas,.exp-scroll,.exp-states,.excerpt,.overview')).slice(0,12).map(e=>[e.tagName,e.className,e.getBoundingClientRect().right])})`);
    assert(overflow.scroll<=overflow.width+1,"report overflows mobile viewport: "+JSON.stringify(overflow));
  }
  const interaction = {};
  if (stage2) {
    const tests = await evalJS(`(() => {
      const change = (e) => e.dispatchEvent(new Event("input", {bubbles:true}));
      const search = document.querySelector(".file-search");
      search.value = "no-file-matches-this-fixture"; change(search);
      const fileFilter = document.querySelector("#file-result").textContent;
      search.value = ""; change(search);
      const file = document.querySelector(".file-row button");
      if (file) file.click();
      const before = document.querySelector("#source-panel a")?.title || "";
      const controls = document.querySelector(".review-controls:has(.compare-mode)") || document.querySelector(".review-controls");
      let modes = [], hasCompare = false, searchHidden = false, shownRestored = false, sourceAtRevision = null;
      if (controls) {
        const section = controls.closest("section");
        const canvas = section.querySelector(".stage2-canvas");
        const box = controls.querySelector(".stage2-all");
        const compare = controls.querySelector(".compare-mode");
        if (compare) {
          hasCompare = true;
          for (const mode of ["head", "base", "diff"]) {
            compare.value = mode; change(compare); modes.push(canvas.dataset.view);
          }
          compare.value = "head"; change(compare);
          const source = canvas.querySelector("[data-goto], [data-ref]");
          if (source) {
            source.dispatchEvent(new MouseEvent("click", {bubbles:true}));
            sourceAtRevision = [...document.querySelectorAll("#source-panel .source")].map(s => s.dataset.revision);
          }
        }
        box.checked = true; change(box);
        const q = controls.querySelector(".projection-search");
        q.value = "no-projection-matches-this-fixture"; change(q);
        searchHidden = !!canvas.querySelector("[data-ref][hidden], [data-item-ref][hidden]");
        q.value = ""; change(q);
        shownRestored = !!canvas.querySelector("[data-ref]:not([hidden]), [data-item-ref]:not([hidden])");
      }
      const marker = document.querySelector("[data-threshold=essential]");
      const selected = [...document.querySelectorAll("#review-relevance tbody td:nth-child(4)")].map(x => x.textContent);
      marker.value = "99"; change(marker);
      const decisionsFixed = JSON.stringify(selected) === JSON.stringify(
        [...document.querySelectorAll("#review-relevance tbody td:nth-child(4)")].map(x => x.textContent));
      const cutoff = document.getElementById("relevance-cutoff");
      const records = JSON.parse(document.getElementById("rp-data").textContent).relevance.dimensions;
      const initial = cutoff.value;
      const cutoffChecks = [];
      for (const value of [0, 100, 60]) {
        cutoff.value = String(value); change(cutoff);
        const expected = records.filter(r => r.override || (r.applicability === "applicable" && r.score !== null && r.score > 0 && r.score >= value)).length;
        const shown = document.querySelectorAll(".relevance-bar-row.is-match").length;
        if (shown !== expected || parseInt(document.getElementById("relevance-count").textContent) !== expected) throw Error("cutoff count mismatch");
        cutoffChecks.push({value, count:shown});
      }
      document.getElementById("relevance-reset").click();
      if (cutoff.value !== initial) throw Error("cutoff reset failed");
      document.querySelector("[data-relevance-detail]").click();
      if (!document.getElementById("relevance-details").open) throw Error("criteria details failed");
      document.getElementById("relevance-details").open = false;
      if (document.getElementById("code-statistics").nextElementSibling.id !== "review-relevance") throw Error("section order");
      return {cutoffChecks, fileFilter, before, hasFile:!!file, hasControls:!!controls, hasCompare, modes, searchHidden, shownRestored,
        sourceAtRevision, decisionsFixed, offline: !navigator.onLine};
    })()`);
    assert.equal(tests.fileFilter, "0 matching files");
    if (tests.hasFile) assert([meta.base, meta.head].includes(tests.before));
    if (tests.hasControls) {
      if (tests.hasCompare) assert.deepEqual(tests.modes, ["head-0", "base-0", "diff-0"]);
      assert(tests.searchHidden && tests.shownRestored);
      if (tests.sourceAtRevision) assert(tests.sourceAtRevision.every((sha) => sha === meta.head));
    }
    assert(tests.decisionsFixed && tests.offline);
    Object.assign(interaction, tests);
    const diffChecks = await evalJS(`(() => {
      const panel = document.getElementById("source-panel");
      const data = JSON.parse(document.getElementById("rp-data").textContent);
      const rows = [];
      for (const file of document.querySelectorAll(".file-row button")) {
        file.click();
        const f = data.git.files[Number(file.dataset.file)];
        for (const r of panel.querySelectorAll(".diff-row")) {
          rows.push({old:r.dataset.old, next:r.dataset.new, text:r.querySelector(".diff-code").textContent,
            kind:r.classList.contains("diff-add")?"add":r.classList.contains("diff-remove")?"remove":"context",
            base:f.links.base, head:f.links.head});
        }
      }
      const selected = [];
      for (const section of document.querySelectorAll("section[data-projection]")) {
        const canvas = section.querySelector(".stage2-canvas");
        if (!canvas) continue;
        const status = section.querySelector(".change-filter");
        if (status) {status.value="";status.dispatchEvent(new Event("input",{bubbles:true}));}
        const rules = [...canvas.querySelectorAll(".model-row")];
        for (const r of rules) {
          r.querySelector(".row-inspect").click();
          const sources = [...panel.querySelectorAll(".source")].map(x => ({
            revision:x.dataset.revision,file:x.querySelector(".loc").dataset.file,
            line:Number(x.querySelector(".loc").dataset.line), highlights:[...x.querySelectorAll(".hl")].map(y=>({n:Number(y.dataset.n),text:y.textContent.slice(y.querySelector(".ln").textContent.length)}))}));
          if (panel.dataset.ref!==r.dataset.itemRef || !r.classList.contains("selected") || !sources.length) throw Error("row selection failed");
          const diff = panel.querySelector(".inspector-tabs button:nth-child(2)");
          if(diff) { diff.click(); if(panel.querySelector(".inspector-diffs").hidden) throw Error("diff tab failed");
            panel.querySelector(".inspector-tabs button").click(); if(!panel.querySelector(".inspector-diffs").hidden) throw Error("source tab failed"); }
          selected.push({ref:r.dataset.itemRef,sources});
        }
        if (rules.length && status) {
          status.value="removed"; status.dispatchEvent(new Event("input",{bubbles:true}));
          if ([...canvas.querySelectorAll(".model-row:not([hidden])")].some(r=>!r.classList.contains("st-removed"))) throw Error("status filter failed");
          status.value=""; status.dispatchEvent(new Event("input",{bubbles:true}));
        }
      }
      return {rows,selected,stats:[...document.querySelectorAll(".stat strong")].map(n=>n.textContent)};
    })()`);
    const contents = new Map();
    const gitLine = (link,n) => {
      const key=link.revision+":"+link.path;
      if(!contents.has(key)) contents.set(key,execFileSync("git",["-C",repo,"show",key],{encoding:"utf8"}).split("\n"));
      return contents.get(key)[Number(n)-1];
    };
    for(const r of diffChecks.rows) {
      if(r.old) assert.equal(r.text,gitLine(r.base,r.old),"old diff source mismatch");
      if(r.next) assert.equal(r.text,gitLine(r.head,r.next),"new diff source mismatch");
      assert.equal(Boolean(r.old),r.kind!=="add"); assert.equal(Boolean(r.next),r.kind!=="remove");
    }
    for(const r of diffChecks.selected) for(const src of r.sources) for(const line of src.highlights)
      assert.equal(line.text,gitLine({revision:src.revision,path:src.file},line.n),"table source mismatch");
    assert.equal(diffChecks.stats.length,3);
    Object.assign(interaction,{diffLines:diffChecks.rows.length,semanticRows:diffChecks.selected.length,statistics:diffChecks.stats});

  }
  console.log(JSON.stringify({ status: "passed", checked: results.length, experimental: experimentalRefs.length,
    nodes: results.filter((r) => r.type === "node").length, edges: results.filter((r) => r.type === "edge").length,
    keyboard: targets.length ? "passed" : "no graph items", interaction, sample: results.slice(0, 6) }));
} finally {
  try { ws && ws.close(); } catch {}
  chrome.kill();
  await sleep(200);
  await rm(profile, { recursive: true, force: true });
}
