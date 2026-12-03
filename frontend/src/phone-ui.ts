/**
 * Settings > Phone: the Zuvo phone app.
 *
 * Switch the phone port on, show a QR code to pair a phone, list paired phones (remove any of them), and set up
 * a secure address with Tailscale so the phone works away from home and can install the app, use the mic and
 * get notifications. The backend owns everything (backend/app/mobile.py, /api/mobile on port 8000, PC token).
 *
 * Like connections-ui.ts it is a plain script: no import/export, every top-level name starts with `phone`, and it
 * only uses renderer.ts's `cfg` and `bridge` inside functions. It refreshes itself whenever Settings opens.
 */

interface PhoneDevice { id: string; name: string; created: number; last_seen: number; last_ip: string; push: boolean; online: boolean }
interface PhoneStatus {
  enabled: boolean;
  forced: boolean;
  running: boolean;
  error: string;
  port: number;
  bind: string;
  screen: boolean;
  push: boolean;
  devices: PhoneDevice[];
  addresses: { secure: string; lan: string[]; tailscale_ip: string[]; tailscale: { installed?: boolean; running?: boolean; dns?: string; serving?: boolean } };
  pairing: { expires?: number; short?: string; paired?: PhoneDevice } | null;
  tls?: { on: boolean; port: number; error: string; fingerprint: string };
}
interface PhonePair { url: string; base: string; choices: string[]; short: string; expires: number; qr: string; secure: boolean; own_cert?: boolean; fingerprint?: string; trust_url?: string; trust_qr?: string }

let phoneState: PhoneStatus | null = null;
let phonePairing: PhonePair | null = null;
let phonePoll = 0;
let phoneTick = 0;
let phoneNote: { ok: boolean; text: string } | null = null;
let phoneBusy = false;
let phoneConfirmRemove = "";

function phoneEl<K extends keyof HTMLElementTagNameMap>(tag: K, cls = "", text = ""): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

function phoneBtn(label: string, cls: string, onClick: () => void, disabled = false): HTMLButtonElement {
  const b = phoneEl("button", cls, label);
  b.type = "button";
  b.disabled = disabled;
  b.addEventListener("click", onClick);
  return b;
}

async function phoneApi<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(cfg.backend + "/api/mobile" + path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json", "X-Jarvis-Token": cfg.token },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { detail?: string }).detail || `Error ${res.status}`);
  return data as T;
}

async function phoneRefresh() {
  try {
    phoneState = await phoneApi<PhoneStatus>("");
    if (phonePairing && phoneState.pairing?.paired) {
      phoneNote = { ok: true, text: `Paired: ${phoneState.pairing.paired.name}. It's ready to use.` };
      phoneStopPairing(false);
    } else if (phonePairing && !phoneState.pairing) {
      phoneStopPairing(false); // expired or closed after wrong codes
    }
  } catch (e) {
    phoneState = null;
    phoneNote = { ok: false, text: "Couldn't reach the backend: " + (e as Error).message };
  }
  renderPhoneSettings();
}

async function phoneToggle(on: boolean) {
  phoneBusy = true;
  renderPhoneSettings();
  try {
    phoneState = await phoneApi<PhoneStatus>("/enable", { on });
    phoneNote = on && phoneState.error ? { ok: false, text: phoneState.error } : null;
    if (!on) phoneStopPairing(false);
  } catch (e) {
    phoneNote = { ok: false, text: (e as Error).message };
  }
  phoneBusy = false;
  renderPhoneSettings();
}

async function phoneScreen(on: boolean) {
  try {
    phoneState = await phoneApi<PhoneStatus>("/enable", { on: phoneState?.enabled ?? true, screen: on });
  } catch (e) {
    phoneNote = { ok: false, text: (e as Error).message };
  }
  renderPhoneSettings();
}

async function phoneStartPairing(base = "") {
  phoneBusy = true;
  phoneNote = null;
  renderPhoneSettings();
  try {
    phonePairing = await phoneApi<PhonePair>("/pair", { base });
    clearInterval(phonePoll);
    clearInterval(phoneTick);
    phonePoll = window.setInterval(phoneRefresh, 2000);
    phoneTick = window.setInterval(() => {
      const left = document.getElementById("phoneCountdown");
      if (!phonePairing) return;
      const s = Math.max(0, Math.round(phonePairing.expires - Date.now() / 1000));
      if (left) left.textContent = s ? `Expires in ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` : "Expired";
      if (!s) phoneStopPairing(true);
    }, 1000);
  } catch (e) {
    phoneNote = { ok: false, text: (e as Error).message };
  }
  phoneBusy = false;
  await phoneRefresh();
}

function phoneStopPairing(tellBackend: boolean) {
  clearInterval(phonePoll);
  clearInterval(phoneTick);
  phonePairing = null;
  if (tellBackend) phoneApi("/pair/cancel", {}).catch(() => undefined);
  renderPhoneSettings();
}

async function phoneRemove(id: string) {
  if (phoneConfirmRemove !== id) {
    phoneConfirmRemove = id;
    renderPhoneSettings();
    return;
  }
  phoneConfirmRemove = "";
  try {
    await phoneApi(`/devices/${encodeURIComponent(id)}/revoke`, {});
  } catch (e) {
    phoneNote = { ok: false, text: (e as Error).message };
  }
  await phoneRefresh();
}

async function phoneTest(id: string) {
  try {
    const r = await phoneApi<{ ok: boolean }>(`/devices/${encodeURIComponent(id)}/test`, {});
    phoneNote = r.ok ? { ok: true, text: "Sent a test notification." } : { ok: false, text: "That phone hasn't turned notifications on." };
  } catch (e) {
    phoneNote = { ok: false, text: (e as Error).message };
  }
  renderPhoneSettings();
}

async function phoneTailscale() {
  phoneBusy = true;
  phoneNote = { ok: true, text: "Setting up the secure address with Tailscale…" };
  renderPhoneSettings();
  try {
    const r = await phoneApi<{ ok: boolean; message: string; status: PhoneStatus }>("/tailscale", {});
    phoneState = r.status;
    phoneNote = { ok: r.ok, text: r.message };
  } catch (e) {
    phoneNote = { ok: false, text: (e as Error).message };
  }
  phoneBusy = false;
  renderPhoneSettings();
}

function phoneAgo(ts: number): string {
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

// ------------------------------------------------------------------ from another city: guide, check & fix, how it's protected

interface PhoneAwayItem { key: string; ok: boolean; label: string; fix: string; auto?: boolean }
interface PhoneAway { ready: boolean; address: string; items: PhoneAwayItem[]; note: string }
let phoneAway: PhoneAway | null = null;
let phoneAwayBusy = false;
let phoneGuideOpen = false;

const PHONE_LINKS = {
  windows: "https://tailscale.com/download/windows",
  android: "https://play.google.com/store/apps/details?id=com.tailscale.ipn",
  iphone: "https://apps.apple.com/app/tailscale/id1470499037",
  dns: "https://login.tailscale.com/admin/dns",
  machines: "https://login.tailscale.com/admin/machines",
  google2fa: "https://myaccount.google.com/signinoptions/two-step-verification",
};

async function phoneAwayCheck(fix = false) {
  phoneAwayBusy = true;
  renderPhoneSettings();
  try {
    if (fix) {
      const r = await phoneApi<{ done: string[]; failed: string[]; check: PhoneAway }>("/away/fix", {});
      phoneAway = r.check;
      phoneNote = r.failed.length ? { ok: false, text: r.failed.join(" ") } : { ok: true, text: r.done.join(" ") || "Nothing to fix." };
      phoneRefresh();
    } else {
      phoneAway = await phoneApi<PhoneAway>("/away");
    }
  } catch (e) {
    phoneNote = { ok: false, text: (e as Error).message };
  }
  phoneAwayBusy = false;
  renderPhoneSettings();
}

function phoneLink(label: string, url: string): HTMLButtonElement {
  return phoneBtn(label, "ghost small", () => bridge.openExternal(url));
}

function phoneGuide(): HTMLElement {
  const box = phoneEl("details", "phoneGuide");
  box.open = phoneGuideOpen;
  box.addEventListener("toggle", () => {
    phoneGuideOpen = box.open;
    if (box.open && !phoneAway && !phoneAwayBusy) phoneAwayCheck();
  });
  box.appendChild(phoneEl("summary", "", "Use your phone from anywhere (another city, mobile data)"));
  box.appendChild(phoneEl("p", "hint", "Your phone reaches this PC over Tailscale: a private, encrypted network between your own devices. Nothing is opened on your router or to the internet. Free for personal use."));

  const steps: [string, HTMLElement[]][] = [
    ["Install Tailscale on this PC and sign in (Google is fine).", [phoneLink("Download for Windows", PHONE_LINKS.windows)]],
    ["Install Tailscale on your phone and sign in with the same account. Keep it switched on.", [phoneLink("Android (Google Play)", PHONE_LINKS.android), phoneLink("iPhone (App Store)", PHONE_LINKS.iphone)]],
    ["In the Tailscale admin, DNS page: turn on MagicDNS and HTTPS Certificates.", [phoneLink("Open DNS settings", PHONE_LINKS.dns)]],
    ["Check and fix this PC: private HTTPS address, Tailscale connected before Windows sign-in, Zuvo starting with Windows.", []],
    ["Pair the phone (button below) and pick the address marked \"anywhere\". It then works on Wi-Fi, mobile data, in any city.", []],
  ];
  const ol = phoneEl("ol", "phoneSteps");
  steps.forEach(([text, links]) => {
    const li = phoneEl("li");
    li.appendChild(phoneEl("span", "", text));
    if (links.length) {
      const row = phoneEl("div", "phoneLinks");
      links.forEach((l) => row.appendChild(l));
      li.appendChild(row);
    }
    ol.appendChild(li);
  });
  box.appendChild(ol);

  const check = phoneEl("div", "phoneAwayCheck");
  if (phoneAwayBusy) check.appendChild(phoneEl("p", "hint", "Checking…"));
  else if (phoneAway) {
    const ul = phoneEl("ul", "phoneChecks");
    for (const i of phoneAway.items) {
      const li = phoneEl("li", i.ok ? "ok" : "bad");
      li.appendChild(phoneEl("b", "", (i.ok ? "✓ " : "! ") + i.label));
      if (!i.ok) li.appendChild(phoneEl("span", "hint", " " + i.fix));
      ul.appendChild(li);
    }
    check.appendChild(ul);
    if (phoneAway.ready) check.appendChild(phoneEl("p", "connNote good", `Ready. On the phone open ${phoneAway.address} (or pair with the "anywhere" address).`));
  }
  const row = phoneEl("div", "phoneLinks");
  row.appendChild(phoneBtn("Check this PC", "ghost small", () => phoneAwayCheck(false), phoneAwayBusy));
  if (phoneAway && phoneAway.items.some((i) => !i.ok && i.auto)) row.appendChild(phoneBtn("Fix it", "btn small", () => phoneAwayCheck(true), phoneAwayBusy));
  check.appendChild(row);
  box.appendChild(check);

  const sec = phoneEl("details", "phoneSecurity");
  sec.appendChild(phoneEl("summary", "", "How the connection is protected"));
  const ul = phoneEl("ul", "phoneSecList");
  [
    "Encrypted all the way: away from home by Tailscale (WireGuard) plus HTTPS; on your Wi-Fi by HTTPS with this PC's own certificate. If HTTPS isn't running, Zuvo refuses plain http instead of sending anything readable.",
    "Only your devices: the private address only answers devices signed in to your Tailscale account. No router ports are opened, and Zuvo checks that Tailscale Funnel (public sharing) is off.",
    "Each phone has its own 256-bit key. The PC keeps only a hash of it. A key ends after 30 days unused or 180 days in all, and you can remove any phone here at once.",
    "Pairing codes work once and only for 5 minutes. Wrong codes or keys lock that address out; every other phone is told when a new one is paired.",
    "Requests are checked for the right address and origin (no DNS rebinding or other websites), size-limited and rate-limited.",
    "A phone can't change settings, API keys, brains or money settings (like recording bank payments by itself). Risky actions still ask you first.",
    "Keys on this PC (API keys, the HTTPS certificate key, the notification key) are encrypted to your Windows account. Notifications are end-to-end encrypted to your phone.",
  ].forEach((t) => ul.appendChild(phoneEl("li", "", t)));
  sec.appendChild(ul);
  sec.appendChild(phoneEl("p", "hint", "Your part, so nobody else gets in:"));
  const you = phoneEl("ul", "phoneSecList");
  [
    "Turn on 2-step verification on the account you sign in to Tailscale with: that account is the key to your private network.",
    "Lost a phone? Remove it here and in Tailscale's Machines page.",
    "Keep a screen lock on your phone.",
  ].forEach((t) => you.appendChild(phoneEl("li", "", t)));
  sec.appendChild(you);
  const r2 = phoneEl("div", "phoneLinks");
  r2.appendChild(phoneLink("Google 2-step verification", PHONE_LINKS.google2fa));
  r2.appendChild(phoneLink("Tailscale machines", PHONE_LINKS.machines));
  sec.appendChild(r2);
  box.appendChild(sec);
  return box;
}

function renderPhoneSettings() {
  const box = document.getElementById("phoneBody");
  if (!box) return;
  const st = phoneState;
  const nodes: HTMLElement[] = [];
  const summary = document.getElementById("phoneSummary");
  if (summary) summary.textContent = st?.running ? `On · ${st.devices.length} paired` : st ? "Off" : "";

  if (!st) {
    nodes.push(phoneEl("p", "hint", "Loading…"));
  } else {
    // on/off
    const sw = phoneEl("label", "switch");
    const cb = phoneEl("input");
    cb.type = "checkbox";
    cb.id = "phoneEnable";
    cb.checked = st.enabled;
    cb.disabled = phoneBusy || st.forced;
    cb.addEventListener("change", () => phoneToggle(cb.checked));
    sw.appendChild(cb);
    sw.appendChild(phoneEl("span", "", "Let my phone connect to Zuvo"));
    nodes.push(sw);
    if (st.forced) nodes.push(phoneEl("p", "hint", "Set by JARVIS_MOBILE in the .env file."));

    if (st.enabled) {
      const sw2 = phoneEl("label", "switch");
      const cb2 = phoneEl("input");
      cb2.type = "checkbox";
      cb2.id = "phoneScreen";
      cb2.checked = st.screen;
      cb2.addEventListener("change", () => phoneScreen(cb2.checked));
      sw2.appendChild(cb2);
      sw2.appendChild(phoneEl("span", "", "Let paired phones see this screen"));
      nodes.push(sw2);
    }

    if (st.enabled && !st.running && st.error) nodes.push(phoneEl("p", "connNote bad", st.error));

    if (st.running) {
      // where the phone can reach this PC
      const where = phoneEl("div", "phoneWhere");
      const a = st.addresses;
      if (a.secure) {
        const row = phoneEl("p", "hint");
        row.appendChild(phoneEl("b", "", "Anywhere (secure): "));
        row.appendChild(phoneEl("code", "", a.secure));
        where.appendChild(row);
      }
      if (a.lan.length) {
        const row = phoneEl("p", "hint");
        row.appendChild(phoneEl("b", "", st.tls?.on ? "Same Wi-Fi (encrypted): " : "Same Wi-Fi: "));
        row.appendChild(phoneEl("code", "", a.lan.join("  ")));
        where.appendChild(row);
      }
      if (st.tls?.on && st.tls.fingerprint) {
        const row = phoneEl("p", "hint phoneFp");
        row.appendChild(document.createTextNode("Wi-Fi uses Zuvo's own HTTPS certificate. If you install it on the phone, its SHA-256 fingerprint must be: "));
        row.appendChild(phoneEl("code", "", st.tls.fingerprint));
        where.appendChild(row);
      } else if (st.tls && !st.tls.on && st.tls.error) {
        where.appendChild(phoneEl("p", "connNote bad", `HTTPS on Wi-Fi is off: ${st.tls.error}`));
      }
      if (!a.secure) {
        const ts = a.tailscale || {};
        const p = phoneEl("p", "hint");
        if (ts.installed && ts.dns) {
          p.textContent = "Use your phone away from home, and unlock voice, install and notifications: give it a private HTTPS address on your Tailscale network.";
          where.appendChild(p);
          where.appendChild(phoneBtn("Turn on secure address (Tailscale)", "ghost wide", phoneTailscale, phoneBusy));
        } else {
          p.textContent = "Want it away from home too, with voice and notifications? Install Tailscale (free) on this PC and your phone and sign in to both; then come back here.";
          where.appendChild(p);
          where.appendChild(phoneBtn("Get Tailscale", "ghost", () => bridge.openExternal("https://tailscale.com/download")));
        }
      }
      nodes.push(where);
      nodes.push(phoneGuide());

      // pairing
      if (phonePairing && phonePairing.trust_qr && phonePairing.trust_url) {
        // Step 1 (once per phone): trust this PC's own certificate, so the link opens without a "not private" warning.
        const trust = phoneEl("div", "phonePair phoneTrust");
        const tq = phoneEl("div", "phoneQr");
        tq.innerHTML = phonePairing.trust_qr; // an SVG made by our own backend from the trust page's address
        trust.appendChild(tq);
        const ti = phoneEl("div", "phonePairInfo");
        ti.appendChild(phoneEl("p", "", "First time on this phone? Scan this first to make the link trusted (no more security warning)."));
        const tl = phoneEl("p", "hint");
        tl.appendChild(document.createTextNode("It opens "));
        tl.appendChild(phoneEl("code", "", phonePairing.trust_url));
        tl.appendChild(document.createTextNode(": download the certificate, install it as a CA certificate, then scan the pairing code below."));
        ti.appendChild(tl);
        trust.appendChild(ti);
        nodes.push(trust);
      }
      if (phonePairing) {
        const pair = phoneEl("div", "phonePair");
        const qr = phoneEl("div", "phoneQr");
        qr.innerHTML = phonePairing.qr; // an SVG made by our own backend from the pairing link
        pair.appendChild(qr);
        const info = phoneEl("div", "phonePairInfo");
        info.appendChild(phoneEl("p", "", "Scan this with your phone's camera."));
        const code = phoneEl("p", "hint");
        code.appendChild(document.createTextNode("Or open "));
        code.appendChild(phoneEl("code", "", phonePairing.base));
        code.appendChild(document.createTextNode(" on the phone and enter "));
        code.appendChild(phoneEl("b", "phoneShort", phonePairing.short));
        info.appendChild(code);
        if (phonePairing.choices.length > 1) {
          const sel = phoneEl("select", "phoneBase");
          sel.setAttribute("aria-label", "Address in the QR code");
          for (const c of phonePairing.choices) {
            const o = phoneEl("option", "", c.startsWith("https://") ? `${c} (anywhere)` : `${c} (Wi-Fi)`);
            o.value = c;
            sel.appendChild(o);
          }
          sel.value = phonePairing.base;
          sel.addEventListener("change", () => phoneStartPairing(sel.value));
          info.appendChild(sel);
        }
        if (!phonePairing.secure) info.appendChild(phoneEl("p", "hint", "Wi-Fi address: chat, approvals and the screen work; voice and notifications need the secure address."));
        else if (phonePairing.own_cert) info.appendChild(phoneEl("p", "hint", "Encrypted with this PC's own certificate. If the phone still warns that the connection isn't private, scan the first code above to trust it (once), or tap Advanced > Proceed for now."));
        info.appendChild(phoneEl("p", "hint", ""));
        (info.lastChild as HTMLElement).id = "phoneCountdown";
        info.appendChild(phoneBtn("Cancel", "ghost", () => phoneStopPairing(true)));
        pair.appendChild(info);
        nodes.push(pair);
      } else {
        nodes.push(phoneBtn(st.devices.length ? "Pair another phone" : "Pair a phone", "btn wide", () => phoneStartPairing(), phoneBusy));
      }

      // paired phones
      if (st.devices.length) {
        const list = phoneEl("ul", "phoneDevices");
        for (const d of st.devices) {
          const li = phoneEl("li", "phoneDevice");
          li.dataset.id = d.id;
          const dot = phoneEl("span", "phoneDot" + (d.online ? " on" : ""));
          dot.title = d.online ? "Open now" : "Not open";
          li.appendChild(dot);
          const text = phoneEl("div", "phoneDevText");
          text.appendChild(phoneEl("div", "phoneDevName", d.name));
          text.appendChild(phoneEl("div", "hint", `${d.online ? "Connected" : "Last seen " + phoneAgo(d.last_seen)}${d.push ? " · notifications on" : ""}`));
          li.appendChild(text);
          if (d.push) li.appendChild(phoneBtn("Test", "ghost small", () => phoneTest(d.id)));
          li.appendChild(phoneBtn(phoneConfirmRemove === d.id ? "Really remove?" : "Remove", "ghost small danger", () => phoneRemove(d.id)));
          list.appendChild(li);
        }
        nodes.push(list);
      }
    }
  }
  if (phoneNote) nodes.push(phoneEl("p", "connNote " + (phoneNote.ok ? "good" : "bad"), phoneNote.text));
  nodes.push(
    phoneEl(
      "p",
      "hint",
      "Each phone gets its own key and can only chat, approve, manage tasks and memories and view the screen. Settings, keys and work-without-asking stay on this PC."
    )
  );
  box.replaceChildren(...nodes);
}

// Refresh whenever Settings opens.
(function phoneWatchSettings() {
  const settings = document.getElementById("settings");
  if (!settings) return;
  new MutationObserver(() => {
    if (!settings.hidden) phoneRefresh();
    else if (phonePairing) phoneStopPairing(true);
  }).observe(settings, { attributes: true, attributeFilter: ["hidden"] });
})();
