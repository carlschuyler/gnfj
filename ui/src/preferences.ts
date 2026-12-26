import { wirePlaces } from "./places.js";

// Preferences: each tab's form has its own Save, enabled only while something in that form
// differs from what was last saved. A save that came back as an error (the message shown
// has class "error") keeps it enabled.
for (const form of document.querySelectorAll<HTMLFormElement>("form.prefs")) {
  const save = form.querySelector<HTMLButtonElement>("button[type=submit]")!;
  const saved = form.querySelector<HTMLElement>(".saved")!;
  const boxes = [...form.querySelectorAll<HTMLTextAreaElement | HTMLInputElement>(
    "textarea, input[type=checkbox]:not(.parent)")]; // a group's box follows its boards
  const value = (b: HTMLTextAreaElement | HTMLInputElement) =>
    b.type === "checkbox" ? String((b as HTMLInputElement).checked) : b.value;

  let baseline = boxes.map(value);
  const sync = () => {
    save.disabled = boxes.every((b, i) => value(b) === baseline[i]);
  };

  form.addEventListener("change", sync); // checkboxes
  form.addEventListener("input", () => {
    saved.replaceChildren(); // an old "Saved." no longer applies
    sync();
  });
  form.addEventListener("htmx:afterSwap", () => {
    if (!saved.querySelector(".error")) baseline = boxes.map(value);
    sync();
  });
  sync();
}

// My Sources: a source's box before its boards is checked when all are, mixed when some are,
// empty when none are; it checks or unchecks them all. It isn't sent: the boards say it all.
for (const tree of document.querySelectorAll<HTMLElement>(".my-sources")) {
  const parents = [...tree.querySelectorAll<HTMLInputElement>("input.parent")];
  const kids = (p: HTMLInputElement) =>
    [...tree.querySelectorAll<HTMLInputElement>("input.child")].filter(k => k.dataset.parent === p.value);
  const sync = (p: HTMLInputElement) => {
    const on = kids(p).filter(k => k.checked).length;
    p.checked = on > 0 && on === kids(p).length;
    p.indeterminate = on > 0 && !p.checked;
  };
  tree.addEventListener("change", e => {
    const i = e.target as HTMLInputElement;
    if (i.classList.contains("parent")) for (const k of kids(i)) k.checked = i.checked;
    const parent = i.classList.contains("child") ? parents.find(p => p.value === i.dataset.parent) : i;
    if (parent?.classList.contains("parent")) sync(parent);
  });
  parents.forEach(sync);

  // All / Selected / Not selected, as in the pickers: which rows show. A group shows under
  // either when its boards are mixed.
  const tools = tree.previousElementSibling?.classList.contains("my-sources-tools")
    ? tree.previousElementSibling as HTMLElement : null;
  const bar = tools?.querySelector<HTMLElement>(".my-sources-show");
  // Collapse or expand every group, as in the sources picker.
  for (const [cls, open] of [["collapse-all", false], ["expand-all", true]] as const) {
    tools?.querySelector(`.${cls}`)?.addEventListener("click", () => {
      for (const g of tree.querySelectorAll<HTMLDetailsElement>("details.group")) g.open = open;
    });
  }
  let show = "all";
  const shown = (i: HTMLInputElement) =>
    show === "in" ? i.checked || i.indeterminate : show === "out" ? !i.checked : true;
  const paint = () => {
    for (const a of bar?.querySelectorAll<HTMLElement>("[data-show]") ?? []) {
      if (a.dataset.show === show) a.setAttribute("aria-current", "true");
      else a.removeAttribute("aria-current");
    }
    for (const row of tree.querySelectorAll<HTMLLabelElement>("label")) {
      row.hidden = !shown(row.querySelector("input")!);
    }
    for (const g of tree.querySelectorAll<HTMLDetailsElement>("details.group")) {
      g.hidden = !shown(g.querySelector<HTMLInputElement>("input.parent")!);
    }
  };
  for (const a of bar?.querySelectorAll<HTMLElement>("[data-show]") ?? []) {
    a.addEventListener("click", e => {
      e.preventDefault(); // stay on this tab
      show = a.dataset.show!;
      paint();
    });
  }
  tree.addEventListener("change", paint);
}

export {};

// Lookup under each places box (home, top choices, other places, relocate): places.ts
wirePlaces(document, "/preferences/places");
