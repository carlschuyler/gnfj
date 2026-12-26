// The jobs page: a job's link opens the job in a panel that slides in from the right
// (htmx fills it; Ctrl/Cmd-click still opens the job's own page). × or Esc closes it.
// Dragging its left edge resizes it, for as long as the page is open.
const drawer = document.getElementById("drawer")!;
const body = document.getElementById("drawer-body")!;
const scroll = drawer.querySelector<HTMLElement>(".scroll")!;
const grip = drawer.querySelector<HTMLElement>(".grip")!;
const MIN_WIDTH = 320;

// The job in the panel: its row in the list shaded ("shown") while the panel is open, again
// after the list loads again (filters, the scoring note's reloads)
let shown = "";
const markShown = () => {
  for (const tr of document.querySelectorAll("tr.shown")) tr.classList.remove("shown");
  if (shown && drawer.classList.contains("open")) {
    document.querySelector(`tr[data-job="${shown}"]`)?.classList.add("shown");
  }
};

const close = () => {
  drawer.classList.remove("open");
  drawer.setAttribute("aria-hidden", "true");
  markShown();
};

// A job loaded into the panel opens it; swaps inside the job (its score, its review) bubble
// here too, and mustn't (a saved review closes the panel: "reviewed" below)
body.addEventListener("htmx:afterSwap", e => {
  if (e.target !== body) return;
  drawer.classList.add("open");
  drawer.setAttribute("aria-hidden", "false");
  scroll.scrollTop = 0;
  const path = (e as CustomEvent<{ pathInfo?: { requestPath?: string } }>).detail.pathInfo?.requestPath ?? "";
  shown = /^\/jobs\/(\d+)/.exec(path)?.[1] ?? "";
  markShown();
});
document.body.addEventListener("htmx:afterSwap", e => {
  if ((e.target as Element).id === "rows") markShown();
});

grip.addEventListener("pointerdown", e => {
  e.preventDefault();
  grip.setPointerCapture(e.pointerId);
  drawer.classList.add("resizing");
});
grip.addEventListener("pointermove", e => {
  if (!grip.hasPointerCapture(e.pointerId)) return;
  const max = window.innerWidth - 40; // keep a strip of the list showing
  drawer.style.width = `${Math.max(MIN_WIDTH, Math.min(max, window.innerWidth - e.clientX))}px`;
});
grip.addEventListener("lostpointercapture", () => drawer.classList.remove("resizing"));
drawer.querySelector(".close")!.addEventListener("click", close);

// The job's copy icon: its description as plain text (without the highlighting) to the
// clipboard. Over plain http (not localhost) there's no clipboard API: then it's selected and
// copied the old way.
body.addEventListener("click", async e => {
  const button = (e.target as Element).closest(".copy-desc");
  const desc = body.querySelector<HTMLElement>("pre.desc");
  if (!button || !desc) return;
  const text = desc.textContent ?? "";
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const range = document.createRange();
    range.selectNodeContents(desc);
    const sel = getSelection()!;
    sel.removeAllRanges();
    sel.addRange(range);
    document.execCommand("copy");
    sel.removeAllRanges();
  }
  const done = button.parentElement!.querySelector<HTMLElement>(".copied")!;
  done.hidden = false;
  setTimeout(() => { done.hidden = true; }, 1500);
});
document.addEventListener("keydown", e => {
  // an open dropdown takes Esc first (dropdowns.ts)
  if (e.key === "Escape") close();
});
// A review saved (the Review tab's panel: its verdict is right, saved, or dismissed): the
// server says so with HX-Trigger "reviewed" (not when the form was missing its choice)
document.body.addEventListener("reviewed", close);

export {};

// A job title's tooltip: the full title, and, once it's hovered, what the job's page
// highlights (asked for then, not worked out for every job the list shows)
document.addEventListener("mouseover", async e => {
  const link = (e.target as Element).closest<HTMLAnchorElement>("a[data-highlighted]");
  if (!link) return;
  const url = link.dataset.highlighted!;
  delete link.dataset.highlighted;  // once
  const resp = await fetch(url);
  const names = resp.ok ? (await resp.text()).trim() : "";
  if (names) link.title = `${link.title}\nHighlighted: ${names}`;
});
