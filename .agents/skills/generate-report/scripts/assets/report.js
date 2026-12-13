(() => {
  const filters = [
      ...document.querySelectorAll('input[name="outcome-filter"]'),
    ],
    groups = [...document.querySelectorAll("[data-outcome-group]")],
    cards = [...document.querySelectorAll("[data-jump-outcome]")];
  const summary = document.getElementById("filter-summary"),
    empty = document.getElementById("no-outcomes");
  function update() {
    const selected = new Set(
      filters.filter((f) => f.checked).map((f) => f.value),
    );
    let visible = 0;
    for (const group of groups) {
      group.hidden = !selected.has(group.dataset.outcomeGroup);
      if (!group.hidden)
        visible += group.querySelectorAll(".requirement").length;
    }
    for (const card of cards) {
      if (selected.size === 1 && selected.has(card.dataset.jumpOutcome))
        card.setAttribute("aria-current", "true");
      else card.removeAttribute("aria-current");
    }
    summary.textContent =
      visible +
      " of " +
      document.querySelectorAll(".requirement").length +
      " requirements shown";
    empty.hidden = selected.size !== 0;
  }
  function only(value) {
    for (const f of filters) f.checked = f.value === value;
    update();
  }
  function reveal(target) {
    if (!target) return;
    const group = target.closest("[data-outcome-group]");
    if (group && group.hidden) only(group.dataset.outcomeGroup);
    for (let el = target; el; el = el.parentElement)
      if (el.tagName === "DETAILS") el.open = true;
  }
  for (const f of filters) f.addEventListener("change", update);
  document.getElementById("filter-all").addEventListener("click", () => {
    for (const f of filters) f.checked = true;
    update();
  });
  document.getElementById("filter-none").addEventListener("click", () => {
    for (const f of filters) f.checked = false;
    update();
  });
  for (const card of cards)
    card.addEventListener("click", () => {
      const key = card.dataset.jumpOutcome;
      only(key);
      const group = document.getElementById("outcome-" + key);
      if (
        key === "failed" ||
        group.querySelectorAll(".requirement").length === 1
      )
        for (const d of group.querySelectorAll(".requirement")) d.open = true;
    });
  document.addEventListener("click", (e) => {
    const link = e.target.closest('a[href^="#"]');
    if (link) reveal(document.getElementById(link.hash.slice(1)));
  });
  function hashChanged() {
    reveal(document.getElementById(location.hash.slice(1)));
  }
  window.addEventListener("hashchange", hashChanged);
  update();
  hashChanged();
})();
