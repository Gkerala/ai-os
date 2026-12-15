// 시스템 상태 화면·개요 카드 공용. /api/system 을 3초마다 읽어 막대와 표를 갱신한다(읽기 전용).
(function () {
  const KEYS = [["cpu", "CPU", "▣"], ["mem", "메모리", "▤"], ["disk", "디스크", "◫"], ["net", "네트워크", "⇅"], ["gpu", "GPU", "◈"]];
  const PERIOD = 3000;

  function level(v) { return v >= 90 ? "var(--red)" : v >= 70 ? "var(--yellow)" : "var(--accent)"; }
  function esc(s) { return String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]); }
  function fmt(v, d) { return v == null ? "–" : Number(v).toFixed(d == null ? 1 : d); }

  // 5줄 막대: 처음 한 번 틀을 만들고, 이후에는 값만 바꾼다
  function bars(box, total, short) {
    if (!box.dataset.ready) {
      box.innerHTML = KEYS.map(([k, name, ic]) =>
        `<div class="row sys" data-k="${k}"><span>${ic}</span><span>${name}</span>` +
        `<span class="bar" role="meter" aria-label="${name}" aria-valuemin="0" aria-valuemax="100"><i></i></span><span class="num">–</span>` +
        (box.id === "sys-bars" ? `<span class="sx xw"></span>` : "") + `</div>`).join("");
      box.dataset.ready = "1";
    }
    for (const [k] of KEYS) {
      const row = box.querySelector(`[data-k="${k}"]`), v = total ? total[k] : null;
      const sx = row.querySelector(".sx");
      if (sx) sx.textContent = (short && short[k]) || "";
      const i = row.querySelector(".bar i"), num = row.querySelector(".num"), meter = row.querySelector(".bar");
      if (v == null) { i.style.width = "0"; num.textContent = "–"; meter.removeAttribute("aria-valuenow"); continue; }
      i.style.width = Math.min(100, v) + "%";
      i.style.background = level(v);
      num.textContent = Math.round(v) + "%";
      num.style.color = v >= 90 ? "var(--red)" : "";
      meter.setAttribute("aria-valuenow", v);
    }
  }

  function poll(url, onData, onErr) {
    let timer = null;
    async function tick() {
      timer = null;
      if (document.hidden) return;  // 탭을 안 보면 쉰다 → 서버 측정도 60초 뒤 멈춤
      try {
        const r = await fetch(url, { cache: "no-store" });
        const d = await r.json();
        if (d.available === false) onErr(d.error || "측정할 수 없어요"); else onData(d);
      } catch (e) { onErr("연결 끊김"); }
      if (!document.hidden) timer = setTimeout(tick, PERIOD);
    }
    document.addEventListener("visibilitychange", () => { if (!document.hidden && !timer) tick(); });
    tick();
  }

  // ---------- 개요 카드 ----------
  const card = document.getElementById("sys-bars");
  if (card) {
    const at = document.getElementById("sys-at");
    poll("/api/system?summary=1", d => { bars(card, d.total, d.short); at.textContent = d.at; },
         msg => { bars(card, null); at.textContent = msg; });
  }

  // ---------- 시스템 화면 ----------
  const page = document.getElementById("sys-page");
  if (!page) return;
  const store = (k, v) => { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) { return null; } };
  let sortKey = store("aios.sysSort") || "cpu", sortDir = store("aios.sysDir") === "asc" ? 1 : -1;
  let group = store("aios.sysGroup") !== "0", filter = "", last = null;

  const groupBtn = document.getElementById("sys-group"), q = document.getElementById("sys-q");
  function syncGroupBtn() { groupBtn.setAttribute("aria-pressed", group); groupBtn.textContent = group ? "이름별로 묶음" : "프로세스별"; }
  syncGroupBtn();
  groupBtn.addEventListener("click", () => { group = !group; store("aios.sysGroup", group ? "1" : "0"); syncGroupBtn(); table(); });
  q.addEventListener("input", () => { filter = q.value.trim().toLowerCase(); table(); });
  page.querySelectorAll("th[data-k]").forEach(th => th.addEventListener("click", () => {
    const k = th.dataset.k;
    if (k === sortKey) sortDir = -sortDir; else { sortKey = k; sortDir = k === "name" ? 1 : -1; }
    store("aios.sysSort", sortKey); store("aios.sysDir", sortDir === 1 ? "asc" : "desc"); table();
  }));

  function rows() {
    let list = last ? last.procs : [];
    if (group) {
      const m = new Map();
      for (const p of list) {
        const key = (p.aios || "") + "\u0000" + p.name;  // ai-os 프로세스는 같은 이름의 다른 프로세스와 섞지 않는다
        const g = m.get(key) || { name: p.name, aios: p.aios, pid: 0, n: 0, cpu: 0, mem_mb: 0, mem: 0, gpu: 0, io_mbs: 0 };
        g.n++; g.cpu += p.cpu; g.mem_mb += p.mem_mb; g.mem += p.mem; g.gpu += p.gpu; g.io_mbs += p.io_mbs;
        m.set(key, g);
      }
      list = [...m.values()].map(g => ({ ...g, gpu: Math.min(100, g.gpu), cpu: Math.min(100, g.cpu) }));
    }
    if (filter) list = list.filter(p => p.name.toLowerCase().includes(filter) || String(p.pid) === filter || (p.aios && "ai-os".includes(filter)));
    const key = group && sortKey === "pid" ? "n" : sortKey;  // 묶으면 PID 열이 개수
    return list.sort((a, b) => {
      const x = a[key], y = b[key];
      return (typeof x === "string" ? x.localeCompare(y) : (x - y)) * sortDir || a.name.localeCompare(b.name);
    });
  }

  function cell(v, d, hot) {
    const s = fmt(v, d);
    return `<td${hot && v >= hot ? ' style="color:var(--yellow)"' : ""}${v === 0 ? ' class="zero"' : ""}>${s}</td>`;
  }

  function table() {
    page.querySelectorAll("th[data-k]").forEach(th => {
      const on = th.dataset.k === sortKey;
      th.setAttribute("aria-sort", on ? (sortDir === 1 ? "ascending" : "descending") : "none");
      th.querySelector(".arr").textContent = on ? (sortDir === 1 ? "▲" : "▼") : "";
    });
    page.querySelector("th[data-k=pid] .lbl").textContent = group ? "개수" : "PID";
    const list = rows();
    document.getElementById("sys-count").textContent = `${list.length}개`;
    document.getElementById("sys-tbody").innerHTML = list.slice(0, 300).map(p =>
      `<tr${p.aios ? ' class="mine"' : ""}><td title="${esc(p.name)}">${p.aios ? `<span class="who">${p.aios === "brief" ? "브리핑" : "ai-os"}</span>` : ""}${esc(p.name)}</td><td class="pid">${group ? p.n : p.pid}</td>` +
      cell(p.cpu, 1, 25) + `<td class="mb">${fmt(p.mem_mb, 0)}</td>` + cell(p.mem, 1, 10) + cell(p.gpu, 1, 25) + cell(p.io_mbs, 2, 20) +
      `</tr>`).join("") || `<tr><td colspan="7" class="meta">없음</td></tr>`;
  }

  function detail(d) {
    const x = d.detail, g = x.gpu, n = x.net;
    const items = [
      ["CPU", `${fmt(d.total.cpu)}% · 논리 코어 ${x.ncpu}개`],
      ["메모리", `${fmt(x.mem_used_gb)} / ${fmt(x.mem_total_gb)} GB`],
      ["디스크", `활성 시간 ${fmt(d.total.disk)}%`],
      ["네트워크", n.nic ? `↑ ${fmt(n.up_mbps, 2)} · ↓ ${fmt(n.down_mbps, 2)} Mbps (${esc(n.nic)})` : "실제 어댑터 없음"],
      ["GPU", g ? `${g.name ? esc(g.name) + " · " : ""}${g.mem_total_mb ? `메모리 ${fmt(g.mem_used_mb / 1024)} / ${fmt(g.mem_total_mb / 1024)} GB` : ""}${g.temp != null ? ` · ${fmt(g.temp, 0)}℃` : ""}` : "읽을 수 없음"],
    ];
    document.getElementById("sys-detail").innerHTML = items.map(([k, v]) => `<div><small>${k}</small><span>${v}</span></div>`).join("");
    document.getElementById("sys-drives").innerHTML = x.drives.map(v =>
      `<div class="row sys"><span>◫</span><span>${esc(v.name)}</span><span class="bar"><i style="width:${v.pct}%;background:${level(v.pct)}"></i></span>` +
      `<span class="num">${Math.round(v.pct)}%</span></div><div class="meta drive-gb">${v.used_gb} / ${v.total_gb} GB</div>`).join("") || '<div class="meta">없음</div>';
  }

  // ai-os 몫: 막대 하나에 전체(옅게)와 ai-os(진하게)를 겹친다
  function mine(d) {
    const a = d.aios || {}, me = a.all, box = document.getElementById("sys-mine");
    if (!me) { box.innerHTML = '<div class="meta">ai-os 프로세스를 읽지 못했어요</div>'; return; }
    const x = d.detail, t = d.total;
    const rows = [
      ["▣", "CPU", me.cpu, t.cpu, `<b>${fmt(me.cpu)}%</b> <span>/ 전체 ${fmt(t.cpu)}%</span>`],
      ["▤", "메모리", me.mem, t.mem, `<b>${fmt(me.mem_mb, 0)} MB</b> <span>(${fmt(me.mem)}%) / 전체 ${fmt(t.mem)}%</span>`],
      ["◈", "GPU", me.gpu, t.gpu, t.gpu == null ? "<span>읽을 수 없음</span>" : `<b>${fmt(me.gpu)}%</b> <span>/ 전체 ${fmt(t.gpu)}%</span>`],
      ["◫", "I/O", null, null, `<b>${fmt(me.io_mbs, 2)} MB/s</b>`],
    ];
    box.innerHTML = rows.map(([ic, name, v, all, txt]) =>
      `<div class="row sys"><span>${ic}</span><span>${name}</span>` +
      (all == null ? `<span></span>` :
        `<span class="bar" role="meter" aria-label="${name} ai-os 몫" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${v}">` +
        `<i class="all" style="width:${Math.min(100, all)}%"></i><i class="me" style="width:${Math.min(100, v)}%"></i></span>`) +
      `<span class="num">${txt}</span></div>`).join("");
    const b = a.brief;
    document.getElementById("sys-mine-note").textContent =
      `프로세스 ${me.n}개` + (b ? ` · 브리핑 작업 실행 중 (CPU ${fmt(b.cpu)}%, ${fmt(b.mem_mb, 0)} MB 포함)` : " · 브리핑 작업은 지금 안 돌아요");
  }

  const at = document.getElementById("sys-at"), box = document.getElementById("sys-bars-page");
  poll("/api/system", d => { last = d; bars(box, d.total); detail(d); mine(d); table(); at.textContent = `${d.at} 기준 · 3초마다 갱신`; },
       msg => { at.textContent = msg; });
})();
