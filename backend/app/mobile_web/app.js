"use strict";
/**
 * Zuvo phone app.
 *
 * A remote for the Zuvo running on your PC, served by the PC itself (backend/app/mobile.py, port 8787), so
 * every API call is same-origin. Built with `npm run build:mobile` in frontend/ (TypeScript 5.9, no bundler);
 * the output is backend/app/mobile_web/app.js.
 *
 * Pairing gives this phone its own token, kept in localStorage for the page and in IndexedDB for the service
 * worker (so a notification's Approve button works with the app closed).
 */
// ------------------------------------------------------------------ small helpers
const $ = (id) => document.getElementById(id);
function h(tag, cls = "", text = "") {
    const e = document.createElement(tag);
    if (cls)
        e.className = cls;
    if (text)
        e.textContent = text;
    return e;
}
function button(label, cls, onClick) {
    const b = h("button", cls, label);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
}
const store = {
    get(k) { try {
        return localStorage.getItem("jarvis." + k) || "";
    }
    catch {
        return "";
    } },
    set(k, v) { try {
        if (v)
            localStorage.setItem("jarvis." + k, v);
        else
            localStorage.removeItem("jarvis." + k);
    }
    catch { /* private mode */ } },
};
function idb(mode, fn) {
    return new Promise((resolve, reject) => {
        if (!("indexedDB" in window))
            return resolve(undefined);
        const open = indexedDB.open("jarvis", 1);
        open.onupgradeneeded = () => open.result.createObjectStore("kv");
        open.onerror = () => reject(open.error);
        open.onsuccess = () => {
            const tx = open.result.transaction("kv", mode);
            const req = fn(tx.objectStore("kv"));
            tx.oncomplete = () => resolve(req ? req.result : undefined);
            tx.onerror = () => reject(tx.error);
        };
    });
}
const kvSet = (k, v) => idb("readwrite", (s) => (v ? s.put(v, k) : s.delete(k))).catch(() => undefined);
let toastTimer = 0;
function toast(text, bad = false) {
    const t = $("toast");
    t.textContent = text;
    t.className = "toast" + (bad ? " bad" : "");
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => (t.hidden = true), 3200);
}
function ago(ts) {
    if (!ts)
        return "";
    const s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 60)
        return "just now";
    if (s < 3600)
        return `${Math.floor(s / 60)} min ago`;
    if (s < 86400)
        return `${Math.floor(s / 3600)} h ago`;
    return new Date(ts * 1000).toLocaleDateString();
}
function vibrate(p) { try {
    navigator.vibrate?.(p);
}
catch { /* not supported */ } }
const S = {
    token: store.get("token"),
    name: "Zuvo",
    user: "",
    device: { id: "", name: "" },
    busy: false,
    agentState: "idle",
    brain: "",
    online: false,
    feed: [],
    confirms: new Map(),
    proofs: new Map(),
    proofOpen: new Set(),
    jobs: new Map(),
    teams: new Map(),
    memories: [],
    memCounts: {},
    memKind: "",
    conns: [],
    reminders: [],
    intel: null,
    tab: "home",
    mode: (store.get("mode") || "do"),
    speak: store.get("speak") !== "0", // on unless you turned it off: on the PC you couldn't hear the replies
    autoSend: store.get("autosend") !== "0",
    pending: [], // base64 pictures waiting to be sent
    pendingFiles: [], // files uploaded to the PC, waiting to be sent
    uploading: 0,
    askedAt: 0, // when this phone last asked something (to read the reply out loud)
    screenAllowed: true,
    pushAvailable: false,
    pushOn: false,
    allowAutonomy: false,
    tts: true,
    urgent: new Map(),
    controls: null,
    controlTap: false,
};
// ------------------------------------------------------------------ API
async function api(path, init = {}) {
    const headers = new Headers(init.headers || {});
    if (S.token)
        headers.set("Authorization", "Bearer " + S.token);
    if (init.body && typeof init.body === "string" && !headers.has("Content-Type"))
        headers.set("Content-Type", "application/json");
    const res = await fetch(path, { ...init, headers, cache: "no-store" });
    if (res.status === 401 && S.token) {
        forgetPairing("This phone was removed on the PC. Pair it again.");
    }
    return res;
}
async function apiJson(path, body) {
    const res = await api(path, body === undefined ? {} : { method: "POST", body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({}));
    if (!res.ok)
        throw new Error(data.detail || `Error ${res.status}`);
    return data;
}
// ------------------------------------------------------------------ pairing
function defaultDeviceName() {
    const ua = navigator.userAgent;
    if (/iPhone/.test(ua))
        return "iPhone";
    if (/iPad/.test(ua))
        return "iPad";
    const m = ua.match(/Android [\d.]+; ([^;)]+?)(?: Build|\))/);
    if (m && m[1] && !/^K$/.test(m[1].trim()))
        return m[1].trim().slice(0, 40);
    if (/Android/.test(ua))
        return "Android phone";
    return "Phone";
}
function showPair(message = "") {
    $("mainView").hidden = true;
    $("pairView").hidden = false;
    const err = $("pairErr");
    err.hidden = !message;
    err.textContent = message;
    const name = $("pairName");
    if (!name.value)
        name.value = defaultDeviceName();
    const hash = new URLSearchParams(location.hash.slice(1));
    const code = hash.get("pair");
    if (code) {
        $("pairCode").value = code;
        $("pairLead").textContent = "Almost there: name this phone and press Pair.";
    }
}
async function pair(ev) {
    ev?.preventDefault();
    const code = $("pairCode").value.trim();
    const name = $("pairName").value.trim() || defaultDeviceName();
    if (!code)
        return showPair("Enter the code shown on your PC.");
    const btn = $("pairBtn");
    btn.disabled = true;
    btn.textContent = "Pairing…";
    try {
        const res = await fetch("/api/pair", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code, name }) });
        const data = await res.json().catch(() => ({}));
        if (!res.ok)
            throw new Error(data.detail || "Pairing failed.");
        S.token = data.token;
        store.set("token", S.token);
        await kvSet("token", S.token);
        history.replaceState(null, "", location.pathname);
        $("pairView").hidden = true;
        startApp();
        toast("Paired. Zuvo is in your pocket now.");
    }
    catch (e) {
        showPair(e.message);
    }
    finally {
        btn.disabled = false;
        btn.textContent = "Pair";
    }
}
function forgetPairing(message) {
    S.token = "";
    store.set("token", "");
    kvSet("token", "");
    try {
        ws?.close();
    }
    catch { /* already closed */ }
    ws = null;
    showPair(message);
}
// ------------------------------------------------------------------ live link
let ws = null;
let retry = 0;
let retryTimer = 0;
let pingTimer = 0;
let lastMessage = 0;
function connect() {
    if (!S.token)
        return;
    clearTimeout(retryTimer);
    const url = (location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws";
    const sock = new WebSocket(url);
    ws = sock;
    setLink("connecting");
    sock.onopen = () => {
        sock.send(JSON.stringify({ type: "auth", token: S.token, visible: document.visibilityState === "visible" }));
    };
    sock.onmessage = (ev) => {
        lastMessage = Date.now();
        markSeen();
        let m;
        try {
            m = JSON.parse(ev.data);
        }
        catch {
            return;
        }
        onMessage(m);
    };
    sock.onclose = (ev) => {
        if (ws !== sock)
            return;
        ws = null;
        S.online = false;
        setLink("offline");
        if (ev.code === 4401)
            return; // unpaired: handled by auth_failed
        if (!S.token)
            return;
        retry = Math.min(retry + 1, 6);
        retryTimer = window.setTimeout(connect, [500, 1000, 2000, 4000, 8000, 15000][retry - 1] || 15000);
    };
    sock.onerror = () => { };
    clearInterval(pingTimer);
    pingTimer = window.setInterval(() => {
        if (ws && ws.readyState === WebSocket.OPEN) {
            send({ type: "ping" });
            if (Date.now() - lastMessage > 70000)
                ws.close(); // a dead link the OS didn't tell us about
        }
    }, 25000);
}
function send(msg) {
    if (!ws || ws.readyState !== WebSocket.OPEN) {
        toast("Not connected to your PC yet.", true);
        return false;
    }
    ws.send(JSON.stringify(msg));
    return true;
}
function setLink(state) {
    const pill = $("linkPill");
    pill.className = "pill" + (state === "online" ? " ok" : state === "offline" ? " bad" : "");
    pill.textContent = state === "online" ? (location.protocol === "https:" ? "Secure" : "Wi-Fi") : state === "offline" ? "Offline" : "…";
    $("orb").classList.toggle("off", state !== "online");
    renderStatus();
    renderHome();
}
function renderStatus() {
    const line = $("statusLine");
    if (!S.online)
        line.textContent = ws ? "Connecting to your PC…" : "Can't reach your PC. Retrying…";
    else if (S.agentState === "thinking")
        line.textContent = "Thinking…";
    else if (S.agentState === "executing")
        line.textContent = "Working on your PC…";
    else
        line.textContent = "Online" + (S.brain ? ` · ${S.brain}` : "");
    const busy = S.busy || S.agentState !== "idle";
    $("orb").classList.toggle("busy", busy && S.online);
    $("stopBtn").hidden = !busy;
    $("micBtn").classList.toggle("busy", busy && !recording);
}
// ------------------------------------------------------------------ incoming
function onMessage(m) {
    switch (m.type) {
        case "auth_failed":
            forgetPairing("This phone isn't paired with your PC any more. Pair it again.");
            return;
        case "hello":
            retry = 0;
            S.online = true;
            S.name = m.name || "Zuvo";
            S.user = String(m.user || "").trim().split(/\s+/)[0] || "";
            S.device = m.device || S.device;
            S.busy = !!m.busy;
            S.brain = m.brain || "";
            S.screenAllowed = m.screen !== false;
            S.pushAvailable = !!m.push?.available;
            S.pushOn = !!m.push?.subscribed;
            S.allowAutonomy = !!m.allow_autonomy;
            S.tts = m.tts !== false;
            $("asstName").textContent = S.name;
            document.title = S.name;
            S.jobs.clear();
            (m.jobs || []).forEach((j) => S.jobs.set(j.id, j));
            S.teams.clear();
            (m.teams || []).forEach((t) => S.teams.set(t.id, t));
            S.proofs.clear();
            (m.proofs || []).forEach((p) => S.proofs.set(p.id, p));
            S.confirms.clear();
            (m.confirms || []).forEach((c) => S.confirms.set(c.id, { ...c, seen: Date.now() - Math.max(0, Date.now() / 1000 - (c.at || Date.now() / 1000)) * 1000 }));
            S.feed = (m.feed || []).map((f) => f);
            S.conns = m.connections || [];
            S.reminders = m.reminders || [];
            S.urgent.clear();
            (m.urgent || []).forEach((u) => S.urgent.set(u.id, u));
            S.controls = m.controls || null;
            renderUrgent();
            renderControls();
            setLink("online");
            renderFeed();
            renderApprovals();
            renderTasks();
            renderConns();
            renderPhone();
            if (S.tab === "more")
                send({ type: "action", name: "memory_list", args: { query: $("memSearch").value, kind: S.memKind } });
            send({ type: "prefs", screenshots: $("agentShots").checked });
            if (!S.pushOn && S.pushAvailable && pushSupported() && Notification.permission === "granted")
                subscribePush(true);
            markSeen();
            officeLoad();
            renderHome();
            return;
        case "state":
            S.agentState = m.state || "idle";
            S.busy = S.agentState !== "idle";
            if (!S.busy)
                setLive("");
            renderStatus();
            return;
        case "pong":
            S.busy = !!m.busy;
            renderStatus();
            return;
        case "narration":
            if (m.text)
                setLive(m.text);
            return;
        case "tool_call":
            if (m.label || m.name)
                setLive(m.label || String(m.name).replace(/_/g, " "));
            return;
        case "tool_result":
            if (m.ok === false && m.summary)
                setLive("Retrying: " + String(m.summary).slice(0, 80));
            return;
        case "screenshot":
            if (m.b64) {
                if (S.tab === "screen")
                    showScreenB64(m.b64);
                else
                    addFeed({ type: "shot", text: "", shot: m.b64 });
            }
            return;
        case "reply":
            setLive("");
            addFeed({ type: "reply", text: m.text || "", status: m.status });
            if (S.speak && S.tts && Date.now() - S.askedAt < 10 * 60 * 1000)
                speak(m.text || "");
            return;
        case "external":
            addFeed({ type: "external", text: m.text, source: m.source });
            return;
        case "notice":
            if (m.level === "warn" || m.level === "error")
                addFeed({ type: "notice", text: m.text, level: m.level });
            else if (m.text)
                toast(m.text);
            return;
        case "rejected":
            toast(m.reason || "Not allowed.", true);
            return;
        case "office":
            onOffice(m);
            return;
        case "intel":
            if (m.error)
                toast(m.error, true);
            else if (m.message)
                toast(m.message);
            if (m.events) {
                S.intel = m;
                renderIntel();
            }
            return;
        case "reminder":
            if (m.kind === "intel")
                intelLoad();
            addFeed({ type: "reminder", text: m.text, kind: m.kind });
            vibrate([60, 40, 60]);
            localNotify(m.kind === "job" ? `${S.name} finished` : "Reminder", m.text, "r-" + Date.now());
            return;
        case "reminders":
            S.reminders = m.items || [];
            renderTasks();
            return;
        case "confirm_request":
            S.confirms.set(m.id, { ...m, seen: Date.now() });
            vibrate([120, 60, 120]);
            renderApprovals();
            localNotify(`${S.name} needs your OK`, m.reason || m.name, "confirm-" + m.id);
            return;
        case "confirm_closed":
            S.confirms.delete(m.id);
            renderApprovals();
            return;
        case "proofs":
            (m.items || []).forEach((p) => S.proofs.set(p.id, { ...(S.proofs.get(p.id) || {}), ...p }));
            renderApprovals();
            return;
        case "proof":
            if (m.proof?.id) {
                const was = S.proofs.get(m.proof.id);
                S.proofs.set(m.proof.id, { ...(was || {}), ...m.proof });
                if (!was && m.proof.status === "pending") {
                    vibrate([120, 60, 120]);
                    localNotify("Proof ready: approve?", m.proof.goal || "Rehearsed work is waiting", "proof-" + m.proof.id);
                }
                renderApprovals();
            }
            return;
        case "urgent":
            S.urgent.set(m.id, { id: m.id, text: m.text, at: Date.now() / 1000 });
            renderUrgent();
            vibrate([400, 150, 400, 150, 400]);
            localNotify(`${S.name} needs you`, m.text, "urgent-" + m.id);
            return;
        case "urgent_closed":
            S.urgent.delete(m.id);
            renderUrgent();
            return;
        case "phone_alert":
            addFeed({ type: "notice", text: m.text, level: "warn" });
            vibrate([120, 60, 120]);
            localNotify(S.name, m.text, "alert-" + m.id);
            return;
        case "security":
            if (S.controls && m.policy) {
                S.controls.locked = !!m.policy.locked;
                renderControls();
            }
            return;
        case "job":
            if (m.job?.id)
                S.jobs.set(m.job.id, m.job);
            renderTasks();
            return;
        case "team":
            if (m.team?.id)
                S.teams.set(m.team.id, m.team);
            renderTasks();
            return;
        case "memories":
            S.memories = m.items || [];
            if (m.counts)
                S.memCounts = m.counts;
            renderMemories();
            return;
        case "connections":
            S.conns = m.items || [];
            renderConns();
            return;
        case "connection_result":
            if (!m.pending)
                toast(m.message || (m.ok ? "Works." : "Didn't work."), !m.ok);
            return;
        case "undone":
            return;
        case "talk_state":
            if (m.state === "thinking")
                setLive("Thinking…");
            return;
        case "talk_chunk":
            talkChunk(m.seq, m.text, m.audio, !!m.stream);
            return;
        case "talk_audio":
            talkAudio(m.seq, m.audio, !!m.final);
            return;
        case "talk_done":
            setLive("");
            if (m.text)
                addFeed({ type: "reply", text: m.text, status: "ok" });
            if (m.task)
                setLive("Working on it…");
            return;
        case "talk_error":
            setLive("");
            addFeed({ type: "notice", text: m.text, level: "warn" });
            return;
    }
}
function setLive(text) {
    $("live").hidden = !text;
    $("liveText").textContent = text;
}
// ------------------------------------------------------------------ chat
function addFeed(item) {
    item.at = item.at || Date.now() / 1000;
    S.feed.push(item);
    if (S.feed.length > 120)
        S.feed.splice(0, S.feed.length - 120);
    renderFeed();
}
const feedDrawn = new WeakSet(); // only bubbles that are new animate in (re-renders stay still)
const cardsShown = new Set();
function renderFeed() {
    const list = $("feed");
    const nodes = [];
    if (!S.feed.length) {
        const w = h("li", "welcome");
        w.textContent = `Ask ${S.name} to do anything on your PC: "open Spotify and play my focus playlist", "what's unread in my inbox", "summarize the PDF on my desktop". Tap the mic to talk.`;
        nodes.push(w);
    }
    for (const f of S.feed.slice(-80)) {
        let li;
        if (f.type === "you" && f.device === S.device.id) {
            li = h("li", "you");
            li.textContent = f.text;
            if (f.images?.length) {
                const t = h("div", "thumbs");
                f.images.forEach((b) => { const img = h("img"); img.src = "data:image/jpeg;base64," + b; t.appendChild(img); });
                li.appendChild(t);
            }
            if (f.files?.length)
                li.appendChild(h("div", "fileNames", f.files.map((n) => "📎 " + n).join("  ")));
        }
        else if (f.type === "you" || f.type === "external") {
            li = h("li", "other");
            li.appendChild(h("span", "meta", f.source || "PC"));
            li.appendChild(document.createTextNode(f.text));
        }
        else if (f.type === "reply") {
            li = h("li", "jarvis" + (f.status && f.status !== "ok" && f.status !== "completed" ? " failed" : ""));
            li.textContent = f.text;
        }
        else if (f.type === "reminder") {
            li = h("li", "jarvis remind");
            li.appendChild(h("span", "meta", f.kind === "job" ? "Finished" : f.kind === "timer" ? "Timer" : "Reminder"));
            li.appendChild(document.createTextNode(f.text));
        }
        else if (f.type === "shot" && f.shot) {
            li = h("li", "jarvis shot");
            const img = h("img");
            img.src = "data:image/jpeg;base64," + f.shot;
            img.alt = "What Zuvo saw";
            li.appendChild(img);
        }
        else {
            li = h("li", "sys" + (f.level === "warn" || f.level === "error" ? " warn" : ""));
            li.textContent = f.text;
        }
        if (!feedDrawn.has(f)) {
            feedDrawn.add(f);
            li.classList.add("new");
        }
        nodes.push(li);
    }
    const atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 80;
    list.replaceChildren(...nodes);
    if (atBottom || true)
        list.scrollTop = list.scrollHeight;
}
function submitText(text) {
    text = text.trim();
    if (S.uploading) {
        toast("Still sending your file to the PC…");
        return;
    }
    const files = S.pendingFiles.map((f) => f.id);
    if (!text && !S.pending.length && !files.length)
        return;
    if (!text)
        text = files.length ? "Have a look at what I sent and tell me what it is." : "What's in this picture?";
    unlockAudio();
    if (S.mode === "talk" && !S.pending.length && !files.length) {
        if (!send({ type: "talk", text }))
            return;
    }
    else {
        if (!send({ type: "chat", text, images: S.pending, files }))
            return;
    }
    S.askedAt = Date.now();
    addFeed({ type: "you", text, device: S.device.id, images: S.pending.slice(), files: S.pendingFiles.map((f) => f.name) });
    S.pending = [];
    S.pendingFiles = [];
    renderAttachments();
    setLive("Sending…");
}
function renderQuick() {
    const ideas = [
        "What's on my screen?",
        "What's unread in my inbox?",
        "What's on my calendar today?",
        "Lock my PC",
        "Mute my PC",
        "Take a screenshot and describe it",
        "What did I work on today?",
        "Check the file I send for mistakes",
        "Enter the attached file into my sheet",
        "Git status of my project",
        "What did I change in my code today?",
        "Run my project's tests",
    ];
    const box = $("quick");
    box.replaceChildren(...ideas.map((t) => button(t, "chip", () => submitText(t))));
}
// ------------------------------------------------------------------ pictures
const UPLOAD_MAX = 19 * 1024 * 1024; // the phone port takes bodies up to 20 MB
/** Pictures are shrunk and sent with the message; any other file (or a .zip of a folder) is uploaded to the PC. */
async function addPictures(files) {
    if (!files)
        return;
    const all = Array.from(files);
    const others = all.filter((f) => !f.type.startsWith("image/"));
    for (const file of others.slice(0, 20 - S.pendingFiles.length)) {
        if (file.size > UPLOAD_MAX) {
            toast(`${file.name} is over 19 MB. Zip it smaller or send it from the PC.`, true);
            continue;
        }
        S.uploading++;
        renderAttachments();
        try {
            const res = await api("/api/upload?name=" + encodeURIComponent(file.name), {
                method: "POST",
                body: file,
                headers: { "Content-Type": "application/octet-stream" },
            });
            const data = (await res.json().catch(() => ({})));
            if (!res.ok || !data.id)
                throw new Error(data.detail || `Error ${res.status}`);
            S.pendingFiles.push({ id: data.id, name: data.name || file.name, kind: data.kind || "file" });
        }
        catch (e) {
            toast(`Couldn't send ${file.name}: ${e.message}`, true);
        }
        finally {
            S.uploading--;
            renderAttachments();
        }
    }
    for (const file of all.filter((f) => f.type.startsWith("image/")).slice(0, 4 - S.pending.length)) {
        try {
            S.pending.push(await shrink(file));
        }
        catch {
            toast("Couldn't read that picture.", true);
        }
    }
    renderAttachments();
}
function shrink(file) {
    return new Promise((resolve, reject) => {
        const img = new Image();
        const url = URL.createObjectURL(file);
        img.onload = () => {
            const max = 1280;
            const r = Math.min(1, max / Math.max(img.width, img.height));
            const c = document.createElement("canvas");
            c.width = Math.round(img.width * r);
            c.height = Math.round(img.height * r);
            c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
            URL.revokeObjectURL(url);
            resolve(c.toDataURL("image/jpeg", 0.82).split(",")[1]);
        };
        img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("bad image")); };
        img.src = url;
    });
}
function renderAttachments() {
    const box = $("attachments");
    box.hidden = !S.pending.length && !S.pendingFiles.length && !S.uploading;
    box.replaceChildren(...S.pending.map((b, i) => {
        const d = h("div", "att");
        const img = h("img");
        img.src = "data:image/jpeg;base64," + b;
        d.appendChild(img);
        d.appendChild(button("✕", "", () => { S.pending.splice(i, 1); renderAttachments(); }));
        return d;
    }), ...S.pendingFiles.map((f, i) => {
        const d = h("div", "att file");
        d.appendChild(h("span", "", (f.kind === "folder" ? "📁 " : "📎 ") + f.name));
        d.appendChild(button("✕", "", () => { S.pendingFiles.splice(i, 1); renderAttachments(); }));
        return d;
    }), ...(S.uploading ? [h("div", "att file", "Sending…")] : []));
}
// ------------------------------------------------------------------ voice in
let recording = false;
let recCtx = null;
let recStream = null;
let recNode = null;
let recChunks = [];
let recRate = 48000;
let recStarted = 0;
let lastVoice = 0;
let heardVoice = false;
let holdMode = false;
function voiceSupported() {
    return !!(window.isSecureContext && navigator.mediaDevices?.getUserMedia);
}
let recStarting = false;
async function startRecording() {
    if (recording || recStarting)
        return;
    if (!voiceSupported()) {
        $("input").focus();
        toast(location.protocol === "http:" ? "Voice needs the secure (https) address. For now, use your keyboard's mic." : "This browser can't record audio. Use your keyboard's mic.", true);
        return;
    }
    unlockAudio();
    stopSpeaking();
    if (S.mode === "talk")
        send({ type: "talk_stop" });
    // Make the audio context now, inside the tap: iPhones only let a page start audio during a tap, and after the
    // permission prompt below that tap is over (a context made then stays "suspended" and records nothing).
    const Ctx = window.AudioContext || window.webkitAudioContext;
    const ctx = new Ctx();
    ctx.resume().catch(() => undefined);
    recStarting = true; // a second tap while the permission prompt is open must not start another recording
    try {
        recStream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
    }
    catch (e) {
        recStarting = false;
        ctx.close().catch(() => undefined);
        const name = e.name || "";
        toast(name === "NotAllowedError" || name === "SecurityError"
            ? "The microphone is blocked. Allow it for this site in your browser's settings (the lock or ⓘ next to the address)."
            : name === "NotFoundError" ? "No microphone found on this phone." : "The microphone is busy in another app. Close it and try again.", true);
        return;
    }
    recStarting = false;
    if (ctx.state !== "running")
        await ctx.resume().catch(() => undefined);
    recCtx = ctx;
    recRate = recCtx.sampleRate;
    const src = recCtx.createMediaStreamSource(recStream);
    recNode = recCtx.createScriptProcessor(4096, 1, 1);
    recChunks = [];
    heardVoice = false;
    recStarted = lastVoice = Date.now();
    recNode.onaudioprocess = (e) => {
        const data = e.inputBuffer.getChannelData(0);
        recChunks.push(new Float32Array(data));
        let sum = 0;
        for (let i = 0; i < data.length; i++)
            sum += data[i] * data[i];
        const rms = Math.sqrt(sum / data.length);
        drawLevel(rms);
        if (rms > 0.02) {
            lastVoice = Date.now();
            heardVoice = true;
        }
        const now = Date.now();
        // Tap mode ends itself: a second and a bit of quiet after speech, or 30 s at most.
        if (!holdMode && ((heardVoice && now - lastVoice > 1300) || now - recStarted > 30000 || (!heardVoice && now - recStarted > 8000)))
            stopRecording(true);
    };
    src.connect(recNode);
    recNode.connect(recCtx.destination);
    recording = true;
    send({ type: "action", name: "warm_voice", args: {} });
    $("micBtn").classList.add("rec");
    vibrate(30);
}
function stopRecording(keep) {
    if (!recording)
        return;
    recording = false;
    $("micBtn").classList.remove("rec");
    drawLevel(0);
    try {
        recNode?.disconnect();
    }
    catch { /* already */ }
    recStream?.getTracks().forEach((t) => t.stop());
    const ctx = recCtx;
    recCtx = null;
    ctx?.close().catch(() => undefined);
    const chunks = recChunks;
    recChunks = [];
    if (!keep || !heardVoice)
        return;
    const wav = encodeWav(chunks, recRate, 16000);
    transcribe(wav);
}
function encodeWav(chunks, rate, target) {
    let len = 0;
    for (const c of chunks)
        len += c.length;
    const all = new Float32Array(len);
    let o = 0;
    for (const c of chunks) {
        all.set(c, o);
        o += c.length;
    }
    const ratio = rate / target;
    const outLen = Math.floor(all.length / ratio);
    const pcm = new Int16Array(outLen);
    for (let i = 0; i < outLen; i++) {
        // average the samples that fold into this one (a simple low-pass before decimating)
        const start = Math.floor(i * ratio);
        const end = Math.min(all.length, Math.floor((i + 1) * ratio));
        let s = 0;
        for (let j = start; j < end; j++)
            s += all[j];
        const v = Math.max(-1, Math.min(1, s / Math.max(1, end - start)));
        pcm[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
    }
    const buf = new ArrayBuffer(44 + pcm.length * 2);
    const dv = new DataView(buf);
    const w = (off, str) => { for (let i = 0; i < str.length; i++)
        dv.setUint8(off + i, str.charCodeAt(i)); };
    w(0, "RIFF");
    dv.setUint32(4, 36 + pcm.length * 2, true);
    w(8, "WAVE");
    w(12, "fmt ");
    dv.setUint32(16, 16, true);
    dv.setUint16(20, 1, true);
    dv.setUint16(22, 1, true);
    dv.setUint32(24, target, true);
    dv.setUint32(28, target * 2, true);
    dv.setUint16(32, 2, true);
    dv.setUint16(34, 16, true);
    w(36, "data");
    dv.setUint32(40, pcm.length * 2, true);
    new Int16Array(buf, 44).set(pcm);
    return new Blob([buf], { type: "audio/wav" });
}
async function transcribe(wav) {
    setLive("Listening back…");
    try {
        const res = await api("/api/stt", { method: "POST", body: wav, headers: { "Content-Type": "audio/wav" } });
        const data = await res.json().catch(() => ({}));
        if (!res.ok)
            throw new Error(data.detail || "Couldn't understand that.");
        const text = String(data.text || "").trim();
        setLive("");
        if (!text)
            return toast("I didn't catch that.");
        if (S.autoSend)
            submitText(text);
        else {
            const input = $("input");
            input.value = (input.value ? input.value + " " : "") + text;
            autoGrow();
            input.focus();
        }
    }
    catch (e) {
        setLive("");
        toast(e.message, true);
    }
}
function drawLevel(rms) {
    const c = $("micLevel");
    const g = c.getContext("2d");
    if (!g)
        return;
    g.clearRect(0, 0, c.width, c.height);
    if (!rms)
        return;
    const r = 33 + Math.min(1, rms * 8) * 24;
    g.beginPath();
    g.arc(60, 60, r, 0, Math.PI * 2);
    g.fillStyle = "rgba(255,122,110,0.18)";
    g.fill();
}
// ------------------------------------------------------------------ voice out
const player = new Audio();
let audioUnlocked = false;
const speechQueue = [];
function unlockAudio() {
    if (audioUnlocked)
        return;
    // Phones only let a page play sound after a tap: a silent play inside the tap unlocks the element for later.
    // It only counts once it really played; until then every tap tries again (it used to try once and give up).
    if (!player.paused || speechQueue.length)
        return; // never cut off a reply that is playing
    player.muted = false;
    player.volume = 1;
    player.src = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=";
    player.play().then(() => { audioUnlocked = true; }).catch(() => undefined);
}
document.addEventListener("pointerdown", () => unlockAudio(), { capture: true, passive: true });
// The browser refused to play a reply without a tap: show one button that plays it (nothing was heard before).
let blockedAudio = "";
function askTapToHear(url) {
    blockedAudio = url;
    let b = document.getElementById("tapToHear");
    if (!b) {
        b = document.createElement("button");
        b.id = "tapToHear";
        b.textContent = `🔊 Tap to hear ${S.name}`;
        b.setAttribute("style", "position:fixed;left:50%;bottom:92px;transform:translateX(-50%);z-index:50;padding:12px 18px;" +
            "border-radius:24px;border:0;background:#2f81f7;color:#fff;font-weight:600;box-shadow:0 4px 14px #0008");
        b.addEventListener("click", () => {
            b?.remove();
            const url2 = blockedAudio;
            blockedAudio = "";
            if (!url2)
                return;
            player.src = url2;
            player.play().then(() => { audioUnlocked = true; }).catch(() => toast("This phone blocked the sound. Check it isn't on silent.", true));
        });
        document.body.appendChild(b);
    }
}
function stopSpeaking() {
    speechQueue.length = 0;
    talkQueue.length = 0;
    talkParts.clear();
    try {
        player.pause();
    }
    catch { /* nothing playing */ }
    try {
        speechSynthesis.cancel();
    }
    catch { /* no system voice */ }
}
async function speak(text) {
    if (!text.trim())
        return;
    try {
        const res = await api("/api/tts", { method: "POST", body: JSON.stringify({ text }) });
        if (!res.ok)
            throw new Error("tts");
        const blob = await res.blob();
        enqueueAudio(URL.createObjectURL(blob));
    }
    catch {
        try {
            const u = new SpeechSynthesisUtterance(text);
            speechSynthesis.speak(u);
        }
        catch { /* no voice at all */ }
    }
}
function enqueueAudio(url) {
    speechQueue.push(url);
    if (player.paused || player.ended || !player.src.startsWith("blob:"))
        playNext();
}
function playNext() {
    const next = speechQueue.shift();
    if (!next)
        return;
    player.src = next;
    player.muted = false;
    player.onended = () => { URL.revokeObjectURL(next); playNext(); };
    player.play().then(() => { audioUnlocked = true; }).catch((e) => {
        if (e?.name === "NotAllowedError") {
            audioUnlocked = false;
            askTapToHear(next); // the rest waits until you tap
            player.onended = () => { URL.revokeObjectURL(next); playNext(); };
            return;
        }
        playNext();
    });
}
// Talk mode: sentences arrive as audio (sometimes in pieces), in order.
const talkParts = new Map();
const talkQueue = [];
function talkChunk(seq, text, audio, streamed) {
    if (!audio) {
        if (text) {
            try {
                speechSynthesis.speak(new SpeechSynthesisUtterance(text));
            }
            catch { /* none */ }
        }
        return;
    }
    talkParts.set(seq, [audio]);
    if (!streamed)
        flushTalk(seq);
}
function talkAudio(seq, audio, final) {
    const parts = talkParts.get(seq) || [];
    if (audio)
        parts.push(audio);
    talkParts.set(seq, parts);
    if (final)
        flushTalk(seq);
}
function flushTalk(seq) {
    const parts = talkParts.get(seq);
    talkParts.delete(seq);
    if (!parts?.length)
        return;
    const bytes = parts.map((b) => Uint8Array.from(atob(b), (c) => c.charCodeAt(0)));
    enqueueAudio(URL.createObjectURL(new Blob(bytes, { type: "audio/mpeg" })));
    talkQueue.push(seq);
}
// ------------------------------------------------------------------ approvals
const PROOF_OPS = { create: "New", modify: "Change", move: "Move", delete: "Remove", mkdir: "New folder", rmdir: "Remove folder", unsafe: "Can't apply" };
function proofCard(p) {
    const open = S.proofOpen.has(p.id);
    const card = h("div", `approval proof ${p.verdict}`);
    card.dataset.proof = p.id;
    const verdict = { pass: "Checker passed", fail: "Checker found problems", unsure: "Checker unsure" }[p.verdict] || "Checked";
    card.appendChild(h("h4", "", `Proof ready · ${verdict}`));
    card.appendChild(h("p", "reason", p.goal));
    const counts = Object.entries(p.counts || {}).map(([k, n]) => `${n} ${(PROOF_OPS[k] || k).toLowerCase()}`).join(", ");
    card.appendChild(h("p", "pmeta", `${p.kind === "web" ? "Web form" : counts || "no changes"} · rehearsed on copies, nothing real changed yet · checked by ${p.judge || "code"}`));
    if (p.reasons?.length)
        card.appendChild(h("p", "pwhy", p.reasons.slice(0, open ? 6 : 1).join(" ")));
    const pics = h("div", "ppics");
    const pic = (b64, label) => {
        if (!b64)
            return;
        const f = h("figure");
        const img = h("img");
        img.src = "data:image/jpeg;base64," + b64;
        img.alt = label;
        f.append(img, h("figcaption", "", label));
        pics.appendChild(f);
    };
    if (p.kind === "web" && p.web) {
        pic(p.web.before, "Before");
        pic(p.web.screenshot, "Filled in (not sent)");
        if (pics.childElementCount)
            card.appendChild(pics);
        for (const r of (p.web.blocked || []).slice(0, open ? 5 : 1))
            card.appendChild(h("pre", "", `Would send ${r.method} ${r.url}\n${r.body}`));
    }
    else {
        const ul = h("ul", "pchanges");
        for (const c of (p.changes || []).slice(0, open ? 60 : 3)) {
            const name = (x) => String(x || "").split(/[\\/]/).filter(Boolean).slice(-2).join("/");
            const li = h("li", "", `${PROOF_OPS[c.op] || c.op}: ${c.op === "move" ? name(c.from) + " → " : ""}${name(c.path)}`);
            if (open && c.diff)
                li.appendChild(h("pre", "", c.diff));
            ul.appendChild(li);
            pic(c.before_img, "Before");
            pic(c.after_img, "After");
        }
        card.appendChild(ul);
        if (pics.childElementCount)
            card.appendChild(pics);
        if (!open && p.total > 3)
            card.appendChild(h("p", "pmeta", `and ${p.total - 3} more`));
    }
    if (open)
        for (const c of p.checks || [])
            card.appendChild(h("p", "pmeta", `${c.ok === false ? "✗" : c.ok ? "✓" : "•"} ${c.name}: ${c.detail}`));
    const row = h("div", "row");
    row.appendChild(button(open ? "Less" : "Evidence", "ghost", () => {
        if (open)
            S.proofOpen.delete(p.id);
        else {
            S.proofOpen.add(p.id);
            send({ type: "action", name: "proof_get", args: { id: p.id } });
        }
        renderApprovals();
    }));
    row.appendChild(button("Reject", "ghost danger", () => decideProof(p.id, false)));
    row.appendChild(button(p.verdict === "fail" ? "Approve anyway" : "Approve", "btn good", () => decideProof(p.id, true)));
    card.appendChild(row);
    return card;
}
function decideProof(id, approved) {
    vibrate(20);
    if (!send({ type: "action", name: "proof_decide", args: { id, approved } })) {
        apiJson("/api/proof/decide", { id, approved }).then(() => toast(approved ? "Applied on your PC." : "Rejected.")).catch(() => toast("Couldn't reach your PC.", true));
    }
    const p = S.proofs.get(id);
    if (p)
        p.status = approved ? "applying" : "rejected";
    renderApprovals();
}
let approvalTimer = 0;
function renderApprovals() {
    const box = $("approvals");
    const items = [...S.confirms.values()];
    const proofs = [...S.proofs.values()].filter((p) => p.status === "pending").sort((a, b) => b.created - a.created).slice(0, 3);
    box.replaceChildren(...proofs.map(proofCard), ...items.map((c) => {
        const card = h("div", "approval");
        card.dataset.id = c.id;
        card.appendChild(h("h4", "", "Approve this?"));
        card.appendChild(h("p", "reason", c.reason || String(c.name || "").replace(/_/g, " ")));
        const args = c.args && Object.keys(c.args).length ? c.args : null;
        if (args) {
            const d = h("details");
            d.appendChild(h("summary", "", `Details (${String(c.name).replace(/_/g, " ")})`));
            d.appendChild(h("pre", "", Object.entries(args).map(([k, v]) => `${k}: ${v}`).join("\n")));
            card.appendChild(d);
        }
        const row = h("div", "row");
        row.appendChild(button("Deny", "ghost danger", () => answer(c.id, false)));
        row.appendChild(button("Approve", "btn good", () => answer(c.id, true)));
        card.appendChild(row);
        if (c.timeout) {
            const t = h("div", "timer");
            const bar = h("i");
            bar.dataset.end = String((c.seen || Date.now()) + c.timeout * 1000);
            bar.dataset.total = String(c.timeout * 1000);
            t.appendChild(bar);
            card.appendChild(t);
        }
        return card;
    }));
    for (const el of Array.from(box.children)) {
        const key = el.dataset.id || el.dataset.proof || "";
        if (key && !cardsShown.has(key)) {
            cardsShown.add(key);
            el.classList.add("new");
        }
    }
    clearInterval(approvalTimer);
    if (items.length) {
        approvalTimer = window.setInterval(() => {
            box.querySelectorAll(".timer i").forEach((bar) => {
                const left = Math.max(0, Number(bar.dataset.end) - Date.now());
                bar.style.transform = `scaleX(${left / Number(bar.dataset.total)})`;
                if (!left)
                    bar.closest(".approval")?.remove();
            });
        }, 250);
    }
    const n = items.length + proofs.length + [...S.teams.values(), ...S.jobs.values()].filter(isLive).length;
    const badge = $("taskBadge");
    badge.hidden = !n;
    if (badge.textContent !== String(n)) {
        badge.textContent = String(n);
        badge.classList.remove("bump");
        void badge.offsetWidth;
        badge.classList.add("bump");
    }
    try {
        navigator.setAppBadge?.(items.length).catch(() => undefined);
    }
    catch { /* unsupported */ }
}
function answer(id, approved) {
    vibrate(20);
    if (!send({ type: "confirm", id, approved })) {
        apiJson("/api/confirm", { id, approved }).then(() => toast(approved ? "Approved." : "Denied.")).catch(() => toast("Couldn't reach your PC.", true));
    }
    S.confirms.delete(id);
    renderApprovals();
}
// ------------------------------------------------------------------ tasks
const isLive = (x) => ["planning", "running", "merging", "queued"].includes(x.status);
function renderTasks() {
    const teams = [...S.teams.values()].sort((a, b) => b.started - a.started);
    const tl = $("teamList");
    tl.replaceChildren(...(teams.length ? teams.map(teamCard) : [h("li", "empty", "No teams yet. Hand off something big above.")]));
    const jobs = [...S.jobs.values()].sort((a, b) => b.started - a.started).slice(0, 12);
    const jl = $("jobList");
    jl.replaceChildren(...(jobs.length ? jobs.map(jobCard) : [h("li", "empty", 'No background jobs. Try: "in the background, tidy my Downloads folder".')]));
    const rl = $("reminderList");
    rl.replaceChildren(...(S.reminders.length
        ? S.reminders.map((r) => {
            const li = h("li", "item");
            const head = h("div", "itemHead");
            head.appendChild(h("div", "itemTitle", r.label || r.text));
            head.appendChild(h("span", "tag", r.kind || "reminder"));
            li.appendChild(head);
            const due = r.when || (r.due_at ? new Date(r.due_at * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" }) : "");
            if (due)
                li.appendChild(h("div", "itemSub", due));
            return li;
        })
        : [h("li", "empty", "Nothing scheduled.")]));
    renderApprovals();
}
// ------------------------------------------------------------------ alerts (Intelligence)
const INTEL_WHY = { sent: "alerted", sent_after_quiet: "after quiet hours", quiet: "quiet hours", below: "no alert", duplicate: "duplicate", limit: "hourly limit", muted: "muted", snoozed: "snoozed", off: "alerts off" };
function intelLoad() {
    if (ws && ws.readyState === WebSocket.OPEN)
        send({ type: "intel", op: "list" });
}
function intelLink(url) {
    if (!/^https?:\/\//i.test(url || ""))
        return null;
    const a = h("a", "ghost small", "Open ↗");
    a.href = url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
}
function intelFinding(f) {
    const li = h("li", "item" + (f.suggestions.some((x) => x.status === "pending") ? " attn" : ""));
    const head = h("div", "itemHead");
    head.append(h("div", "itemTitle", f.title), h("span", "tag", f.priority >= 3 ? "urgent" : f.priority === 2 ? "high" : "info"));
    li.appendChild(head);
    li.appendChild(h("div", "itemSub", `${f.source} · ${ago(f.ts)}`));
    const m = f.meeting;
    if (m) {
        const when = new Date(m.start).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
        const clash = m.conflicts && m.conflicts.length ? ` · clashes with "${m.conflicts[0].title}"` : m.already_booked ? " · already booked" : " · you're free";
        li.appendChild(h("div", "itemSub", `Proposed ${when} (${m.minutes} min)${clash}`));
    }
    if (f.cause_hint)
        li.appendChild(h("div", "itemSub", "Error: " + f.cause_hint));
    if (f.diagnosis) {
        const d = h("details", "intelMore");
        d.append(h("summary", "", "What failed"), h("pre", "intelText", f.diagnosis));
        li.appendChild(d);
    }
    for (const sg of f.suggestions) {
        const box = h("div", "intelSugg");
        box.append(h("div", "itemTitle", sg.label), h("pre", "intelText", sg.detail));
        const row = h("div", "row");
        if (sg.status === "pending") {
            row.append(button("Approve", "btn small good", () => { send({ type: "intel", op: "decide", event_id: f.id, id: sg.id, approve: true }); vibrate(20); }), button("Reject", "ghost small", () => send({ type: "intel", op: "decide", event_id: f.id, id: sg.id, approve: false })));
        }
        else
            row.appendChild(h("span", "tag", sg.status));
        if (sg.result)
            row.appendChild(h("span", "itemSub", sg.result));
        box.appendChild(row);
        li.appendChild(box);
    }
    const link = intelLink(f.url);
    if (link)
        li.appendChild(link);
    return li;
}
function renderIntel() {
    const v = S.intel;
    if (!v)
        return;
    const problems = v.sources.filter((x) => x.last_error || x.paused).length;
    const snoozed = Object.values(v.alerts.snoozed || {}).some((t) => t > Date.now() / 1000) || !!(v.alerts.snoozed || {})["*"];
    $("intelSummary").textContent = !v.running ? "The monitor isn't running on your PC." :
        `${v.sources.length} watched${problems ? ` · ${problems} with a problem` : ""}${v.alerts.enabled ? "" : " · alerts off"}${snoozed ? " · snoozed" : ""}`;
    $("intelLevel").value = String(Math.max(1, v.alerts.min_priority));
    $("intelSnooze").textContent = (v.alerts.snoozed || {})["*"] ? "Un-snooze" : "Snooze 1 h";
    const sg = v.suggestions.filter((f) => f.suggestions.length || f.cause_hint || f.meeting);
    $("intelSugg").replaceChildren(...sg.map(intelFinding));
    const evs = v.events.filter((e) => e.status !== "dismissed").slice(0, 15);
    $("intelEvents").replaceChildren(...(evs.length ? evs.map((e) => {
        const li = h("li", "item p" + e.priority);
        const head = h("div", "itemHead");
        head.append(h("div", "itemTitle", e.title), h("span", "tag", INTEL_WHY[e.alert] || e.alert || "new"));
        li.appendChild(head);
        li.appendChild(h("div", "itemSub", `${e.source} · ${ago(e.ts)}`));
        if (e.content)
            li.appendChild(h("pre", "intelText", e.content));
        const row = h("div", "row");
        const link = intelLink(e.url);
        if (link)
            row.appendChild(link);
        row.appendChild(button("Dismiss", "ghost small", () => send({ type: "intel", op: "dismiss", event_id: e.id })));
        row.appendChild(button("Snooze source", "ghost small", () => send({ type: "intel", op: "snooze", source: e.source, minutes: 60 })));
        li.appendChild(row);
        return li;
    }) : [h("li", "empty", "No events yet.")]));
    $("intelSources").replaceChildren(...(v.sources.length ? v.sources.map((x) => {
        const li = h("li", "item");
        const head = h("div", "itemHead");
        head.append(h("div", "itemTitle", x.name), h("span", "tag", x.paused ? "needs sign-in" : x.last_error ? "problem" : "ok"));
        li.appendChild(head);
        li.appendChild(h("div", "itemSub", x.last_error || `checked ${ago(x.last_ok) || "not yet"}`));
        li.appendChild(button("Check now", "ghost small", () => send({ type: "intel", op: "check", key: x.key })));
        return li;
    }) : [h("li", "empty", "Nothing watched yet. Connect services or add watches on the PC.")]));
    $("intelRules").replaceChildren(...(v.alerts.rules.length ? v.alerts.rules.map((r) => {
        const li = h("li", "item");
        const head = h("div", "itemHead");
        head.append(h("div", "itemTitle", `${r.action === "mute" ? "Mute" : "Alert"}: ${r.source} ${r.type !== "*" ? r.type : ""}`), button("Remove", "ghost small danger", () => send({ type: "intel", op: "rule_remove", id: r.id })));
        li.appendChild(head);
        return li;
    }) : [h("li", "empty", "No rules.")]));
}
function teamCard(t) {
    const li = h("li", "item" + (t.agents?.some((a) => a.waiting) ? " attn" : ""));
    const head = h("div", "itemHead");
    head.appendChild(h("div", "itemTitle", t.title || t.goal));
    head.appendChild(h("span", "tag " + t.status, t.status));
    li.appendChild(head);
    const done = (t.agents || []).filter((a) => a.status === "done").length;
    li.appendChild(h("div", "itemSub", `${t.agents?.length || 0} agents · ${done} done · ${ago(t.started)}${t.source && t.source !== "you" ? " · " + t.source : ""}`));
    if (t.providers && t.providers.length > 1)
        li.appendChild(h("div", "itemSub", `AI team: ${t.providers.join(", ")}${t.checked_by ? ` · checked by ${t.checked_by}` : ""}${t.issues && t.issues.length ? ` · ${t.issues.length} fix(es)` : ""}`));
    if (t.agents?.length) {
        const prog = h("div", "progress");
        const bar = h("i");
        bar.style.width = `${Math.round((done / t.agents.length) * 100)}%`;
        prog.appendChild(bar);
        li.appendChild(prog);
        const box = h("div", "agents");
        for (const a of t.agents) {
            const row = h("div", "agent " + (a.waiting ? "waiting" : a.status));
            const ah = h("div", "itemHead");
            ah.appendChild(h("div", "itemTitle", a.title + (a.provider ? ` · ${a.provider}` : "")));
            ah.appendChild(h("span", "tag " + (a.waiting ? "waiting" : a.status), a.waiting ? "needs OK" : a.status));
            row.appendChild(ah);
            const sub = a.waiting || a.screen_wait ? (a.waiting || `waiting for the screen (${a.screen_wait})`) : a.step || (a.status === "done" ? a.result.slice(0, 120) : "");
            if (sub)
                row.appendChild(h("div", "itemSub", sub));
            box.appendChild(row);
        }
        li.appendChild(box);
    }
    if (t.result && !isLive(t)) {
        const d = h("details");
        d.appendChild(h("summary", "", "Result"));
        d.appendChild(h("div", "itemBody", t.result));
        li.appendChild(d);
    }
    if (isLive(t)) {
        const act = h("div", "itemActions");
        act.appendChild(button("Cancel team", "ghost danger small", () => { if (confirm("Cancel this team?"))
            send({ type: "action", name: "cancel_team", args: { id: t.id } }); }));
        li.appendChild(act);
    }
    return li;
}
function jobCard(j) {
    const li = h("li", "item" + (j.waiting ? " attn" : ""));
    const head = h("div", "itemHead");
    head.appendChild(h("div", "itemTitle", j.title));
    const st = j.paused ? "paused" : j.waiting ? "waiting" : j.status;
    head.appendChild(h("span", "tag " + st, j.waiting ? "needs OK" : st));
    li.appendChild(head);
    const sub = j.waiting || j.step || (isLive(j) ? "Starting…" : "");
    li.appendChild(h("div", "itemSub", `${sub ? sub + " · " : ""}${j.steps || 0} steps · ${ago(j.started)}`));
    if (j.result && !isLive(j)) {
        const d = h("details");
        d.appendChild(h("summary", "", "Result"));
        d.appendChild(h("div", "itemBody", j.result));
        li.appendChild(d);
    }
    if (isLive(j)) {
        const act = h("div", "itemActions");
        act.appendChild(button(j.paused ? "Resume" : "Pause", "ghost small", () => send({ type: "action", name: j.paused ? "resume_job" : "pause_job", args: { id: j.id } })));
        act.appendChild(button("Cancel", "ghost danger small", () => send({ type: "action", name: "cancel_job", args: { id: j.id } })));
        li.appendChild(act);
    }
    return li;
}
// ------------------------------------------------------------------ screen
let screenFps = Number(store.get("fps") || "1");
let screenQ = store.get("quality") || "std";
let screenMonitor = 1;
let screenTimer = 0;
let screenBusy = false;
let lastScreenUrl = "";
let screenFails = 0;
const QUALITY = { data: { w: 720, q: 45 }, std: { w: 1100, q: 60 }, hd: { w: 1700, q: 72 } };
function screenLoop() {
    clearTimeout(screenTimer);
    if (S.tab !== "screen" || document.visibilityState !== "visible" || !S.token)
        return;
    if (!S.screenAllowed) {
        $("screenEmpty").hidden = false;
        $("screenEmpty").textContent = "Screen viewing is switched off on the PC (Settings > Phone).";
        return;
    }
    grabScreen().finally(() => {
        if (screenFps > 0)
            screenTimer = window.setTimeout(screenLoop, Math.max(250, 1000 / screenFps));
    });
}
async function grabScreen() {
    if (screenBusy)
        return;
    screenBusy = true;
    const { w, q } = QUALITY[screenQ] || QUALITY.std;
    const width = Math.min(w, Math.round(window.innerWidth * (window.devicePixelRatio || 1) * ($("screenWrap").classList.contains("zoom") ? 2.2 : 1)) || w);
    try {
        const res = await api(`/api/screen?w=${Math.max(480, width)}&q=${q}&monitor=${screenMonitor}`);
        if (!res.ok) {
            const data = await res.json().catch(() => ({}));
            throw new Error(data.detail || "Couldn't get the screen.");
        }
        const count = Number(res.headers.get("x-monitors") || "1");
        renderMonitors(count);
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const img = $("screenImg");
        img.onload = () => { if (lastScreenUrl && lastScreenUrl !== url)
            URL.revokeObjectURL(lastScreenUrl); lastScreenUrl = url; };
        img.src = url;
        $("screenEmpty").hidden = true;
        screenFails = 0;
    }
    catch (e) {
        screenFails++;
        if (screenFails > 1 || !lastScreenUrl) {
            $("screenEmpty").hidden = false;
            $("screenEmpty").textContent = e.message;
        }
    }
    finally {
        screenBusy = false;
    }
}
function showScreenB64(b64) {
    $("screenImg").src = "data:image/jpeg;base64," + b64;
    $("screenEmpty").hidden = true;
}
let monitorsShown = 0;
function renderMonitors(count) {
    if (count === monitorsShown)
        return;
    monitorsShown = count;
    const sel = $("monitorSel");
    sel.hidden = count < 2;
    sel.replaceChildren(...Array.from({ length: count }, (_, i) => { const o = h("option", "", `Screen ${i + 1}`); o.value = String(i + 1); return o; }));
    sel.value = String(screenMonitor);
}
// ------------------------------------------------------------------ urgent alerts and desktop controls
function renderUrgent() {
    const box = $("urgent");
    const first = Array.from(S.urgent.values())[0];
    box.hidden = !first;
    if (!first)
        return;
    $("urgentTitle").textContent = `${S.name} needs you` + (S.urgent.size > 1 ? ` (${S.urgent.size})` : "");
    $("urgentText").textContent = first.text;
    box.dataset.id = first.id;
}
function ackUrgent() {
    const id = $("urgent").dataset.id || "";
    if (!id)
        return;
    send({ type: "urgent_ack", id });
    S.urgent.delete(id);
    renderUrgent();
    vibrate(20);
}
function control(action, args = {}) {
    if (!send({ type: "action", name: "pc_control", args: { action, args } }))
        toast("Not connected to your PC.", true);
    vibrate(15);
}
function renderControls() {
    const c = S.controls;
    $("ctlCard").hidden = !c;
    if (!c)
        return;
    $("ctlButtons").replaceChildren(...c.buttons.map((b) => button(b.label, "ghost small", () => control(b.id))));
    const quick = ["enter", "esc", "tab", "backspace", "up", "down", "left", "right", "ctrl+c", "ctrl+v", "ctrl+z", "ctrl+s"].filter((k) => c.keys.includes(k));
    $("ctlKeys").replaceChildren(...quick.map((k) => button(k.replace("ctrl+", "Ctrl+").replace(/^\w/, (x) => x.toUpperCase()), "ghost small", () => control("key", { keys: k }))));
    $("ctlTypeForm").hidden = !c.remote_input;
    $("ctlKeys").hidden = !c.remote_input;
    $("ctlTap").disabled = !c.remote_input;
    if (!c.remote_input && S.controlTap)
        setControlTap(false);
    $("ctlLockJarvis").textContent = c.locked ? "🛡 Zuvo is locked (unlock it at the PC)" : "🛡 Lock Zuvo (only the PC can unlock)";
    $("ctlLockJarvis").disabled = c.locked;
    $("ctlNote").textContent = c.locked
        ? "Locked: Zuvo won't change anything until you unlock it at the PC."
        : c.remote_input ? "Taps, typing and keys go to your PC. They pause while Zuvo is using the screen." : "Tapping and typing from the phone are off on the PC.";
}
function setControlTap(on) {
    S.controlTap = on;
    $("ctlTap").checked = on;
    $("screenWrap").classList.toggle("control", on);
    if (on && screenFps === 0) {
        screenFps = 1;
        screenLoop();
    }
}
function tapScreen(e) {
    if (!S.controlTap)
        return;
    const img = $("screenImg");
    const r = img.getBoundingClientRect();
    if (!r.width || !r.height)
        return;
    const x = (e.clientX - r.left) / r.width;
    const y = (e.clientY - r.top) / r.height;
    if (x < 0 || x > 1 || y < 0 || y > 1)
        return;
    control("tap", { x: Math.round(x * 10000) / 10000, y: Math.round(y * 10000) / 10000, monitor: screenMonitor });
    window.setTimeout(grabScreen, 350);
}
// ------------------------------------------------------------------ memories and connections
let memSearchTimer = 0;
function loadMemories() {
    send({ type: "action", name: "memory_list", args: { query: $("memSearch").value.trim(), kind: S.memKind } });
}
function renderMemories() {
    const kinds = $("memKinds");
    const labels = { "": "All", fact: "Facts", preference: "Preferences", person: "People", project: "Projects", episode: "Done before" };
    kinds.replaceChildren(...Object.entries(labels).map(([k, label]) => {
        const n = k ? S.memCounts[k] : undefined;
        const b = button(label + (n ? ` ${n}` : ""), "chip" + (S.memKind === k ? " on" : ""), () => { S.memKind = k; loadMemories(); renderMemories(); });
        return b;
    }));
    const list = $("memList");
    if (!S.memories.length) {
        list.replaceChildren(h("li", "empty", $("memSearch").value ? "Nothing matches." : "Nothing remembered yet. Zuvo learns as you talk, or teach it below."));
        return;
    }
    list.replaceChildren(...S.memories.map((m) => {
        const li = h("li", "item mem");
        const head = h("div", "itemHead");
        const star = button(m.pinned ? "★" : "☆", "star" + (m.pinned ? " on" : ""), () => send({ type: "action", name: "memory_update", args: { id: m.id, pinned: !m.pinned } }));
        star.setAttribute("aria-label", m.pinned ? "Unpin" : "Pin");
        head.appendChild(star);
        head.appendChild(h("div", "memText", m.text));
        li.appendChild(head);
        const sub = h("div", "itemActions");
        sub.appendChild(h("span", "tag", m.kind));
        sub.appendChild(h("span", "itemSub", m.when || ""));
        const del = button("Forget", "ghost danger small", () => {
            if (confirm("Forget this?\n\n" + m.text))
                send({ type: "action", name: "memory_delete", args: { id: m.id } });
        });
        del.style.marginLeft = "auto";
        sub.appendChild(del);
        li.appendChild(sub);
        return li;
    }));
}
function renderConns() {
    const list = $("connList");
    if (!S.conns.length) {
        list.replaceChildren(h("li", "empty", "No connections set up. Add them on the PC in Settings > Connections."));
        return;
    }
    const sorted = [...S.conns].sort((a, b) => Number(b.connected) - Number(a.connected) || a.name.localeCompare(b.name));
    list.replaceChildren(...sorted.map((c) => {
        const li = h("li", "item conn");
        const head = h("div", "itemHead");
        const left = h("div", "row");
        left.appendChild(h("span", "dot" + (c.error ? " err" : c.connected ? " on" : "")));
        left.appendChild(h("div", "itemTitle", c.name));
        head.appendChild(left);
        head.appendChild(h("span", "tag" + (c.connected ? " connected" : ""), c.connected ? "connected" : "not set up"));
        li.appendChild(head);
        li.appendChild(h("div", "itemSub", c.error || c.account || c.blurb || c.category));
        if (c.connected) {
            if (c.tools?.length)
                li.appendChild(h("div", "itemSub", "Can: " + c.tools.slice(0, 6).map((t) => t.replace(/_/g, " ")).join(" · ")));
            const act = h("div", "itemActions");
            act.appendChild(button("Test", "ghost small", () => { send({ type: "action", name: "connection_test", args: { id: c.id } }); toast(`Testing ${c.name}…`); }));
            li.appendChild(act);
        }
        return li;
    }));
}
// ------------------------------------------------------------------ notifications
function pushSupported() {
    return "serviceWorker" in navigator && "PushManager" in window && "Notification" in window && window.isSecureContext;
}
function urlB64ToUint8(b64) {
    const pad = "=".repeat((4 - (b64.length % 4)) % 4);
    const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}
async function subscribePush(quiet = false) {
    try {
        if (!pushSupported())
            throw new Error(isIOS() && !isStandalone() ? "On iPhone, add Zuvo to your Home Screen first (Share > Add to Home Screen), then turn notifications on from there." : "Notifications need the secure (https) address.");
        const perm = await Notification.requestPermission();
        if (perm !== "granted")
            throw new Error("Notifications are blocked for this app in your phone's settings.");
        const { available, key } = await apiJson("/api/push/key");
        if (!available)
            throw new Error("Push isn't set up on the PC (install the 'cryptography' package: run setup-jarvis.bat again).");
        await kvSet("vapid", key);
        const reg = await navigator.serviceWorker.ready;
        let sub = await reg.pushManager.getSubscription();
        if (sub) {
            const current = sub.options?.applicationServerKey;
            if (current && btoa(String.fromCharCode(...new Uint8Array(current))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "") !== key) {
                await sub.unsubscribe();
                sub = null;
            }
        }
        if (!sub)
            sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: urlB64ToUint8(key) });
        await apiJson("/api/push/subscribe", { subscription: sub.toJSON() });
        S.pushOn = true;
        if (!quiet)
            toast("Notifications on.");
    }
    catch (e) {
        if (!quiet)
            toast(e.message, true);
    }
    renderPhone();
}
async function unsubscribePush() {
    try {
        const reg = await navigator.serviceWorker.ready;
        const sub = await reg.pushManager.getSubscription();
        await sub?.unsubscribe();
        await apiJson("/api/push/unsubscribe", {});
        S.pushOn = false;
        toast("Notifications off.");
    }
    catch (e) {
        toast(e.message, true);
    }
    renderPhone();
}
/** While the app is open but in the background (and before the OS suspends it), a local notification. */
function localNotify(title, body, tag) {
    if (document.visibilityState === "visible" || S.pushOn)
        return; // on screen, or push will cover it
    if (!("Notification" in window) || Notification.permission !== "granted" || !("serviceWorker" in navigator))
        return;
    navigator.serviceWorker.ready.then((reg) => reg.showNotification(title, { body, tag, icon: "icon-192.png", badge: "favicon.png" })).catch(() => undefined);
}
// ------------------------------------------------------------------ install
let installEvent = null;
const isIOS = () => /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const isStandalone = () => window.matchMedia?.("(display-mode: standalone)").matches || navigator.standalone === true;
function renderPhone() {
    $("optSpeak").checked = S.speak;
    $("optAutoSend").checked = S.autoSend;
    $("speakBtn").setAttribute("aria-pressed", String(S.speak));
    $("speakBtn").textContent = S.speak ? "🔊 Speak" : "🔈 Speak";
    const name = $("devName");
    if (document.activeElement !== name)
        name.value = S.device.name || "";
    const pb = $("pushBtn");
    pb.textContent = S.pushOn ? "Turn off" : "Turn on";
    $("pushTestBtn").hidden = !S.pushOn;
    const hint = $("pushHint");
    if (!window.isSecureContext)
        hint.textContent = "Notifications need the secure address (Tailscale or your own HTTPS). On plain Wi-Fi, approvals still show here while the app is open.";
    else if (isIOS() && !isStandalone())
        hint.textContent = "On iPhone, add Zuvo to your Home Screen first, then turn notifications on from there.";
    else if (!S.pushAvailable)
        hint.textContent = "Push isn't available on the PC yet. Run setup-jarvis.bat again to install it.";
    else
        hint.textContent = S.pushOn ? "On: approvals (with Approve/Deny buttons on Android), finished tasks and reminders reach you even with the app closed." : "Get approvals, finished tasks and reminders even when the app is closed.";
    const ih = $("installHint");
    const ib = $("installBtn");
    if (isStandalone()) {
        ih.textContent = "Installed. Open Zuvo from your home screen.";
        ib.hidden = true;
    }
    else if (!window.isSecureContext) {
        ih.textContent = "To install it as an app, open the secure address (see the PC's Settings > Phone). On plain Wi-Fi you can still use it here, or add a bookmark.";
        ib.hidden = true;
    }
    else if (isIOS()) {
        ih.textContent = "In Safari: tap Share, then Add to Home Screen.";
        ib.hidden = true;
    }
    else if (installEvent) {
        ih.textContent = "Add Zuvo to your home screen: it opens full screen, like any app.";
        ib.hidden = false;
    }
    else {
        ih.textContent = "In your browser's menu, choose Install app or Add to Home screen.";
        ib.hidden = true;
    }
    const ownCert = location.protocol === "https:" && location.port !== "" && location.port !== "443";
    $("trustCard").hidden = !ownCert;
    $("linkInfo").textContent =
        ownCert
            ? `Encrypted over your Wi-Fi (${location.host}) with your PC's own certificate. Away from home, use the Tailscale address shown on the PC.`
            : location.protocol === "https:"
                ? `Connected securely through ${location.host}. Works anywhere your phone has internet.`
                : `Connected over your Wi-Fi (${location.host}). Away from home, use the secure address shown on the PC.`;
    const banner = $("banner");
    if (!window.isSecureContext && !store.get("httpOk")) {
        banner.hidden = false;
        banner.replaceChildren(document.createTextNode("Wi-Fi link: chat, approvals and the screen work. Voice, install and notifications need the secure address (PC: Settings > Phone). "), button("Got it", "ghost small", () => { store.set("httpOk", "1"); banner.hidden = true; }));
    }
    else
        banner.hidden = true;
}
const O = {
    view: {}, loadedAt: 0, diaryWhen: "", diaryText: "", away: null, fixing: false, editing: new Set(), pcAlerts: store.get("pcalerts") !== "0",
};
let homeTimer = 0;
let seenSaved = 0;
function markSeen() {
    const now = Date.now();
    if (now - seenSaved > 20000) {
        seenSaved = now;
        store.set("lastseen", String(Math.floor(now / 1000)));
    }
}
function officeLoad(op = "overview", extra = {}) {
    if (!S.online)
        return false;
    if (!ws || ws.readyState !== WebSocket.OPEN)
        return false;
    ws.send(JSON.stringify({ type: "office", op, ...extra }));
    return true;
}
function homeLoop() {
    clearTimeout(homeTimer);
    if (S.tab !== "home")
        return;
    officeLoad();
    homeTimer = window.setTimeout(homeLoop, 60000);
}
function onOffice(m) {
    if (m.error)
        toast(m.error, true);
    if (m.op === "overview") {
        O.view = m;
        O.loadedAt = Date.now();
    }
    if (m.drafts)
        O.view.drafts = m.drafts;
    if (m.autopilot)
        O.view.autopilot = m.autopilot;
    if (m.unfinished)
        O.view.unfinished = m.unfinished;
    if (m.op === "diary" && typeof m.text === "string") {
        O.diaryText = m.text;
    }
    if (m.away) {
        O.away = m.away;
        O.fixing = false;
        renderAway();
    }
    if (m.away_fix) {
        if (m.away_fix.done.length)
            toast(m.away_fix.done.join(" "));
        if (m.away_fix.failed.length)
            toast(m.away_fix.failed.join(" "), true);
    }
    if (typeof m.pc_alerts === "boolean") {
        O.pcAlerts = m.pc_alerts;
        store.set("pcalerts", m.pc_alerts ? "1" : "0");
        renderAway();
    }
    renderHome();
}
/** Ask the PC through chat, so the agent does it with the usual approvals here on the phone. */
function askPC(text) {
    if (!send({ type: "chat", text, images: [], files: [] }))
        return;
    S.askedAt = Date.now();
    addFeed({ type: "you", text, device: S.device.id });
    setLive("Sending…");
    setTab("chat");
}
function homeCard(title, icon, extra) {
    const card = h("section", "card hcard");
    const head = h("div", "hhead");
    const t = h("h3", "", title);
    t.prepend(h("span", "hicon", icon));
    head.append(t);
    if (extra)
        head.append(extra);
    const body = h("div", "hbody");
    card.append(head, body);
    return { card, body };
}
function stat(label, value, cls = "") {
    const d = h("div", "stat " + cls);
    d.append(h("b", "", value), h("span", "", label));
    return d;
}
function timeOf(ts) {
    if (!ts)
        return "";
    const d = new Date(ts * 1000);
    const t = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    const today = new Date();
    if (d.toDateString() === today.toDateString())
        return t;
    const y = new Date(Date.now() - 86400000);
    if (d.toDateString() === y.toDateString())
        return `${t} yesterday`;
    return d.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" }) + ", " + t;
}
const QI = {
    screen: '<rect x="3" y="4" width="18" height="12.5" rx="2.5"/><path d="M9 20.5h6M12 16.5v4"/>',
    lock: '<rect x="5" y="10.5" width="14" height="10" rx="2.5"/><path d="M8.5 10.5V7.8a3.5 3.5 0 0 1 7 0v2.7"/>',
    day: '<path d="M5 4.5h14a1.5 1.5 0 0 1 1.5 1.5v13A1.5 1.5 0 0 1 19 20.5H5A1.5 1.5 0 0 1 3.5 19V6A1.5 1.5 0 0 1 5 4.5z"/><path d="M3.5 9.5h17M8 2.8v3.4M16 2.8v3.4M7.5 13.5h4"/>',
    ask: '<path d="M12 3.5l1.9 4.6 4.6 1.9-4.6 1.9L12 16.5l-1.9-4.6L5.5 10l4.6-1.9z"/><path d="M18.5 15.5l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z"/>',
};
function quickTile(label, icon, onClick) {
    const b = h("button", "qtile");
    b.type = "button";
    const ic = h("span", "qicon");
    ic.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true">${icon}</svg>`;
    b.append(ic, h("span", "qlabel", label));
    b.addEventListener("click", onClick);
    return b;
}
function renderGreeting() {
    const tab = $("tab-home");
    let g = document.getElementById("homeGreet");
    if (!g) {
        g = h("div", "greet");
        g.id = "homeGreet";
        g.append(h("span", "eyebrow"), h("h1", "greetTitle"), h("p", "greetSub"));
        tab.prepend(g);
    }
    const now = new Date();
    const hr = now.getHours();
    const part = hr < 5 ? "Good night" : hr < 12 ? "Good morning" : hr < 17 ? "Good afternoon" : hr < 22 ? "Good evening" : "Good night";
    g.children[0].textContent = now.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" });
    g.children[1].textContent = S.user ? `${part}, ${S.user}` : part;
    const bits = [];
    const waiting = S.confirms.size + S.proofs.size + S.urgent.size;
    if (!S.online)
        bits.push("Your PC is out of reach right now");
    else {
        if (waiting)
            bits.push(`${waiting} waiting for you`);
        const drafts = (O.view.drafts || []).filter((d) => d.text || d.problem).length;
        if (drafts)
            bits.push(`${drafts} ${drafts === 1 ? "reply" : "replies"} to check`);
        const running = [...S.jobs.values()].filter((j) => /running|queued|planning/.test(j.status || "") && !j.ended).length;
        if (running)
            bits.push(`${running} task${running === 1 ? "" : "s"} running`);
        if (!bits.length)
            bits.push("Everything is calm. Nothing needs you.");
    }
    g.children[2].textContent = bits.join(" · ");
}
function renderHero() {
    const hero = $("pcHero");
    const pc = O.view.pc;
    const seen = Number(store.get("lastseen") || 0);
    hero.classList.toggle("off", !S.online);
    const title = $("pcTitle"), sub = $("pcSub"), stats = $("pcStats"), acts = $("pcActions");
    stats.replaceChildren();
    acts.replaceChildren();
    if (!S.online) {
        title.textContent = ws ? "Connecting to your PC…" : "Can't reach your PC";
        sub.textContent = seen ? `Last seen ${ago(seen)} (${timeOf(seen)}).` : "It hasn't answered yet.";
        const tips = h("ul", "tips");
        [
            "Is the PC on and awake? If it's off, nothing can reach it until it's switched on.",
            "Away from home: is the Tailscale app on this phone switched on, with the same account as the PC?",
            "Is Zuvo running on the PC? It starts with Windows when that's on.",
        ].forEach((t) => tips.append(h("li", "", t)));
        stats.append(tips);
        acts.append(button("Try again", "btn small", () => { retry = 0; connect(); }));
        return;
    }
    title.textContent = pc ? `${pc.name || "Your PC"} is on` : "Your PC is on";
    sub.textContent = pc?.zuvo_since_text ? `Zuvo running since ${pc.zuvo_since_text}` : "Zuvo is running";
    if (pc) {
        if (pc.boot)
            stats.append(stat("Started", timeOf(pc.boot)));
        if (pc.battery !== null && pc.battery !== undefined)
            stats.append(stat(pc.plugged ? "Charging" : "Battery", `${pc.battery}%`, !pc.plugged && pc.battery < 25 ? "warn" : ""));
        stats.append(stat("Now", S.busy || S.agentState !== "idle" ? "Working" : "Free", S.busy || S.agentState !== "idle" ? "busy" : "ok"));
        if (pc.was_off) {
            const w = h("p", "hint", `Was off or asleep ${pc.was_off}.`);
            stats.append(w);
        }
    }
    acts.append(quickTile("Screen", QI.screen, () => setTab("screen")), quickTile("Lock PC", QI.lock, () => { if (confirm("Lock your PC now?"))
        control("lock_pc"); }), quickTile("My day", QI.day, () => askPC("What did I do today? Use the diary.")), quickTile("Ask", QI.ask, () => { setTab("chat"); setTimeout(() => $("input")?.focus(), 250); }));
}
function renderHome() {
    if (!$("tab-home"))
        return;
    renderGreeting();
    renderHero();
    if (O.editing.size)
        return; // don't wipe a WhatsApp reply being edited
    const box = $("homeCards");
    box.replaceChildren();
    if (!S.online && !O.loadedAt)
        return;
    const v = O.view;
    // Needs you: approvals waiting
    const waiting = S.confirms.size + S.proofs.size + S.urgent.size;
    if (waiting) {
        const c = h("button", "card hcard needs");
        c.type = "button";
        c.append(h("b", "", `${waiting} waiting for you`), h("span", "", "Approve or deny in Chat"));
        c.addEventListener("click", () => setTab("chat"));
        box.append(c);
    }
    // WhatsApp drafts
    const drafts = (v.drafts || []).filter((d) => d.text || d.problem);
    if (drafts.length) {
        const { card, body } = homeCard("WhatsApp replies to check", "💬", h("span", "count", String(drafts.length)));
        drafts.slice(0, 6).forEach((d) => {
            const it = h("div", "draft" + (d.urgent ? " hot" : ""));
            const top = h("div", "dtop");
            top.append(h("b", "", d.chat));
            if (d.urgent)
                top.append(h("span", "tag bad", "Urgent"));
            it.append(top, h("p", "their", "“" + d.their + "”"));
            if (d.context)
                it.append(h("p", "hint", d.context));
            if (d.text) {
                const ta = h("textarea", "dtext");
                ta.value = d.text;
                ta.rows = 3;
                ta.addEventListener("focus", () => O.editing.add(d.id));
                ta.addEventListener("blur", () => setTimeout(() => O.editing.delete(d.id), 400));
                it.append(ta);
                const row = h("div", "row");
                row.append(button("Discard", "ghost small", () => officeLoad("draft_discard", { id: d.id })), button("Send", "btn small", () => {
                    const t = ta.value.trim();
                    if (t !== d.text)
                        officeLoad("draft_edit", { id: d.id, text: t });
                    askPC(`Send WhatsApp draft ${d.id} to ${d.chat}` + (t !== d.text ? ` with this text: ${t}` : "") + ".");
                }));
                it.append(row);
            }
            else {
                it.append(h("p", "hint", d.problem || "No draft yet."));
                it.append(button("Write it with Zuvo", "ghost small", () => askPC(`Help me reply to ${d.chat} on WhatsApp. They wrote: ${d.their}`)));
            }
            body.append(it);
        });
        box.append(card);
    }
    // Money
    const mo = v.money;
    if (mo) {
        const { card, body } = homeCard("Money this month", "₨");
        const g = h("div", "stats");
        const cut = (x) => x.replace(/\.00$/, "");
        g.className = "stats money";
        g.append(stat(`${mo.sales} sale${mo.sales === 1 ? "" : "s"}`, cut(mo.total)), stat("Received", cut(mo.paid), "ok"), stat("Owed to you", cut(mo.owed), mo.overdue_count ? "warn" : ""));
        body.append(g);
        if (mo.overdue.length) {
            body.append(h("div", "sub", `Overdue (${mo.overdue_count})`));
            mo.overdue.forEach((o) => {
                const r = h("div", "line");
                r.append(h("span", "", `${o.customer} · ${o.number}`), h("span", "warnText", `${o.owed.replace(/\.00$/, "")} · ${o.days} d late`));
                r.append(button("Chase", "ghost small", () => askPC(`Draft a polite payment reminder to ${o.customer} for invoice ${o.number} (${o.owed}, ${o.days} days late). Show it to me before sending.`)));
                body.append(r);
            });
        }
        if (mo.followups.length) {
            body.append(h("div", "sub", "Follow-ups due"));
            mo.followups.forEach((f) => {
                const r = h("div", "line");
                r.append(h("span", "", `${f.customer}${f.name ? " · " + f.name : ""}`), h("span", "hint", f.next || (f.late ? `${f.late} d late` : "today")));
                r.append(button("Do it", "ghost small", () => askPC(`Help me follow up with ${f.customer}${f.next ? ": " + f.next : ""}.`)));
                body.append(r);
            });
        }
        if (!mo.sales && !mo.overdue.length)
            body.append(h("p", "hint", "No sales recorded this month yet. Invoices Zuvo makes are added by themselves."));
        box.append(card);
    }
    // Unfinished
    const un = v.unfinished || [];
    if (un.length) {
        const { card, body } = homeCard("Left unfinished", "⏸");
        un.forEach((t) => {
            const it = h("div", "task");
            it.append(h("b", "", t.goal), h("span", "hint", `${t.when} · ${t.status} · ${t.done} step${t.done === 1 ? "" : "s"} done` + (t.note ? ` · ${t.note}` : "")));
            const row = h("div", "row");
            row.append(button("Drop", "ghost small", () => officeLoad("task_drop", { id: t.id })), button("Continue", "btn small", () => askPC(`Continue task ${t.id}: ${t.goal}`)));
            it.append(row);
            body.append(it);
        });
        box.append(card);
    }
    // Today (diary)
    {
        const chips = h("div", "chips");
        [["Today", "today"], ["Yesterday", "yesterday"], ["This week", "this week"], ["Last month", "last month"]].forEach(([label, when]) => {
            const c = button(label, "chip" + (O.diaryWhen === when ? " on" : ""), () => { O.diaryWhen = when; O.diaryText = "Loading…"; renderHome(); officeLoad("diary", { when }); });
            chips.append(c);
        });
        const { card, body } = homeCard("Diary", "📖");
        body.append(chips);
        const text = O.diaryWhen ? O.diaryText : (v.today?.empty ? "Nothing yet today." : (v.today?.text || ""));
        const pre = h("div", "diary");
        text.split("\n").filter(Boolean).forEach((ln) => pre.append(h("p", ln.startsWith("  - ") ? "dl bul" : "dl", ln.replace(/^ {2}- /, ""))));
        body.append(pre);
        const f = h("form", "row dsearch");
        const inp = h("input");
        inp.placeholder = "A day (2 Nov, Monday) or a word (K-Electric)";
        inp.maxLength = 80;
        f.append(inp, button("Find", "ghost small", () => f.requestSubmit()));
        f.addEventListener("submit", (e) => {
            e.preventDefault();
            const q = inp.value.trim();
            if (!q)
                return;
            const isDay = /\d|today|yesterday|week|month|ago|monday|tuesday|wednesday|thursday|friday|saturday|sunday|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec/i.test(q);
            O.diaryWhen = q;
            O.diaryText = "Loading…";
            renderHome();
            officeLoad("diary", isDay ? { when: q } : { search: q });
        });
        body.append(f);
        box.append(card);
    }
    // Autopilot
    const ap = v.autopilot;
    if (ap) {
        const { card, body } = homeCard("Autopilot", "🛫", h("span", "tag " + (ap.on ? "ok" : ""), ap.on ? "On" : "Off"));
        const sw = (label, key, hint) => {
            const l = h("label", "switch");
            const i = h("input");
            i.type = "checkbox";
            i.checked = !!ap[key];
            i.addEventListener("change", () => officeLoad("autopilot", { changes: { [key]: i.checked } }));
            const s = h("span", "", label);
            s.append(h("small", "", hint));
            l.append(i, s);
            return l;
        };
        body.append(sw("Autopilot", "on", `Watches ${ap.folders.join(", ") || "Downloads"} for bank statements and attendance files`), sw("Draft WhatsApp replies", "whatsapp", "You check and send them here"), sw("Record sure bank payments by itself", "auto_apply", "Only exact matches; the rest waits for you"));
        if (ap.log.length) {
            const d = h("details", "intelMore");
            d.append(h("summary", "", "Recent"));
            ap.log.slice().reverse().forEach((l) => d.append(h("p", "hint mono", l)));
            body.append(d);
        }
        box.append(card);
    }
    // Office runs
    const of = v.office;
    if (of && (of.bank || of.payroll)) {
        const { card, body } = homeCard("Office work", "🗂");
        if (of.bank) {
            const r = h("div", "line");
            r.append(h("span", "", `Bank · ${of.bank.file || "statement"}`), h("span", "hint", `${of.bank.matched} matched` + (of.bank.problems ? ` · ${of.bank.problems} to check` : "") + ` · ${of.bank.when}`));
            r.append(button("Open", "ghost small", () => askPC(`Show me bank reconciliation ${of.bank.id}: what's matched and what needs me.`)));
            body.append(r);
        }
        if (of.payroll) {
            const r = h("div", "line");
            r.append(h("span", "", `Payroll · ${of.payroll.month}`), h("span", "hint", `${of.payroll.people} people · net ${of.payroll.net} · ${of.payroll.closed ? "closed" : "draft"}`));
            r.append(button("Open", "ghost small", () => askPC(`Show me payroll ${of.payroll.id} and anything that needs checking.`)));
            body.append(r);
        }
        box.append(card);
    }
    if (O.loadedAt)
        box.append(h("p", "hint center", `Updated ${new Date(O.loadedAt).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`));
}
function renderAway() {
    const list = $("awayList");
    if (!list)
        return;
    const sw = $("optPcAlerts");
    if (sw)
        sw.checked = O.pcAlerts;
    list.replaceChildren();
    const a = O.away;
    const onTs = location.hostname.endsWith(".ts.net");
    $("awayLead").textContent = onTs
        ? "This phone is using your private Tailscale address, so it works on Wi-Fi, mobile data, in any city."
        : "Reach your PC from another city over Tailscale, a private network between your own devices (nothing is opened to the internet).";
    if (!a) {
        list.append(h("li", "empty", S.online ? "Checking…" : "Connect to your PC to check."));
        return;
    }
    a.items.forEach((i) => {
        const li = h("li", "check " + (i.ok ? "ok" : "bad"));
        li.append(h("span", "mark", i.ok ? "✓" : "!"));
        const t = h("div", "");
        t.append(h("b", "", i.label));
        if (!i.ok)
            t.append(h("span", "hint", i.fix));
        li.append(t);
        list.append(li);
    });
    const fix = $("awayFix");
    fix.hidden = a.ready || !a.items.some((i) => !i.ok && i.auto);
    fix.disabled = O.fixing;
    fix.textContent = "Fix it (asks you first)";
    const addr = $("awayAddr");
    addr.replaceChildren();
    if (a.address && !onTs) {
        addr.append(h("span", "", "Then open "), Object.assign(h("a", "", a.address), { href: a.address + "/" }), h("span", "", " on this phone with Tailscale on, and pair once more there (Settings > Phone on the PC, pick the Tailscale address)."));
    }
    else if (a.ready)
        addr.textContent = "All set.";
}
// ------------------------------------------------------------------ tabs
const TAB_ORDER = ["home", "chat", "tasks", "screen", "more"];
function setTab(tab) {
    const from = TAB_ORDER.indexOf(S.tab), to = Math.max(0, TAB_ORDER.indexOf(tab));
    const changed = S.tab !== tab;
    S.tab = tab;
    $("tabs").style.setProperty("--i", String(to)); // the sliding highlight under the active tab
    document.querySelectorAll(".tab").forEach((t) => {
        t.hidden = t.dataset.tab !== tab;
        if (!t.hidden && changed) {
            t.classList.remove("enter");
            t.style.setProperty("--dir", to >= from ? "1" : "-1");
            void t.offsetWidth; // restart the entrance animation
            t.classList.add("enter");
        }
    });
    if (changed)
        vibrate(6);
    document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
    if (tab === "screen")
        screenLoop();
    else
        clearTimeout(screenTimer);
    if (tab === "more")
        loadMemories();
    if (tab === "tasks")
        intelLoad();
    if (tab === "chat") {
        const f = $("feed");
        f.scrollTop = f.scrollHeight;
    }
    if (tab === "home") {
        renderHome();
        homeLoop();
    }
    else
        clearTimeout(homeTimer);
}
function setPane(pane) {
    document.querySelectorAll("#moreSeg button").forEach((b) => b.classList.toggle("on", b.dataset.pane === pane));
    document.querySelectorAll(".pane").forEach((p) => (p.hidden = p.id !== "pane-" + pane));
    if (pane === "memories")
        loadMemories();
    if (pane === "phone") {
        renderAway();
        officeLoad("away");
    }
}
function setMode(mode) {
    S.mode = mode;
    store.set("mode", mode);
    $("modeDo").classList.toggle("on", mode === "do");
    $("modeTalk").classList.toggle("on", mode === "talk");
    $("modeDo").setAttribute("aria-pressed", String(mode === "do"));
    $("modeTalk").setAttribute("aria-pressed", String(mode === "talk"));
    $("input").placeholder = mode === "talk" ? "Chat with Zuvo…" : "Ask Zuvo to do anything…";
    if (mode === "talk" && !S.speak) {
        S.speak = true;
        store.set("speak", "1");
        renderPhone();
    }
}
function autoGrow() {
    const t = $("input");
    t.style.height = "auto";
    t.style.height = Math.min(140, t.scrollHeight) + "px";
}
// ------------------------------------------------------------------ wiring
function wire() {
    $("awayFix").addEventListener("click", () => {
        // Through Zuvo, so the PC asks for your approval here first (the phone can't change PC settings on its own).
        askPC("Set up my PC so this phone can reach it from anywhere: phone_away with action fix.");
    });
    $("awayRecheck").addEventListener("click", () => { O.away = null; renderAway(); officeLoad("away"); });
    $("optPcAlerts").addEventListener("change", (e) => officeLoad("pc_alerts", { on: e.target.checked }));
    $("pairForm").addEventListener("submit", pair);
    $("composer").addEventListener("submit", (e) => {
        e.preventDefault();
        const t = $("input");
        submitText(t.value);
        t.value = "";
        autoGrow();
    });
    const input = $("input");
    input.addEventListener("input", autoGrow);
    input.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !e.shiftKey && !("ontouchstart" in window)) {
            e.preventDefault();
            $("composer").requestSubmit();
        }
    });
    $("attachBtn").addEventListener("click", () => $("fileInput").click());
    $("fileInput").addEventListener("change", (e) => {
        const inp = e.target;
        addPictures(inp.files).finally(() => (inp.value = ""));
    });
    $("stopBtn").addEventListener("click", () => { send({ type: "stop" }); stopSpeaking(); setLive(""); vibrate(20); });
    // Mic: tap to talk (it stops by itself when you pause), or press and hold and let go when done.
    const mic = $("micBtn");
    let downAt = 0;
    mic.addEventListener("pointerdown", (e) => {
        e.preventDefault();
        downAt = Date.now();
        if (recording) {
            stopRecording(true);
            downAt = 0;
            return;
        }
        holdMode = false;
        startRecording();
    });
    mic.addEventListener("pointerup", () => {
        if (!downAt)
            return;
        if (recording && Date.now() - downAt > 450)
            stopRecording(true); // it was a hold
        downAt = 0;
    });
    mic.addEventListener("pointerleave", () => { if (recording && downAt && Date.now() - downAt > 450)
        stopRecording(true); downAt = 0; });
    mic.addEventListener("contextmenu", (e) => e.preventDefault());
    const holdTimer = () => { if (recording && downAt && Date.now() - downAt > 450)
        holdMode = true; };
    setInterval(holdTimer, 150);
    $("modeDo").addEventListener("click", () => setMode("do"));
    $("modeTalk").addEventListener("click", () => setMode("talk"));
    $("speakBtn").addEventListener("click", () => {
        S.speak = !S.speak;
        store.set("speak", S.speak ? "1" : "0");
        if (!S.speak)
            stopSpeaking();
        unlockAudio();
        renderPhone();
    });
    document.querySelectorAll("#tabs button").forEach((b) => b.addEventListener("click", () => setTab(b.dataset.tab || "chat")));
    document.querySelectorAll("#moreSeg button").forEach((b) => b.addEventListener("click", () => setPane(b.dataset.pane || "memories")));
    // Data entry: build a clear instruction from the card and send it (with any attached files) as a chat message.
    const deFiles = () => {
        const n = S.pendingFiles.length + S.pending.length;
        $("deFiles").textContent = n ? `${n} attached` : "";
    };
    $("deAttach").addEventListener("click", () => $("fileInput").click());
    $("fileInput").addEventListener("change", () => window.setTimeout(deFiles, 400));
    const deSend = (checkOnly) => {
        const src = $("deSource").value.trim();
        const target = $("deTarget").value.trim();
        const req = $("deRequired").value.trim();
        const hasFiles = S.pendingFiles.length + S.pending.length > 0;
        if (!src && !hasFiles)
            return toast("Paste the rows or attach a file first.");
        if (!checkOnly && !target)
            return toast("Say where the records should go.");
        const parts = [
            checkOnly
                ? "Data entry check: go through these records and list every problem (missing values, bad emails, phones, dates, amounts, duplicates). Don't enter anything."
                : `Data entry job: enter these records into ${target}. Check them first and tell me the problems, enter every record that is fine, read them back, and finish with how many went in and which were skipped and why.`,
            req ? `Required fields: ${req}.` : "",
            !checkOnly && /form|chrome|edge|browser|app|portal|website|site/i.test(target)
                ? ($("deSubmit").checked ? "Submit each form after filling it." : "Fill each form but ask me before submitting.")
                : "",
            hasFiles ? "The records are in the attached file(s)." : "",
            src ? `Records:\n${src}` : "",
        ];
        submitText(parts.filter(Boolean).join("\n"));
        $("deSource").value = "";
        deFiles();
        setTab("chat");
    };
    $("deBtn").addEventListener("click", () => deSend(false));
    $("deCheckBtn").addEventListener("click", () => deSend(true));
    $("intelReload").addEventListener("click", () => send({ type: "intel", op: "list" }));
    $("intelLevel").addEventListener("change", () => send({ type: "intel", op: "alerts", changes: { min_priority: Number($("intelLevel").value) } }));
    $("intelSnooze").addEventListener("click", () => send({ type: "intel", op: "snooze", source: "*", minutes: S.intel && (S.intel.alerts.snoozed || {})["*"] ? 0 : 60 }));
    $("intelRuleBtn").addEventListener("click", () => {
        const src = $("intelRuleSource");
        if (!src.value.trim())
            return toast("Type a source first, e.g. slack:*");
        send({ type: "intel", op: "rule_add", rule: { source: src.value.trim(), action: $("intelRuleAction").value } });
        src.value = "";
    });
    $("teamBtn").addEventListener("click", () => {
        const g = $("teamGoal");
        if (!g.value.trim())
            return toast("Describe the task first.");
        if (send({ type: "team", goal: g.value.trim() })) {
            S.askedAt = Date.now();
            g.value = "";
            toast("Team started. Zuvo is splitting up the work.");
        }
    });
    document.querySelectorAll("#fpsSeg button").forEach((b) => {
        b.classList.toggle("on", Number(b.dataset.fps) === screenFps);
        b.addEventListener("click", () => {
            screenFps = Number(b.dataset.fps);
            store.set("fps", String(screenFps));
            document.querySelectorAll("#fpsSeg button").forEach((x) => x.classList.toggle("on", x === b));
            screenLoop();
        });
    });
    document.querySelectorAll("#qualSeg button").forEach((b) => {
        b.classList.toggle("on", b.dataset.q === screenQ);
        b.addEventListener("click", () => {
            screenQ = b.dataset.q || "std";
            store.set("quality", screenQ);
            document.querySelectorAll("#qualSeg button").forEach((x) => x.classList.toggle("on", x === b));
            grabScreen();
        });
    });
    $("monitorSel").addEventListener("change", (e) => { screenMonitor = Number(e.target.value) || 1; grabScreen(); });
    $("screenWrap").addEventListener("dblclick", () => { if (S.controlTap)
        return; $("screenWrap").classList.toggle("zoom"); grabScreen(); });
    let lastTap = 0;
    $("screenWrap").addEventListener("touchend", () => {
        if (S.controlTap)
            return;
        if (Date.now() - lastTap < 300) {
            $("screenWrap").classList.toggle("zoom");
            grabScreen();
        }
        lastTap = Date.now();
    });
    $("screenImg").addEventListener("click", tapScreen);
    $("ctlTap").addEventListener("change", (e) => setControlTap(e.target.checked));
    $("ctlTypeForm").addEventListener("submit", (e) => {
        e.preventDefault();
        const t = $("ctlTypeInput");
        if (!t.value)
            return;
        control("type", { text: t.value });
        t.value = "";
        window.setTimeout(grabScreen, 400);
    });
    $("ctlLockPc").addEventListener("click", () => { if (confirm("Lock your PC now?"))
        control("lock_pc"); });
    $("ctlStopAll").addEventListener("click", () => control("stop_all"));
    $("ctlLockJarvis").addEventListener("click", () => {
        if (!confirm("Lock Zuvo? It won't change anything until you unlock it at the PC."))
            return;
        send({ type: "action", name: "lock_jarvis", args: {} });
    });
    $("urgentAck").addEventListener("click", ackUrgent);
    $("urgentScreen").addEventListener("click", () => { setTab("screen"); });
    $("fullBtn").addEventListener("click", () => {
        const wrap = $("screenWrap");
        if (document.fullscreenElement)
            document.exitFullscreen().catch(() => undefined);
        else if (wrap.requestFullscreen)
            wrap.requestFullscreen().then(() => screen.orientation?.lock?.("landscape").catch(() => undefined)).catch(() => undefined);
        else
            wrap.webkitRequestFullscreen?.();
    });
    $("agentShots").addEventListener("change", (e) => send({ type: "prefs", screenshots: e.target.checked }));
    $("askScreen").addEventListener("submit", (e) => {
        e.preventDefault();
        const q = $("askScreenInput");
        if (!q.value.trim())
            return;
        submitText("Look at my screen. " + q.value.trim());
        q.value = "";
        setTab("chat");
    });
    $("memSearch").addEventListener("input", () => { clearTimeout(memSearchTimer); memSearchTimer = window.setTimeout(loadMemories, 300); });
    $("memAdd").addEventListener("submit", (e) => {
        e.preventDefault();
        const t = $("memText");
        if (!t.value.trim())
            return;
        send({ type: "action", name: "memory_add", args: { text: t.value.trim(), kind: $("memKind").value } });
        t.value = "";
        toast("Remembered.");
    });
    $("pushBtn").addEventListener("click", () => (S.pushOn ? unsubscribePush() : subscribePush()));
    $("pushTestBtn").addEventListener("click", () => apiJson("/api/push/test", {}).then((r) => toast(r.ok ? "Sent. Lock your phone to see it." : "Couldn't send.", !r.ok)).catch((e) => toast(e.message, true)));
    $("optSpeak").addEventListener("change", (e) => { S.speak = e.target.checked; store.set("speak", S.speak ? "1" : "0"); unlockAudio(); renderPhone(); });
    $("optAutoSend").addEventListener("change", (e) => { S.autoSend = e.target.checked; store.set("autosend", S.autoSend ? "1" : "0"); });
    $("devName").addEventListener("change", (e) => {
        const v = e.target.value.trim();
        if (v)
            apiJson("/api/rename", { name: v }).then((r) => { S.device = r.device; toast("Renamed."); }).catch((err) => toast(err.message, true));
    });
    $("freshBtn").addEventListener("click", () => { send({ type: "new_session" }); S.feed = []; renderFeed(); });
    $("unpairBtn").addEventListener("click", async () => {
        if (!confirm("Unpair this phone? You'll need a new code from the PC to use it again."))
            return;
        try {
            await apiJson("/api/unpair", {});
        }
        catch { /* already gone */ }
        try {
            const reg = await navigator.serviceWorker?.ready;
            (await reg?.pushManager.getSubscription())?.unsubscribe();
        }
        catch { /* none */ }
        forgetPairing("Unpaired. To pair again, open Settings > Phone on the PC.");
    });
    $("installBtn").addEventListener("click", async () => {
        if (!installEvent)
            return;
        await installEvent.prompt();
        installEvent = null;
        renderPhone();
    });
    window.addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); installEvent = e; renderPhone(); });
    document.addEventListener("visibilitychange", () => {
        const visible = document.visibilityState === "visible";
        if (ws && ws.readyState === WebSocket.OPEN)
            send({ type: "visibility", visible });
        if (visible) {
            if (!ws && S.token) {
                retry = 0;
                connect();
            }
            else if (ws && ws.readyState === WebSocket.OPEN)
                send({ type: "snapshot" });
            if (S.tab === "screen")
                screenLoop();
        }
        else {
            clearTimeout(screenTimer);
            if (recording)
                stopRecording(false);
        }
    });
    window.addEventListener("online", () => { if (!ws && S.token) {
        retry = 0;
        connect();
    } });
    navigator.serviceWorker?.addEventListener("message", (e) => {
        const d = e.data || {};
        if (d.type === "open" && d.message?.kind === "confirm")
            setTab("chat");
        if (d.type === "open" && ["question", "done", "alert"].includes(d.message?.kind))
            setTab("chat");
        if (d.type === "open" && d.reply) {
            setTab("chat");
            $("input")?.focus();
        }
        if (d.type === "open" && d.message?.kind === "urgent")
            renderUrgent();
    });
}
function readLaunchParams() {
    const q = new URLSearchParams(location.search);
    const shared = [q.get("share_title"), q.get("share_text"), q.get("share_url")].filter(Boolean).join("\n");
    if (shared) {
        const t = $("input");
        t.value = shared;
        autoGrow();
    }
    const tab = q.get("tab");
    if (tab && ["chat", "tasks", "screen", "more"].includes(tab))
        setTab(tab);
    if (q.get("reply"))
        setTimeout(() => $("input")?.focus(), 300);
    if (q.get("talk")) {
        setMode("talk");
        setTab("chat");
    }
    if (q.toString())
        history.replaceState(null, "", location.pathname + location.hash);
}
function startApp() {
    $("pairView").hidden = true;
    $("mainView").hidden = false;
    renderQuick();
    renderFeed();
    renderTasks();
    renderPhone();
    setMode(S.mode);
    setTab(S.tab);
    readLaunchParams();
    connect();
}
function boot() {
    wire();
    if ("serviceWorker" in navigator && window.isSecureContext)
        navigator.serviceWorker.register("sw.js", { scope: "/" }).catch(() => undefined);
    const hasCode = new URLSearchParams(location.hash.slice(1)).get("pair");
    if (S.token && !hasCode) {
        kvSet("token", S.token);
        startApp();
    }
    else {
        showPair();
    }
}
if (document.readyState === "loading")
    document.addEventListener("DOMContentLoaded", boot);
else
    boot();
