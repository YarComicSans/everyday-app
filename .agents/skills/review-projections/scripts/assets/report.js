(() => {
  const data = JSON.parse(document.getElementById("rp-data").textContent);
  const panel = document.getElementById("source-panel");
  const sideName = { base: "Before", head: "After" };
  const statusText = {
    verified: "quote verified at this line",
    relocated: "quote found here; cited line corrected",
    located: "line exists (no quote to verify)",
    resolved: "line found by name search",
  };

  const el = (tag, attrs = {}, ...children) => {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined) continue;
      if (k === "text") node.textContent = v;
      else node.setAttribute(k, v);
    }
    for (const c of children) if (c) node.append(c);
    return node;
  };

  function lookup(ref) {
    const [pid, coll, index] = ref.split("/");
    const p = data.projections[pid];
    if (!p) return null;
    return { pid, item: (coll === "e" ? p.entities : p.relationships)[Number(index)] };
  }

  function source(s) {
    const shortRev = s.revision.slice(0, 10);
    const range = s.endLine ? `${s.line}-${s.endLine}` : `${s.line}`;
    const head = el("div", { class: "source-head" },
      el("div", {}, el("strong", { text: `${sideName[s.side]} (${s.side}) · ` }),
        el("code", { class: "rev", title: s.revision, text: shortRev })),
      el("div", { class: "loc", "data-file": s.file, "data-line": String(s.line), text: `${s.file}:${range}` }),
      el("div", { class: "check", text: statusText[s.status] || s.status }));
    const links = el("div", {});
    if (s.permalink) links.append(el("a", { href: s.permalink, target: "_blank", rel: "noopener", text: "Open at commit" }));
    links.append(el("a", { href: s.editor, text: "Open revision copy in editor" }));
    head.append(links);
    const pre = el("div", { class: "excerpt", role: "region", "aria-label": `${s.file} at ${shortRev}` });
    const last = s.endLine || s.line;
    s.excerpt.lines.forEach((text, i) => {
      const n = s.excerpt.start + i;
      pre.append(el("div", { class: n >= s.line && n <= last ? "hl" : null, "data-n": String(n) },
        el("span", { class: "ln", text: String(n) }), document.createTextNode(text)));
    });
    return el("div", { class: "source", "data-side": s.side, "data-revision": s.revision }, head, pre);
  }

  // Parse unified hunks without exposing transport headers; keep source text unchanged.
  function diffView(file) {
    if (!file.diff) return el("p", {class:"hint", text:file.binary ? "Binary file — no text diff." : "Patch is outside the embedded diff budget."});
    const wrapper = el("div", {class:"diff-view", role:"region", "aria-label":"Unified file diff"});
    let oldLine = 0, newLine = 0, oldLeft = 0, newLeft = 0, hunk = false;
    let block;
    for (const line of file.diff.split("\n")) {
      const match = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$/.exec(line);
      if (match) {
        oldLine = Number(match[1]); newLine = Number(match[3]);
        oldLeft = Number(match[2] ?? 1); newLeft = Number(match[4] ?? 1); hunk = true;
        wrapper.append(el("div", {class:"diff-hunk", text:`Lines ${oldLine}–${oldLine + Math.max(0,oldLeft-1)} → ${newLine}–${newLine + Math.max(0,newLeft-1)}${match[5]}`}));
        block = el("div", {class:"diff-lines"}); wrapper.append(block); continue;
      }
      if (!hunk || !block) continue;
      if (line.startsWith("\\ No newline")) {
        block.append(el("div", {class:"diff-no-newline", text:"No newline at end of file"})); continue;
      }
      if (!oldLeft && !newLeft) { hunk = false; continue; }
      const kind = line[0];
      if (![" ", "+", "-"].includes(kind)) continue;
      const old = kind !== "+" && oldLeft > 0 ? oldLine++ : "";
      const next = kind !== "-" && newLeft > 0 ? newLine++ : "";
      if (old !== "") oldLeft--; if (next !== "") newLeft--;
      const cls = kind === "+" ? "diff-add" : kind === "-" ? "diff-remove" : "diff-context";
      block.append(el("div", {class:`diff-row ${cls}`, "data-old":String(old), "data-new":String(next)},
        el("span", {class:"diff-ln", text:String(old)}), el("span", {class:"diff-ln", text:String(next)}),
        el("code", {class:"diff-code", text:line.slice(1)})));
    }
    if (!wrapper.childElementCount) return el("p", {class:"hint", text:"No textual hunks. This may be a rename, mode change or binary file."});
    return wrapper;
  }

  function fileHeading(file) {
    const links = el("div", {class:"file-revision-links"});
    for (const [side, link] of Object.entries(file.links)) {
      links.append(el("a", {href:link.url, title:link.revision, text:`${sideName[side]} · ${link.revision.slice(0,10)}`}));
    }
    return el("div", {class:"diff-file-head"},
      el("div", {class:"file-path", text:file.previousPath ? `${file.previousPath} → ${file.path}` : file.path}),
      el("div", {class:"file-delta"},
        el("span", {class:"delta-added", text:file.binary ? "Binary" : `+${file.added}`}),
        file.binary ? null : el("span", {class:"delta-removed", text:`−${file.deleted}`})),
      links);
  }

  function renderFileDiff(file, trigger) {
    panel.replaceChildren();
    preparePanel(trigger);
    delete panel.dataset.ref;
    panel.append(el("p", {class:"panel-kicker", text:"FILE DIFF"}),
      el("p", {class:"panel-title", text:file.previousPath ? `${file.previousPath} → ${file.path}` : file.path}));
    // Preserve direct revision links for keyboard users and automated navigation checks.
    panel.append(fileHeading(file), diffView(file));
    panel.scrollTop = 0;
  }

  function attachSourceDiffs(item, side) {
    if (!data.git) return;
    const sources = item.sources.filter(s => !side || side === s.side);
    const files = data.git.files.filter(f => sources.some(s => s.file === (s.side === "base" ? f.previousPath || f.path : f.path)));
    if (!files.length) return;
    const tabs = el("div", {class:"inspector-tabs", role:"group", "aria-label":"Inspector view"});
    const sourceTab = el("button", {type:"button", "aria-pressed":"true", text:"Source"});
    const diffTab = el("button", {type:"button", "aria-pressed":"false", text:`Diff (${files.length})`});
    tabs.append(sourceTab,diffTab);
    const region = el("div", {class:"inspector-diffs", hidden:""});
    for (const f of files) {
      const card = el("div", {class:"inspector-diff-file"}, fileHeading(f), diffView(f));
      for (const s of sources.filter(s => s.file === (s.side === "base" ? f.previousPath || f.path : f.path))) {
        const attr = s.side === "base" ? "data-old" : "data-new";
        for (const row of card.querySelectorAll(".diff-row")) {
          const n = Number(row.getAttribute(attr));
          if (n >= s.line && n <= (s.endLine || s.line)) row.classList.add("diff-cited");
        }
      }
      region.append(card);
    }
    const excerpts = [...panel.querySelectorAll(".source")];
    const change = diff => {
      sourceTab.setAttribute("aria-pressed",String(!diff)); diffTab.setAttribute("aria-pressed",String(diff));
      excerpts.forEach(x => x.hidden = diff); region.hidden = !diff;
    };
    sourceTab.addEventListener("click",()=>change(false)); diffTab.addEventListener("click",()=>change(true));
    panel.insertBefore(tabs, excerpts[0] || null);
    panel.append(region);
  }

  function show(ref, trigger) {
    const found = lookup(ref);
    if (!found) return;
    const { pid, item } = found;
    const section = document.getElementById(`p-${pid}`);
    const mode = section?.querySelector(".compare-mode")?.value;
    const side = mode === "base" || mode === "head" ? mode : null;
    const state = side ? item.bySide?.[side] : null;
    const visibleItem = state || item;
    panel.replaceChildren();
    preparePanel(trigger);
    const isRel = item.collection === "relationships";
    const p = data.projections[pid];
    const name = (id) => {
      const node = p.entities.find((e) => e.id === id);
      return (side && node?.bySide?.[side]?.label) || node?.label || id;
    };
    panel.append(el("p", { class: "panel-title", text: isRel ? `${name(visibleItem.from)} → ${name(visibleItem.to)}` : visibleItem.label }));
    panel.append(el("div", { class: "badges" },
      item.kind && pid === "showcase" ? el("span", { class: "badge", text: "Experimental" }) : el("span", { class: `badge st-${item.status}`, text: item.status }),
      el("span", { class: "badge", text: `${isRel ? "relationship" : "entity"} · ${item.kind}` }),
      el("span", { class: "badge", text: visibleItem.basis === "fact" ? (pid === "relevance" ? "Observed source" : "Fact declared in code") :
        visibleItem.basis === "derived" ? "Derived from source" : "Inferred interpretation" })));
    if (isRel && item.label && item.label !== item.id) panel.append(el("p", { text: item.label }));
    if (item.description) panel.append(el("p", { text: item.description }));
    if (item.basis !== "fact" && item.rationale)
      panel.append(el("p", { class: "note" }, el("strong", { text: item.basis === "derived" ? "Derivation " : "Why inferred " }),
        document.createTextNode(item.rationale)));
    const d = state ? { value: state.data } : item.data || {};
    if (d.before !== undefined) {
      if (p.representation === "erd") {
        const fields = el("details", {}, el("summary", {text: "Fields before and after"}));
        for (const [label, record] of [["Before", d.before], ["After", d.after]]) {
          fields.append(el("p", {text: label}), el("div", {class: "kv", text: JSON.stringify(record.fields, null, 1)}));
        }
        panel.append(fields);
      }
      panel.append(el("p", { class: "note", text: "Data before → after" }),
        el("div", { class: "kv", text: JSON.stringify(d.before, null, 1) + "\n→\n" + JSON.stringify(d.after, null, 1) }));
    } else if (d.value && Object.keys(d.value).length) {
      if (p.representation === "erd" && d.value.fields) {
        const details = el("details", {}, el("summary", { text: "Fields" }));
        for (const [field, value] of Object.entries(d.value.fields)) {
          details.append(el("p", {}, el("code", { text: field }), document.createTextNode(` ${JSON.stringify(value)}`)));
        }
        panel.append(details);
      }
      panel.append(el("div", { class: "kv", text: JSON.stringify(d.value, null, 1) }));
    }
    addRelatedLinks(pid, item, side);
    for (const s of item.sources.filter((s) => !side || side === s.side || !state)) panel.append(source(s));
    attachSourceDiffs(item, state ? side : null);
    panel.dataset.ref = ref;
    panel.scrollTop = 0;
    document.querySelectorAll(".selected").forEach((n) => n.classList.remove("selected"));
    document.querySelectorAll(`[data-ref="${CSS.escape(ref)}"],[data-item-ref="${CSS.escape(ref)}"]`).forEach((n) => n.classList.add("selected"));
    if (section?.querySelector(".stage2-canvas")) refreshProjection(section);
  }

  document.addEventListener("click", (ev) => {
    const target = ev.target.closest("[data-ref]");
    if (target && target.closest("svg")) { show(target.dataset.ref, target); return; }
    const go = ev.target.closest("[data-goto]");
    if (go) { ev.preventDefault(); show(go.dataset.goto, go); return; }
    const row = ev.target.closest(".model-row[data-item-ref]");
    if (row) { show(row.dataset.itemRef, row.querySelector("button") || row); return; }
    const step = ev.target.closest("[data-step]");
    if (step) {
      const section = step.closest("section");
      const changes = new Set(data.projections[section.dataset.projection].steps[Number(step.dataset.step)].changes);
      section.querySelectorAll("svg [data-id]").forEach((n) => n.classList.toggle("dim", !changes.has(n.dataset.id)));
    }
  });
  document.addEventListener("keydown", (ev) => {
    if ((ev.key === "Enter" || ev.key === " ") && ev.target.matches && ev.target.matches("svg [data-ref]")) {
      ev.preventDefault();
      show(ev.target.dataset.ref, ev.target);
    }
  });
  document.querySelectorAll(".show-all").forEach((box) => box.addEventListener("change", () => {
    const section = box.closest("section");
    section.querySelector(".view-default").hidden = box.checked;
    section.querySelector(".view-full").hidden = !box.checked;
  }));
  function preparePanel(trigger) {
    if (!trigger || panel.contains(trigger)) return;
    if (matchMedia("(max-width: 960px)").matches) {
      const back = el("button", { type: "button", class: "source-return", text: "Back to selected item" });
      back.addEventListener("click", () => trigger.focus());
      panel.append(back);
      panel.focus();
      panel.scrollIntoView({ block: "start" });
    }
  }

  const identityIndex = new Map();
  const anchorKey = ({revision, file, line, symbol}) => JSON.stringify([revision, file, line, symbol]);
  for (const [pid, projection] of Object.entries(data.projections)) {
    if (!projection.visible) continue;
    projection.entities.forEach((item, i) => {
      for (const revision of Object.values(item.bySide || {})) {
        if (!revision.identity) continue;
        const key = anchorKey(revision.identity);
        const list = identityIndex.get(key) || [];
        list.push({pid, ref: `${pid}/e/${i}`});
        identityIndex.set(key, list);
      }
    });
  }

  function addRelatedLinks(pid, item, side) {
    const matches = new Map();
    for (const [key, revision] of Object.entries(item.bySide || {})) {
      if ((side && key !== side) || !revision.identity) continue;
      const candidates = identityIndex.get(anchorKey(revision.identity)) || [];
      for (const hit of candidates) {
        if (hit.pid !== pid) matches.set(hit.ref, { ...hit, side: key });
      }
    }
    if (!matches.size) return;
    const box = el("details", {}, el("summary", {text: "Same source symbol in other views"}));
    for (const hit of matches.values()) {
      const button = el("button", {type: "button", class: "related-link", text: data.projections[hit.pid].title});
      button.addEventListener("click", () => {
        const section = document.getElementById(`p-${hit.pid}`);
        const mode = section.querySelector(".compare-mode");
        if (mode) mode.value = hit.side;
        const all = section.querySelector(".stage2-all");
        if (all) all.checked = true;
        for (const sel of [".projection-search", ".locale-filter"]) {
          const input = section.querySelector(sel);
          if (input) input.value = "";
        }
        for (const btn of section.querySelectorAll("[aria-pressed=true]")) btn.setAttribute("aria-pressed", "false");
        refreshProjection(section, true);
        show(hit.ref);
        const same = section.querySelector(`.stage2-canvas [data-ref="${CSS.escape(hit.ref)}"], .stage2-canvas [data-goto="${CSS.escape(hit.ref)}"]`);
        (same || section).scrollIntoView({block: "center"});
        same?.focus();
      });
      box.append(button);
    }
    panel.append(box);
  }

  function refreshProjection(section, replace = false) {
    const canvas = section.querySelector(".stage2-canvas");
    if (!canvas) return;
    const mode = section.querySelector(".compare-mode")?.value || "diff";
    const all = section.querySelector(".stage2-all").checked;
    const key = `${mode}-${Number(all)}`;
    if (replace && canvas.dataset.view !== key) {
      const template = section.querySelector(`template[data-view="${key}"]`);
      if (template) canvas.replaceChildren(template.content.cloneNode(true));
      canvas.dataset.view = key;
    }
    const query = section.querySelector(".projection-search").value.trim().toLowerCase();
    const locale = section.querySelector(".locale-filter")?.value;
    const changeFilter = section.querySelector(".change-filter")?.value;
    const direct = section.querySelector(".related")?.getAttribute("aria-pressed") === "true";
    const closure = section.querySelector(".dependency-paths")?.getAttribute("aria-pressed") === "true";
    const current = lookup(panel.dataset.ref || "");
    const anchor = current?.pid === section.dataset.projection && current.item;
    const graph = [...canvas.querySelectorAll("g[data-ref]")];
    const edges = graph.filter((n) => n.classList.contains("edge"));
    const active = new Set();
    if (anchor && (direct || closure)) {
      if (anchor.collection === "relationships") {
        const item = anchor.bySide?.[mode] || anchor;
        active.add(item.from);
        active.add(item.to);
      } else {
        active.add(anchor.id);
      }
      if (direct) {
        const roots = new Set(active);
        for (const e of edges) {
          if (roots.has(e.dataset.from) || roots.has(e.dataset.to)) {
            active.add(e.dataset.from);
            active.add(e.dataset.to);
          }
        }
      }
      if (closure) {
        const outgoing = new Map();
        for (const {dataset} of edges) {
          if (!outgoing.has(dataset.from)) outgoing.set(dataset.from, []);
          outgoing.get(dataset.from).push(dataset.to);
        }
        const queue = [...active];
        for (const id of queue) {
          for (const next of outgoing.get(id) || []) {
            if (!active.has(next)) {
              active.add(next);
              queue.push(next);
            }
          }
        }
      }
    }
    const nodesToShow = new Set();
    const searchMatch = (item) => {
      const states = mode === "diff" ? [item, ...Object.values(item.bySide || {})] : [item.bySide?.[mode] || item];
      return states.some((x) => (!locale || x.data?.locale === locale) &&
        (!query || JSON.stringify([x.id || item.id, x.label, x.kind, x.data]).toLowerCase().includes(query)));
    };
    if (query || changeFilter) {
      for (const edge of edges) {
        if (searchMatch(lookup(edge.dataset.ref).item) && (!changeFilter || lookup(edge.dataset.ref).item.status === changeFilter)) {
          nodesToShow.add(edge.dataset.from);
          nodesToShow.add(edge.dataset.to);
        }
      }
    }
    for (const node of graph.filter((n) => n.classList.contains("node"))) {
      const showNode = (!active.size || active.has(node.dataset.id)) &&
        (nodesToShow.has(node.dataset.id) || (searchMatch(lookup(node.dataset.ref).item) && (!changeFilter || lookup(node.dataset.ref).item.status === changeFilter)));
      node.toggleAttribute("hidden", !showNode);
      if (showNode) nodesToShow.add(node.dataset.id);
      else nodesToShow.delete(node.dataset.id);
    }
    for (const edge of edges) {
      edge.toggleAttribute("hidden", !nodesToShow.has(edge.dataset.from) || !nodesToShow.has(edge.dataset.to) || (!!changeFilter && lookup(edge.dataset.ref).item.status !== changeFilter));
    }
    for (const node of canvas.querySelectorAll("[data-item-ref]")) {
      node.toggleAttribute("hidden", !searchMatch(lookup(node.dataset.itemRef).item) || (!!changeFilter && lookup(node.dataset.itemRef).item.status !== changeFilter));
    }
    const shown = [...canvas.querySelectorAll("[data-ref],[data-item-ref]")].filter((n) => !n.hasAttribute("hidden")).length;
    section.querySelector(".view-feedback").textContent = (direct || closure) && !anchor ? "Select an item to focus the graph." :
      query || locale || changeFilter || active.size ? `${shown} visible items` : "";
  }

  for (const controls of document.querySelectorAll(".review-controls")) {
    const section = controls.closest("section");
    const canvas = section.querySelector(".stage2-canvas");
    canvas.dataset.view = "diff-0";
    controls.addEventListener("input", (ev) => {
      refreshProjection(section, true);
      if (ev.target.matches(".compare-mode") && lookup(panel.dataset.ref || "")?.pid === section.dataset.projection) {
        const ref = panel.dataset.ref;
        if (ev.target.value === "diff" || lookup(ref).item.bySide?.[ev.target.value]) show(ref);
        else panel.replaceChildren(el("p", {text: "Select an item in this revision."}));
      }
    });
    controls.addEventListener("click", (ev) => {
      const target = ev.target;
      if (target.matches(".related, .dependency-paths")) {
        const value = target.getAttribute("aria-pressed") === "true";
        for (const button of controls.querySelectorAll("[aria-pressed]")) button.setAttribute("aria-pressed", "false");
        target.setAttribute("aria-pressed", String(!value));
        refreshProjection(section);
      }
      if (target.dataset.canvasAction) canvasAction(section, canvas, target.dataset.canvasAction);
    });
    let pan;
    canvas.addEventListener("pointerdown", (event) => {
      if (event.button !== 0 || event.target.closest("[data-ref],[data-goto],button,a")) return;
      if (canvas.scrollWidth <= canvas.clientWidth && canvas.scrollHeight <= canvas.clientHeight) return;
      pan = { x: event.clientX, y: event.clientY, left: canvas.scrollLeft, top: canvas.scrollTop };
      canvas.setPointerCapture(event.pointerId);
    });
    canvas.addEventListener("pointermove", (event) => {
      if (pan) {
        canvas.scrollLeft = pan.left + pan.x - event.clientX;
        canvas.scrollTop = pan.top + pan.y - event.clientY;
      }
    });
    canvas.addEventListener("lostpointercapture", () => { pan = undefined; });
  }

  async function canvasAction(section, canvas, action) {
    const svg = canvas.querySelector("svg");
    if (!svg) return;
    const feedback = section.querySelector(".view-feedback");
    try {
      if (action === "full") {
        if (document.fullscreenElement) await document.exitFullscreen();
        else await canvas.requestFullscreen();
      } else if (["in", "out", "reset"].includes(action)) {
        const zoom = Number(svg.dataset.zoom || 1);
        const next = action === "reset" ? 1 : Math.max(0.4, Math.min(4, zoom * (action === "in" ? 1.25 : 0.8)));
        svg.dataset.zoom = next;
        const box = svg.viewBox.baseVal;
        svg.style.width = `${box.width * next}px`;
        svg.style.height = `${box.height * next}px`;
      } else {
        const copy = svg.cloneNode(true);
        copy.querySelectorAll("[hidden]").forEach((node) => node.remove());
        copy.setAttribute("xmlns", "http://www.w3.org/2000/svg");
        const css = document.querySelector("head style").textContent.replace(":root", "svg");
        const style = document.createElementNS("http://www.w3.org/2000/svg", "style");
        style.textContent = css;
        copy.prepend(style);
        const blob = new Blob([new XMLSerializer().serializeToString(copy)], {type: "image/svg+xml;charset=utf-8"});
        const url = URL.createObjectURL(blob);
        try {
          if (action === "png") {
            const image = new Image();
            image.src = url;
            await image.decode();
            const raster = document.createElement("canvas");
            const scale = Math.min(1, 4096 / Math.max(image.naturalWidth, image.naturalHeight));
            raster.width = Math.max(1, Math.round(image.naturalWidth * scale));
            raster.height = Math.max(1, Math.round(image.naturalHeight * scale));
            raster.getContext("2d").drawImage(image, 0, 0, raster.width, raster.height);
            download(raster.toDataURL("image/png"), `${section.dataset.projection}.png`);
          } else download(url, `${section.dataset.projection}.svg`);
        } finally {
          setTimeout(() => URL.revokeObjectURL(url), 5000);
        }
      }
    } catch {
      feedback.textContent = "The browser could not complete that action.";
    }
  }

  function download(url, name) {
    const link = el("a", { href: url, download: name });
    document.body.append(link);
    link.click();
    link.remove();
  }

  const fileSearch = document.querySelector(".file-search");
  if (data.git && fileSearch) {
    let status = "";
    function filterFiles() {
      const query = fileSearch.value.trim().toLowerCase();
      let count = 0;
      document.querySelectorAll("[data-file-index]").forEach((row) => {
        const f = data.git.files[Number(row.dataset.fileIndex)];
        const found = (!status || status === f.status || status === "binary" && f.binary) &&
          [f.path, f.previousPath || ""].some((p) => p.toLowerCase().includes(query));
        row.hidden = !found;
        if (found) count++;
      });
      document.querySelectorAll(".file-directory").forEach((node) => {
        const found = !!node.querySelector(".file-row:not([hidden])");
        node.parentElement.hidden = !found;
        if (query || status) node.open = found;
      });
      document.getElementById("file-result").textContent = query || status ? `${count} matching files` : "";
    }
    fileSearch.addEventListener("input", filterFiles);
    document.querySelectorAll("[data-file-filter]").forEach((button) => button.addEventListener("click", () => {
      status = button.dataset.fileFilter;
      if (!status) fileSearch.value = "";
      filterFiles();
      if (status) {
        document.getElementById("files-map").scrollIntoView({block: "start"});
        fileSearch.focus({preventScroll: true});
      }
    }));
    document.querySelectorAll(".file-row [data-file]").forEach((button) => button.addEventListener("click", () => {
      const file = data.git.files[Number(button.dataset.file)];
      renderFileDiff(file, button);
    }));
  }

  const cutoff = document.getElementById("relevance-cutoff");
  if (cutoff) {
    const original = Number(cutoff.value);
    const update = () => {
      const value = Number(cutoff.value);
      let count = 0;
      document.getElementById("relevance-cutoff-value").textContent = `${value}/100`;
      for (const r of data.relevance.dimensions) {
        const row = document.querySelector(`[data-relevance-bar="${r.dimension}"]`);
        const match = !!r.override || (r.applicability === "applicable" && r.score !== null && r.score > 0 && r.score >= value);
        if (match) count++;
        const reason = r.override ? "Critical override" : r.applicability === "not-applicable" ? "Not applicable" :
          r.score === null ? "Unknown" : match ? "Meets threshold" : "Below threshold";
        row.classList.toggle("is-match", match);
        const mark = row.querySelector(".relevance-mark");
        mark.textContent = match ? "✓" : "−";
        mark.title = reason;
        mark.setAttribute("aria-label", reason);
        row.querySelector(".relevance-bar-note").textContent = `${reason} · Recorded: ${r.decision}`;
      }
      document.getElementById("relevance-count").textContent = `${count} ${count === 1 ? "category" : "categories"} meet threshold`;
    };
    cutoff.addEventListener("input", update);
    document.getElementById("relevance-reset").addEventListener("click", () => {cutoff.value = original; update();});
    document.querySelectorAll("[data-relevance-detail]").forEach(button => button.addEventListener("click", () => {
      document.getElementById("relevance-details").open = true;
      const row = document.querySelector(`[data-dimension="${button.dataset.relevanceDetail}"]`);
      row.querySelector("details").open = true;
      row.querySelector("summary").focus({preventScroll:true});
      row.scrollIntoView({block:"nearest"});
    }));
    update();
  }

  const thresholds = [...document.querySelectorAll("[data-threshold]")];
  function previewScores() {
    const cuts = Object.fromEntries(thresholds.map((n) => [n.dataset.threshold, n.valueAsNumber]));
    const valid = 100 >= cuts.essential && cuts.essential > cuts.relevant && cuts.relevant > cuts.optional && cuts.optional >= 1;
    document.getElementById("threshold-feedback").textContent = valid ?
      "Preview changes score tiers only. Recorded decisions and rendered views stay fixed." :
      "Enter thresholds between 1 and 100 in descending order.";
    for (const row of data.relevance.dimensions) {
      const cell = document.querySelector(`[data-dimension="${row.dimension}"] .preview`);
      const tier = Object.keys(cuts).find((key) => row.score >= cuts[key]) || "below-threshold";
      cell.textContent = valid ? (row.score === null ? "—" : tier) + (row.override ? " · critical override" : "") : "—";
    }
  }
  for (const input of thresholds) input.addEventListener("input", previewScores);
  if (thresholds.length) previewScores();

  for (const scenario of document.querySelectorAll(".scenario")) {
    const rules = JSON.parse(scenario.dataset.rules);
    scenario.querySelector(".scenario-step").addEventListener("click", () => {
      const state = scenario.querySelector(".scenario-state");
      const event = scenario.querySelector(".scenario-event").value;
      const result = scenario.querySelector(".scenario-result");
      const rule = rules.find((r) => r.from === state.value && r.event === event);
      if (!rule) {
        result.textContent = "No cited rule for this state and event.";
        return;
      }
      state.value = rule.to;
      result.replaceChildren(document.createTextNode(`${rule.from} → ${rule.to} `),
        el("button", {type: "button", "data-goto": rule.ref, text: "Inspect rule"}));
    });
  }

  window.reviewProjections = { show };
})();
