// Application sent, and when: a dialog with the date sent (today by default, never later),
// in the browser's date field (day, month and year each editable) or picked from the
// calendar its icon opens, and Save or Cancel. Opened by
// - a button with data-sent-action (My Jobs' Application sent, Change date): Save posts the
//   date there (a page load), with data-sent-date as the date to start from;
// - turning a job's Application sent on (a form with data-asks-sent and a sent_on field):
//   htmx's request waits for Save, which sends the date with it; Cancel sends nothing.
const dialog = document.getElementById("sent-dialog") as HTMLDialogElement | null;

// A day as the server and the date field take it (YYYY-MM-DD), in the browser's time zone
function iso(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

// The date field's value as a day; null when it's empty or incomplete
function parse(value: string): Date | null {
  const m = value.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  return m ? new Date(+m[1], +m[2] - 1, +m[3]) : null;
}

// The locale's first day of the week (0 Sunday … 6 Saturday), Sunday if it doesn't say
function firstWeekday(): number {
  const info = (new Intl.Locale(navigator.language) as Intl.Locale & { weekInfo?: { firstDay: number } }).weekInfo;
  return info ? info.firstDay % 7 : 0;
}

// The date field and the calendar its icon opens below it
class DateField {
  private shown = new Date();
  private readonly input: HTMLInputElement;
  private readonly toggle: HTMLButtonElement;
  private readonly calendar: HTMLElement;
  private readonly error: HTMLElement;

  constructor(private readonly root: HTMLDialogElement) {
    this.input = root.querySelector<HTMLInputElement>("input[name=sent_on]")!;
    this.toggle = root.querySelector<HTMLButtonElement>(".cal-toggle")!;
    this.calendar = root.querySelector<HTMLElement>(".calendar")!;
    this.error = root.querySelector<HTMLElement>(".sent-error")!;
    this.toggle.addEventListener("click", () => this.open(this.calendar.hidden !== false));
    root.querySelector(".cal-prev")!.addEventListener("click", () => this.move(-1));
    root.querySelector(".cal-next")!.addEventListener("click", () => this.move(1));
    root.querySelector(".cal-grid")!.addEventListener("click", e => {
      const b = (e.target as Element).closest<HTMLButtonElement>("button[data-day]");
      if (!b || b.disabled) return;
      this.input.value = b.dataset.day!;
      this.say("");
      this.open(false);
      this.input.focus();
    });
    this.input.addEventListener("input", () => this.say(""));
    // Escape closes the calendar first, the dialog after
    root.addEventListener("cancel", e => {
      if (!this.calendar.hidden) {
        e.preventDefault();
        this.open(false);
      }
    });
  }

  start(value: string): void {
    this.input.max = iso(new Date());
    this.input.value = value;
    this.say("");
    this.open(false);
  }

  // The date as the server takes it, or null (saying why) if it isn't one it can be
  check(): string | null {
    const d = parse(this.input.value);
    if (!d) {
      this.say("Enter the date it was sent, or choose it from the calendar.");
      return null;
    }
    if (iso(d) > iso(new Date())) {
      this.say("The date it was sent can't be in the future.");
      return null;
    }
    return iso(d);
  }

  private say(message: string): void {
    this.error.textContent = message;
    this.error.hidden = !message;
  }

  private open(show: boolean): void {
    this.calendar.hidden = !show;
    this.toggle.setAttribute("aria-expanded", String(show));
    if (!show) return;
    const d = parse(this.input.value) ?? new Date();
    this.shown = new Date(d.getFullYear(), d.getMonth(), 1);
    this.render();
  }

  private move(months: number): void {
    this.shown = new Date(this.shown.getFullYear(), this.shown.getMonth() + months, 1);
    this.render();
  }

  private render(): void {
    const today = new Date();
    const todayIso = iso(today);
    const chosen = parse(this.input.value);
    const chosenIso = chosen ? iso(chosen) : "";
    const year = this.shown.getFullYear(), month = this.shown.getMonth();
    this.root.querySelector(".cal-month")!.textContent = this.shown.toLocaleDateString(
      undefined, { month: "long", year: "numeric" });
    // No later month than this one: nothing there can be chosen
    this.root.querySelector<HTMLButtonElement>(".cal-next")!.disabled =
      year > today.getFullYear() || (year === today.getFullYear() && month >= today.getMonth());
    const grid = this.root.querySelector(".cal-grid")!;
    grid.replaceChildren();
    const first = firstWeekday();
    for (let i = 0; i < 7; i++) {  // weekday names, from the locale's first day
      const name = new Date(2023, 0, 1 + ((first + i) % 7));  // 2023-01-01 was a Sunday
      grid.append(Object.assign(document.createElement("span"), {
        className: "dow", textContent: name.toLocaleDateString(undefined, { weekday: "narrow" }) }));
    }
    const blanks = (new Date(year, month, 1).getDay() - first + 7) % 7;
    for (let i = 0; i < blanks; i++) grid.append(document.createElement("span"));
    const days = new Date(year, month + 1, 0).getDate();
    for (let d = 1; d <= days; d++) {
      const date = new Date(year, month, d);
      const b = Object.assign(document.createElement("button"), {
        type: "button", textContent: String(d), disabled: iso(date) > todayIso });
      b.dataset.day = iso(date);
      b.setAttribute("aria-pressed", String(iso(date) === chosenIso));
      b.setAttribute("aria-label", date.toLocaleDateString(undefined, { dateStyle: "full" }));
      if (iso(date) === todayIso) b.classList.add("today");
      grid.append(b);
    }
  }
}

const field = dialog ? new DateField(dialog) : null;

// Save closes the dialog only with a date it can take
dialog?.querySelector<HTMLButtonElement>("button[value=save]")!.addEventListener("click", e => {
  if (!field!.check()) e.preventDefault();
});

// The dialog, with `title` and `note`, starting at `date` (today if none); resolves to the
// date on Save, null on Cancel (or Escape)
function ask(title: string, note: string, date: string): Promise<string | null> {
  dialog!.querySelector(".sent-title")!.textContent = title;
  dialog!.querySelector(".sent-note")!.textContent = note;
  field!.start(date || iso(new Date()));
  dialog!.returnValue = "";
  dialog!.showModal();
  return new Promise(resolve => {
    dialog!.addEventListener("close", () => {
      resolve(dialog!.returnValue === "save" ? field!.check() : null);
    }, { once: true });
  });
}

if (dialog) {
  document.addEventListener("click", async e => {
    const button = (e.target as Element).closest<HTMLButtonElement>("button[data-sent-action]");
    if (!button) return;
    e.preventDefault();
    const date = await ask(button.dataset.sentTitle ?? "Application sent",
                           button.dataset.sentNote ?? "", button.dataset.sentDate ?? "");
    if (date === null) return;
    const form = document.createElement("form");
    form.method = "post";
    form.action = button.dataset.sentAction!;
    form.append(Object.assign(document.createElement("input"),
                              { type: "hidden", name: "sent_on", value: date }));
    document.body.append(form);
    form.submit();
  });

  // A job's Application sent, turned on: hold the request for the date
  document.addEventListener("htmx:confirm", async e => {
    const form = e.target as HTMLElement;
    const sentOn = form.querySelector?.<HTMLInputElement>("input[name=sent_on]");
    if (!sentOn || !form.hasAttribute("data-asks-sent")) return;
    e.preventDefault();
    const detail = (e as CustomEvent<{ issueRequest(skip?: boolean): void }>).detail;
    const date = await ask("Application sent", "When did you send it?", "");
    if (date === null) return;
    sentOn.value = date;
    detail.issueRequest(true);
  });
}

export {};
