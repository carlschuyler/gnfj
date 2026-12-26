// The job list's columns. Dragging a header's right edge resizes its column: the first drag
// fixes every column at its current width in pixels, and after that the table is as wide as
// its columns and scrolls sideways when wider than the page. The Columns picker (above the
// table) shows and hides columns; the server draws the same ones on a reload. Widths last only
// while the page is open.
import { nextSort } from "./sorting";

declare const htmx: { trigger(elt: Element, event: string): void };

const MIN_WIDTH = 40;
const ADDED_WIDTH = 100; // a column shown again once widths are in pixels

// A header's button sorts the list by its column (on the server, so every page), stably
// (sorting.ts). The order rides in the filters form (input name=sort), so the URL keeps it.
const DESCENDING_FIRST = new Set(["score", "salary", "posted", "level"]);
for (const table of document.querySelectorAll<HTMLTableElement>("table.jobs")) {
  const form = document.querySelector<HTMLFormElement>("form#filters");
  const sort = form?.querySelector<HTMLInputElement>("input[name=sort]");
  if (!form || !sort) continue;
  table.querySelector("thead")!.addEventListener("click", e => {
    const button = (e.target as Element).closest<HTMLButtonElement>("button.sort");
    if (!button) return;
    const name = button.dataset.sort!;
    sort.value = nextSort(sort.value, name, DESCENDING_FIRST);
    const next = sort.value.split(",")[0];
    for (const th of table.querySelectorAll<HTMLTableCellElement>("thead th")) {
      if (th.dataset.col === name) {
        th.setAttribute("aria-sort", next.startsWith("-") ? "descending" : "ascending");
      } else th.removeAttribute("aria-sort");
    }
    const page = form.querySelector<HTMLInputElement>("input[name=page]");
    if (page) page.value = ""; // a new order starts at its first page
    htmx.trigger(form, "change");
  });
}

// View: Table, Summary (a few lines a job) or Auto (summary on a small screen; the CSS decides).
// Its radios (in the top bar) belong to the filter form but sit outside it: send the form, for
// the URL.
document.addEventListener("change", e => {
  const view = e.target as HTMLInputElement;
  if (view.name !== "view" || view.type !== "radio") return;
  for (const table of document.querySelectorAll<HTMLTableElement>("table.jobs")) {
    table.dataset.view = view.value || "auto";
  }
  // The dropdown's button takes the picked layout's icon and name, and the menu closes
  const menu = view.closest<HTMLDetailsElement>("details.view-pick");
  const label = view.closest<HTMLLabelElement>("label");
  const button = menu?.querySelector<HTMLElement>(":scope > summary");
  if (menu && label && button) {
    const name = `Layout: ${label.querySelector(":scope > span")!.firstChild!.textContent!.trim()}`;
    button.querySelector("svg")!.innerHTML = label.dataset.icon!;
    button.title = name;
    button.setAttribute("aria-label", name);
    menu.open = false;
  }
  if (view.form) htmx.trigger(view.form, "change");
});

for (const table of document.querySelectorAll<HTMLTableElement>("table.jobs")) {
  const colgroup = table.querySelector("colgroup")!;
  const heads = [...table.querySelectorAll<HTMLTableCellElement>("thead th")];
  const cols = new Map<string, HTMLTableColElement>(
    [...colgroup.querySelectorAll<HTMLTableColElement>("col")].map(c => [c.dataset.col!, c]));
  const px = (el: HTMLElement) => parseFloat(el.style.width);
  const shown = () => heads.filter(th => !th.hidden);

  const freeze = () => {
    if (table.dataset.sized) return;
    for (const th of shown()) cols.get(th.dataset.col!)!.style.width = `${th.getBoundingClientRect().width}px`;
    table.style.width = `${shown().reduce((sum, th) => sum + th.getBoundingClientRect().width, 0)}px`;
    table.dataset.sized = "1";
  };

  for (const th of heads) {
    const grip = document.createElement("span");
    grip.className = "col-grip";
    grip.title = "Drag to resize";
    th.append(grip);
    grip.addEventListener("pointerdown", e => {
      e.preventDefault();
      freeze();
      const col = cols.get(th.dataset.col!)!;
      grip.setPointerCapture(e.pointerId);
      grip.classList.add("dragging");
      const [x0, w0, t0] = [e.clientX, px(col), px(table)];
      const move = (ev: PointerEvent) => {
        const w = Math.max(MIN_WIDTH, w0 + ev.clientX - x0);
        col.style.width = `${w}px`;
        table.style.width = `${t0 + w - w0}px`;
      };
      grip.addEventListener("pointermove", move);
      grip.addEventListener("lostpointercapture", () => {
        grip.removeEventListener("pointermove", move);
        grip.classList.remove("dragging");
      }, { once: true });
    });
  }

  // Show the checked columns: their headers, cells and <col>s (only shown ones have a <col>, so
  // the widths line up with the cells). At least one stays shown.
  const picker = document.querySelector<HTMLElement>("details.columns");
  const apply = () => {
    const boxes = [...picker!.querySelectorAll<HTMLInputElement>("input[name=cols]")];
    const on = new Set(boxes.filter(b => b.checked).map(b => b.value));
    for (const cell of table.querySelectorAll<HTMLElement>("[data-col]")) {
      if (cell.tagName !== "COL") cell.hidden = !on.has(cell.dataset.col!);
    }
    for (const th of heads) {
      const name = th.dataset.col!;
      if (on.has(name) && !cols.has(name)) {
        const col = document.createElement("col");
        col.dataset.col = name;
        col.style.width = table.dataset.sized ? `${ADDED_WIDTH}px` : th.dataset.width!;
        if (table.dataset.sized) table.style.width = `${px(table) + ADDED_WIDTH}px`;
        cols.set(name, col);
      } else if (!on.has(name) && cols.has(name)) {
        if (table.dataset.sized) table.style.width = `${px(table) - px(cols.get(name)!)}px`;
        cols.delete(name);
      }
    }
    colgroup.replaceChildren(...heads.filter(th => on.has(th.dataset.col!)).map(th => cols.get(th.dataset.col!)!));
    for (const td of table.querySelectorAll<HTMLTableCellElement>("tr.pager td, td[colspan]")) {
      td.colSpan = on.size;
    }
  };
  picker?.addEventListener("change", e => {
    const box = e.target as HTMLInputElement;
    const any = picker.querySelector("input[name=cols]:checked");
    if (!any) box.checked = true; // keep at least one column
    apply();
    // Its boxes belong to the filter form but sit outside it: send the form, which puts them in
    // the URL (and the rows the server sends come with the same columns).
    const form = box.form;
    if (form) htmx.trigger(form, "change");
  });
  // The rows the server sends after a change already have the right cells hidden; keep the
  // pager's span right.
  table.addEventListener("htmx:afterSwap", () => picker && apply());
  if (picker) apply();
}

export {};
