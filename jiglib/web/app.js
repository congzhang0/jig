"use strict";
const DOMAIN = "__DOMAIN__", ADMIN = "__ADMIN__", NS = "http://www.w3.org/2000/svg", $ = id => document.getElementById(id), keys = {};
const C = {build: "#73aaff", review: "#c5abfc", pass: "#42c7a0", lost: "#ff8080", fault: "#fbb315", met: "#42c7a0", goal: "#a4bbff", cancel: "#92a2b9", other: "#92a2b9"};
const TYPES = {auto: "Auto", code: "Code", writing: "Text", research: "Research", data: "Data", design: "Design", "3d": "3D", video: "Video", mixed: "Mixed"};
const EXAMPLES = {
    auto: "Describe the result you want, who will use it and what matters most. jig will select a workflow from the goal and your files.",
    code: "Add CSV export to the existing reports page. Preserve filters and test empty and large reports.",
    writing: "Write a 1,200-word field guide for new gardeners. Use plain English and include a seasonal checklist.",
    research: "Compare three options for our team. Deliver a decision memo with primary sources, trade-offs and uncertainties.",
    data: "Reconcile the two uploaded CSVs by order ID. Return an exceptions table and explain discrepancies by month.",
    design: "Design a responsive checkout flow. Include mobile and desktop layouts, empty states and validation errors.",
    "3d": "Model a 120 mm desk lamp. Deliver a textured GLB, re-import it to verify its height and inspect the shade and base from three angles.",
    video: "Create a 15-second MP4 ad for a new coffee blend. Use three original shots, morning light and ambient sound. Deliver a 16:9 film at 1280 × 720.",
    mixed: "Turn the supplied data into an interactive chart and a one-page executive summary. Verify their figures agree."
};
let ME = null, S = null, skew = 0, route = {page: "home"}, timer = null, tab = "steps", filter = "all", generation = 0;
let CFG = null, DIAG = null, clearApi = false, clearWh = false;
const now = () => Date.now() / 1000 + skew;
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
const sv = (tag, attrs, parent) => { const e = document.createElementNS(NS, tag); for (const k in attrs) e.setAttribute(k, attrs[k]); if (parent) parent.append(e); return e; };
const pad = n => String(n).padStart(2, "0");
const hm = t => { const d = new Date(t * 1000); return `${pad(d.getHours())}:${pad(d.getMinutes())}`; };
const day = t => new Date(t * 1000).toLocaleDateString("en", {month: "short", day: "numeric"});
const midnight = () => { const d = new Date(now() * 1000); d.setHours(0, 0, 0, 0); return d.getTime() / 1000; };
const when = t => t >= midnight() ? hm(t) : `${day(t)} ${hm(t)}`;
const dur = s => { s = Math.max(0, Math.round(s)); const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : m ? `${m}m` : `${s}s`; };
const ago = t => t ? dur(now() - t) + " ago" : "—";
const clock = s => { s = Math.max(0, Math.floor(s)); const h = Math.floor(s / 3600); return (h ? h + ":" : "") + pad(Math.floor(s % 3600 / 60)) + ":" + pad(s % 60); };
const nice = v => { if (v <= 4) return 4; const p = 10 ** Math.floor(Math.log10(v)); return Math.ceil(v / p * 2) / 2 * p; };
const human = n => ({_views: "3D import & views", _preserved: "Original files", _video: "Video & soundtrack", _render: "Media render"})[n] || n.replace(/^(check|test)_?/i, "").replace(/[_-]+/g, " ").trim() || n;
const plain = s => s.replace(/\*\*|__|`/g, "");
const big = n => n >= 1e9 ? (n / 1e9).toFixed(1) + "B" : n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e4 ? Math.round(n / 1e3) + "k" : n >= 1e3 ? (n / 1e3).toFixed(1) + "k" : String(Math.round(n));
const isoT = iso => iso ? Date.parse(iso) / 1000 : 0;
const pct = (a, b) => b ? Math.floor(100 * a / b) : 0;
const STATUS = {running: "Running", waiting: "Waiting", met: "Accepted", stopped: "Stopped", new: "Not started"};
const BUDGET_WAIT = /^waiting for (model|judge|experts)\b.*[;,] (Gateway budget exceeded); retrying in (\d+)s$/;
const PAUSED = {model: "Main session", judge: "Text checks", experts: "Expert review"};
const PREREQUISITES = {input: "Missing input", permission: "Permission needed", tool: "Tool unavailable", feasibility: "Feasibility unproven"};
function pauseOf(text) {
    const m = BUDGET_WAIT.exec(text);
    if (m) return {label: "Budget wait", title: m[2], job: PAUSED[m[1]], delay: +m[3]};
    const hold = /^waiting for prerequisite \((input|permission|tool|feasibility) (R\d+)\); retrying in (\d+)s$/.exec(text);
    if (hold) return {label: PREREQUISITES[hold[1]], title: PREREQUISITES[hold[1]], job: hold[2],
                      hint: `${hold[2]} · Rechecking before resuming`, delay: +hold[3]};
    const pending = /^waiting for inspection evidence \((\w+)\); retrying in (\d+)s(?: · .*)?$/.exec(text);
    if (pending) return {label: "Evidence wait", title: "Waiting for evidence", job: PANELS[pending[1]] || "Inspection",
                         hint: "Retrying only missing reports", delay: +pending[2]};
    const record = /^waiting for original record; retrying in (\d+)s$/.exec(text);
    if (record) return {label: "Evidence wait", title: "Original record unavailable", job: "Preservation check",
                        hint: "Restore the goal-start inventory", delay: +record[1]};
}
const badge = m => m.status === "running" && pauseOf(m.doing) ? "waiting" : m.status;
function fill(node, key, build) {
  if (keys[node.id] === key) return; keys[node.id] = key;
  const tail = node.dataset.tail && node.scrollTop + node.clientHeight >= node.scrollHeight - 40;
  node.replaceChildren(...build());
  if (tail) node.scrollTop = node.scrollHeight;
}
function pill(status, text) { const p = el("span", "pill " + status); p.append(el("i"), document.createTextNode(text || STATUS[status] || status)); return p; }
function chip(label, value, cls) { const c = el("span", "chip" + (cls ? " " + cls : "")); if (label) c.append(el("b", "", label)); c.append(document.createTextNode(value)); c.title = value; return c; }
function toast(text, bad) { const t = $("toast"); t.textContent = text; t.className = "toast" + (bad ? " bad" : ""); t.hidden = false; clearTimeout(t._h); t._h = setTimeout(() => t.hidden = true, bad ? 7000 : 3500); }
function busy(btn, on, label) { if (on) { btn._l = btn.textContent; btn.disabled = true; btn.replaceChildren(el("span", "spin"), document.createTextNode(label || btn._l)); } else { btn.disabled = false; btn.textContent = btn._l || btn.textContent; } }

// ------------------------------------------------------------------ what the log says
function parseLog(lines, times = []) {
  const out = []; let total = 0;
    for (const [i, line] of lines.entries()) {
    const m = /^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (.*)$/.exec(line); if (!m) continue;
        const text = m[2], e = {t: times[i] || new Date(m[1].replace(" ", "T")).getTime() / 1000, text, kind: "other"};
    let x;
    if ((x = /^build: (\d+)\/(\d+) checks pass \(([+-]\d+)\)/.exec(text))) Object.assign(e, {kind: "build", pass: +x[1], total: +x[2], gain: +x[3]});
    else if ((x = /^review \((\w+)\): (\d+) checks, (\d+) pass/.exec(text))) {
      Object.assign(e, {kind: "review", why: x[1], total: +x[2], pass: +x[3], added: +x[2] - total});
      if ((x = /, verdict (met|not met) \((\d+)\/(\d+)\)/.exec(text))) Object.assign(e, {verdict: x[1], acc: +x[2], fin: +x[3]});
        e.note = text.replace(/^.*?\d+ pass(?:, verdict (?:not )?met \(\d+\/\d+\))?/, "").replace(/ \[\d+ turns?,.*$/, "").replace(/^, /, "");
    }
    else if ((x = /^panel \(trials\): (\d+ candidates?, .+?) \[/.exec(text))) Object.assign(e, {kind: "panel", phase: "trials", outcome: x[1]});
    else if ((x = /^panel \((\w+)\): (\d+) reports, (.+?) \[/.exec(text))) Object.assign(e, {kind: "panel", phase: x[1], reports: +x[2], outcome: x[3]});
    else if ((x = pauseOf(text))) Object.assign(e, {kind: "wait"}, x);
    else if ((x = /^session lost \((.*)\); /.exec(text))) Object.assign(e, {kind: "lost", reason: x[1]});
    else if (/^new goal/.test(text)) { e.kind = "goal"; total = 0; }
    else if (/^goal (not )?met/.test(text)) e.kind = /^goal met/.test(text) ? "met" : "cancel";
    else if (/^(cancelled|stopped) /.test(text)) e.kind = "cancel";
    else if (/^jig fault/.test(text)) e.kind = "fault";
        if (e.total != null || e.kind === "panel") {
            if (e.total != null) total = e.total;
            const stats = text.slice(text.lastIndexOf(" [") + 2), tk = /(\d+) tokens/.exec(stats);
            e.secs = +((/(?:^|, )(\d+)s[;,]/.exec(stats) || [])[1] || 0);
            e.tokens = tk ? +tk[1] : null;
            e.model = (/, model ([^,;\]]+)/.exec(stats) || [])[1] || "";
        }
    out.push(e);
  }
  const g = out.map(e => e.kind).lastIndexOf("goal");
  return g < 0 ? out : out.slice(g);
}
const PANELS = {plan: "Scope check", options: "Comparing approaches", trials: "Comparing drafts", pivot: "Testing alternatives", audit: "Slice inspection", slice: "Whole-project inspection", accept: "Evidence check"};
function phaseOf(doing, failing, kind) {
    let m;
    if (/^(finishing|goal met)$/.test(doing)) return ["Finishing", "", C.review];
    if ((m = pauseOf(doing))) return [m.title, m.hint || m.job + " paused", C.fault];
    if (/^waiting for judge/.test(doing)) return ["Waiting for judge", doing.split(", ")[1], C.fault];
    if (/^waiting for experts/.test(doing)) return ["Waiting for experts", doing.split(", ")[1], C.fault];
    if (/^experts \(trials\)/.test(doing)) return [PANELS.trials, "Testing isolated copies", C.build];
    if ((m = /^experts \((\w+)\), (\d+) assigned/.exec(doing))) return [PANELS[m[1]] || "Independent inspection", `${m[2]} expert${m[2] === "1" ? "" : "s"} assigned`, C.review];
    if (/lost/.test(doing)) return ["Retrying model", doing.split("lost, ")[1] || "", C.lost];
    if (/^fault/.test(doing)) return ["Recovering", "Retry in 5 minutes", C.fault];
    if (/^Render: /.test(doing)) return ["Rendering", doing.replace(/^Render: /, ""), C.build];
    if (/^builder/.test(doing)) return [({writing:"Writing", research:"Researching", data:"Analyzing", design:"Designing", "3d":"3D modeling", video:"Directing", mixed:"Creating"})[kind] || "Building",
        failing ? `${failing} failing check${failing === 1 ? "" : "s"}` : "", C.build];
  if ((m = /^reviewer \((\w+)\)/.exec(doing))) return {
        start: ["Planning", "Requirements and checks", C.review],
        audit: ["Auditing", "Looking for gaps beyond the checks", C.review],
        slice: ["Reviewing scope", "Next part or final audit", C.review],
        accept: ["Acceptance review", "", C.review],
        stalled: ["Changing approach", "Reproducing the blocker", C.fault],
        dispute: ["Reviewing a dispute", "", C.fault]}[m[1]] || ["Reviewing", "", C.review];
    if (/checks/.test(doing)) return ["Running checks", "", C.build];
  return ["Starting", "", C.goal];
}
function planOf(notes) {
  const items = [], rest = []; let level = 0;
  for (const line of notes.split("\n")) {
    const heading = /^(#{1,6})\s/.exec(line);
    if (heading) {
      if (!level || heading[1].length <= level) level = /^#{1,6}\s+(?:(?:the\s+)?plan\b|(?:任务|执行|工作)?计划)/i.test(line) ? heading[1].length : 0;
      if (!level) rest.push(line);
      continue;
    }
        const m = /^\s*[-*]\s+\[([ xX])\](.*)/.exec(line);
        if (level && m) {
            const text = plain(m[2]).trim();
            items.push({done: m[1] !== " " && !!text, text: text || "Missing step description"});
        } else rest.push(line);
  }
  return {items, rest};
}
function story(e) {
  const score = e.total != null ? ` · ${e.pass}/${e.total}` : "";
        if (e.kind === "panel" && e.phase === "trials") return [PANELS.trials, e.outcome];
        if (e.kind === "panel") return [PANELS[e.phase] || "Independent inspection", `${e.reports} expert report${e.reports === 1 ? "" : "s"} · ${e.outcome}`];
    if (e.kind === "build") return ["Work", (e.gain > 0 ? `+${e.gain} passing` : e.gain < 0 ? `${e.gain} passing` : "no net gain") + score];
  if (e.kind === "review" && e.why === "accept") return ["Acceptance", (e.verdict === "met" ? `every requirement met · ${e.acc} of ${e.fin} in a row` :
        e.note || "not counted") + score];
    if (e.kind === "review") {
        const label = {start: "Plan", audit: "Audit", slice: "Scope", stalled: "Change of approach", dispute: "Dispute"}[e.why] || "Review";
        const change = e.note || (e.why === "start" ? "Initial checks" : e.added ? `${e.added > 0 ? "+" : ""}${e.added} checks` : "");
        return [label, change ? change + score : `${e.pass}/${e.total} checks passed`];
    }
    if (e.kind === "wait") return [e.label, `${e.job} · retry after ${dur(e.delay)}`];
  if (e.kind === "lost") return ["Session lost", e.reason];
    if (e.kind === "goal") return ["Wish started", e.text.replace(/^new goal: /, "")];
    if (e.kind === "met") return ["Wish fulfilled", e.text.replace(/^goal met: /, "")];
  if (e.kind === "cancel") return [/^cancelled/.test(e.text) ? "Cancelled" : "Stopped", e.text.replace(/^(cancelled|stopped) ?/, "")];
  if (e.kind === "fault") return ["Fault", e.text.replace(/^jig fault: /, "")];
  return ["", e.text];
}

// ------------------------------------------------------------------ charts
function progress(box, pts) {
  const W = box.clientWidth, H = box.clientHeight;
  if (pts.length < 2 || !W) return [el("div", "empty", "The chart starts once there are checks.")];
  const P = {l: 34, r: 86, t: 10, b: 24}, t0 = pts[0].t, t1 = Math.max(pts.at(-1).t, t0 + 60), max = nice(Math.max(...pts.map(p => p.total)));
  const x = t => P.l + (t - t0) / (t1 - t0) * (W - P.l - P.r), y = v => H - P.b - v / max * (H - P.t - P.b);
  const s = sv("svg", {width: W, height: H, role: "img", "aria-label": "Checks passing over time"}), g = sv("linearGradient", {id: "ga", x1: 0, y1: 0, x2: 0, y2: 1}, sv("defs", {}, s));
  sv("stop", {offset: 0, "stop-color": C.pass, "stop-opacity": .22}, g); sv("stop", {offset: 1, "stop-color": C.pass, "stop-opacity": 0}, g);
  for (const v of [0, max / 4, max / 2, max * 3 / 4, max]) {
    sv("line", {x1: P.l, x2: W - P.r, y1: y(v), y2: y(v), stroke: v ? "#1f2533" : "#3a4253"}, s);
    sv("text", {x: P.l - 9, y: y(v) + 4, "text-anchor": "end"}, s).textContent = Math.round(v);
  }
  const fmt = t1 - t0 > 172800 ? day : hm, seen = new Set();
    const ticks = Math.max(1, Math.min(6, Math.floor((W - P.l - P.r) / 75)));
    for (let i = 0; i <= ticks; i++) {
        const t = t0 + (t1 - t0) * i / ticks, label = fmt(t); if (seen.has(label)) continue; seen.add(label);
        sv("text", {x: x(t), y: H - 5, "text-anchor": i ? i === ticks ? "end" : "middle" : "start"}, s).textContent = label;
  }
  const step = k => pts.map((p, i) => i ? `H${x(p.t).toFixed(1)}V${y(p[k]).toFixed(1)}` : `M${x(p.t).toFixed(1)},${y(p[k]).toFixed(1)}`).join("");
  sv("path", {d: step("pass") + `V${y(0)}H${x(t0)}Z`, fill: "url(#ga)"}, s);
  sv("path", {d: step("total"), fill: "none", stroke: "#5d6678", "stroke-width": 2, "stroke-linejoin": "round"}, s);
  sv("path", {d: step("pass"), fill: "none", stroke: C.pass, "stroke-width": 2, "stroke-linejoin": "round"}, s);
  const last = pts.at(-1), lx = x(last.t), ly = y(last.pass), ty = y(last.total);
  sv("circle", {cx: lx, cy: ly, r: 4.5, fill: C.pass, stroke: "#0e121b", "stroke-width": 2}, s);
  const near = Math.abs(ty - ly) < 16;
  sv("text", {x: lx + 10, y: ly + (near ? 12 : 4), style: "fill:#eef1f7;font-weight:600"}, s).textContent = `${last.pass} passing`;
  if (last.total !== last.pass) sv("text", {x: lx + 10, y: ty - (near ? 4 : -4)}, s).textContent = `${last.total} checks`;
  const cross = sv("line", {y1: P.t, y2: H - P.b, stroke: "#3a4253", visibility: "hidden"}, s), tip = el("div", "tip"); tip.hidden = true;
  const hit = sv("rect", {x: P.l, y: 0, width: Math.max(1, W - P.l - P.r), height: H, fill: "transparent"}, s);
  hit.addEventListener("pointermove", ev => {
    const bx = ev.clientX - s.getBoundingClientRect().left, t = t0 + (bx - P.l) / (W - P.l - P.r) * (t1 - t0);
    let p = pts[0]; for (const q of pts) if (q.t <= t) p = q;
    cross.setAttribute("x1", x(p.t)); cross.setAttribute("x2", x(p.t)); cross.setAttribute("visibility", "visible");
    const rows = [[C.pass, p.pass, "passing"], ["#5d6678", p.total, "checks"]];
    tip.replaceChildren(el("div", "tt", `${day(p.t)} ${hm(p.t)}`), ...rows.map(([c, v, n]) => { const d = el("div"), i = el("i"); i.style.background = c; d.append(i, el("b", "", v), el("span", "", n)); return d; }));
    tip.hidden = false; tip.style.left = Math.min(x(p.t) + 12, W - 140) + "px"; tip.style.top = "8px";
  });
  hit.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); tip.hidden = true; });
  return [s, tip];
}

// ------------------------------------------------------------------ pages
function show(page) {
    $("app").dataset.page = page === "loading" && route.page === "view" ? "view" : page;
    for (const p of ["home", "create", "view", "settings", "loading"]) $(p).hidden = p !== page;
    $("settingsbtn").classList.toggle("on", page === "settings");
}
function matching() {
    const q = $("q").value.trim().toLowerCase();
  const order = {running: 0, stopped: 1, met: 2, new: 3};
    return S.missions.filter(m => !q || [m.name, m.owner, m.goal, m.kind, TYPES[m.kind]].join(" ").toLowerCase().includes(q))
        .sort((a, b) => order[a.status] - order[b.status] || (b.last || 0) - (a.last || 0));
}
function stage(m) {
    if (m.stale) return "Needs review";
    const wait = m.status === "running" && pauseOf(m.doing);
    if (wait) return wait.label;
    if (m.status === "running" && m.planning && /^reviewer/.test(m.doing)) return m.objections ? "Revising plan" : "Planning";
    return m.status === "running" ? phaseOf(m.doing || "", m.total - m.pass - (m.pending || 0), m.kind)[0] : STATUS[m.status];
}
function renderList() {
    const ms = matching();
    $("listcount").textContent = ms.length;
    fill($("list"), JSON.stringify(ms) + route.root, () => !ms.length ? [el("div", "empty", "No matching wishes")] : ms.map(m => {
        const a = el("a", "mi" + (m.root === route.root ? " sel" : "")), top = el("div", "mi-top");
    a.href = "#/m/" + encodeURIComponent(m.root); a.title = m.root;
        if (m.root === route.root) a.setAttribute("aria-current", "page");
        top.append(el("i", "sdot " + badge(m)), el("b", "", m.name));
        const extra = ME.admin && !ME.local && m.owner !== ME.email ? m.owner?.split("@")[0] || "CLI" : m.status !== "running" ? TYPES[m.kind] : "";
        const sub = [stage(m), extra].filter(Boolean);
        a.append(top, el("div", "mi-sub", sub.join(" · ")));
    return a;
  }));
}
function renderHome() {
    show("home"); document.title = "Wishes · jig";
    if (ME.can_configure && DIAG === null) {
        DIAG = false;
        fetch("api/settings").then(r => r.ok ? r.json() : null).then(d => {
            if (d?.ok && d.diagnostics) { DIAG = d.diagnostics; if (route.page === "home") renderHome(); }
        }).catch(() => {});
    }
    const missingHarness = ME.can_configure && DIAG && DIAG.harness && !DIAG.harness.available;
    $("setupbanner").hidden = !missingHarness;
    if (missingHarness) {
        $("setuptitle").textContent = `${DIAG.harness.display_name || "Agent harness"} was not found on PATH`;
        $("setupbody").textContent = "Install the CLI on PATH, or switch to another detected harness before starting a wish.";
    }
    const ms = matching(), rows = ms.filter(m => filter === "all" || m.status === filter);
    $("htitle").textContent = ME.admin && !ME.local ? "All wishes" : "Your wishes";
    const counts = ["all","running","stopped","met"].map(k => [k, k === "all" ? ms.length : ms.filter(m => m.status === k).length]);
    $("hstats").hidden = !S.missions.length;
    fill($("hstats"), JSON.stringify(counts) + filter, () => counts.map(([k, n]) => {
        const b = el("button", filter === k ? "on" : "", STATUS[k] || "All"); b.setAttribute("aria-pressed", String(filter === k));
        b.setAttribute("aria-label", `${b.textContent} (${n})`);
        b.append(el("span", "", n)); b.onclick = () => { filter = k; renderHome(); }; return b;
    }));
  const showOwner = ME.admin && !ME.local;
  for (const th of document.querySelectorAll("#htable .owner")) th.hidden = !showOwner;
    $("htable").hidden = !rows.length; $("hempty").hidden = !!rows.length;
    $("emptytitle").textContent = S.missions.length ? "No matching wishes" : "No wishes yet";
    $("new3").hidden = !!ME.readonly || !!S.missions.length; $("clearfilters").hidden = !S.missions.length;
  fill($("hrows"), JSON.stringify(rows) + Math.floor(now() / 30), () => rows.map(m => {
        const tr = el("tr"), nm = el("td", "nm"), a = el("a", "", m.name), st = el("td");
        a.href = "#/m/" + encodeURIComponent(m.root); a.title = m.name; nm.append(a, el("span", "", m.goal)); nm.title = m.goal;
        const pr = el("td", "num", m.total ? `${m.pass}/${m.total} checks passed` : m.proposed ? `${m.proposed} proposed` : "—");
        if (m.planning) pr.append(el("small", "", m.objections ? `${m.objections} open objection${m.objections === 1 ? "" : "s"}` : "Plan pending"));
        else if (m.pending) pr.append(el("small", "", `${m.pending} pending`));
        else if (m.accepted) pr.append(el("small", "", `${m.accepted}/${m.finals} reviews`));
        st.append(pill(badge(m), stage(m)));
    const cells = [nm];
        if (showOwner) cells.push(el("td", "dim hide", m.owner || "CLI"));
        cells.push(el("td", "dim hide", TYPES[m.kind] || "—"), st, pr, el("td", "dim hide", ago(m.last)));
        tr.append(...cells); tr.onclick = e => { if (!e.target.closest("a")) location.hash = a.hash; }; return tr;
  }));
}
function models(select, list, chosen) {
  const opts = list.length ? list : [chosen || "default"];
  select.replaceChildren(...opts.map(m => { const o = el("option", "", m); o.value = list.length ? m : ""; o.selected = m === chosen; return o; }));
  select.disabled = !list.length;
}
function renderCreate() {
    show("create"); document.title = "Make a wish · jig";
  if (!$("cmodel").options.length) models($("cmodel"), ME.models, ME.model);
  $("cmodelnote").textContent = (ME.harness ? `${ME.harness} · ` : "") + (ME.key ? "configured gateway" : "machine setup");
  const name = $("cname").value.trim();
  $("cpath").textContent = ME.admin && /^([\/~]|[A-Za-z]:)/.test(name) ? name : `${ME.workspace}${ME.sep || "/"}${name || "…"}`;
  $("csrcfolder").hidden = !ME.folders;
    for (const b of document.querySelectorAll("#ckind button,#csrc button")) {
        const on = b.dataset.kind === KIND || b.dataset.src === SRC.kind;
        b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on));
    }
    $("cgoal").placeholder = EXAMPLES[KIND];
    $("cvnote").hidden = KIND !== "video";
  $("cdrop").hidden = SRC.kind !== "upload"; $("cfolder").hidden = SRC.kind !== "folder"; $("csrcnote").hidden = SRC.kind === "empty";
  if (SRC.label) {
    const p = el("span", "picked"), x = el("button", "linkbtn", "choose another"); x.type = "button"; x.onclick = () => pick(null);
    p.append(el("b", "", SRC.label)); $("cdroptitle").replaceChildren(p); $("cdropsub").replaceChildren(el("span", "", SRC.sub + " · "), x);
  } else {
    $("cdroptitle").textContent = "Drop files, a folder or a ZIP";
    $("cdropsub").replaceChildren(PICKS[0], document.createTextNode(" · "), PICKS[1]);
  }
}

// ------------------------------------------------------------------ settings
function renderDiagnostics(d) {
  const items = [
    [d.harness.available ? "met" : "bad", `${d.harness.display_name}: ${d.harness.available ? "detected" : "missing on PATH"}`, d.harness.path || ""],
    [d.git.available ? "met" : "waiting", `Git: ${d.git.available ? "detected" : "not found (optional)"}`, d.git.path || ""],
    [d.ffmpeg.available ? "met" : "stopped", `FFmpeg: ${d.ffmpeg.available ? "detected" : "not found (video only)"}`, d.ffmpeg.path || ""],
    [d.isolation.available ? "met" : "waiting", d.isolation.label, d.isolation.path || ""],
    ["met", `Python ${d.python}`, d.platform],
  ];
  $("sdiag").replaceChildren(...items.map(([cls, text, title]) => { const p = pill(cls, text); if (title) p.title = title; return p; }));
}
function fillSettings(cfg, diag) {
  CFG = cfg; DIAG = diag; clearApi = false; clearWh = false;
  $("scfgpath").textContent = cfg.config_path;
  renderDiagnostics(diag);
  $("senvnote").hidden = !cfg.env_overrides?.length;
  $("senvlist").textContent = (cfg.env_overrides || []).join(", ") + " (environment variables take precedence over saved file values)";
  const resolved = (cfg.harnesses || []).find(h => h.name === cfg.resolved_harness);
  const autoLabel = resolved ? `Auto-detect (currently: ${resolved.display_name})` : "Auto-detect";
  $("sharness").replaceChildren(
    (() => { const o = new Option(autoLabel, "auto"); o.selected = cfg.harness === "auto"; return o; })(),
    ...(cfg.harnesses || []).map(h => {
      const o = new Option(`${h.display_name}${h.available ? "" : " (not on PATH)"}`, h.name); o.selected = h.name === cfg.harness; return o;
    }),
  );
  $("shcmd").value = cfg.harness_cmd || "";
  syncHarnessUi();
  $("smodel").value = cfg.preferred_model || "";
  $("sgateway").value = cfg.gateway_url || "";
  $("sapikey").value = "";
  $("sapikey").placeholder = cfg.api_key_set ? "Configured — enter a new key to replace" : "Write-only; stored in ~/.jig/config.json (0600)";
  $("sapibadge").hidden = !cfg.api_key_set;
  $("sclearapi").hidden = !cfg.api_key_set;
  $("sworkspace").value = cfg.workspace || "";
  const labels = {json: "Generic JSON webhook", slack: "Slack", discord: "Discord", teams: "Microsoft Teams"};
  $("swhfmt").replaceChildren(...(cfg.webhook_formats || ["json"]).map(f => {
    const o = new Option(labels[f] || f, f); o.selected = f === cfg.webhook_format; return o;
  }));
  $("swhurl").value = "";
  $("swhurl").placeholder = cfg.webhook_url_set ? "Configured — enter a new URL to replace" : "https://hooks.slack.com/services/...";
  $("swhbadge").hidden = !cfg.webhook_url_set;
  $("sclearwh").hidden = !cfg.webhook_url_set;
  syncWebhookUi();
  $("sauthurl").value = cfg.auth_url || "";
  $("sauthendpoint").value = cfg.auth_endpoint || "/api/jig/auth";
  $("sdomain").value = cfg.domain || "";
  $("sadmin").value = cfg.admin_email || "admin@localhost";
  const profiles = cfg.comfy_profiles || [];
  $("scomfy").textContent = profiles.length ? `Configured profiles: ${profiles.join(", ")}` : "No ComfyUI profiles configured yet.";
  $("serr").textContent = "";
}
async function loadSettings() {
  if (!ME?.can_configure) { location.replace("#/"); return; }
  show("settings"); document.title = "Settings · jig";
  try {
    const r = await fetch("api/settings");
    if (r.status === 401) return signedOut();
    const d = await r.json();
    if (!d.ok) { $("serr").textContent = d.error || "Cannot load settings"; return; }
    fillSettings(d.config, d.diagnostics);
  } catch (e) { $("serr").textContent = "jig is not answering"; }
}
function syncHarnessUi() {
  const name = $("sharness").value;
  $("shcmdwrap").hidden = name !== "command";
  if (name === "auto") {
    $("sharnessdesc").textContent = "Automatically picks the first installed CLI on PATH (claude → codex → gemini → opencode → command).";
    return;
  }
  const info = (CFG?.harnesses || []).find(h => h.name === name);
  if (info) {
    const caps = Object.entries(info.capabilities || {}).filter(([, v]) => v).map(([k]) => k).join(", ");
    $("sharnessdesc").textContent = `${info.description || ""} ${caps ? "(" + caps + ")" : ""}`.trim();
  }
}
function syncWebhookUi() {
  const hasUrl = Boolean($("swhurl").value.trim() || (CFG?.webhook_url_set && !clearWh));
  $("stestwh").disabled = !hasUrl;
  $("stestwh").title = hasUrl ? "Send a test notification" : "Enter or save a webhook URL first";
}
$("sharness").onchange = syncHarnessUi;
$("swhurl").oninput = syncWebhookUi;
$("settingsbtn").onclick = () => { location.hash = route.page === "settings" ? "#/" : "#/settings"; };
$("srecheck").onclick = async () => { busy($("srecheck"), true, "Checking…"); await loadSettings(); busy($("srecheck"), false); toast("Environment rechecked"); };
$("sclearapi").onclick = () => { clearApi = true; $("sapikey").value = ""; $("sapibadge").hidden = true; $("sclearapi").hidden = true; $("sapikey").placeholder = "Will be cleared on save"; };
$("sclearwh").onclick = () => { clearWh = true; $("swhurl").value = ""; $("swhbadge").hidden = true; $("sclearwh").hidden = true; $("swhurl").placeholder = "Will be cleared on save"; syncWebhookUi(); };
$("stestwh").onclick = async () => {
  busy($("stestwh"), true, "Sending…");
  const payload = {webhook_format: $("swhfmt").value};
  if ($("swhurl").value.trim()) payload.webhook_url = $("swhurl").value.trim();
  const d = await api("api/settings/test-webhook", payload);
  busy($("stestwh"), false);
  d.ok ? toast("Test notification sent") : toast(d.error || "Failed to send test notification", true);
};
$("ssave").onclick = async () => {
  const patch = {
    harness: $("sharness").value,
    harness_cmd: $("shcmd").value.trim(),
    preferred_model: $("smodel").value.trim(),
    gateway_url: $("sgateway").value.trim(),
    workspace: $("sworkspace").value.trim(),
    webhook_format: $("swhfmt").value,
    auth_url: $("sauthurl").value.trim(),
    auth_endpoint: $("sauthendpoint").value.trim(),
    domain: $("sdomain").value.trim(),
    admin_email: $("sadmin").value.trim(),
  };
  if ($("sapikey").value.trim()) patch.api_key = $("sapikey").value.trim();
  else if (clearApi) patch.clear_api_key = true;
  if ($("swhurl").value.trim()) patch.webhook_url = $("swhurl").value.trim();
  else if (clearWh) patch.clear_webhook_url = true;
  $("serr").textContent = "";
  busy($("ssave"), true, "Saving…");
  const d = await api("api/settings", patch);
  busy($("ssave"), false);
  if (!d.ok) { $("serr").textContent = d.error || "Could not save settings"; return; }
  fillSettings(d.config, d.diagnostics);
  try {
    const me = await (await fetch("api/me")).json();
    if (me.ok) {
      ME = me;
      models($("cmodel"), ME.models, ME.model);
      if (ME.local) $("merole").textContent = `Local · ${ME.harness || "machine setup"}${ME.key ? " · gateway" : ""}`;
    }
  } catch (e) {}
  toast("Settings saved");
};

function fact(label, value, total) {
    const d = el("div", "fact", label), bar = el("div", "bar"), i = el("i");
    i.style.width = pct(value, total) + "%"; bar.append(i); d.append(el("b", "", `${value}/${total}`), bar); return d;
}
function renderBrief(M) {
    const doc = M.brief || {}, req = doc.requirements || [], evidence = M.evidence || {};
    $("briefbox").hidden = !req.length;
    if (!req.length) return;
    const {methods = {}, matched = {}, scenes = {}, videos = {}} = M.proof || {}, first = new Set(doc.first_slice || []);
    const labels = {source: "Original source", run: "Command output", read: "Deliverable text"};
    $("outcome").hidden = !doc.outcome || doc.outcome.trim() === M.goal.trim();
    $("outcome").textContent = doc.outcome;
    fill($("outputs"), JSON.stringify(M.outputs) + M.status, () => Object.entries(M.outputs).map(([name, ready]) => {
        const b = el("button", "artifact"); b.disabled = !ready; b.append(el("span", "", name));
        if (!ready) b.dataset.unavailable = M.status === "running" ? "Pending" : "Missing";
        b.onclick = () => { openFile(name); $("project").scrollIntoView({block: "start"}); }; return b;
    }));
    $("assumptions").hidden = !doc.assumptions.length;
    fill($("assumptions"), JSON.stringify(doc.assumptions), () => {
        const list = el("ul"); for (const a of doc.assumptions) list.append(el("li", "", a));
        return [el("b", "", "Assumptions"), list];
    });
    fill($("measurements"), JSON.stringify([scenes, videos]), () => Object.entries({...scenes, ...videos}).map(([name, sample]) => {
        const row = el("li");
      if (Object.hasOwn(videos, name)) {
        const label = sample ? `Last decode: ${sample.seconds} s · ${sample.width} × ${sample.height} · ${sample.frames} frames · ${sample.fps} fps · ${sample.audio ? "Audio" : "No audio"}` : "Awaiting decode";
        row.append(el("b", "", `Film · ${name}`), el("span", "", label)); return row;
      }
        const info = sample ? `Last import: ${sample.extent.join(" × ")} scene units · ${sample.elements} elements · ${sample.views} views` : "Re-import and three views required";
        row.append(el("b", "", `3D · ${name}`), el("span", "", info)); return row;
    }));
    const note = M.counted ? " · Review evidence" : M.verdict ? " · Last review not counted" : "";
    $("reqtitle").textContent = `${req.length} requirement${req.length === 1 ? "" : "s"}${note}`;
    fill($("requirements"), JSON.stringify([req, evidence, M.counted, methods, matched, doc.first_slice]), () => req.map((text, i) => {
        const id = `R${i+1}`, row = evidence[id], li = el("li", "requirement" + (M.counted ? " ok" : row && !row[0] ? " gap" : ""));
        li.append(el("b", "", id), el("span", "", text));
        const detail = first.has(id) ? ["First slice"] : [];
        if (methods[id]) detail.push(labels[methods[id]], matched[id] ? `Matched via ${matched[id]}` : "No counted observation yet");
        if (detail.length) li.append(el("small", matched[id] ? "matched" : "", detail.join(" · ")));
        if (row) li.append(el("p", "", (row[0] ? "" : "Gap: ") + row[1].replace("=>", "→")));
        return li;
    }));
    fill($("bindings"), JSON.stringify([doc.source_files, doc.preserve_files]), () => {
        const refs = new Set(doc.source_files), fixed = new Set(doc.preserve_files);
        return [...new Set([...refs, ...fixed])].map(path => {
            const line = el("li"), roles = [refs.has(path) && "Reference", fixed.has(path) && "Keep unchanged"];
            line.append(el("span", "", path), el("small", "", roles.filter(Boolean).join(" · "))); return line;
        });
    });
}
function fitGoal() {
    const goal = $("goal");
    if (goal.classList.contains("clamp")) $("goalmore").hidden = goal.scrollHeight <= goal.clientHeight + 2;
}
function mission(M) {
  show("view");
    const st = M.state || {}, live = M.status === "running", log = parseLog(M.log, M.times), git = M.git, mid = midnight();
    const inSession = live && /^(builder|reviewer)/.test(st.doing || "") && !/session lost/.test(st.doing), sess = (inSession && M.session) || {};
    const checking = live && st.checking, checks = Object.entries(st.checks || {}), {pass, total} = M, failing = total - pass - (M.pending || 0);
  const {items, rest} = planOf(M.notes || ""), done = items.filter(i => i.done).length, next = items.find(i => !i.done);
    const since = M.since || log[0]?.t || st.started, stats = M.usage, sessions = stats.sessions + Number(inSession);
    const tokens = stats.tokens + (sess.tokens || 0), requests = stats.requests + (sess.requests || 0);
    const agentsOn = sess.active || 0, lastT = Math.max(M.last || 0, isoT(sess.last) || 0);
  document.title = `${M.status === "met" ? "✓ " : ""}${M.name} · jig`;

    $("vname").textContent = M.name; $("vpath").textContent = M.root;
  const used = inSession && (sess.models || []).length ? sess.models : M.models || [];
    const model = used.length ? used.join(" + ") : M.model;
        fill($("vchips"), [badge(M), M.stale, M.owner, M.kind, model, M.model, M.root, used.length].join("|"), () => {
                const c = [pill(badge(M), M.stale ? "Needs review" : "")];
        if (M.kind !== "auto") c.push(chip("", TYPES[M.kind]));
        if (ME.admin && !ME.local) c.push(chip("owner", M.owner || "CLI"));
        if (model) {
            const mc = chip(used.length ? "" : "selected", model); if (M.model && used.length && !used.includes(M.model)) mc.title = `${model} (chosen: ${M.model})`;
            c.push(mc);
        }
    return c;
  });
    $("aresume").hidden = !!ME.readonly || M.status !== "stopped";
    $("acancel").hidden = !!ME.readonly || !live;
    $("agoal").hidden = !!ME.readonly || (live && ["finishing", "goal met", "stopped"].includes(st.doing));
    $("agoal").textContent = live ? "Refine wish" : M.status === "met" ? "Next wish" : "Change wish";
    $("adownload").classList.toggle("primary", M.status === "met");

    const alerts = [], lost = log.filter(e => e.kind === "lost" && e.t > now() - 7200);
        if (M.status === "met" && !ME.readonly) alerts.push(["good", "Wish fulfilled", "Next wish keeps this project and its files and starts your next goal."]);
        if (M.revision) alerts.push(["warn", "Wish update queued", live ? "Applies after this session. Open Refine wish to view or edit it." : "Resume to apply the update."]);
        if (M.planning && (M.proposed || M.objections)) alerts.push(["warn", "Plan not approved",
            [M.proposed && `${M.proposed} proposed check${M.proposed === 1 ? "" : "s"}`, M.objections && `${M.objections} unresolved objection${M.objections === 1 ? "" : "s"}`].filter(Boolean).join(" · ")]);
        if (M.stale) alerts.push(["bad", "Verification expired", Object.values(M.outputs).includes(false)
            ? "A required file is missing or empty. Resume to restore and verify it." : "The files or acceptance record changed. Resume to verify the current version."]);
  if (M.dispute) alerts.push(["warn", "Dispute", M.dispute.split("\n").find(l => l.trim()) || ""]);
    if (st.feedback && M.status !== "met") alerts.push(["warn", "Next action", st.feedback]);
    if (live && lost.length && /session lost/.test(st.doing)) alerts.push(["bad", "Model endpoint", lost.at(-1).reason]);
    const flat = st.checkpoint?.stall || 0;
    if (live && flat >= 2 && !pauseOf(st.doing)) alerts.push(["warn", "Progress check", `${flat} attempts without resolving the blocker. The original requirements still apply.`]);
    if (inSession && lastT && now() - lastT > 1800) alerts.push(["warn", "Quiet", `No recorded activity for ${dur(now() - lastT)}`]);
    $("alerts").hidden = !alerts.length;
  fill($("alerts"), JSON.stringify(alerts), () => alerts.map(([cls, b, s]) => { const d = el("div", "alert " + cls); d.append(el("b", "", b), el("span", "", s)); d.title = s; return d; }));

    const goal = $("goal");
    if (goal._root !== M.root || goal._since !== M.since || goal.textContent !== M.goal) {
        goal._root = M.root; goal._since = M.since; goal.textContent = M.goal; goal.classList.add("clamp");
        $("goalmore").textContent = "Show all"; requestAnimationFrame(fitGoal);
    }
    fill($("meta"), [since, live, lastT, Math.floor(now() / 15)].join(), () => {
        const end = live ? now() : lastT;
        return [since && `Started ${when(since)}`, since && end && `Elapsed ${dur(end - since)}`,
            lastT && (live ? `Active ${ago(lastT)}` : `Last event ${when(lastT)}`)].filter(Boolean).map(t => el("span", "", t));
    });
    const reviewing = live && (st.reviewing || st.doing === "reviewer (accept)");
    const reviews = M.finals && (M.accepted > 0 || reviewing);
    $("facts").hidden = !total && !reviews; $("hero").classList.toggle("solo", $("facts").hidden);
    fill($("facts"), [pass, total, M.accepted, M.finals, reviews].join(), () => [
        total && fact("Checks passed", pass, total), reviews && fact("Reviews passed", M.accepted, M.finals)].filter(Boolean));
    renderBrief(M);
    $("usage").textContent = [`${sessions} session${sessions === 1 ? "" : "s"}`, stats.reports && `${stats.reports} expert report${stats.reports === 1 ? "" : "s"}`, tokens && `${big(tokens)} tokens`, requests && `${big(requests)} requests`,
        M.words?.[0] && `${big(M.words[0])} word${M.words[0] === 1 ? "" : "s"} in ${M.words[1]} text file${M.words[1] === 1 ? "" : "s"}`].filter(Boolean).join(" · ");

    const [name, sub, color] = M.planning && M.objections && /^reviewer/.test(st.doing) ?
        ["Revising plan", "Checking unresolved objections", C.review] : phaseOf(st.doing || "", failing, M.kind);
        const panes = {steps: sess.events?.length, shell: sess.shell?.length, agents: sess.agents?.length};
        const visible = Object.keys(panes).filter(p => panes[p]), hasSteps = !!visible.length;
    $("livecard").hidden = !live;
        document.querySelector(".tabs").hidden = visible.length < 2;
        if (!panes[tab]) tab = visible[0] || "steps";
        for (const b of document.querySelectorAll(".tabs button")) {
            const p = b.dataset.tab; b.hidden = !panes[p]; b.classList.toggle("on", p === tab);
            b.setAttribute("aria-pressed", String(p === tab)); $("p-" + p).hidden = !hasSteps || p !== tab;
        }
  $("phase").className = "phase" + (live ? " on" : ""); $("phase").style.setProperty("--c", color);
    $("phasename").textContent = name; $("phasesub").textContent = name === "Acceptance review" ? `${Math.min(M.accepted + 1, M.finals)} of ${M.finals}` : st.doing === "builder" ? "" : sub;
    const windowSize = live && /^experts \(/.test(st.doing) && st.width;
    const batch = live && /^Render: /.test(st.doing) && st.render;
    $("meters").hidden = !hasSteps && !windowSize && !batch;
    fill($("meters"), JSON.stringify([sess.requests, sess.context, agentsOn, sess.spawned, windowSize, batch]), () => [
      batch && chip("film", `${batch.number}/${batch.movies} · ${batch.movie}`),
      batch && chip("shots ready", `${batch.ready}/${batch.total}`),
      batch?.shot && chip("shot", batch.shot),
        windowSize && chip("parallel limit", String(windowSize)),
        sess.requests && chip("requests", String(sess.requests)), sess.context && chip("context", big(sess.context)),
        sess.spawned && chip("subagents", `${agentsOn} active · ${sess.spawned} started`)].filter(Boolean));
    $("said").hidden = !sess.said || /^DONE[.!]?$/i.test(sess.said.trim()); if ($("said").textContent !== (sess.said || "")) $("said").textContent = sess.said || "";

  const ev = sess.events || [];
    fill($("p-steps"), JSON.stringify(ev), () => ev.map(e => {
    const row = el("div", "ev " + (e.kind === "said" ? "talk" : e.kind));
    row.append(el("span", "tm", e.t ? new Date(e.t).toLocaleTimeString([], {hour12: false}) : ""), el("span", "k", e.kind === "tool" ? e.name : e.kind === "said" ? "Agent" : "error"), el("span", "x", e.text));
    row.title = e.text; return row;
  }));
  const shell = sess.shell || [];
    fill($("p-shell"), JSON.stringify(shell), () => shell.map((s, i) => {
    const b = el("div", "blk"); b.append(el("div", "cmd", s.cmd));
    if (s.out == null) { const r = el("div", "run"); r.append(el("span", "cur"), document.createTextNode(" running")); b.append(r); }
    else { const lines = s.out.replace(/\s+$/, "").split("\n"), keep = i === shell.length - 1 ? 60 : 6; b.append(el("div", "out" + (s.error ? " err" : ""), (lines.length > keep ? "…\n" : "") + lines.slice(-keep).join("\n"))); }
    return b;
  }));
  const ag = sess.agents || [];
  $("agcount").textContent = agentsOn ? `${agentsOn}/${sess.spawned}` : String(sess.spawned || 0);
    fill($("p-agents"), JSON.stringify(ag), () => ag.map(a => {
    const r = el("div", "ag" + (a.running ? " on" : "")), top = el("div", "ag-top"), s = a.step;
    top.append(el("i"), el("b", "", a.desc), el("span", "", a.type || "agent"));
    r.append(top, el("div", "ag-step", s ? (s.kind === "tool" ? `${s.name} · ${s.text}` : s.text) : ""),
      el("div", "ag-meta", [a.model, `${a.requests} requests`, `${big(a.tokens)} tokens`].filter(Boolean).join(" · ") + (a.first ? ` · ${dur(a.running ? now() - isoT(a.first) : isoT(a.last) - isoT(a.first))}` : "")));
    r.title = a.desc; return r;
  }));

    const tiles = checking || checks.map(([n, [ok]]) => [n, ok]).sort((a, b) => a[0].localeCompare(b[0]));
    $("checkcard").hidden = !tiles.length;
    $("checkcount").textContent = checking ? `${total - M.pending}/${total} run`
        : [total && `${pass}/${total} passed`, failing && `${failing} failed`, M.pending && `${M.pending} waiting`].filter(Boolean).join(" · ");
    fill($("tiles"), JSON.stringify(tiles) + !!checking, () => tiles.map(([n, ok]) => {
        const i = el("i", ok == null ? (checking ? "wait" : "pending") : ok ? "" : "bad");
        i.title = `${human(n)} · ${ok == null ? "pending" : ok ? "passes" : "fails"}`; i.setAttribute("aria-label", i.title); return i;
    }));
    const fails = [], deferred = [];
    if (!checking) for (const [n, [ok, out]] of checks) {
        if (ok == null && out === "Gateway budget exceeded") deferred.push(n);
        else if (!ok) fails.push([n, [ok, out]]);
    }
    fails.sort((a, b) => a[0].localeCompare(b[0]));
    if (deferred.length) fails.push([live && BUDGET_WAIT.test(st.doing) ? "Pending text checks" : "Gateway budget exceeded",
        [null, deferred.join("\n"), deferred.join(", ")]]);
    fill($("fails"), JSON.stringify(fails), () => fails.map(([n, [ok, out, preview]]) => {
        const d = el("details", "fail" + (ok == null ? " pending" : "")), head = el("summary", "", human(n));
        head.append(el("span", "", preview || (out || "").trim().split("\n").filter(Boolean).at(-1) || "No output"));
        d.append(head, el("pre", "", out || "No output")); return d;
  }));

  const pts = log.filter(e => e.total != null).map(e => ({t: e.t, pass: e.pass, total: e.total}));
    $("chartcard").hidden = !pts.some(p => p.pass !== pts[0].pass || p.total !== pts[0].total);
    if ($("runbox").open && !$("chartcard").hidden) {
        if (live && total && !checking) pts.push({t: Math.max(Math.floor(now() / 60) * 60, pts.at(-1).t), pass, total});
        fill($("chart"), JSON.stringify(pts) + $("chart").clientWidth, () => progress($("chart"), pts));
    }

    $("plancard").hidden = !items.length || (st.doing === "reviewer (start)" && !M.brief.requirements) || M.stale;
    const rail = $("rail"), parent = document.querySelector(M.status === "met" ? "#runbox>.grid" : "#view>.grid");
    if (rail.parentNode !== parent) parent.append(rail);
    rail.hidden = $("checkcard").hidden && $("plancard").hidden;
    rail.classList.toggle("wide", !hasSteps);
    $("livecard").classList.toggle("s3", rail.hidden || !hasSteps);
  $("plancount").textContent = items.length ? `${done} of ${items.length} done` : "";
  $("planbar").hidden = !items.length; $("planbar").firstChild.style.width = pct(done, items.length) + "%";
    fill($("plan"), JSON.stringify(items), () => items.map(i => {
    const li = el("li", i.done ? "done" : i === next ? "next" : ""); li.append(el("i"), el("span", "", i.text)); return li;
  }));

    $("sesscount").textContent = log.length > 120 ? "Latest 120 events" : "";
    fill($("hist"), M.root + M.log.length + (M.log.at(-1) || "") + Math.floor(mid), () => {
    const rows = log.slice().reverse().filter(e => e.kind !== "other").slice(0, 120);
    return !rows.length ? [el("div", "empty", "No sessions yet")] : rows.map(e => {
      const [b, x] = story(e), row = el("div", "h"), d = el("span", "d"), xs = el("span", "x");
      d.style.setProperty("--c", C[e.kind] || C.other); xs.append(el("b", "", b), document.createTextNode(x));
      const stats = [e.secs ? dur(e.secs) : "", e.tokens != null ? big(e.tokens) + " tokens" : "", e.model].filter(Boolean).join(" · ");
      row.append(el("span", "tm", when(e.t)), d, xs, el("span", "du", stats)); row.title = e.text; return row;
    });
  });
    $("commitcount").textContent = `${git.times.length}${git.times.length === 3000 ? "+" : ""} commits · +${big(git.added)} −${big(git.removed)}`;
    fill($("commits"), JSON.stringify(git.recent) + Math.floor(now() / 60), () => git.recent.slice(0, 7).map(([h, t, s]) => {
    const row = el("div", "commit"); row.append(el("span", "hsh", h), el("span", "s", s), el("span", "w", ago(t))); row.title = `${h}  ${s}`; return row;
  }));
  const chg = Object.entries(git.changed || {});
    $("commitcard").hidden = !chg.length && !git.recent.length;
    $("sesscard").classList.toggle("s3", $("commitcard").hidden);
  $("chgbox").hidden = !chg.length; $("chgcount").textContent = chg.length ? `${chg.length} file${chg.length === 1 ? "" : "s"}` : "";
  fill($("changed"), JSON.stringify(chg), () => chg.slice(0, 8).map(([p, [a, d]]) => {
    const row = el("div", "chg"); row.append(el("span", "p", p), el("span", "a", "+" + a), el("span", "dl", "−" + d)); row.title = p; return row;
  }));
  const lines = rest.filter(l => l.trim());
    $("notescard").hidden = !lines.length;
    $("notescount").textContent = `${lines.length} line${lines.length === 1 ? "" : "s"}`;
    if ($("notesbox").open) fill($("notes"), JSON.stringify(rest), () => {
    const d = el("div", "md"); d.style.cssText = "padding:0;max-width:none"; d.append(md(rest.join("\n"), ".jig")); return [d];
  });
    const verdict = (M.verdict || "").trim();
    $("verdictbox").hidden = !verdict || !!M.brief.requirements;
    if (!$("verdictbox").hidden) {
        $("vbadge").className = "vbadge " + (M.status === "met" ? "met" : "not");
        $("vbadge").textContent = STATUS[M.status];
        fill($("verdict"), verdict, () => [md(verdict.split("\n").filter(l => !/^[\s*`#]*VERDICT:/i.test(l)).join("\n"), ".jig")]);
    }
  project(M);
  tick();
}
const FILES = {root: null, treeId: 0, viewId: 0, files: {}, versions: {}, at: 0, open: new Set(), path: null, shown: null, mode: "preview"};
function stopMovie() {
  const player = $("fbody").querySelector("video");
  if (player) { player.onerror = null; player.pause(); player.removeAttribute("src"); player.load(); }
}
function releasePreview() {
  stopMovie();
    FILES.treeId++; FILES.viewId++;
    Object.assign(FILES, {root: null, files: {}, versions: {}, open: new Set(), at: 0, path: null, shown: null, treeKey: null,
                         view: null, text: "", image: null, next: null, pages: []});
    $("ftree").replaceChildren(); $("fbody").replaceChildren(); $("project").hidden = true;
}
const kb = n => n >= 1e6 ? (n / 1e6).toFixed(1) + " MB" : n >= 1e3 ? Math.round(n / 1e3) + " kB" : n + " B";
const fileUrl = (p, extra = "") => `api/file?root=${encodeURIComponent(FILES.root)}&path=${encodeURIComponent(p)}${extra}`;
async function project(M) {
    const card = $("project"), done = M.status === "met";
    card.classList.toggle("result", done);
    $("projtitle").textContent = done ? "Result" : "Project";
  $("adownload").href = "api/download?root=" + encodeURIComponent(M.root);
  $("adownload").setAttribute("download", M.name + ".zip");
    if (FILES.root !== M.root || FILES.since !== M.since) {
      stopMovie();
        FILES.viewId++; card.hidden = true;
        Object.assign(FILES, {root: M.root, since: M.since, files: {}, versions: {}, at: 0, open: new Set(), path: null, shown: null, view: null, manual: false, mode: "preview"});
        $("ftree").replaceChildren(); $("fbody").replaceChildren(); $("fraw").hidden = true;
    }
    const primary = Object.keys(M.outputs).find(n => M.outputs[n]);
    if (FILES.primary === primary && FILES.status === M.status && now() - FILES.at < (done ? 15 : 6)) return;
    if (FILES.status !== M.status && !FILES.video) FILES.shown = null;
    FILES.at = now(); FILES.primary = primary; FILES.status = M.status;
    const id = ++FILES.treeId;
    let index;
    try { index = await (await fetch("api/tree?root=" + encodeURIComponent(M.root))).json(); } catch (e) { return; }
    if (FILES.treeId !== id || !index.ok || route.root !== M.root || !ME) return;
    FILES.files = index.files; FILES.versions = index.versions || {};
  const paths = Object.keys(FILES.files), total = paths.reduce((a, p) => a + FILES.files[p], 0);
    $("projcount").textContent = index.truncated ? `First ${paths.length} files` : `${paths.length} file${paths.length === 1 ? "" : "s"} · ${kb(total)}`;
    const first = paths.find(p => !p.startsWith(".jig/") && !p.startsWith(".")) || paths.find(p => !p.startsWith(".jig/"));
    card.hidden = !first;
    if (!FILES.manual || !Object.hasOwn(FILES.files, FILES.path)) {
        FILES.path = primary && Object.hasOwn(FILES.files, primary) ? primary : paths.find(p => /^readme(\.md|\.txt|\.rst)?$/i.test(p)) || first || null;
        FILES.manual = false;
        if (FILES.path !== FILES.view && FILES.path) revealPath(FILES.path);
    }
    const treeKey = JSON.stringify([M.root, FILES.since, FILES.files, FILES.path]);
    if (treeKey !== FILES.treeKey) { FILES.treeKey = treeKey; drawTree(); }
    view(FILES.path);
}
function revealPath(p) {
  const parts = p.split("/"); for (let i = 1; i < parts.length; i++) { const k = parts.slice(0, i).join("/") + "/"; FILES.open.add(k); FILES.open.delete("!" + k); }
}
function openFile(p) {
    revealPath(p); FILES.manual = true; FILES.path = p; FILES.shown = null; FILES.page = 0; drawTree(); view(p);
}
function drawTree() {
    const tree = Object.create(null), focused = document.activeElement?.dataset.path;
    for (const p of Object.keys(FILES.files)) { let node = tree; const parts = p.split("/"); parts.forEach((x, i) => { if (i === parts.length - 1) node[x] = p; else node = node[x + "/"] ||= Object.create(null); }); }
  const rows = [], walk = (node, depth, prefix) => {
        const keys = Object.keys(node).sort((a, b) => (a === ".jig/") - (b === ".jig/") || (b.endsWith("/") - a.endsWith("/")) || a.localeCompare(b));
    for (const k of keys) {
            const r = el("button", "fn" + (k.endsWith("/") ? " dir" : "") + (node[k] === FILES.path ? " on" : ""));
            r.dataset.path = prefix + k; r.style.paddingLeft = 8 + depth * 14 + "px";
      if (k.endsWith("/")) {
        const key = prefix + k, open = FILES.open.has(key) || (depth === 0 && k !== ".jig/" && !FILES.open.has("!" + key));
                r.setAttribute("aria-expanded", String(open));
        r.append(el("span", "ic", open ? "▾" : "▸"), document.createTextNode(k.slice(0, -1)));
        r.onclick = () => { if (open) { FILES.open.delete(key); FILES.open.add("!" + key); } else { FILES.open.add(key); FILES.open.delete("!" + key); } drawTree(); };
        rows.push(r); if (open) walk(node[k], depth + 1, key);
      } else {
        r.append(el("span", "ic", "·"), document.createTextNode(k)); r.title = `${node[k]} · ${kb(FILES.files[node[k]])}`;
        if (node[k] === FILES.path) r.setAttribute("aria-current", "true");
        r.onclick = () => openFile(node[k]); rows.push(r);
      }
    }
  };
  walk(tree, 0, "");
  const st = $("ftree").scrollTop; $("ftree").replaceChildren(...(rows.length ? rows : [el("div", "empty", "No files yet")])); $("ftree").scrollTop = st;
    if (focused) rows.find(r => r.dataset.path === focused)?.focus({preventScroll: true});
}
async function view(path, page = null) {
  if (!path || FILES.view !== path) stopMovie();
    if (!path) { FILES.viewId++; Object.assign(FILES, {shown: null, text: "", image: null, pages: []}); $("fpath").textContent = $("fsize").textContent = ""; $("fmode").hidden = $("fraw").hidden = true; $("fbody").replaceChildren(); return; }
    const key = [path, FILES.files[path], FILES.versions[path]].join(":"); if (page == null && FILES.shown === key) return;
    const reload = page == null;
    if (reload && FILES.view === path && FILES.page > 0 && FILES.pages[FILES.page] < FILES.files[path]) page = FILES.page;
    const pages = page == null ? [0] : FILES.pages, offset = pages[page || 0];
    const id = ++FILES.viewId; FILES.shown = key;
    if (FILES.view !== path) { $("fpath").textContent = path; $("fsize").textContent = ""; $("fmode").hidden = $("fraw").hidden = true; $("fbody").replaceChildren(); }
    let d; try { d = await (await fetch(fileUrl(path, offset ? "&offset=" + offset : ""))).json(); }
    catch (e) { d = {ok: false, error: "Preview unavailable. Select the file to retry."}; }
    if (FILES.viewId !== id || FILES.path !== path || FILES.root !== route.root || !ME) return;
  const same = FILES.view === path, st = $("fbody").scrollTop;
    Object.assign(FILES, {view: path, text: "", next: null, image: null, video: null, info: null, pages, page: page || 0});
    if (!d.ok) { FILES.shown = null; FILES.next = null; FILES.info = d.error; }
    else if (d.video) FILES.video = fileUrl(path, "&media=1&v=" + encodeURIComponent(FILES.versions[path] || ""));
    else if (d.binary) FILES.info = "Download this file to open it."; else if (d.image) FILES.image = `data:${d.mime};base64,${d.image}`;
    else { FILES.text = d.text; FILES.next = d.next; }
    $("fpath").title = $("fpath").textContent = path; $("fsize").textContent = d.ok ? kb(d.size) : "";
  drawFile();
    $("fbody").scrollTop = reload && same ? st : 0;
}
function drawFile() {
  stopMovie();
  const path = FILES.view, lang = langOf(path), isMd = lang === "md", nodes = [], body = $("fbody");
  $("fmode").hidden = !isMd || !!FILES.info; for (const b of $("fmode").children) b.classList.toggle("on", b.dataset.mode === FILES.mode);
    $("fraw").hidden = false; $("fraw").href = fileUrl(path, "&raw=1");
  const prose = isMd && FILES.mode === "preview" && !FILES.info;
  if (FILES.info) nodes.push(el("div", "finfo", FILES.info));
  else if (FILES.video) {
    const player = el("video", "movie");
    player.controls = true; player.playsInline = true; player.preload = "metadata";
    player.setAttribute("aria-label", `Play ${path}`);
    player.onerror = () => player.replaceWith(el("div", "finfo", "Preview unavailable. Download this film to open it in a local player."));
    player.src = FILES.video; nodes.push(player);
  }
  else if (FILES.image) { const img = el("img", "fimg"); img.src = FILES.image; img.alt = path; nodes.push(img); }
  else if (prose) { const d = el("div", "md"); d.append(md(FILES.text, path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "")); nodes.push(d); }
  else {
    const text = FILES.text.replace(/\r\n?/g, "\n").replace(/\n$/, ""), n = text.split("\n").length, box = el("div", "code"), src = el("pre", "src");
    src.append(highlight(text, lang)); box.append(el("pre", "gut", Array.from({length: n}, (_, i) => i + 1).join("\n")), src); nodes.push(box);
  }
    if (FILES.page > 0) {
        const back = el("button", "btn more-btn", "‹ Previous page");
        back.onclick = () => view(path, FILES.page - 1); nodes.unshift(back);
    }
    if (FILES.next != null) {
        const b = el("button", "btn more-btn", `Next page · ${kb(Math.max(0, FILES.files[path] - FILES.next))} left`);
        b.onclick = () => { busy(b, true, "Loading…"); FILES.pages[FILES.page + 1] = FILES.next; view(path, FILES.page + 1); }; nodes.push(b);
  }
  body.className = "fbody" + (prose ? " prose" : ""); body.replaceChildren(...nodes);
}

// ------------------------------------------------------------------ reading files: syntax colours and Markdown
const R = String.raw, Q = R`"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'`, BLOCK = R`\/\*[\s\S]*?(?:\*\/|$(?![\s\S]))`;
const LANG = {py: "py", pyw: "py", pyi: "py", js: "js", mjs: "js", cjs: "js", jsx: "js", ts: "js", tsx: "js", json: "json", jsonl: "json", ipynb: "json",
  c: "c", h: "c", cc: "c", cpp: "c", cxx: "c", hpp: "c", cs: "c", go: "go", rs: "rs", java: "java", kt: "java", kts: "java", scala: "java", swift: "java",
  sh: "sh", bash: "sh", zsh: "sh", dockerfile: "sh", makefile: "sh", mk: "sh", bat: "sh", cmd: "sh", rb: "sh", pl: "sh", ps1: "ps", psm1: "ps", sql: "sql",
  html: "html", htm: "html", xml: "html", svg: "html", vue: "html", xaml: "html", csproj: "html", css: "css", scss: "css", less: "css",
  yml: "yaml", yaml: "yaml", toml: "ini", ini: "ini", cfg: "ini", conf: "ini", env: "ini", properties: "ini", gitignore: "ini", editorconfig: "ini",
  md: "md", markdown: "md", diff: "diff", patch: "diff", python: "py", javascript: "js", typescript: "js", shell: "sh", powershell: "ps", rust: "rs", golang: "go", "c++": "c", csharp: "c"};
const langOf = p => { const n = (p || "").split("/").pop().toLowerCase(); return LANG[n.includes(".") ? n.split(".").pop() : n] || ""; };
const CLIKE = [[R`\/\/.*|` + BLOCK, "c"], [Q + R`|\x60(?:[^\x60\\]|\\[\s\S])*\x60`, "s"]];
const GRAMMAR = {
  py: [[R`[rRbBuUfF]{0,2}(?:"{3}[\s\S]*?(?:"{3}|$(?![\s\S]))|'{3}[\s\S]*?(?:'{3}|$(?![\s\S])))`, "s"], [R`#.*`, "c"], [R`[rRbBuUfF]{0,2}(?:` + Q + ")", "s"], [R`@[\w.]+`, "d"]],
  js: CLIKE, go: CLIKE, java: CLIKE, rs: [[R`\/\/.*|` + BLOCK, "c"], [R`"(?:[^"\\]|\\[\s\S])*"`, "s"]], c: [...CLIKE, [R`^\s*#\s*\w+`, "d"]],
  sh: [[R`#.*`, "c"], [Q, "s"], [R`\$\{?[\w@#?*!-]+\}?`, "v"]], ps: [[R`<#[\s\S]*?(?:#>|$(?![\s\S]))|#.*`, "c"], [Q, "s"], [R`\$[\w:]+`, "v"]],
  sql: [[R`--.*|` + BLOCK, "c"], [Q, "s"]], json: [[R`"(?:[^"\\\n]|\\.)*"(?=\s*:)`, "p"], [Q, "s"]],
  yaml: [[R`#.*`, "c"], [R`^[ \t-]*[^\s:#'"-][^:#\n]*?(?=:(?:\s|$))`, "p"], [Q, "s"]], ini: [[R`^\s*[#;].*`, "c"], [R`^\s*\[[^\]\n]*\]`, "k"], [R`^\s*[\w.\-"]+(?=\s*[=:])`, "p"], [Q, "s"]],
  css: [[BLOCK, "c"], [Q, "s"], [R`#[\da-fA-F]{3,8}\b`, "n"], [R`[\w-]+(?=\s*:[^;{}]*[;}])`, "p"], [R`[.#][\w-]+|@[\w-]+`, "f"]],
  html: [[R`<\!--[\s\S]*?(?:--\>|$(?![\s\S]))`, "c"], [R`<\/?[\w:.-]+|\/?>`, "t"], [R`[\w:.-]+(?==)`, "a"], [Q, "s"]],
  md: [[R`^ {0,3}#{1,6} .*`, "k"], [R`^ {0,3}(?:\x60{3,}|~{3,}).*`, "c"], [R`\x60[^\x60\n]+\x60`, "s"], [R`^\s*(?:[-*+]|\d+[.)])\s(?:\[[ xX]\])?`, "d"], [R`!?\[[^\]\n]*\]\([^)\n]*\)`, "f"]],
  diff: [[R`^(?:diff|index|---|\+\+\+) .*`, "c"], [R`^\+.*`, "o"], [R`^-.*`, "r"], [R`^@@.*`, "d"]],
};
const WORDS = {
  py: "False None True and as assert async await break case class continue def del elif else except finally for from global if import in is lambda match nonlocal not or pass raise return try while with yield",
  js: "abstract as async await break case catch class const continue debugger declare default delete do else enum export extends false finally for from function get if implements import in instanceof interface let new null of private protected public readonly return set static super switch this throw true try type typeof undefined var void while yield",
  c: "auto bool break case catch char class const constexpr continue default delete do double else enum explicit extern false float for friend goto if inline int long namespace new nullptr operator override private protected public return short signed sizeof static struct switch template this throw true try typedef typename union unsigned using virtual void volatile while string var foreach in out ref",
  go: "break case chan const continue default defer else fallthrough false for func go goto if import interface map nil package range return select struct switch true type var",
  rs: "as async await break const continue crate dyn else enum extern false fn for if impl in let loop match mod move mut pub ref return self Self static struct super trait true type unsafe use where while",
  java: "abstract assert boolean break byte case catch char class const continue default do double else enum extends false final finally float for fun if implements import instanceof int interface is long new null object override package private protected public return short static super switch this throw throws true try val var void when while",
  sh: "if then else elif fi case esac for while until do done in function return exit export local readonly set unset shift echo cd source alias sudo",
  ps: "begin break catch class continue do else elseif end exit filter finally for foreach function if in param process return switch throw try until while",
  sql: "add all alter and as asc between by case create default delete desc distinct drop else end exists foreign from group having in index inner insert into is join key left like limit not null offset on or order outer primary references right select set table then union unique update values view when where with",
  json: "true false null", yaml: "true false null yes no on off", css: "important",
};
const KEYS = {}, BUILTIN = new Set("print len range str int float list dict set tuple open super isinstance self cls console document window require module exports Math JSON Object Array Promise String Number".split(" "));
const DEFINES = new Set(["def", "class", "function", "fn", "func", "struct", "interface", "trait", "enum", "type", "fun"]);
function highlight(text, lang) {
  const frag = document.createDocumentFragment(), rules = GRAMMAR[lang];
  if (!rules || text.length > 800000) { frag.append(text); return frag; }
  const words = KEYS[lang] ||= new Set((WORDS[lang] || "").split(" ").filter(Boolean)), n = rules.length;
  const re = new RegExp(rules.map(([s]) => `(${s})`).join("|") + R`|(\b(?:0[xX][\da-fA-F_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?)\b)|([A-Za-z_$][\w$]*)`, "gm");
  let last = 0, m, prev = "", plain = "";
  const put = (cls, s) => { if (plain) { frag.append(plain); plain = ""; } const e = document.createElement("span"); e.className = "t-" + cls; e.textContent = s; frag.append(e); };
  while ((m = re.exec(text))) {
    if (!m[0]) { re.lastIndex++; continue; }
    plain += text.slice(last, m.index); last = re.lastIndex;
    let g = 1; while (m[g] === undefined) g++;
    const s = m[0];
    if (g <= n) { put(rules[g - 1][1], s); prev = ""; }
    else if (g === n + 1) put("n", s);
    else {
      if (words.has(lang === "sql" ? s.toLowerCase() : s)) put("k", s);
      else if (DEFINES.has(prev) || text[last] === "(") put("f", s);
      else if (BUILTIN.has(s)) put("b", s);
      else plain += s;
      prev = s;
    }
  }
  plain += text.slice(last); if (plain) frag.append(plain);
  return frag;
}
const LIST = /^( {0,3})([-*+]|\d{1,9}[.)])\s+(.*)$/;
function md(src, base) {
  const frag = document.createDocumentFragment(); blocks(src.replace(/\r\n?/g, "\n").split("\n"), frag, base); return frag;
}
function blocks(lines, parent, base) {
  const para = [];
  const flush = () => { if (para.length) { const p = el("p"); inline(para.join("\n"), p, base); parent.append(p); para.length = 0; } };
  const starts = l => /^ {0,3}(#{1,6}\s|```|~~~|>|([-*_])(\s*\2){2,}\s*$)/.test(l);
  for (let i = 0; i < lines.length;) {
    const line = lines[i]; let m;
    if (!line.trim()) { flush(); i++; continue; }
    if ((m = /^ {0,3}(`{3,}|~{3,})\s*([^\s`]*)/.exec(line))) {
      flush(); const body = []; i++;
      while (i < lines.length && !lines[i].trimStart().startsWith(m[1])) body.push(lines[i++]);
      i++; const pre = el("pre"), code = el("code"); code.append(highlight(body.join("\n"), LANG[m[2].toLowerCase()] || m[2].toLowerCase())); pre.append(code); parent.append(pre); continue;
    }
    if ((m = /^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line))) { flush(); const h = el("h" + m[1].length); inline(m[2], h, base); parent.append(h); i++; continue; }
    if (/^ {0,3}([-*_])(\s*\1){2,}\s*$/.test(line)) { flush(); parent.append(el("hr")); i++; continue; }
    if (/^ {0,3}>/.test(line)) {
      flush(); const body = []; while (i < lines.length && /^ {0,3}>/.test(lines[i])) body.push(lines[i++].replace(/^ {0,3}> ?/, ""));
      const q = el("blockquote"); blocks(body, q, base); parent.append(q); continue;
    }
    if (line.includes("|") && /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/.test(lines[i + 1] || "") && (lines[i + 1] || "").includes("-")) {
      flush(); const cells = l => l.trim().replace(/^\|/, "").replace(/\|$/, "").split(/(?<!\\)\|/).map(c => c.trim().replace(/\\\|/g, "|"));
      const align = cells(lines[i + 1]).map(c => c.endsWith(":") ? (c.startsWith(":") ? "center" : "right") : "");
      const row = (l, tag) => { const tr = el("tr"); cells(l).forEach((c, k) => { const td = el(tag); if (align[k]) td.style.textAlign = align[k]; inline(c, td, base); tr.append(td); }); return tr; };
      const t = el("table"), head = el("thead"), tb = el("tbody"), wrap = el("div", "tablewrap"); head.append(row(line, "th")); i += 2;
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) tb.append(row(lines[i++], "td"));
      t.append(head, tb); wrap.append(t); parent.append(wrap); continue;
    }
    if ((m = LIST.exec(line))) {
      flush(); const ordered = /\d/.test(m[2]), list = el(ordered ? "ol" : "ul"); if (ordered && parseInt(m[2]) !== 1) list.start = parseInt(m[2]);
      let mm;
      while (i < lines.length && (mm = LIST.exec(lines[i])) && /\d/.test(mm[2]) === ordered) {
        const ind = mm[1].length + mm[2].length + 1, body = [mm[3]]; i++;
        while (i < lines.length) {
          const l = lines[i];
          if (!l.trim()) { if (/^\s{2,}\S/.test(lines[i + 1] || "")) { body.push(""); i++; continue; } break; }
          if (/^\s{2,}/.test(l)) { body.push(l.replace(new RegExp(`^ {0,${ind}}`), "")); i++; continue; }
          if (LIST.test(l) || starts(l)) break;
          body.push(l); i++;
        }
        const li = el("li"), task = /^\[([ xX])\]\s+/.exec(body[0]);
        if (task) { body[0] = body[0].slice(task[0].length); li.className = "task"; li.append(el("span", "box" + (task[1] !== " " ? " on" : ""))); }
        const box = task ? el("div") : li;
        const sub = body.findIndex((l, k) => k && (!l.trim() || LIST.test(l) || starts(l)));
        inline((sub < 0 ? body : body.slice(0, sub)).join("\n"), box, base); if (sub >= 0) blocks(body.slice(sub), box, base);
        if (task) li.append(box);
        list.append(li);
        if (!lines[i]?.trim() && LIST.test(lines[i + 1] || "")) i++;
      }
      parent.append(list); continue;
    }
    if (/^( {4}|\t)/.test(line) && !para.length) {
      const body = []; while (i < lines.length && (/^( {4}|\t)/.test(lines[i]) || !lines[i].trim())) body.push(lines[i++].replace(/^( {4}|\t)/, ""));
      parent.append(el("pre", "", body.join("\n").replace(/\s+$/, ""))); continue;
    }
    if (para.length && starts(line)) flush();
    para.push(line); i++;
  }
  flush();
}
const INLINE = /(`+)([\s\S]*?[^`])\1(?!`)|!\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)|\[((?:[^\[\]]|\[[^\]]*\])+)\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)|<(https?:\/\/[^>\s]+)>|(?<![\w*])(\*\*|__)(?=\S)([\s\S]*?\S)\8(?![\w*])|(?<![\w*])(\*|_)(?=[^\s*])([\s\S]*?[^\s*])\10(?![\w*])|~~(?=\S)([\s\S]*?\S)~~|(https?:\/\/[^\s<>()]+[^\s<>().,;:!?'"*_])|( {2,}|\\)\n/g;
const unescape = s => s.replace(/\\([\\`*_{}\[\]()#+\-.!|~<>])/g, "$1");
function inline(s, parent, base) {
  const re = new RegExp(INLINE.source, "g"); let last = 0, m;
  while ((m = re.exec(s))) {
    if (m.index > last) parent.append(unescape(s.slice(last, m.index)));
    last = re.lastIndex;
    if (m[1]) parent.append(el("code", "", m[2].replace(/^ ([\s\S]*) $/, "$1")));
    else if (m[4] !== undefined) parent.append(image(m[3], m[4], base));
    else if (m[6] !== undefined) { const a = link(m[6], base); inline(m[5], a, base); parent.append(a); }
    else if (m[7] || m[13]) { const a = link(m[7] || m[13], base); a.textContent = m[7] || m[13]; parent.append(a); }
    else if (m[8] || m[10]) { const b = el(m[8] ? "strong" : "em"); inline(m[8] ? m[9] : m[11], b, base); parent.append(b); }
    else if (m[12] !== undefined) { const b = el("del"); inline(m[12], b, base); parent.append(b); }
    else parent.append(el("br"));
  }
  if (last < s.length) parent.append(unescape(s.slice(last)));
}
function inProject(base, href) {
  let rel; try { rel = decodeURIComponent(href.split(/[?#]/)[0]); } catch (e) { return null; }
  if (!rel || /^[a-z][\w+.-]*:/i.test(rel)) return null;
  const parts = rel.startsWith("/") ? [] : base.split("/").filter(Boolean);
  for (const x of rel.split("/")) { if (x === "..") parts.pop(); else if (x && x !== ".") parts.push(x); }
  const p = parts.join("/");
    return Object.hasOwn(FILES.files, p) ? p : null;
}
function link(href, base) {
  if (/^(https?:|mailto:)/i.test(href)) { const a = el("a"); a.href = href; a.target = "_blank"; a.rel = "noopener noreferrer"; a.title = href; return a; }
  const p = inProject(base, href), a = el("span", p ? "lnk" : "");
  if (p) { a.title = p; a.tabIndex = 0; a.onclick = () => openFile(p); a.onkeydown = e => { if (e.key === "Enter") openFile(p); }; }
  return a;
}
function image(alt, src, base) {
  const p = inProject(base, src);
  if (!p || !/\.(png|jpe?g|gif|webp|svg|ico|bmp)$/i.test(p)) { const a = link(src, base); a.textContent = "🖼 " + (alt || src); return a; }
  const img = el("img"); img.alt = alt;
  fetch(fileUrl(p)).then(r => r.json()).then(d => { if (d.image) img.src = `data:${d.mime};base64,${d.image}`; }).catch(() => {});
  return img;
}
function tick() {
  const M = S && S.mission; if (!M || route.page !== "view") return;
  const st = M.state || {}, live = M.status === "running";
    const wait = pauseOf(st.doing);
        let time = live && st.since ? clock(now() - st.since) : "";
        if (time && wait) {
        const left = Math.ceil(st.since + wait.delay - now());
                time = left > 0 ? `Retry in ${clock(left)}` : "Retry due";
        }
        $("timer").textContent = time; $("timer").hidden = !time;
}
function render() {
  if (route.page === "settings") return loadSettings();
  if (!S) return;
  if (route.page === "create") return renderCreate();
    if (route.page === "view") {
        renderList();
        if (S.mission?.root === route.root) return mission(S.mission);
        return show("loading");
    }
  renderHome();
}

// ------------------------------------------------------------------ talking to jig
function parseRoute() {
  const h = location.hash.replace(/^#\/?/, "");
  if (h === "new" && !ME?.readonly) route = {page: "create"};
  else if (h === "settings" && ME?.can_configure) route = {page: "settings"};
  else if (/^(m|dl)\//.test(h)) route = {page: "view", root: decodeURIComponent(h.slice(h.indexOf("/") + 1)), download: h.startsWith("dl/")};
  else route = {page: "home"};
}
async function api(path, body) {
  try {
    const r = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json", "X-Jig-Token": ME ? ME.csrf : ""}, body: JSON.stringify(body || {})});
    if (r.status === 401 || r.status === 403) { signedOut(); return {ok: false, error: "sign in again"}; }
    return await r.json();
  } catch (e) { return {ok: false, error: "jig is not answering"}; }
}
async function refresh() {
  if (!ME) return;
    const id = ++generation;
  try {
    const r = await fetch("api/state" + (route.page === "view" ? "?root=" + encodeURIComponent(route.root) : ""));
        if (id !== generation) return;
    if (r.status === 401) return signedOut();
    if (!r.ok) throw new Error(r.status);
        const data = await r.json(); if (id !== generation) return;
        S = data; skew = S.now - Date.now() / 1000; $("off").hidden = true;
    if (route.page === "view" && !S.mission) {
    toast(route.download ? "Only the owner or an administrator can download this wish" : "No such wish, or it is not yours", true);
      location.replace("#/"); return;
    }
    if (route.download) { location.replace("#/m/" + encodeURIComponent(route.root)); location.assign("api/download?root=" + encodeURIComponent(route.root)); toast("Downloading " + S.mission.name + ".zip"); }
    render();
    } catch (e) { if (id === generation) $("off").hidden = false; }
}
let pollId = 0;
async function poll() {
    clearTimeout(timer);
    const id = ++pollId;
    if (!ME || (S && (document.hidden || route.page === "create" || route.page === "settings"))) return;
    await refresh();
    if (ME && id === pollId && !document.hidden && route.page !== "create" && route.page !== "settings") {
        const active = route.page === "view" ? S?.mission?.status === "running" : S?.missions.some(m => m.status === "running");
        timer = setTimeout(poll, !S || active ? 2000 : 10000);
    }
}
document.addEventListener("visibilitychange", poll);
function signedOut() {
    generation++; ME = null; S = null; clearTimeout(timer); filter = "all";
    releasePreview(); $("q").value = "";
    for (const k in keys) delete keys[k];
    resetForm(); closeDialogs(); document.title = "Sign in · jig";
    if ($("proj").classList.contains("full")) $("ffull").click();
    show("loading");
  $("app").hidden = true; $("login").hidden = false; $("lgo").disabled = false; $("lgo").textContent = "Sign in";
  setTimeout(() => ($("lemail").readOnly ? $("lpass") : $("lemail")).focus(), 50);
}
async function boot() {
  try {
    const r = await fetch("api/me");
    if (r.status === 401) return signedOut();
    ME = await r.json();
  } catch (e) { $("off").hidden = false; setTimeout(boot, 3000); return; }
  $("login").hidden = true; $("app").hidden = false;
  $("meemail").textContent = ME.local ? "Local workspace" : ME.email;
  $("avatar").textContent = ME.local ? "JG" : ME.email.slice(0, 2).toUpperCase();
  $("new").hidden = $("adelete").hidden = !!ME.readonly;
  $("readmode").hidden = !ME.readonly;
  $("settingsbtn").hidden = !ME.can_configure;
  $("logout").hidden = !!ME.local;
  if (ME.local) $("merole").textContent = `Local · ${ME.harness || "machine setup"}${ME.key ? " · gateway" : ""}`;
  else if (ME.admin) $("merole").textContent = "Administrator";
  else $("merole").textContent = ME.key ? `Gateway key · ${ME.models.length} model${ME.models.length === 1 ? "" : "s"}` : "this machine's setup";
  $("merole").className = ME.admin && !ME.local ? "admin" : "";
    $("listhead").textContent = ME.admin && !ME.local ? "All wishes" : "Your wishes";
    $("cname").placeholder = ME.admin ? "Weekly review, or a full path" : "Weekly review";
  models($("cmodel"), ME.models, ME.model);
  parseRoute();
  if (route.page === "settings") loadSettings();
  else poll();
}
const isAdmin = v => {
  v = v.normalize("NFKC").replaceAll("。", ".").trim().toLowerCase();
  if (v === "admin") return true;
  if (v && DOMAIN && !v.includes("@")) v += "@" + DOMAIN;
  return v === ADMIN;
};
if (document.body.dataset.access === "admin-view") {
  $("lemail").value = ADMIN;
  $("lemail").readOnly = true;
  $("lpwrap").hidden = false;
  document.querySelector(".lcard h1").textContent = "Administrator sign-in";
  document.querySelector(".lfoot").textContent = "Read-only access to all wishes.";
}
$("lemail").oninput = () => {
  $("lpwrap").hidden = !isAdmin($("lemail").value);
  if ($("lpwrap").hidden) $("lpass").value = "";
  $("lerr").textContent = "";
};
$("lform").onsubmit = async e => {
  e.preventDefault();
  const email = $("lemail").value.trim(); if (!email) return $("lemail").focus();
  if (isAdmin(email) && !$("lpass").value) { $("lpwrap").hidden = false; return $("lpass").focus(); }
  busy($("lgo"), true, "Signing in…"); $("lerr").textContent = "";
  const password = isAdmin(email) || !$("lpwrap").hidden ? $("lpass").value : "";
  let d; try { d = await (await fetch("api/login", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({email, password})})).json(); }
  catch (x) { d = {ok: false, error: "jig is not answering"}; }
  busy($("lgo"), false);
  if (d.ok) { $("lpass").value = ""; return boot(); }
  if (d.password) { $("lpwrap").hidden = false; $("lpass").focus(); }
  $("lerr").textContent = d.error === "password" ? "" : d.error;
};
$("logout").onclick = async () => { await api("api/logout"); signedOut(); };
$("q").oninput = () => S && (route.page === "home" ? renderHome() : renderList());
$("clearfilters").onclick = () => { filter = "all"; $("q").value = ""; renderHome(); };
for (const id of ["new", "new3"]) $(id).onclick = () => { location.hash = "#/new"; };
$("cname").oninput = () => { $("cerr").textContent = ""; renderCreate(); };

// ------------------------------------------------------------------ starting from a project of one's own
const SRC = {kind: "empty", files: null, zip: null, label: "", sub: ""}, PICKS = [$("cpickfiles"), $("cpickdir")];
let KIND = "auto";
for (const [id, label] of Object.entries(TYPES)) {
    const b = el("button", "", label); b.type = "button"; b.dataset.kind = id; $("ckind").append(b);
    $("mkind").append(new Option(label, id));
}
function resetForm() {
    KIND = "auto"; Object.assign(SRC, {kind: "empty", files: null, zip: null, label: "", sub: ""});
    for (const id of ["cname", "cgoal", "ccriteria", "cfolder", "cfiles", "cdir", "mgoal"]) $(id).value = "";
    $("creviews").value = "3";
    $("cgates").open = false; $("cerr").textContent = "";
}
const SKIP = new Set([".jig", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox"]);
const UPLOAD_MAX = 2 * 1024 ** 3;
function pick(files, zip, top, loose = false) {
  Object.assign(SRC, {files: null, zip: null, label: "", sub: ""}); $("cerr").textContent = "";
  if (files) {
    const venvs = files.filter(f => /(^|\/)pyvenv\.cfg$/.test(f.path)).map(f => f.path.slice(0, -"pyvenv.cfg".length));
    files = files.filter(f => !f.path.split("/").slice(0, -1).some(p => SKIP.has(p)) && !venvs.some(v => f.path.startsWith(v)));
    const size = files.reduce((a, f) => a + f.file.size, 0);
    if (!files.length) $("cerr").textContent = "That folder holds no files to start from";
    else if (size > UPLOAD_MAX || files.length > 60000) $("cerr").textContent = `${files.length} files, ${kb(size)}: too big to upload (2 GB and 60,000 files at most)`;
        else if (new Set(files.map(f => f.path)).size !== files.length) $("cerr").textContent = "Choose files with distinct names";
        else Object.assign(SRC, {files, label: loose ? files.slice(0, 3).map(f => f.path).join(", ") + (files.length > 3 ? "…" : "") : top + "/",
            sub: `${files.length} file${files.length === 1 ? "" : "s"} · ${kb(size)}`});
  } else if (zip) {
    if (zip.size > UPLOAD_MAX) $("cerr").textContent = "That zip is bigger than 2 GB";
    else Object.assign(SRC, {zip, label: zip.name, sub: kb(zip.size)});
  }
    if (SRC.label && !$("cname").value.trim()) $("cname").value = top.replace(/\.zip$/i, "").replace(/[^\p{L}\p{N}._ -]+/gu, "-").replace(/^[^\p{L}\p{N}]+/u, "").replace(/\.{2,}/g, "-").slice(0, 64).replace(/[. ]+$/, "");
  if (route.page === "create") renderCreate();
}
function pickFiles(files) {
    if (!files.length) return;
    if (files.length === 1 && /\.zip$/i.test(files[0].name)) return pick(null, files[0], files[0].name);
    pick(files.map(file => ({path: file.name, file})), null, files[0].name.replace(/\.[^.]+$/, ""), true);
}
$("csrc").onclick = e => { const b = e.target.closest("button"); if (!b) return; SRC.kind = b.dataset.src; $("cerr").textContent = ""; renderCreate(); if (SRC.kind === "folder") $("cfolder").focus(); };
$("ckind").onclick = e => { const b = e.target.closest("button"); if (b) { KIND = b.dataset.kind; renderCreate(); } };
PICKS[0].onclick = () => $("cfiles").click();
PICKS[1].onclick = () => $("cdir").click();
$("cdir").onchange = () => {
  const fs = [...$("cdir").files];
  if (fs.length) pick(fs.map(f => ({path: f.webkitRelativePath.split("/").slice(1).join("/"), file: f})), null, fs[0].webkitRelativePath.split("/")[0]);
  $("cdir").value = "";
};
$("cfiles").onchange = () => { pickFiles([...$("cfiles").files]); $("cfiles").value = ""; };
async function walk(entry, prefix, out) {
  if (entry.isFile) { out.push({path: prefix + entry.name, file: await new Promise((ok, no) => entry.file(ok, no))}); return; }
  const reader = entry.createReader(), all = []; let batch;
  do { batch = await new Promise((ok, no) => reader.readEntries(ok, no)); all.push(...batch); } while (batch.length);
  if (all.some(e => e.isFile && e.name === "pyvenv.cfg")) return;
  for (const e of all) if (!(e.isDirectory && SKIP.has(e.name))) await walk(e, prefix + entry.name + "/", out);
}
$("cdrop").ondragover = e => { e.preventDefault(); $("cdrop").classList.add("over"); };
$("cdrop").ondragleave = () => $("cdrop").classList.remove("over");
$("cdrop").ondrop = async e => {
  e.preventDefault(); $("cdrop").classList.remove("over");
  const entries = [...e.dataTransfer.items].map(i => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
    if (entries.every(item => item.isFile)) return pickFiles([...e.dataTransfer.files]);
  if (entries.length === 1 && entries[0].isDirectory) {
    $("cdroptitle").textContent = "Reading the folder…"; const out = [];
    try { await walk(entries[0], "", out); } catch (x) { $("cerr").textContent = "Cannot read that folder"; return renderCreate(); }
    return pick(out.map(f => ({path: f.path.split("/").slice(1).join("/"), file: f.file})), null, entries[0].name);
  }
    $("cerr").textContent = "Drop files together, or a single folder or ZIP";
};
const CRC = new Uint32Array(256).map((_, n) => { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1; return c >>> 0; });
const put = (view, fields) => fields.forEach(([o, v, w]) => w === 4 ? view.setUint32(o, v, true) : view.setUint16(o, v, true));
async function zipOf(files, progress) {
  const parts = [], central = [], enc = new TextEncoder(); let off = 0, n = 0;
  for (const {path, file} of files) {
    const name = enc.encode("inputs/" + path), h = new DataView(new ArrayBuffer(30)), d = new DataView(new ArrayBuffer(46));
    let c = ~0;
    for (let at = 0; at < file.size; at += 1048576) {
        const data = new Uint8Array(await file.slice(at, at + 1048576).arrayBuffer());
        for (let i = 0; i < data.length; i++) c = CRC[(c ^ data[i]) & 255] ^ (c >>> 8);
    }
    c = ~c >>> 0;
    put(h, [[0, 0x04034b50, 4], [4, 20], [6, 0x800], [12, 0x21], [14, c, 4], [18, file.size, 4], [22, file.size, 4], [26, name.length]]);
    put(d, [[0, 0x02014b50, 4], [4, 20], [6, 20], [8, 0x800], [14, 0x21], [16, c, 4], [20, file.size, 4], [24, file.size, 4], [28, name.length], [42, off, 4]]);
    parts.push(h, name, file); central.push(d, name); off += 30 + name.length + file.size;
    if (++n % 25 === 0) progress(n);
  }
  const size = central.reduce((a, x) => a + x.byteLength, 0), end = new DataView(new ArrayBuffer(22));
  put(end, [[0, 0x06054b50, 4], [8, files.length], [10, files.length], [12, size, 4], [16, off, 4]]);
  return new Blob([...parts, ...central, end], {type: "application/zip"});
}
function upload(blob, progress) {
  return new Promise(done => {
    const x = new XMLHttpRequest(); x.open("POST", "api/upload"); x.setRequestHeader("Content-Type", "application/zip"); x.setRequestHeader("X-Jig-Token", ME.csrf);
    x.upload.onprogress = e => e.lengthComputable && progress(e.loaded / e.total);
    x.onload = () => { if (x.status === 403) signedOut(); try { done(JSON.parse(x.responseText)); } catch (e) { done({ok: false, error: `the upload failed (HTTP ${x.status})`}); } };
    x.onerror = () => done({ok: false, error: "the upload did not get through"}); x.send(blob);
  });
}
async function create() {
    const name = $("cname").value.trim(), goal = $("cgoal").value.trim(), criteria = $("ccriteria").value.trim(), btn = $("cgo");
    const body = {name, goal: criteria ? `${goal}\n\nAcceptance criteria:\n${criteria}` : goal, model: $("cmodel").value, kind: KIND, reviews: Number($("creviews").value) || 3};
  if (btn.disabled) return;
    const invalid = (id, text) => { $("cerr").textContent = text; $(id).focus(); };
    if (!goal) return invalid("cgoal", "Describe the result you need");
    if (!name) return invalid("cname", "Give your wish a name");
    if (SRC.kind === "folder" && !(body.source = $("cfolder").value.trim())) return invalid("cfolder", "Enter a folder path");
    $("cerr").textContent = "";
  if (SRC.kind === "upload") {
        if (!SRC.files && !SRC.zip) return invalid("cpickfiles", "Choose files, a folder or a ZIP first");
    const say = t => btn.lastChild.textContent = t;
    busy(btn, true, "Packing…");
        try {
            const files = SRC.files;
            const blob = SRC.zip || await zipOf(files, k => say(`Packing ${k} of ${files.length} files…`));
            const u = await upload(blob, f => say(`Uploading ${Math.floor(100 * f)}%…`));
            if (!u.ok) { busy(btn, false); $("cerr").textContent = u.error; return; }
            body.upload = u.id; say("Unpacking…");
        } catch (e) { busy(btn, false); $("cerr").textContent = "Cannot read these files. Choose them again."; return; }
  } else busy(btn, true, "Starting…");
  const d = await api("api/start", body); busy(btn, false);
  if (!d.ok) { $("cerr").textContent = d.error; return; }
    resetForm(); filter = "all"; $("q").value = "";
    toast("Wish started"); location.hash = "#/m/" + encodeURIComponent(d.root);
}
$("cgo").onclick = create;
$("create").onkeydown = e => { if (!e.isComposing && e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); create(); } };
$("goalmore").onclick = () => { const closed = $("goal").classList.toggle("clamp"); $("goalmore").textContent = closed ? "Show all" : "Show less"; fitGoal(); };
$("notesbox").ontoggle = () => { keys.notes = null; render(); };
$("runbox").ontoggle = () => { if ($("runbox").open) { delete keys.chart; render(); } };
for (const b of document.querySelectorAll(".tabs button")) b.onclick = () => {
    tab = b.dataset.tab; render();
  const pane = $("p-" + tab); if (pane.dataset.tail) pane.scrollTop = pane.scrollHeight;
};
async function act(path, label, btn) {
  const M = S && S.mission; if (!M) return;
  busy(btn, true); const d = await api(path, {root: M.root}); busy(btn, false);
  d.ok ? toast(label) : toast(d.error, true); setTimeout(refresh, 600);
}
$("aresume").onclick = () => act("api/resume", "Wish resumed", $("aresume"));
$("acancel").onclick = () => { const M = S && S.mission; if (M && confirm(`Stop “${M.name}”? Files are kept. You can resume later.`)) act("api/stop", "Wish stopped", $("acancel")); };
function openDialog(id, mission, field) {
    const box = $(id);
    box._target = {root: mission.root, name: mission.name, goal: mission.revision || mission.goal, live: mission.status === "running"};
    box.showModal(); $(field).focus();
}
function dialogTarget(id) {
    const box = $(id), target = box._target;
    return box.open && target?.root === route.root && S?.mission?.root === route.root ? target : null;
}
function closeDialogs() {
    for (const id of ["modal", "dmodal"]) if ($(id).open) $(id).close();
}
for (const id of ["modal", "dmodal"]) $(id).onclick = e => { if (e.target === $(id)) $(id).close(); };
$("adelete").onclick = () => {
  const M = S && S.mission; if (!M) return;
  $("dtitle").textContent = `Delete “${M.name}”?`;
    $("dtext").textContent = (M.status === "running" ? "This stops the wish first. " : "") + (M.deletes === "folder"
        ? `This permanently deletes ${M.root}, including all project files, Git history and wish records, plus the session transcripts.`
        : `This deletes the .jig records and session transcripts. Your project files stay in ${M.root}.`);
  $("dname").textContent = M.name; $("dconfirm").value = ""; $("dgo").disabled = true; $("derr").textContent = "";
  $("ddl").href = "api/download?root=" + encodeURIComponent(M.root); $("ddl").setAttribute("download", M.name + ".zip");
    openDialog("dmodal", M, "dconfirm");
};
$("dconfirm").oninput = () => { $("dgo").disabled = $("dconfirm").value.trim() !== dialogTarget("dmodal")?.name; };
$("dconfirm").onkeydown = e => { if (!e.isComposing && e.key === "Enter" && !$("dgo").disabled) $("dgo").click(); };
$("dcancel").onclick = () => $("dmodal").close();
$("dgo").onclick = async () => {
    const M = dialogTarget("dmodal"); if (!M || $("dconfirm").value.trim() !== M.name) return;
  busy($("dgo"), true, "Deleting…"); const d = await api("api/delete", {root: M.root}); busy($("dgo"), false);
    if (dialogTarget("dmodal") !== M) return;
  if (!d.ok) { $("derr").textContent = d.error; return; }
    $("dmodal").close(); $("dgo").disabled = true; toast(d.note || "Deleted"); location.hash = "#/";
};
$("fmode").onclick = e => { const b = e.target.closest("button"); if (!b || !FILES.view) return; FILES.mode = b.dataset.mode; drawFile(); };
$("ffull").onclick = () => { const on = $("proj").classList.toggle("full"); $("ffull").textContent = on ? "✕" : "⤢"; document.body.style.overflow = on ? "hidden" : ""; };
$("agoal").onclick = () => {
    const M = S && S.mission; if (!M) return;
    const live = M.status === "running", met = M.status === "met";
    $("mtitle").textContent = live ? "Refine wish" : met ? "Next wish" : "Change wish";
    $("mnote").textContent = live ? "Replaces this wish after the current session. Files stay; planning and acceptance restart."
        : "Keeps this project and its files. Say what comes next, including anything from before that must keep working.";
    $("mgoal").value = met ? "" : M.revision || M.goal; $("merr").textContent = "";
    $("mgo").textContent = live ? "Queue update" : "Start";
    $("mkindwrap").hidden = live; $("mkind").value = M.mode || "auto";
    const own = !M.owner || M.owner === ME.email || ME.local; $("mmodelwrap").hidden = live || !own || !ME.models.length;
  if (own) models($("mmodel"), ME.models, ME.models.includes(M.model) ? M.model : ME.model);
    openDialog("modal", M, "mgoal");
};
$("mcancel").onclick = () => $("modal").close();
document.addEventListener("keydown", e => {
    if (e.key !== "Escape" || e.isComposing) return;
    if (document.querySelector("dialog[open]")) { e.preventDefault(); closeDialogs(); }
    else if ($("proj").classList.contains("full")) $("ffull").click();
});
$("mgo").onclick = async () => {
    const M = dialogTarget("modal"), goal = $("mgoal").value.trim(); if (!M) return; if (!goal) return $("mgoal").focus();
    if (M.live && goal === M.goal) { $("merr").textContent = "Edit the wish before queuing an update"; return; }
    busy($("mgo"), true, M.live ? "Queuing…" : "Starting…");
    const update = M.live ? {after_session: true} : {kind: $("mkind").value, model: $("mmodelwrap").hidden ? "" : $("mmodel").value};
    const d = await api("api/goal", {root: M.root, goal, ...update}); busy($("mgo"), false);
    if (dialogTarget("modal") !== M) return;
  if (!d.ok) { $("merr").textContent = d.error; return; }
    $("modal").close(); toast(M.live ? "Wish update queued" : "Next wish started"); setTimeout(refresh, 600);
};
window.onhashchange = () => {
    if ($("proj").classList.contains("full")) $("ffull").click();
    closeDialogs();
    for (const id of ["reqbox", "notesbox", "runbox"]) $(id).open = false;
    generation++; parseRoute(); for (const k in keys) delete keys[k];
    if (route.root !== FILES.root) {
        releasePreview();
        if (S && S.mission?.root !== route.root) S.mission = null;
    }
    window.scrollTo(0, 0);
    if (route.page === "settings") { loadSettings(); return; }
    if (S) render();
    poll();
};
window.onresize = () => { delete keys.chart; S && render(); if (route.page === "view") fitGoal(); };
setInterval(tick, 1000);
boot();
