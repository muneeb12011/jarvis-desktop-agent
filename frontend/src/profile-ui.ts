/**
 * "About you": the profile Zuvo keeps about the person he works for (backend: user_profile.py).
 *
 * One editor, used twice: as step 2 of the setup wizard (#obProfile) and under Settings > About you
 * (#profileEditor). It asks who you are, what you're working on, your stack and everyday apps, what you want help
 * with, and how Zuvo should talk to you. Stack and focus are chips: tap a suggestion, or type your own and press
 * Enter.
 *
 * Like lessons-ui.ts it is a plain script: no import/export, and every top-level name starts with `profile` so
 * nothing collides with renderer.ts.
 */

interface ProfileView {
  role: string;
  work: string;
  stack: string[];
  focus: string[];
  tone: string;
  about: string;
  name?: string;
  call_me?: string;
  city?: string;
  tones?: { id: string; label: string; hint: string }[];
  focus_suggestions?: string[];
  stack_suggestions?: string[];
  role_suggestions?: string[];
}

interface ProfileEditor {
  fill(p: ProfileView): void;
  collect(): { role: string; work: string; stack: string[]; focus: string[]; tone: string; about: string };
  onChange(fn: () => void): void;
  focusFirst(): void;
}

function profileEl<K extends keyof HTMLElementTagNameMap>(tag: K, cls = "", text = ""): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

/** A chip picker: suggestions you tap, plus your own entries typed into a box. */
function profileChips(label: string, placeholder: string, changed: () => void) {
  const wrap = profileEl("div", "pfChips");
  wrap.appendChild(profileEl("p", "obLabel", label));
  const list = profileEl("div", "pfChipList");
  const input = profileEl("input", "pfChipInput");
  input.type = "text";
  input.maxLength = 40;
  input.placeholder = placeholder;
  input.autocomplete = "off";
  wrap.append(list, input);

  let chosen: string[] = [];
  let suggestions: string[] = [];

  const render = () => {
    const extra = chosen.filter((c) => !suggestions.some((s) => s.toLowerCase() === c.toLowerCase()));
    list.replaceChildren(
      ...[...suggestions, ...extra].map((item) => {
        const on = chosen.some((c) => c.toLowerCase() === item.toLowerCase());
        const b = profileEl("button", "pfChip", item);
        b.type = "button";
        b.setAttribute("aria-pressed", String(on));
        b.addEventListener("click", () => {
          chosen = on ? chosen.filter((c) => c.toLowerCase() !== item.toLowerCase()) : [...chosen, item];
          render();
          changed();
        });
        return b;
      }),
    );
  };
  const addTyped = () => {
    const parts = input.value.split(/[,;]+/).map((s) => s.trim()).filter(Boolean);
    for (const p of parts) if (!chosen.some((c) => c.toLowerCase() === p.toLowerCase())) chosen.push(p.slice(0, 40));
    input.value = "";
    if (parts.length) { render(); changed(); }
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === ",") { e.preventDefault(); addTyped(); }
  });
  input.addEventListener("blur", addTyped);

  return {
    root: wrap,
    set(values: string[], sugg: string[]) { chosen = [...values]; suggestions = sugg; render(); },
    get(): string[] { addTyped(); return [...chosen]; },
  };
}

function profileMakeEditor(host: HTMLElement): ProfileEditor {
  const listeners: (() => void)[] = [];
  const changed = () => listeners.forEach((fn) => fn());
  host.replaceChildren();

  const roleField = profileEl("label", "field pfField");
  roleField.appendChild(profileEl("span", "", "I'm a"));
  const role = profileEl("input");
  role.type = "text";
  role.maxLength = 120;
  role.placeholder = "e.g. Founder of a web agency, Python developer, student";
  role.autocomplete = "off";
  const roleList = profileEl("datalist");
  roleList.id = `${host.id}Roles`;
  role.setAttribute("list", roleList.id);
  roleField.append(role, roleList);

  const workLabel = profileEl("p", "obLabel", "What are you working on right now?");
  const work = profileEl("textarea", "pfText");
  work.maxLength = 400;
  work.rows = 2;
  work.placeholder = "e.g. Getting clients for my agency on Facebook and LinkedIn, and shipping our booking app";

  const stack = profileChips("Your stack and everyday apps", "add your own and press Enter", changed);
  const focus = profileChips("What should I help with most?", "add your own and press Enter", changed);

  const toneLabel = profileEl("p", "obLabel", "How should I talk to you?");
  const tone = profileEl("div", "segmented pfTone");
  tone.setAttribute("role", "radiogroup");
  tone.setAttribute("aria-label", "How Zuvo talks to you");
  const toneHint = profileEl("p", "hint pfToneHint");
  let toneValue = "friendly";
  let tones: { id: string; label: string; hint: string }[] = [];
  const renderTone = () => {
    tone.replaceChildren(
      ...tones.map((t) => {
        const b = profileEl("button", "", t.label);
        b.type = "button";
        b.setAttribute("role", "radio");
        b.setAttribute("aria-checked", String(t.id === toneValue));
        b.addEventListener("click", () => { toneValue = t.id; renderTone(); changed(); });
        return b;
      }),
    );
    toneHint.textContent = tones.find((t) => t.id === toneValue)?.hint ?? "";
  };

  const aboutLabel = profileEl("p", "obLabel", "Anything else I should always keep in mind?");
  const about = profileEl("textarea", "pfText");
  about.maxLength = 600;
  about.rows = 2;
  about.placeholder = "e.g. I write in a casual tone, I'm in Pakistan (PKT), never post anything without showing me first";

  host.append(roleField, workLabel, work, stack.root, focus.root, toneLabel, tone, toneHint, aboutLabel, about);
  for (const e of [role, work, about]) e.addEventListener("input", changed);

  return {
    fill(p) {
      role.value = p.role ?? "";
      work.value = p.work ?? "";
      about.value = p.about ?? "";
      roleList.replaceChildren(...(p.role_suggestions ?? []).map((r) => { const o = profileEl("option"); o.value = r; return o; }));
      stack.set(p.stack ?? [], p.stack_suggestions ?? []);
      focus.set(p.focus ?? [], p.focus_suggestions ?? []);
      tones = p.tones ?? [];
      toneValue = p.tone || "friendly";
      renderTone();
    },
    collect() {
      return {
        role: role.value.trim(),
        work: work.value.trim(),
        stack: stack.get(),
        focus: focus.get(),
        tone: toneValue,
        about: about.value.trim(),
      };
    },
    onChange(fn) { listeners.push(fn); },
    focusFirst() { role.focus(); },
  };
}

let profileWizard: ProfileEditor | null = null;
let profileSettings: ProfileEditor | null = null;

function profileInit() {
  const ob = document.getElementById("obProfile");
  if (ob && !profileWizard) profileWizard = profileMakeEditor(ob);
  const st = document.getElementById("profileEditor");
  if (st && !profileSettings) {
    profileSettings = profileMakeEditor(st);
    const save = document.getElementById("profileSave") as HTMLButtonElement | null;
    const msg = document.getElementById("profileMsg");
    profileSettings.onChange(() => { if (save) save.disabled = false; if (msg) msg.textContent = ""; });
    save?.addEventListener("click", () => {
      if (!profileSettings) return;
      hudAction("profile_save", { values: profileSettings.collect() });
      save.disabled = true;
      if (msg) msg.textContent = "Saved. I'll use this from now on.";
    });
  }
}

/** Called by the renderer whenever the backend sends the profile (hello, setup state, or after a change). */
function renderProfile(p?: ProfileView) {
  if (!p) return;
  profileInit();
  // The wizard is filled once, when it opens (profileWizardFill), so a reply arriving mid-typing can't wipe it.
  // Don't overwrite what someone is in the middle of typing in Settings.
  const st = document.getElementById("profileEditor");
  if (profileSettings && !(st && st.contains(document.activeElement))) {
    profileSettings.fill(p);
    const save = document.getElementById("profileSave") as HTMLButtonElement | null;
    if (save) save.disabled = true;
  }
}

/** Fill the wizard's step from the saved profile; called when the wizard opens. */
function profileWizardFill(p?: ProfileView) {
  profileInit();
  if (p) profileWizard?.fill(p);
}

/** The wizard's answers, for setup_save. */
function profileWizardValues() {
  profileInit();
  return profileWizard ? profileWizard.collect() : null;
}

function profileWizardFocus() {
  profileWizard?.focusFirst();
}
