/* Zuvo phone app service worker: offline shell, push notifications, and approve/deny straight from a
   notification (Android shows the buttons; on iPhone a tap opens the app at the approval). */
const SHELL = "jarvis-shell-v6";
const FILES = ["/", "/app.js", "/app.css", "/manifest.webmanifest", "/icon-192.png", "/icon-512.png", "/favicon.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.addAll(FILES)).catch(() => undefined).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== SHELL).map((k) => caches.delete(k)))).then(() => self.clients.claim())
  );
});

// Network first, so an updated PC serves an updated app; the cached shell only when the PC can't be reached.
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== self.location.origin || url.pathname.startsWith("/api/") || url.pathname === "/ws") return;
  e.respondWith(
    fetch(e.request)
      .then((res) => {
        if (res.ok && FILES.includes(url.pathname)) {
          const copy = res.clone();
          caches.open(SHELL).then((c) => c.put(url.pathname, copy));
        }
        return res;
      })
      .catch(() => caches.match(url.pathname === "/" || url.search ? "/" : url.pathname).then((r) => r || caches.match("/")))
  );
});

// --- the phone's key, shared with the page through IndexedDB (a worker can't read localStorage)
function kv(mode, fn) {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open("jarvis", 1);
    open.onupgradeneeded = () => open.result.createObjectStore("kv");
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const tx = open.result.transaction("kv", mode);
      const req = fn(tx.objectStore("kv"));
      tx.oncomplete = () => resolve(req && req.result);
      tx.onerror = () => reject(tx.error);
    };
  });
}
const getToken = () => kv("readonly", (s) => s.get("token")).catch(() => "");

self.addEventListener("push", (e) => {
  let m = {};
  try { m = e.data ? e.data.json() : {}; } catch { m = { title: "Zuvo", body: e.data ? e.data.text() : "" }; }
  const isConfirm = m.kind === "confirm";
  const isUrgent = m.kind === "urgent";
  const loud = isConfirm || isUrgent || m.kind === "question" || m.kind === "alert";
  const options = {
    body: m.body || "",
    tag: m.tag || undefined,
    renotify: loud,
    requireInteraction: isConfirm || isUrgent || m.kind === "question",
    icon: "/icon-192.png",
    badge: "/favicon.png",
    vibrate: isUrgent ? [500, 200, 500, 200, 500, 200, 800] : isConfirm ? [120, 60, 120, 60, 240] : loud ? [120, 60, 120] : [80],
    data: m,
    actions: isConfirm
      ? [{ action: "approve", title: "Approve" }, { action: "deny", title: "Deny" }]
      : isUrgent ? [{ action: "ack", title: "I'm on it" }, { action: "reply", title: "Reply" }]
      : m.kind === "question" || m.kind === "alert" ? [{ action: "reply", title: "Reply" }] : [],
  };
  e.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((wins) => {
      // The app is open and on screen: it shows the approval itself, no need for a system notification too.
      if (wins.some((w) => w.visibilityState === "visible") && m.kind !== "test") {
        wins.forEach((w) => w.postMessage({ type: "push", message: m }));
        return undefined;
      }
      return self.registration.showNotification(m.title || "Zuvo", options);
    })
  );
});

self.addEventListener("notificationclick", (e) => {
  const m = (e.notification && e.notification.data) || {};
  e.notification.close();
  if (m.kind === "confirm" && (e.action === "approve" || e.action === "deny")) {
    const approved = e.action === "approve";
    e.waitUntil(
      getToken().then((token) =>
        fetch("/api/confirm", {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
          body: JSON.stringify({ id: m.confirm, approved }),
        })
          .then((r) => r.json())
          .then((res) =>
            self.registration.showNotification("Zuvo", {
              body: res && res.ok ? (approved ? "Approved." : "Denied.") : "That approval had already closed.",
              tag: "confirm-result", icon: "/icon-192.png", badge: "/favicon.png",
            })
          )
          .catch(() => self.registration.showNotification("Zuvo", { body: "Couldn't reach your PC.", tag: "confirm-result" }))
      )
    );
    return;
  }
  if (m.kind === "urgent" && e.action === "ack") {
    e.waitUntil(
      getToken().then((token) =>
        fetch("/api/urgent/ack", {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
          body: JSON.stringify({ id: m.urgent }),
        }).catch(() => self.registration.showNotification("Zuvo", { body: "Couldn't reach your PC.", tag: "urgent-result" }))
      )
    );
    return;
  }
  // "Reply" (and a tap on a question, alert or finished task) opens the chat with the box ready to type in.
  const chat = e.action === "reply" || ["confirm", "question", "done", "alert"].includes(m.kind);
  const target = chat ? "/?tab=chat" + (e.action === "reply" ? "&reply=1" : "") : m.kind === "reminder" ? "/?tab=tasks" : "/";
  e.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((wins) => {
      const win = wins[0];
      if (win) { win.postMessage({ type: "open", message: m, reply: e.action === "reply" }); return win.focus(); }
      return self.clients.openWindow(target);
    })
  );
});

// The browser rotated the subscription: hand the new one to the PC.
self.addEventListener("pushsubscriptionchange", (e) => {
  e.waitUntil(
    Promise.all([getToken(), kv("readonly", (s) => s.get("vapid")).catch(() => "")]).then(([token, key]) => {
      if (!token || !key) return undefined;
      const pad = "=".repeat((4 - (key.length % 4)) % 4);
      const raw = Uint8Array.from(atob((key + pad).replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
      return self.registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: raw }).then((sub) =>
        fetch("/api/push/subscribe", {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
          body: JSON.stringify({ subscription: sub.toJSON() }),
        })
      );
    })
  );
});
