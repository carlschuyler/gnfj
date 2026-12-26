// Every page: Esc closes an open dropdown (the filter menus) and puts the focus
// back on its button, or an open popover (an (i)'s help). It listens first (capture) and
// keeps that Esc from closing anything else, such as the job panel.
document.addEventListener("keydown", e => {
  if (e.key !== "Escape") return;
  const open = [...document.querySelectorAll<HTMLDetailsElement>("details.multi[open]")];
  for (const menu of open) {
    menu.open = false;
    menu.querySelector<HTMLElement>(":scope > summary")?.focus();
  }
  const pops = [...document.querySelectorAll<HTMLElement>("[popover]:popover-open")];
  for (const pop of pops) pop.hidePopover();
  if (open.length || pops.length) e.stopImmediatePropagation();
}, { capture: true });

export {};
