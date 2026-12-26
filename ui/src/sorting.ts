// Stable sorting by column, shared by the job list and the Review tab: a click sorts by the
// column (highest/newest first for those in descendingFirst, else A to Z), again the other way.
// Every earlier sort follows the latest ("-company,score"), so ties keep their order, as sorting
// the whole list stably each time would; a column sorted by again moves to the front (its
// earlier sort can't break any tie of its own). The server sorts by the result.
export function nextSort(current: string, name: string, descendingFirst: Set<string>): string {
  const sorts = current ? current.split(",") : [];
  const latest = sorts[0]?.replace(/^-/, "") === name ? sorts[0] : "";
  const next = latest ? (latest.startsWith("-") ? name : `-${name}`)
    : descendingFirst.has(name) ? `-${name}` : name;
  const earlier = sorts.filter(s => s.replace(/^-/, "") !== name);
  return [next, ...earlier].join(",");
}
