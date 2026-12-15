// ai-os 서비스 워커: 앱 설치용. 화면은 늘 서버에서 새로 받고(캐시 안 함 — 메일 데이터가 폰에 남지 않게),
// 서버에 못 닿으면 안내 문구만 보여 준다.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", e => {
  if (e.request.mode !== "navigate") return;
  e.respondWith(fetch(e.request).catch(() => new Response(
    '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' +
    '<body style="background:#121315;color:#eceae5;font:15px system-ui;padding:40px 24px;line-height:1.6">' +
    '<h2>PC에 연결할 수 없어요</h2><p>PC가 켜져 있는지, 폰의 Tailscale이 연결돼 있는지 확인해 주세요.</p>' +
    '<button onclick="location.reload()" style="padding:8px 16px;border:0;border-radius:8px;background:#e9b451">다시 시도</button></body>',
    {status: 503, headers: {"Content-Type": "text/html; charset=utf-8"}})));
});
