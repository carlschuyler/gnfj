// Lookup for places boxes (the guest form's, Preferences'): each .places-field's textarea, its
// US ZIP codes and cities, becomes the places near them (the server's places.suggest), one a
// line, to edit; then "Lookup again", off until the box is edited. Filling the box is an input
// like typing (so Preferences' Save turns on), but not an edit that turns Lookup on again.
export function wirePlaces(root: ParentNode, endpoint: string, extra: Record<string, string> = {}): void {
  for (const field of root.querySelectorAll<HTMLElement>(".places-field")) {
    const box = field.querySelector<HTMLTextAreaElement>("textarea");
    const lookup = field.querySelector<HTMLButtonElement>("button.lookup-places");
    const said = field.querySelector<HTMLElement>(".lookup-said");
    if (!box || !lookup || !said) continue;
    let filling = false;
    box.addEventListener("input", () => {
      if (filling) return;
      lookup.disabled = false;
      said.textContent = "";
    });
    lookup.addEventListener("click", async () => {
      lookup.disabled = true;
      said.textContent = "Looking up…";
      const body = new FormData();
      for (const [k, v] of Object.entries(extra)) body.set(k, v);
      body.set("location", box.value);
      try {
        const resp = await fetch(endpoint, { method: "POST", body });
        if (!resp.ok) throw new Error(String(resp.status));
        const { places } = (await resp.json()) as { places: string[] };
        box.value = places.join("\n");
        box.rows = Math.min(Math.max(places.length, 4), 12);
        filling = true;
        box.dispatchEvent(new Event("input", { bubbles: true }));
        filling = false;
        said.textContent = places.length ? `${places.length} places. Edit them as you like.` : "";
        lookup.textContent = "Lookup again";  // off until the box is edited
      } catch {
        said.textContent = "Lookup didn't work; the box is as it was.";
        lookup.disabled = false;
      }
    });
  }
}
