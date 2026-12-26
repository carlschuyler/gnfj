// My Jobs: Upload, and Delete.
//
// Upload (.upload[data-upload]): files chosen with its button, or files or a folder
// dropped on it, posted as the entry's next version, which adds them to its current files.
// Ones with the same name as a current file (data-files) replace it, if the Replace dialog
// says so; it isn't asked about ones the same as the current file (data-version's), as when
// a job's files are downloaded again: the server leaves those out, and makes no new version
// if nothing changed. Then the page shows the entry again. No folder picker: browsers put a prompt of
// their own before it, and with the Replace dialog that would be two.

// A file with where it is in what was chosen ("Life360/resume.pdf"); the server takes the
// folder's name from it, and leaves out hidden files and the folder's provenance file
type Picked = { file: File; path: string };

const PROVENANCE = "gnfj.json";
const replaceDialog = document.getElementById("replace-dialog") as HTMLDialogElement | null;

function baseName(path: string): string {
  return path.split("/").pop() ?? path;
}

// Asks whether to replace these files; true on Replace
function confirmReplace(names: string[]): Promise<boolean> {
  if (!replaceDialog) return Promise.resolve(true);
  replaceDialog.querySelector(".replace-what")!.textContent =
    `Already there: ${names.join(", ")}. Replace ${names.length === 1 ? "it" : "them"} with the one${names.length === 1 ? "" : "s"} uploaded?`;
  replaceDialog.returnValue = "";
  replaceDialog.showModal();
  return new Promise(resolve => replaceDialog.addEventListener(
    "close", () => resolve(replaceDialog.returnValue === "replace"), { once: true }));
}

// Whether the picked file is byte for byte the current one of its name (the latest
// version's); false if that can't be told
async function sameAsCurrent(box: HTMLElement, p: Picked): Promise<boolean> {
  try {
    const resp = await fetch(
      `/applications/versions/${box.dataset.version}/files/${encodeURIComponent(baseName(p.path))}`);
    if (!resp.ok) return false;
    const [have, got] = await Promise.all([resp.arrayBuffer(), p.file.arrayBuffer()]);
    const a = new Uint8Array(have), b = new Uint8Array(got);
    return a.length === b.length && a.every((x, i) => x === b[i]);
  } catch {
    return false;
  }
}

async function upload(box: HTMLElement, picked: Picked[]): Promise<void> {
  const say = (text: string) => { box.querySelector(".upload-msg")!.textContent = text; };
  const kept = picked.filter(p => !baseName(p.path).startsWith(".") && baseName(p.path) !== PROVENANCE);
  if (!kept.length) {
    say("Nothing to upload there.");
    return;
  }
  const current: string[] = JSON.parse(box.dataset.files ?? "[]");
  const clashing = kept.filter(p => current.includes(baseName(p.path)));
  const unchanged = await Promise.all(clashing.map(p => sameAsCurrent(box, p)));
  const same = [...new Set(clashing.filter((_, i) => !unchanged[i]).map(p => baseName(p.path)))];
  if (clashing.length === kept.length && unchanged.every(Boolean)) {
    say("Nothing changed: the same as its current files.");
    return;
  }
  if (same.length && !await confirmReplace(same)) {
    say("");
    return;
  }
  const form = new FormData();
  for (const p of picked) form.append("files", p.file, p.path);
  say("Uploading…");
  const resp = await fetch(box.dataset.upload!, { method: "POST", body: form, headers: { "x-upload": "1" } });
  if (!resp.ok) {
    say(await resp.text());
    return;
  }
  location.hash = `entry-${box.dataset.entry}`;
  location.reload();
}

// Every file under a dropped folder, with its path
async function filesUnder(entry: FileSystemEntry, path: string): Promise<Picked[]> {
  if (entry.isFile) {
    const file = await new Promise<File>((ok, fail) => (entry as FileSystemFileEntry).file(ok, fail));
    return [{ file, path: path + entry.name }];
  }
  const reader = (entry as FileSystemDirectoryEntry).createReader();
  const out: Picked[] = [];
  for (;;) {  // readEntries gives a batch at a time, then none
    const batch = await new Promise<FileSystemEntry[]>((ok, fail) => reader.readEntries(ok, fail));
    if (!batch.length) return out;
    for (const e of batch) out.push(...await filesUnder(e, `${path}${entry.name}/`));
  }
}

for (const box of document.querySelectorAll<HTMLElement>(".upload[data-upload]")) {
  const input = box.querySelector<HTMLInputElement>(".pick-files")!;
  box.querySelector(".upload-button")!.addEventListener("click", () => input.click());
  input.addEventListener("change", () => {
    const picked = [...input.files ?? []].map(f => ({ file: f, path: f.name }));
    input.value = "";  // the same choice again still counts as a change
    if (picked.length) upload(box, picked);
  });
  box.addEventListener("dragover", e => {
    e.preventDefault();
    box.classList.add("dragging");
  });
  box.addEventListener("dragleave", () => box.classList.remove("dragging"));
  box.addEventListener("drop", async e => {
    e.preventDefault();
    box.classList.remove("dragging");
    const entries = [...e.dataTransfer?.items ?? []]
      .map(i => i.webkitGetAsEntry()).filter((x): x is FileSystemEntry => x !== null);
    const picked = (await Promise.all(entries.map(en => filesUnder(en, "")))).flat();
    if (picked.length) upload(box, picked);
  });
}

// Delete (button[data-delete], on an entry with no files or notes): asks, then posts
const deleteDialog = document.getElementById("delete-dialog") as HTMLDialogElement | null;
document.addEventListener("click", e => {
  const button = (e.target as Element).closest<HTMLButtonElement>("button[data-delete]");
  if (!button || !deleteDialog) return;
  e.preventDefault();  // in the entry's summary: not opening it
  deleteDialog.querySelector(".delete-what")!.textContent =
    `${button.dataset.name} leaves My Jobs; a saved job goes back to new.`;
  deleteDialog.returnValue = "";
  deleteDialog.showModal();
  deleteDialog.addEventListener("close", () => {
    if (deleteDialog.returnValue !== "delete") return;
    const form = Object.assign(document.createElement("form"),
                               { method: "post", action: button.dataset.delete! });
    document.body.append(form);
    form.submit();
  }, { once: true });
});

export {};
