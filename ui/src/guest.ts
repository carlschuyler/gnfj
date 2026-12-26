import { wirePlaces } from "./places.js";

// The guest sign-in form: once sent, Start is disabled and a spinner shows till the setup page
// (which shows the setup's steps) comes.
for (const form of document.querySelectorAll<HTMLFormElement>("form.guest-form")) {
  form.addEventListener("submit", () => {
    const start = form.querySelector<HTMLButtonElement>("button[type=submit]");
    const working = form.querySelector<HTMLElement>(".working");
    // After this event, so the browser still sends the form
    setTimeout(() => {
      if (start) start.disabled = true;
      if (working) working.hidden = false;
    });
  });
}

// Lookup, for each places box (where they'd work, where they'd move to): places.ts, with
// the form's ticket (the lookup is only for a live guest form)
for (const form of document.querySelectorAll<HTMLFormElement>("form.guest-form")) {
  const ticket = form.querySelector<HTMLInputElement>("input[name=ticket]")?.value ?? "";
  wirePlaces(form, "/login/guest/places", { ticket });
}

export {};
