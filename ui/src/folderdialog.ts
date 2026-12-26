// Download to Jobs Folder (_stages.html): the first time, it downloads, and its stage shows as
// done at once (the server logs it; the stage's next render says so too). Once downloaded (the
// link's data-downloaded-on), a dialog asks first, saying when: Download again downloads;
// Cancel, nothing.
const dialog = document.getElementById("folder-dialog") as HTMLDialogElement | null;

function downloaded(link: HTMLAnchorElement): void {
  const on = new Date().toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
  link.dataset.downloadedOn = on;
  link.title = `Downloaded ${on}`;
  link.closest(".folder-stage")?.classList.add("done");
}

document.body.addEventListener("click", e => {
  const link = (e.target as Element).closest<HTMLAnchorElement>("a.job-folder");
  if (!link) return;
  if (!link.dataset.downloadedOn || !dialog) {
    downloaded(link);
    return;
  }
  e.preventDefault();
  dialog.querySelector(".folder-downloaded-on")!.textContent = link.dataset.downloadedOn;
  dialog.returnValue = "";
  dialog.showModal();
  dialog.addEventListener("close", () => {
    if (dialog.returnValue !== "download") return;
    const again = document.createElement("a");  // the link's own download, without asking
    again.href = link.href;
    again.download = "";
    again.click();
    downloaded(link);
  }, { once: true });
});

export {};
