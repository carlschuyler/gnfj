// Unsaving a job whose My Jobs entry has files deletes them with it, so the server asks first
// (an "unsave-has-files" event, with the save toggle's slot and the entry's address in My
// Jobs): Unsave clicks the toggle again, saying to go ahead (its slot's data-files); Cancel, nothing.
const dialog = document.getElementById("unsave-dialog") as HTMLDialogElement | null;

document.body.addEventListener("unsave-has-files", e => {
  const { slot, entry } = (e as CustomEvent<{ slot: string; entry: string }>).detail;
  if (!dialog) return;
  dialog.querySelector<HTMLAnchorElement>(".unsave-entry")!.href = entry;
  dialog.returnValue = "";
  dialog.showModal();
  dialog.addEventListener("close", () => {
    const box = document.getElementById(slot);
    const button = box?.querySelector<HTMLButtonElement>("button.save");
    if (dialog.returnValue !== "unsave" || !box || !button) return;
    box.dataset.files = "1";  // the response replaces the slot, and this with it
    button.click();
  }, { once: true });
});

export {};
