import { spawn, spawnSync } from "node:child_process";
import { mkdtemp, readFile, writeFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";
const profile = await mkdtemp(join(tmpdir(), "report-g-"));
const candidates = process.env.CHROME_PATH
  ? [process.env.CHROME_PATH]
  : [
      "chromium",
      "chromium-browser",
      "google-chrome",
      "google-chrome-stable",
      "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ];
const browser = candidates.find(
  (p) => spawnSync(p, ["--version"], { stdio: "ignore" }).status === 0,
);
if (!browser) {
  console.log("SKIP: no Chromium browser; set CHROME_PATH");
  await rm(profile, { recursive: true, force: true });
  process.exit(0);
}
const chrome = spawn(
  browser,
  [
    "--headless",
    "--disable-gpu",
    "--no-first-run",
    "--remote-debugging-port=0",
    "--user-data-dir=" + profile,
    "--window-size=1200,1400",
    "about:blank",
  ],
  { stdio: "ignore" },
);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let ws;
try {
  let port;
  for (let i = 0; i < 50; i++) {
    try {
      port = (
        await readFile(join(profile, "DevToolsActivePort"), "utf8")
      ).split("\n")[0];
      break;
    } catch {
      await sleep(100);
    }
  }
  assert(port, "Chrome did not start");
  const tabs = await (
    await fetch("http://127.0.0.1:" + port + "/json/list")
  ).json();
  ws = new WebSocket(tabs.find((t) => t.type === "page").webSocketDebuggerUrl);
  await new Promise((res, rej) => {
    ws.onopen = res;
    ws.onerror = rej;
  });
  let serial = 0;
  const pending = new Map();
  ws.onmessage = (e) => {
    let v = JSON.parse(e.data);
    if (pending.has(v.id)) {
      const [res, rej] = pending.get(v.id);
      pending.delete(v.id);
      v.error ? rej(v.error) : res(v.result);
    }
  };
  const call = (method, params = {}) =>
    new Promise((res, rej) => {
      const id = ++serial;
      pending.set(id, [res, rej]);
      ws.send(JSON.stringify({ id, method, params }));
    });
  const evalJS = async (expression) => {
    let r = await call("Runtime.evaluate", {
      expression,
      returnByValue: true,
      awaitPromise: true,
    });
    if (r.exceptionDetails) throw Error(JSON.stringify(r.exceptionDetails));
    return r.result.value;
  };
  await call("Page.enable");
  await call("Page.navigate", {
    url: pathToFileURL(resolve(process.argv[2])).href,
  });
  for (let i = 0; i < 40; i++) {
    if (
      await evalJS(
        "document.readyState==='complete'&&!!document.querySelector('[data-jump-outcome]')",
      )
    )
      break;
    await sleep(100);
  }
  const state = () =>
    evalJS(
      "({shown:[...document.querySelectorAll('[data-outcome-group]')].filter(x=>!x.hidden).map(x=>x.dataset.outcomeGroup),selected:[...document.querySelectorAll('input[name=outcome-filter]:checked')].map(x=>x.value),count:document.getElementById('filter-summary').textContent,hash:location.hash})",
    );
  const counts = await evalJS(
    "Object.fromEntries([...document.querySelectorAll('[data-count-scope=requirements]')].map(x=>[x.dataset.status,Number(x.dataset.count)]))",
  );
  const keys = Object.keys(counts),
    total = Object.values(counts).reduce((a, b) => a + b, 0);
  let s = await state();
  assert.equal(s.shown.length, keys.length);
  assert.equal(s.count, total + " of " + total + " requirements shown");
  console.log("PASS default");
  for (const key of keys) {
    await evalJS(
      "document.querySelector('[data-jump-outcome=" + key + "]').click()",
    );
    await sleep(100);
    s = await state();
    assert.deepEqual(s.shown, [key]);
    assert.deepEqual(s.selected, [key]);
    assert.equal(s.hash, "#outcome-" + key);
    assert.equal(s.count, counts[key] + " of " + total + " requirements shown");
    if (key === "failed")
      assert(
        await evalJS(
          "[...document.querySelectorAll('#outcome-failed details.requirement')].every(x=>x.open)",
        ),
      );
  }
  console.log("PASS all outcome cards, counts, anchors and failure expansion");
  const first = keys[0],
    second = keys[1];
  await evalJS(
    "document.querySelector('[data-jump-outcome=" +
      first +
      "]').click();document.querySelector('input[value=" +
      second +
      "]').click()",
  );
  s = await state();
  assert.deepEqual(s.shown, [first, second]);
  assert.equal(
    s.count,
    counts[first] + counts[second] + " of " + total + " requirements shown",
  );
  console.log("PASS multi-select");
  await evalJS("document.getElementById('filter-none').click()");
  s = await state();
  assert.equal(s.shown.length, 0);
  assert.equal(
    await evalJS("document.getElementById('no-outcomes').hidden"),
    false,
  );
  console.log("PASS clear");
  await evalJS("document.getElementById('filter-all').click()");
  s = await state();
  assert.equal(s.shown.length, keys.length);
  console.log("PASS show all");
  const target = await evalJS(
    "(()=>{const x=document.querySelector('.claim-result');return x?{id:x.id,group:x.closest('[data-outcome-group]').dataset.outcomeGroup}:null})()",
  );
  if (target) {
    const other = keys.find((k) => k !== target.group);
    await evalJS(
      "document.querySelector('[data-jump-outcome=" +
        other +
        "]').click();location.hash=" +
        JSON.stringify("#" + target.id),
    );
    await sleep(150);
    assert(
      await evalJS(
        "!document.getElementById(" +
          JSON.stringify(target.id) +
          ").closest('[data-outcome-group]').hidden&&document.getElementById(" +
          JSON.stringify(target.id) +
          ").closest('details').open",
      ),
    );
    console.log("PASS hidden source link");
  }
  await call("Emulation.setDeviceMetricsOverride", {
    width: 390,
    height: 844,
    deviceScaleFactor: 1,
    mobile: true,
  });
  await evalJS(
    "document.getElementById('filter-all').click();window.scrollTo(0,0)",
  );
  await sleep(100);
  assert(await evalJS("document.documentElement.scrollWidth<=innerWidth"));
  console.log("PASS 390px layout no horizontal overflow");
} finally {
  ws?.close();
  chrome.kill();
  await sleep(300);
  await rm(profile, { recursive: true, force: true }).catch(() => {});
}
