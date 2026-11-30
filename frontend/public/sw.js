/* eslint-disable no-restricted-globals */
// 短线台 PWA Service Worker — Web Push (VAPID) 离线推送接收与点击直达

self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("push", (event) => {
  if (!event.data) return;

  let payload = {};
  try {
    payload = event.data.json();
  } catch {
    payload = { title: "短线台告警", body: event.data.text(), level: "P2" };
  }

  const level = payload.level || "P2";
  const title = payload.title || "短线台实时信号";
  const body = payload.body || "";
  const tag = payload.tag || `zhunban-${level}`;
  const targetUrl = payload.target_url || "/";
  const requireInteraction =
    typeof payload.requireInteraction === "boolean"
      ? payload.requireInteraction
      : level === "P0" || level === "P1" || level === "P2";

  const vibrate =
    level === "P0"
      ? [300, 100, 300, 100, 400]
      : level === "P1" || level === "P2"
        ? [200, 80, 200]
        : [120];

  event.waitUntil(
    self.registration.showNotification(title, {
      body,
      icon: "/icons/icon.svg",
      badge: "/icons/icon.svg",
      tag,
      renotify: true,
      requireInteraction,
      vibrate,
      data: { target_url: targetUrl, level },
    })
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const targetUrl = (event.notification.data && event.notification.data.target_url) || "/";

  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clientList) => {
      for (const client of clientList) {
        if ("focus" in client) {
          client.navigate(targetUrl);
          return client.focus();
        }
      }
      if (self.clients.openWindow) {
        return self.clients.openWindow(targetUrl);
      }
      return undefined;
    })
  );
});
