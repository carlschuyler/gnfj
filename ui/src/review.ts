// The Review tab: its lists' Score and Verdict headers sort both lists, stably
// (sorting.ts), on the server; the order is kept in the page's URL (?sort=), so a reload
// shows it, and in the list's own reload after a review is saved.
import { nextSort } from "./sorting";

declare const htmx: {
  ajax(verb: string, path: string, options: { target: string; swap: string }): void;
};

const DESCENDING_FIRST = new Set(["score", "verdict"]);

document.addEventListener("click", e => {
  const button = (e.target as Element).closest<HTMLButtonElement>(".review-rows button.sort");
  if (!button) return;
  const url = new URL(location.href);
  const sort = nextSort(url.searchParams.get("sort") ?? "", button.dataset.sort!,
                        DESCENDING_FIRST);
  url.searchParams.set("sort", sort);
  history.replaceState(null, "", url);
  htmx.ajax("GET", `/review/list?sort=${encodeURIComponent(sort)}`,
            { target: "#review-list", swap: "outerHTML" });
});

export {};
