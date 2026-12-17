const SHELL = "/static/app.html";
const CACHE = "omni-public-shell-v1";
const entryPages = new Set(["/", SHELL, "/static/index.html", "/static/chat.html"]);

let refreshing;
function refreshShell() {
    // All entry URLs serve the same public HTML. Coalesce concurrent checks.
    if (!refreshing) refreshing = downloadShell().finally(() => { refreshing = null; });
    return refreshing.then(response => response.clone());
}

async function downloadShell() {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    try {
        const response = await fetch(SHELL, {
            cache: "no-store", credentials: "omit", redirect: "error", signal: controller.signal
        });
        if (response.status !== 200 || !response.headers.get("Content-Type")?.includes("text/html")) {
            throw new Error("Shell unavailable");
        }
        const html = await response.clone().text();
        if (!html.includes('<meta name="omni-app-shell" content="1">') || !html.trimEnd().endsWith("</html>")) {
            throw new Error("Incomplete app shell");
        }
        try {
            const cache = await caches.open(CACHE);
            await cache.put(SHELL, response.clone());
        } catch (_) {}
        return response;
    } finally {
        clearTimeout(timeout);
    }
}

self.addEventListener("install", event => {
    event.waitUntil((async () => {
        try {
            await refreshShell();
        } catch (error) {
            if (!await caches.match(SHELL, {cacheName: CACHE})) throw error;
        }
        await self.skipWaiting();
    })());
});

self.addEventListener("activate", event => {
    event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", event => {
    const {request} = event;
    const url = new URL(request.url);
    if (request.method !== "GET" || request.mode !== "navigate" ||
        url.origin !== self.location.origin || !entryPages.has(url.pathname)) return;

    const network = refreshShell();
    // A slow successful response can still refresh the shell for the next launch.
    event.waitUntil(network.catch(() => {}));
    event.respondWith((async () => {
        const saved = await caches.match(SHELL, {cacheName: CACHE}).catch(() => null);
        if (saved) {
            // Give an online launch a short chance to pick up a new release.
            let timer;
            try {
                return await Promise.race([
                    network,
                    new Promise(resolve => { timer = setTimeout(() => resolve(saved), 1200); })
                ]);
            } catch (_) {
                return saved;
            } finally {
                clearTimeout(timer);
            }
        }
        try {
            return await network;
        } catch (_) {
            return new Response('<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Omni</title><body style="background:#0f1916;color:#e4efe9;font:18px system-ui;padding:2rem"><p>Не удалось загрузить Omni. Проверьте соединение.</p><a href="/static/app.html" style="color:#74e1ac">Повторить</a></body></html>',
                {status: 503, headers: {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}});
        }
    })());
});

// Called on resume and after a slow launch. A failed check never replaces the cache.
self.addEventListener("message", event => {
    if (event.data?.type !== "omni-check-release" || !event.source?.url ||
        new URL(event.source.url).origin !== self.location.origin) return;
    event.waitUntil((async () => {
        try {
            const response = await refreshShell();
            const cached = await caches.match(SHELL, {cacheName: CACHE});
            if (!cached) return;
            const html = await response.text();
            if (html !== await cached.text()) return;
            const release = html.match(/<meta name="omni-release" content="([a-z0-9._-]+)">/i)?.[1];
            if (release) event.source.postMessage({type: "omni-release", release});
        } catch (_) {}
    })());
});
