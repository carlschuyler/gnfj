// A page's subtabs: links to "#name" above sections "panel-name"; the one named
// in the URL hash shows (the first when none is), the others are hidden. The tab is in the
// URL, so a reload keeps it. A hash naming something inside a panel ("#entry-4") shows that
// panel, opens it if it's collapsed (a <details>) and scrolls to it.
const links = [...document.querySelectorAll<HTMLAnchorElement>(".subtabs a")];
const tabs = links.map(a => a.hash.slice(1));

function showTab() {
  const hash = location.hash.slice(1);
  const inside = hash && !tabs.includes(hash)
    ? document.getElementById(hash)?.closest<HTMLElement>("[id^='panel-']") : null;
  const tab = tabs.includes(hash) ? hash : inside ? inside.id.slice("panel-".length) : tabs[0];
  for (const t of tabs) document.getElementById(`panel-${t}`)!.hidden = t !== tab;
  if (inside) {
    const target = document.getElementById(hash)!;
    if (target instanceof HTMLDetailsElement) target.open = true;
    target.scrollIntoView();
  }
  for (const a of links) {
    if (a.hash === `#${tab}`) a.setAttribute("aria-current", "true");
    else a.removeAttribute("aria-current");
  }
}

window.addEventListener("hashchange", showTab);
showTab();

export {};
