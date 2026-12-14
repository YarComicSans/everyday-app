"use strict";
const get = (id) => document.getElementById(id);
const search = get("text-search");
if (search) {
  const rows = [...document.querySelectorAll("#text tbody tr")];
  const locale = get("text-locale");
  const basis = get("text-basis");
  function filterText() {
    const query = search.value.trim().toLocaleLowerCase();
    let visible = 0;
    for (const row of rows) {
      row.hidden = Boolean((locale.value && row.dataset.locale !== locale.value)
        || (basis.value && row.dataset.basis !== basis.value)
        || !row.textContent.toLocaleLowerCase().includes(query));
      if (!row.hidden) visible++;
    }
    get("text-count").textContent = `${visible} shown`;
  }
  search.addEventListener("input", filterText);
  locale.addEventListener("change", filterText);
  basis.addEventListener("change", filterText);
}
const platform = get("media-platform");
if (platform) {
  const locale = get("media-locale");
  const size = get("media-size");
  const cards = [...document.querySelectorAll(".media-card")];
  const groups = [...document.querySelectorAll(".platform-group")];
  function filterMedia() {
    for (const card of cards) {
      card.hidden = Boolean((platform.value && card.dataset.platform !== platform.value)
        || (locale.value && card.dataset.locale !== locale.value));
    }
    for (const group of groups) {
      const count = group.querySelectorAll(".gallery > .media-card:not([hidden])").length;
      group.hidden = !group.querySelector(".media-card:not([hidden])");
      group.querySelector(".platform-count").textContent = `${count} ${count === 1 ? "asset" : "assets"}`;
    }
    get("media-empty").hidden = cards.some((card) => !card.hidden);
  }
  platform.addEventListener("change", filterMedia);
  locale.addEventListener("change", filterMedia);
  size.addEventListener("change", () => {
    document.documentElement.style.setProperty("--screenshot-height", `${size.value}px`);
  });
  for (const frame of document.querySelectorAll(".frames button")) {
    frame.addEventListener("click", () => {
      const video = get(`video-${frame.dataset.video}`);
      video.currentTime = Number(frame.dataset.time);
      video.focus();
    });
  }
  for (const link of document.querySelectorAll(".evidence-link")) {
    link.addEventListener("click", () => {
      platform.value = "";
      locale.value = "";
      filterMedia();
    });
  }
}
