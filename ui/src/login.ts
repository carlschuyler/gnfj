// The sign-in page's password box: the eye shows the password as typed, and hides it again.
// Without this script the eye stays hidden and the box works as any password box.
for (const field of document.querySelectorAll<HTMLElement>(".password-field")) {
  const input = field.querySelector<HTMLInputElement>("input");
  const eye = field.querySelector<HTMLButtonElement>("button.reveal");
  if (!input || !eye) continue;
  eye.hidden = false;
  eye.addEventListener("click", () => {
    const shown = input.type === "password";
    input.type = shown ? "text" : "password";
    eye.setAttribute("aria-pressed", String(shown));
    eye.setAttribute("aria-label", shown ? "Hide password" : "Show password");
    input.focus();
  });
  // Shown, then the form sent: hidden again first, so the browser treats it as a password
  input.form?.addEventListener("submit", () => { input.type = "password"; });
}

export {};
