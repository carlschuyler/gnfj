// Admin: Fetch and Score new are disabled while either runs (the server would refuse a second
// one anyway). The top bar's banner says so: it's data-busy while one runs, and refreshes itself.
const banner = document.getElementById("banner");
const buttons = [...document.querySelectorAll<HTMLButtonElement>("button.job-start")];

const sync = () => {
  const busy = Boolean(banner?.querySelector("[data-busy]"));
  for (const b of buttons) b.disabled = busy;
};

banner?.addEventListener("htmx:afterSwap", sync);
// After htmx has sent the click's request (a disabled button would be ignored), until the
// banner says otherwise.
for (const b of buttons) b.addEventListener("click", () => {
  setTimeout(() => { for (const other of buttons) other.disabled = true; });
});

export {};
