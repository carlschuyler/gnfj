// The jobs page's filter dropdowns.

declare const htmx: { trigger(elt: Element, event: string): void };

// A dropdown row's Only this
const ONLY_ICON = '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">'
  + '<circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" stroke-width="1.6"/>'
  + '<circle cx="8" cy="8" r="2.4" fill="currentColor"/></svg>';

// Sources. The summary says what's picked; Clear unchecks all (= all sources). A source with
// boards (Workday sites etc.) is a collapsible group of them, its box before its name: checked
// when all are (the whole source is sent, so later boards count too), mixed when some are
// (only those boards are sent), empty when none are. Icons collapse or expand all
// groups, and All / Selected / Not selected picks the rows shown (hidden while every row fits).
for (const box of document.querySelectorAll<HTMLDetailsElement>("form.filters details.sources")) {
  const parents = [...box.querySelectorAll<HTMLInputElement>("input.parent")];
  const children = [...box.querySelectorAll<HTMLInputElement>("input.child")];
  const kids = (p: HTMLInputElement) => children.filter(k => k.dataset.parent === p.value);
  const menu = box.querySelector<HTMLElement>(".menu")!;
  const groups = [...menu.querySelectorAll<HTMLDetailsElement>("details.group")];
  const bar = box.querySelector<HTMLElement>(".show-bar")!;
  const shows = [...bar.querySelectorAll<HTMLButtonElement>("button")];
  const rows = [...menu.querySelectorAll<HTMLLabelElement>("label")];
  let show = "all"; // "in": only the chosen, "out": only the others

  const sync = (p: HTMLInputElement) => {
    const on = kids(p).filter(k => k.checked).length;
    p.checked = on > 0 && on === kids(p).length;
    p.indeterminate = on > 0 && !p.checked;
    if (p.checked) p.name = "source";
    else p.removeAttribute("name");
    for (const k of kids(p)) {
      if (p.checked) k.removeAttribute("name");
      else k.name = "source";
    }
  };

  const label = () => {
    const on = [...box.querySelectorAll<HTMLInputElement>("input[name=source]:checked")]
      .map(i => i.parentElement?.textContent?.trim() ?? i.value);
    box.querySelector(":scope > summary")!.textContent =
      on.length === 0 ? "All sources" : on.length <= 2 ? on.join(", ") : `${on.length} sources`;
  };

  // A mixed source has both chosen and unchosen boards, so it shows under either.
  const shown = (i: HTMLInputElement) =>
    show === "in" ? i.checked || i.indeterminate : show === "out" ? !i.checked : true;
  // Find a source: a source or board whose name has the text. A matching source keeps all
  // its boards; a matching board shows (and opens) its group.
  const find = box.querySelector<HTMLInputElement>("input.find");
  const text = (el: Element) => el.textContent!.trim().toLowerCase();
  const paint = () => {
    const q = find?.value.trim().toLowerCase() ?? "";
    for (const b of shows) b.setAttribute("aria-pressed", String(b.dataset.show === show));
    for (const row of rows) {
      const group = row.closest<HTMLDetailsElement>("details.group");
      const named = !q || text(row).includes(q)
        || (!!group && text(group.querySelector(":scope > summary")!).includes(q));
      row.hidden = !shown(row.querySelector("input")!) || !named;
    }
    for (const g of groups) {
      const own = !q || text(g.querySelector(":scope > summary")!).includes(q);
      const boards = [...g.querySelectorAll<HTMLLabelElement>("label.sub")];
      g.hidden = !shown(g.querySelector<HTMLInputElement>("input.parent")!)
        || !(own || boards.some(b => !b.hidden));
      if (q && !g.hidden && !own) g.open = true;
    }
  };
  // Not a filter: the form mustn't send for it, on typing, leaving it, or Enter.
  find?.addEventListener("input", e => {
    e.stopPropagation();
    paint();
  });
  find?.addEventListener("change", e => e.stopPropagation());
  find?.addEventListener("keydown", e => {
    if (e.key === "Enter") e.preventDefault();
  });

  const fitBar = () => {
    bar.hidden = true;
    const keep = show;
    show = "all";
    paint();
    const fits = menu.scrollHeight <= menu.clientHeight + 1;
    bar.hidden = fits;
    show = fits ? "all" : keep;
    paint();
  };

  for (const b of shows) {
    b.addEventListener("click", () => {
      show = b.dataset.show!;
      paint();
    });
  }
  box.addEventListener("toggle", () => {
    if (box.open) fitBar();
  });

  for (const [cls, open] of [["collapse-all", false], ["expand-all", true]] as const) {
    const b = box.querySelector<HTMLButtonElement>(`.${cls}`)!;
    b.hidden = groups.length === 0;
    b.addEventListener("click", () => {
      for (const g of groups) g.open = open;
    });
  }

  // Runs before htmx's handler on the form, so the names are right when it sends.
  box.addEventListener("change", e => {
    const i = e.target as HTMLInputElement;
    if (i.classList.contains("parent")) {
      for (const k of kids(i)) k.checked = i.checked;
      sync(i);
    } else if (i.classList.contains("child")) {
      const parent = parents.find(p => p.value === i.dataset.parent);
      if (parent) sync(parent);
    }
    label();
    paint();
  });

  // Set every box (the checkboxes in `keep` to the opposite), then send it like any change.
  const setAll = (on: boolean, keep: HTMLInputElement[] = []) => {
    for (const i of [...box.querySelectorAll<HTMLInputElement>("input[type=checkbox]")]) {
      i.checked = keep.includes(i) ? !on : on;
    }
    const page = box.closest("form")!.querySelector<HTMLInputElement>("input[name=page]");
    if (page) page.value = ""; // a filter changed
    parents.forEach(sync);
    label();
    paint();
    htmx.trigger(box.closest("form")!, "change");
  };
  box.querySelector(".clear")!.addEventListener("click", () => setAll(false));
  // A job row's source Only this (see below): just that source, as its row's Only this does.
  box.addEventListener("only-source", e => {
    const name = (e as CustomEvent<string>).detail;
    const input = [...box.querySelectorAll<HTMLInputElement>("input.parent, :scope .menu > label > input")]
      .find(i => i.value === name);
    if (input) setAll(false, input.classList.contains("parent") ? [input, ...kids(input)] : [input]);
  });

  // Each row: Only this (just this source, board or group) and Hide (everything but it), shown
  // while the row is hovered. A group's buttons act on the group and its boards.
  const tool = (cls: string, title: string, icon: string, act: () => void) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = cls;
    b.title = b.ariaLabel = title;
    b.innerHTML = icon;
    b.addEventListener("click", e => {
      e.preventDefault(); // not the row's own click: no checkbox toggle, no group open/close
      e.stopPropagation();
      act();
    });
    return b;
  };
  const rowsWithBoxes = [
    ...menu.querySelectorAll<HTMLElement>(":scope > label, details.group > summary, label.sub"),
  ];
  for (const row of rowsWithBoxes) {
    const input = row.querySelector<HTMLInputElement>("input")!;
    const name = row.textContent!.trim();
    const these = input.classList.contains("parent") ? [input, ...kids(input)] : [input];
    const tools = document.createElement("span");
    tools.className = "row-tools";
    tools.append(
      tool("only", `Only ${name}`, ONLY_ICON, () => setAll(false, these)),
      tool("hide", `Hide ${name}`, '<img src="/ui/static/hide.png" alt="">', () => setAll(true, these)),
    );
    row.append(tools);
  }

  parents.forEach(sync);
  label();
}

// Pay: any, hourly or not, then (below the rule) a range, per hour when Hourly is picked and
// per year otherwise. The summary says what's picked.
for (const box of document.querySelectorAll<HTMLDetailsElement>("form.filters details.pay")) {
  const input = (name: string) => box.querySelector<HTMLInputElement>(`input[name=${name}]`)!;
  const label = () => {
    const mode = box.querySelector<HTMLInputElement>("input[name=pay]:checked")!;
    const hourly = mode.value === "hourly";
    box.querySelector(".per")!.textContent = hourly ? "per hour" : "per year";
    const [min, max] = [input("pay_min").value, input("pay_max").value];
    const range = min && max ? `${min}–${max}` : min ? `≥ ${min}` : max ? `≤ ${max}` : "";
    const name = mode.parentElement?.textContent?.trim() ?? "";
    box.querySelector(":scope > summary")!.textContent =
      range ? `${mode.value ? name : "Pay"} ${range}${hourly ? "/hr" : "/yr"}` : name;
  };
  box.addEventListener("input", label);
  box.addEventListener("change", label);
  label();
}

// Show: the kinds of job shown, a job showing if any of its kinds is checked. The summary says
// which; each row's Only this checks just it. The last one checked can't be unchecked (none
// would show nothing). Capture, so it runs before htmx reads the form.
for (const box of document.querySelectorAll<HTMLDetailsElement>("form.filters details.include")) {
  const inputs = [...box.querySelectorAll<HTMLInputElement>("input[name=include]")];
  const label = () => {
    box.querySelector(":scope > summary")!.textContent = inputs.filter(i => i.checked)
      .map(i => i.parentElement!.textContent!.trim()).join(", ");
  };
  box.addEventListener("change", e => {
    const input = e.target as HTMLInputElement;
    if (!inputs.some(i => i.checked)) input.checked = true;
    label();
  }, { capture: true });
  for (const input of inputs) {
    const row = input.parentElement!;
    const name = row.textContent!.trim();
    const only = document.createElement("button");
    only.type = "button";
    only.className = "only";
    only.title = only.ariaLabel = `Only ${name}`;
    only.innerHTML = ONLY_ICON;
    only.addEventListener("click", e => {
      e.preventDefault(); // not the row's own click: no checkbox toggle
      e.stopPropagation();
      for (const i of inputs) i.checked = i === input;
      input.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const tools = document.createElement("span");
    tools.className = "row-tools";
    tools.append(only);
    row.append(tools);
  }
  label();
}

// Paging: ‹ Prev / Next › (under the rows) set the form's page and send it like any filter
// change; any other change goes back to page 1. Capture, so it runs before htmx reads the form.
for (const form of document.querySelectorAll<HTMLFormElement>("form.filters")) {
  const page = form.querySelector<HTMLInputElement>("input[name=page]")!;
  for (const type of ["input", "change"]) {
    form.addEventListener(type, e => {
      const t = e.target as HTMLElement;
      if (t !== form && t.dataset.local === undefined) page.value = ""; // a filter changed
    }, { capture: true });
  }
  document.addEventListener("click", e => {
    const b = (e.target as Element).closest<HTMLButtonElement>("tr.pager button[data-page]");
    if (!b) return;
    page.value = b.dataset.page === "1" ? "" : b.dataset.page!;
    htmx.trigger(form, "change");
    document.querySelector("table")?.scrollIntoView({ block: "start" });
  });
}

// The filters live in the URL too, so a reload or a bookmark shows the same jobs (the server
// fills the form from it). Replaced, not pushed: Back leaves the page instead of stepping
// back through every change. Runs as htmx sends, after the handlers above set the names.
for (const form of document.querySelectorAll<HTMLFormElement>("form.filters")) {
  form.addEventListener("htmx:beforeRequest", () => {
    const params = new URLSearchParams();
    for (const [k, v] of new FormData(form)) {
      if (typeof v === "string" && v) params.append(k, v);
    }
    const qs = params.toString();
    history.replaceState(null, "", qs ? `?${qs}` : location.pathname);
    refreshCompanies(qs);
    // The top bar's links carry them too, so gnfj from About or Preferences comes back here.
    for (const a of document.querySelectorAll<HTMLAnchorElement>("a[data-keep-filters]")) {
      a.search = qs;
    }
  });
}

// An × in the search box and the pay range's boxes, shown while they have text: clearing
// sends the change like typing does. The search box also gets a magnifying glass.
for (const input of document.querySelectorAll<HTMLInputElement>(
  "form.filters input[type=search]:not([data-local]), form.filters input[name=pay_min], "
    + "form.filters input[name=pay_max]",
)) {
  const wrap = document.createElement("span");
  wrap.className = "clearable";
  input.replaceWith(wrap);
  const x = document.createElement("button");
  x.type = "button";
  x.className = "clear-x";
  x.textContent = "×";
  x.title = x.ariaLabel = "Clear";
  wrap.append(input, x);
  if (input.type === "search") { // the magnifying glass, inside on the left
    wrap.insertAdjacentHTML("afterbegin", '<svg class="search-glass" width="14" height="14" '
      + 'viewBox="0 0 16 16" aria-hidden="true"><circle cx="7" cy="7" r="4.5" fill="none" '
      + 'stroke="currentColor" stroke-width="1.6"/><path d="M10.5 10.5 14 14" stroke="currentColor" '
      + 'stroke-width="1.6" stroke-linecap="round"/></svg>');
  }
  const show = () => {
    x.hidden = input.value === "";
    wrap.classList.toggle("set", !x.hidden); // blue while it has text
  };
  input.addEventListener("input", show);
  x.addEventListener("click", () => {
    input.value = "";
    show();
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
    input.focus();
  });
  show();
}

// Company: every company among the jobs the other filters match (all pages), refreshed as they
// change; the server keeps picked ones listed. "Find a company" narrows the list on the page
// only (data-local: it isn't a filter, so it doesn't send anything).
const companyBox = document.querySelector<HTMLDetailsElement>("form.filters details.companies");
const companyList = companyBox?.querySelector<HTMLElement>(".company-list");
const companyFind = companyBox?.querySelector<HTMLInputElement>("input.find");

function companyLabel() {
  if (!companyBox) return;
  const on = [...companyBox.querySelectorAll<HTMLInputElement>("input[name=company]:checked")]
    .map(i => i.value || "(no company)");
  companyBox.querySelector(":scope > summary")!.textContent =
    on.length === 0 ? "All companies" : on.length <= 2 ? on.join(", ") : `${on.length} companies`;
}

// A–Z (as the server lists them) or most jobs first; for as long as the page is open.
let companySort = "name";
function sortCompanies() {
  if (!companyList) return;
  const rows = [...companyList.querySelectorAll<HTMLLabelElement>("label")];
  const jobs = (r: HTMLLabelElement) => Number(r.dataset.jobs);
  if (companySort === "jobs") rows.sort((a, b) => jobs(b) - jobs(a));
  else rows.sort((a, b) => Number(a.dataset.order) - Number(b.dataset.order));
  companyList.append(...rows);
  for (const b of companyBox!.querySelectorAll<HTMLButtonElement>(".sort-bar button")) {
    b.setAttribute("aria-pressed", String(b.dataset.sort === companySort));
  }
}

// All / Selected / Not selected, as in the sources picker: which rows show, with the find box.
// Hidden while every company fits unscrolled.
let companyShow = "all";
function findCompanies() {
  const find = companyFind?.value.trim().toLowerCase() ?? "";
  for (const row of companyList?.querySelectorAll<HTMLLabelElement>("label") ?? []) {
    const on = row.querySelector<HTMLInputElement>("input[name=company]")!.checked;
    const picked = companyShow === "all" || (companyShow === "in") === on;
    row.hidden = !picked || (Boolean(find) && !row.textContent!.toLowerCase().includes(find));
  }
  for (const b of companyBox?.querySelectorAll<HTMLButtonElement>(".pick-bar button") ?? []) {
    b.setAttribute("aria-pressed", String(b.dataset.show === companyShow));
  }
}

function fitPickBar() {
  const bar = companyBox?.querySelector<HTMLElement>(".pick-bar");
  const menu = companyBox?.querySelector<HTMLElement>(".menu");
  if (!bar || !menu || !companyBox!.open) return;
  bar.hidden = true;
  const keep = companyShow;
  companyShow = "all";
  findCompanies();
  const fits = menu.scrollHeight <= menu.clientHeight + 1;
  bar.hidden = fits;
  companyShow = fits ? "all" : keep;
  findCompanies();
}

let companiesAsked = 0;
async function refreshCompanies(qs: string) {
  if (!companyList) return;
  const asked = ++companiesAsked;
  const resp = await fetch(`/companies${qs ? `?${qs}` : ""}`);
  if (!resp.ok || asked !== companiesAsked) return; // a newer refresh is on its way
  companyList.innerHTML = await resp.text();
  sortCompanies();
  findCompanies();
  fitPickBar();
  companyLabel();
}

if (companyBox && companyFind) {
  companyBox.addEventListener("change", () => {
    companyLabel();
    findCompanies(); // a row unchecked under Selected leaves it
  });
  companyBox.addEventListener("toggle", fitPickBar);
  for (const b of companyBox.querySelectorAll<HTMLButtonElement>(".pick-bar button")) {
    b.addEventListener("click", () => {
      companyShow = b.dataset.show!;
      findCompanies();
    });
  }
  for (const b of companyBox.querySelectorAll<HTMLButtonElement>(".sort-bar button")) {
    b.addEventListener("click", () => {
      companySort = b.dataset.sort!;
      sortCompanies();
    });
  }
  // A row's Only this (just this company) and Hide (into Preferences' My Hidden Companies,
  // which takes its jobs out of the list); not the row's own click, so no checkbox toggle.
  const send = () => {
    const page = companyBox.closest("form")!.querySelector<HTMLInputElement>("input[name=page]");
    if (page) page.value = ""; // a filter changed
    companyLabel();
    findCompanies();
    htmx.trigger(companyBox.closest("form")!, "change");
  };
  // The same two, floating over a job row's Company cell; a Source cell's go to the sources
  // picker (Only this) and My Sources (Hide).
  document.addEventListener("click", async e => {
    const button = (e.target as Element).closest<HTMLButtonElement>(".cell-tools button");
    if (!button) return;
    const tools = button.closest<HTMLElement>(".cell-tools")!;
    if (tools.dataset.source) {
      const source = tools.dataset.source;
      if (button.classList.contains("only")) {
        document.querySelector("form.filters details.sources")!
          .dispatchEvent(new CustomEvent("only-source", { detail: source }));
        return;
      }
      const resp = await fetch("/sources/hide", {
        method: "POST", body: new URLSearchParams({ source }),
      });
      if (resp.ok) location.reload(); // the sources picker leaves it out too
      return;
    }
    const company = tools.dataset.company!;
    if (button.classList.contains("only")) {
      let found = false;
      for (const i of companyList!.querySelectorAll<HTMLInputElement>("input[name=company]")) {
        i.checked = i.value === company;
        found ||= i.checked;
      }
      if (!found) { // not listed (e.g. the list is still loading): add it, checked
        companyList!.insertAdjacentHTML("afterbegin", "<label hidden><input type=checkbox "
          + `name="company" checked></label>`);
        companyList!.querySelector<HTMLInputElement>("input[name=company]")!.value = company;
      }
    } else {
      const resp = await fetch("/companies/hide", {
        method: "POST", body: new URLSearchParams({ company }),
      });
      if (!resp.ok) return;
    }
    send();
  });
  companyList!.addEventListener("click", async e => {
    const button = (e.target as Element).closest<HTMLButtonElement>(".row-tools button");
    if (!button) return;
    e.preventDefault();
    const input = button.closest("label")!.querySelector<HTMLInputElement>("input[name=company]")!;
    if (button.classList.contains("only")) {
      for (const i of companyList!.querySelectorAll<HTMLInputElement>("input[name=company]")) {
        i.checked = i === input;
      }
    } else {
      const resp = await fetch("/companies/hide", {
        method: "POST", body: new URLSearchParams({ company: input.value }),
      });
      if (!resp.ok) return;
      input.checked = false;
    }
    send();
  });
  // Not a filter: the form mustn't send for it, on typing, leaving it, or Enter.
  companyFind.addEventListener("input", e => {
    e.stopPropagation();
    findCompanies();
  });
  companyFind.addEventListener("change", e => e.stopPropagation());
  companyFind.addEventListener("keydown", e => {
    if (e.key === "Enter") e.preventDefault();
  });
  companyBox.querySelector(".clear")!.addEventListener("click", () => {
    for (const i of companyBox.querySelectorAll<HTMLInputElement>("input[name=company]")) {
      i.checked = false;
    }
    const page = companyBox.closest("form")!.querySelector<HTMLInputElement>("input[name=page]");
    if (page) page.value = ""; // a filter changed
    companyLabel();
    htmx.trigger(companyBox.closest("form")!, "change");
  });
  companyLabel();
}

// An × beside each filter that's set (Company, Sources, Score, Age, Pay, Show): it puts that
// one filter back to its default, which sends the change like any other. Score, Age, Pay and
// Show count as set when they differ from the user's default filters (Make these my defaults
// changes those); Company, which has no default, when it has anything; Sources when not every
// source is selected, defaults or not (its × selects them all).
for (const form of document.querySelectorAll<HTMLFormElement>("form.filters")) {
  const pick = (sel: string) => form.querySelector<HTMLElement>(sel);
  let defaults = new URLSearchParams(pick(".clear-filters")?.dataset.defaults ?? "");
  const byDefault = (name: string) => defaults.get(name) ?? "";
  const reset = (el: HTMLSelectElement | HTMLInputElement) =>
    el.dispatchEvent(new Event("change", { bubbles: true }));
  const select = (name: string): [HTMLElement | null, () => boolean, () => void] => {
    const s = form.querySelector<HTMLSelectElement>(`select[name=${name}]`);
    return [s, () => s!.value !== byDefault(name), () => { s!.value = byDefault(name); reset(s!); }];
  };
  const box = (sel: string, name: string): [HTMLElement | null, () => boolean, () => void] => {
    const d = pick(sel);
    return [d, () => !!d?.querySelector(`input[name=${name}]:checked`),
      () => d!.querySelector<HTMLButtonElement>(".clear")!.click()];
  };
  const scores = [...form.querySelectorAll<HTMLSelectElement>(".score-range select")];
  const payBox = pick("details.pay");
  const includeBox = pick("details.include");
  const includes = [...includeBox?.querySelectorAll<HTMLInputElement>("input[name=include]") ?? []];
  const includeDefault = () => defaults.has("include") ? defaults.getAll("include")
    : (includeBox?.dataset.default ?? "").split(" ");
  const payInput = (name: string) => payBox!.querySelector<HTMLInputElement>(`input[name=${name}]`)!;
  const controls: [HTMLElement | null, () => boolean, () => void][] = [
    box("details.companies", "company"),
    sourcesControl(pick("details.sources")),
    [pick(".score-range"), () => scores.some(s => s.value !== byDefault(s.name)), () => {
      for (const s of scores) s.value = byDefault(s.name);
      reset(scores[0]);
    }],
    select("age"),
    [includeBox, () => includes.some(i => i.checked !== includeDefault().includes(i.value)), () => {
      for (const i of includes) i.checked = includeDefault().includes(i.value);
      reset(includes[0]);
    }],
    [payBox, () => (payBox?.querySelector<HTMLInputElement>("input[name=pay]:checked")?.value ?? "")
      !== byDefault("pay") || payInput("pay_min").value !== byDefault("pay_min")
      || payInput("pay_max").value !== byDefault("pay_max"),
    () => {
      for (const name of ["pay_min", "pay_max"]) {
        const input = payInput(name);
        input.value = byDefault(name);
        const x = input.parentElement!.querySelector<HTMLButtonElement>(".clear-x");
        if (x) x.hidden = input.value === "";
        input.parentElement!.classList.toggle("set", input.value !== "");
      }
      const pay = payBox!.querySelector<HTMLInputElement>(`input[name=pay][value="${byDefault("pay")}"]`)
        ?? payBox!.querySelector<HTMLInputElement>('input[name=pay][value=""]')!;
      pay.checked = true;
      reset(pay);
    }],
  ];
  function sourcesControl(d: HTMLElement | null): [HTMLElement | null, () => boolean, () => void] {
    const leaves = () => [...d?.querySelectorAll<HTMLInputElement>(
      "input[type=checkbox]:not(.parent)") ?? []];
    return [d, () => leaves().some(i => i.checked) && !leaves().every(i => i.checked),
      () => d!.querySelector<HTMLButtonElement>(".clear")!.click()];
  }
  const updates: (() => void)[] = [];
  for (const [el, isSet, clear] of controls) {
    if (!el) continue;
    const wrap = document.createElement("span");
    wrap.className = "filter-ctl";
    el.replaceWith(wrap);
    const x = document.createElement("button");
    x.type = "button";
    x.className = "filter-x";
    x.textContent = "×";
    x.title = x.ariaLabel = "Reset this filter";
    wrap.append(el, x);
    x.addEventListener("click", () => {
      clear();
      x.hidden = true;
    });
    const update = () => { // set: blue, with its × (see the filter box below)
      x.hidden = !isSet();
      wrap.classList.toggle("set", !x.hidden);
    };
    updates.push(update);
    update();
  }
  const updateAll = () => updates.forEach(u => u());
  form.addEventListener("change", updateAll);
  form.addEventListener("input", updateAll);
  form.addEventListener("htmx:afterRequest", updateAll);
  form.addEventListener("defaultsSaved", e => { // Make these my defaults: what's set now
    defaults = new URLSearchParams((e as CustomEvent<{ query: string }>).detail.query);
    updateAll();
  });
  document.addEventListener("click", e => { // Only this / Hide change checkboxes without a change
    if ((e.target as Element).closest(".row-tools, .cell-tools")) setTimeout(updateAll);
  });
}

// The filter box: the icon opens and closes the panel of filters under the search;
// Escape closes it (an open dropdown takes Escape first, see dropdowns.ts) before the job
// panel, and so does a click outside it. The icon is highlighted while the filters differ from the user's defaults, and
// hovering it summarises those set;
// Back to defaults (the page afresh, with the user's default filters) is enabled while the
// filters differ from those defaults.
for (const form of document.querySelectorAll<HTMLFormElement>("form.filters")) {
  const toggle = form.querySelector<HTMLButtonElement>(".filter-toggle");
  if (!toggle) continue;
  const clearAll = form.querySelector<HTMLButtonElement>(".clear-filters");
  // The page afresh, with only the search and the columns: every filter at its default
  clearAll?.addEventListener("click", () => {
    const keep = new URLSearchParams();
    for (const [name, value] of new FormData(form)) {
      if (name === "q" && value || name === "cols" || name === "sort" && value) {
        keep.append(name, value as string);
      }
    }
    // The page afresh: the click is taken (the button disabled) and, if it takes a while,
    // the loading screen shows, as for the list's own reloads
    if (clearAll) clearAll.disabled = true;
    document.body.classList.add("page-loading");
    location.assign(`${location.pathname}?${keep}`);
  });
  // Back to this page from the next (the browser's page cache): as it was before the click
  addEventListener("pageshow", (e) => {
    if (!e.persisted || !document.body.classList.contains("page-loading")) return;
    document.body.classList.remove("page-loading");
    if (clearAll) clearAll.disabled = false;  // enabled to be clicked
  });
  // The filters Back to defaults resets, as a comparable string ("" values left out)
  const filters = (pairs: Iterable<[string, string]>) => {
    const keys = new Set((clearAll?.dataset.keys ?? "").split(" "));
    return [...pairs].filter(([k, v]) => keys.has(k) && v).map(([k, v]) => `${k}=${v}`)
      .sort().join("&");
  };
  let defaults = filters(new URLSearchParams(clearAll?.dataset.defaults ?? ""));
  const atDefaults = () => filters([...new FormData(form)].map(
    ([k, v]) => [k, String(v)] as [string, string])) === defaults;
  const open = (on: boolean) => {
    form.classList.toggle("open", on);
    toggle.setAttribute("aria-expanded", String(on));
  };
  toggle.addEventListener("click", () => open(!form.classList.contains("open")));
  document.addEventListener("keydown", e => {
    if (e.key !== "Escape" || !form.classList.contains("open")) return;
    open(false);
    e.stopImmediatePropagation();
  });
  // A click outside the filter box closes it (not one on something the click removed)
  document.addEventListener("click", e => {
    const t = e.target as Node;
    if (form.classList.contains("open") && t.isConnected && !form.contains(t)) open(false);
  });

  // What's set (the blue ones, which can be cleared), in each field's words: a select's option,
  // a dropdown's summary.
  // Location: All, or any of its kinds. Checking All unchecks the kinds; checking a kind
  // unchecks All; with none left, All again. Include unspecified goes with On-Site or Relocate.
  // Runs before htmx's handler on the form, so what it sends is already right.
  const all = form.querySelector<HTMLInputElement>("input.loc-all");
  const kinds = [...form.querySelectorAll<HTMLInputElement>("input[name=loc]")];
  const unspecified = form.querySelector<HTMLLabelElement>("label.unspecified");
  const showUnspecified = () => {
    if (!unspecified) return;
    unspecified.hidden = !kinds.some(k => k.checked && ["local", "relocate"].includes(k.value));
    if (unspecified.hidden) unspecified.querySelector("input")!.checked = false;
  };
  form.addEventListener("change", e => {
    const box = e.target as HTMLInputElement;
    if (box === all) {
      if (all.checked) kinds.forEach(k => { k.checked = false; });
      else if (!kinds.some(k => k.checked)) all.checked = true;  // All until a kind is
    } else if (kinds.includes(box) && all) {
      all.checked = !kinds.some(k => k.checked);
    } else {
      return;
    }
    showUnspecified();
  }, { capture: true });
  const summarise = () => {
    // Every filter set, each under its field's name ("Location: On-Site", "Level: Senior,
    // Unspecified"), and the search: the whole of what narrows the list
    const parts: string[] = [];
    const q = form.querySelector<HTMLInputElement>("input[name=q]")?.value.trim();
    if (q) parts.push(`Search: “${q}”`);
    for (const field of form.querySelectorAll<HTMLElement>(".filter-panel .field")) {
      const label = field.querySelector(".field-label")?.textContent?.trim() ?? "";
      const boxes = field.querySelectorAll<HTMLInputElement>(
        "input[name=level], input[name=loc]");
      if (boxes.length) {
        const on = [...boxes].filter(b => b.checked && !b.disabled).map(b => b.parentElement!.textContent!.trim());
        const also = field.querySelector<HTMLLabelElement>("label.unspecified:not([hidden])");
        const plus = also?.querySelector("input")!.checked ? ` + ${also.textContent!.trim()}` : "";
        if (on.length) parts.push(`${label}: ${on.join(", ")}${plus}`);
        continue;
      }
      const selects = [...field.querySelectorAll("select")];
      if (selects.length) {  // Score has two: its range
        const also = field.querySelector<HTMLLabelElement>("label.unspecified:not([hidden])");
        const plus = also?.querySelector("input")!.checked ? ` + ${also.textContent!.trim()}` : "";
        const set = selects.filter(s => s.value && !s.disabled);
        if (set.length) {
          parts.push(`${label}: ${set.map(s => s.selectedOptions[0].text).join(", ")}${plus}`);
        }
        continue;
      }
      if (field.querySelector(":scope > .filter-ctl.set")) {  // Sources, Company, Pay, Show
        parts.push(`${label}: ${field.querySelector("details > summary")!.textContent!.trim()}`);
      }
    }
    // Blue only when the filters differ from the defaults (Back to defaults has something
    // to do); the tooltip names every filter set either way
    const defaulted = atDefaults();
    toggle.classList.toggle("set", !defaulted);
    if (clearAll) {  // at the defaults it says so, and has nothing to do
      clearAll.disabled = defaulted;
      clearAll.textContent = defaulted ? "My filters" : "Back to defaults";
    }
    toggle.title = parts.length ? `Filters: ${parts.join(" · ")}` : "Filters";
  };
  // After the × updates (they listen on the form too, earlier)
  for (const type of ["change", "input", "htmx:afterRequest"]) {
    form.addEventListener(type, () => setTimeout(summarise));
  }
  document.addEventListener("click", e => {
    if ((e.target as Element).closest(".row-tools, .cell-tools, .filter-x")) setTimeout(summarise);
  });
  // Make these my defaults: what's set now is the defaults
  form.addEventListener("defaultsSaved", e => {
    const query = (e as CustomEvent<{ query: string }>).detail.query;
    if (clearAll) clearAll.dataset.defaults = query;
    defaults = filters(new URLSearchParams(query));
    summarise();
  });
  summarise();
}

// While the scoring note shows (a fetch round, a new guest's jobs), a reload starts at the
// top, where the note is, not where the page was scrolled to; otherwise the browser puts it
// back as usual.
if (document.getElementById("scoring-note")) {
  history.scrollRestoration = "manual";
  scrollTo(0, 0);
} else {
  history.scrollRestoration = "auto";
}
