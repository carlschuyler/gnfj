// Under `serve --reload` (./gnfj) every page reloads itself when the server restarts after a
// code change or a page file changes, and its title ends in DEV. Elsewhere /api/dev/reload
// is 404 and this stops.
(async function liveReload() {
  const token = async (): Promise<string | undefined> => {
    const resp = await fetch("/api/dev/reload");
    return resp.ok ? ((await resp.json()) as { token: string }).token : undefined;
  };
  let start: string | undefined;
  try {
    start = await token();
  } catch {
    return;
  }
  if (start === undefined) return;
  document.title += " DEV";
  setInterval(async () => {
    try {
      const now = await token();
      if (now !== undefined && now !== start) location.reload();
    } catch {
      // restarting: try again
    }
  }, 1000);
})();

export {};
