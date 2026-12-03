/* BONES site. No libraries, no network calls except reading the two JSON files beside this folder.
   Data from those files is only ever inserted with textContent. The demos are simulations and say so on the page. */
(() => {
"use strict";

const $ = (s, r = document) => r.querySelector(s);
const el = (tag, props = {}, kids = []) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) { if (k === "class") n.className = v; else if (k === "text") n.textContent = v; else n.setAttribute(k, v); }
  for (const c of [].concat(kids)) n.append(c);
  return n;
};
const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
const still = new URLSearchParams(location.search).has("still");

/* ---- SHA-256 (small, synchronous, so nothing depends on a secure context) ---- */
const K = new Uint32Array([0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2]);
function sha256(text) {
  const bytes = new TextEncoder().encode(text);
  const l = bytes.length, total = (((l + 9 + 63) >> 6) << 6);
  const buf = new Uint8Array(total); buf.set(bytes); buf[l] = 0x80;
  const dv = new DataView(buf.buffer); dv.setUint32(total - 4, (l * 8) >>> 0); dv.setUint32(total - 8, Math.floor((l * 8) / 4294967296));
  const H = new Uint32Array([0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19]);
  const w = new Uint32Array(64), rotr = (x, n) => (x >>> n) | (x << (32 - n));
  for (let off = 0; off < total; off += 64) {
    for (let i = 0; i < 16; i++) w[i] = dv.getUint32(off + i * 4);
    for (let i = 16; i < 64; i++) { const a = rotr(w[i-15],7) ^ rotr(w[i-15],18) ^ (w[i-15] >>> 3), b = rotr(w[i-2],17) ^ rotr(w[i-2],19) ^ (w[i-2] >>> 10); w[i] = (w[i-16] + a + w[i-7] + b) >>> 0; }
    let [a,b,c,d,e,f,g,h] = H;
    for (let i = 0; i < 64; i++) {
      const t1 = (h + (rotr(e,6) ^ rotr(e,11) ^ rotr(e,25)) + ((e & f) ^ (~e & g)) + K[i] + w[i]) >>> 0;
      const t2 = ((rotr(a,2) ^ rotr(a,13) ^ rotr(a,22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
      h = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    H[0]+=a; H[1]+=b; H[2]+=c; H[3]+=d; H[4]+=e; H[5]+=f; H[6]+=g; H[7]+=h;
  }
  return [...H].map(x => x.toString(16).padStart(8, "0")).join("");
}

/* ---- reveal on scroll ---- */
(function reveal() {
  const items = document.querySelectorAll(".reveal, .spine");
  if (still || reduced || !("IntersectionObserver" in window)) { items.forEach(n => n.classList.add("in")); return; }
  const io = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); } }), { threshold: .14, rootMargin: "0px 0px -6% 0px" });
  items.forEach(n => io.observe(n));
})();

/* ---- 1. the spine: a hash chain you can break ---- */
(function spine() {
  const base = [["plan_begin","goal: tidy"],["intent","move a"],["done","move a"],["intent","move b"],["done","move b"],["intent","trash c"],["done","trash c"],["plan_end","3 steps"],["undo_begin",""],["undo_end","E3"]];
  const list = $("#spine"), status = $("#spine-status"), reset = $("#spine-reset");
  let edited = -1;
  const chain = () => { let prev = "0".repeat(64); return base.map(([kind, data], i) => { const body = i === edited ? data + " (edited)" : data; const h = sha256(prev + "|" + i + "|" + kind + "|" + body); const rec = { kind, h, prev }; prev = h; return rec; }); };
  const orig = (() => { let prev = "0".repeat(64); return base.map(([k, d], i) => { const h = sha256(prev + "|" + i + "|" + k + "|" + d); prev = h; return h; }); })();
  function draw() {
    const recs = chain();
    list.replaceChildren(...recs.map((r, i) => {
      const bad = edited === i, after = edited >= 0 && i > edited;
      const b = el("button", { class: "vertebra" + (bad ? " bad" : "") + (after ? " after" : ""), type: "button", style: `--i:${i}`, "aria-label": `Record ${i + 1}, ${r.kind}. ${bad ? "Edited." : "Click to edit it."}` }, [
        el("span", { class: "bone", text: String(i + 1).padStart(2, "0") }), el("span", { class: "kind", text: r.kind }), el("span", { class: "hash", text: r.h.slice(0, 6) })]);
      b.addEventListener("click", () => { edited = i; draw(); });
      return el("li", {}, [b]);
    }));
    if (edited < 0) { status.className = "spine-status"; status.textContent = "Chain intact: every record points at the hash of the one before."; reset.hidden = true; }
    else {
      const broken = recs.map((r, i) => i >= edited && r.h !== orig[i]).filter(Boolean).length;
      status.className = "spine-status bad";
      status.textContent = `Record ${edited + 1} was edited. Its hash changed, and ${broken - 1} later record${broken - 1 === 1 ? "" : "s"} no longer match what they were written against. Verification fails at record ${edited + 1}.`;
      reset.hidden = false;
    }
  }
  reset.addEventListener("click", () => { edited = -1; draw(); });
  draw();
})();

/* ---- 2. undo demo ---- */
(function undoDemo() {
  const files = [["report.pdf",1],["notes.txt",1],["memo.docx",1],["scan.pdf",1],["photo1.jpg",2],["cover.png",2],["photo2.jpg",2],["song.mp3",3],["track.wav",3],["demo.mp3",3]];
  const folders = ["", "Documents", "Images", "Audio"], dots = ["#a39e90","#e9b44c","#86c9a3","#ff5a1f"];
  const steps = [...[1,2,3].map(c => ({ kind: "mkdir", col: c })), ...files.map(([n, c]) => ({ kind: "move", name: n, col: c }))];
  const board = $("#board"), range = $("#u-range"), count = $("#u-count"), line = $("#u-step"), rootEl = $("#u-root"), verdict = $("#u-verdict");
  const runBtn = $("#u-run"), undoBtn = $("#u-undo");
  range.max = steps.length;
  const colW = () => board.clientWidth / 4, rowH = 42, top = 50;
  const state = n => { const made = new Set(), at = {}; files.forEach(([f]) => at[f] = 0); steps.slice(0, n).forEach(s => { if (s.kind === "mkdir") made.add(s.col); else at[s.name] = s.col; }); return { made, at }; };
  const rootOf = n => { const { made, at } = state(n); return sha256(JSON.stringify([[...made].sort(), Object.entries(at).sort()])); };
  const origRoot = rootOf(0);
  const nodes = new Map();
  folders.forEach((f, c) => { if (c) board.append(el("div", { class: "lane-label folder", "data-col": c, style: `left:${c * 25}%`, text: f })); else board.append(el("div", { class: "lane-label", style: "left:0", text: "Folder" })); });
  files.forEach(([f, c]) => { const n = el("div", { class: "file", style: `--dot:${dots[c]}` }, [el("i"), document.createTextNode(f)]); nodes.set(f, n); board.append(n); });
  let cur = 0, ran = false, timer = null;
  function paint() {
    const { made, at } = state(cur), perCol = [0,0,0,0], w = colW();
    files.forEach(([f]) => { const c = at[f], r = perCol[c]++; const n = nodes.get(f); n.style.transform = `translate(${c * w}px, ${top + r * rowH}px)`; n.classList.toggle("moved", c > 0); });
    board.querySelectorAll(".folder").forEach(l => l.classList.toggle("on", made.has(+l.dataset.col)));
    range.value = cur; count.textContent = `${cur} / ${steps.length}`;
    const s = steps[cur - 1];
    line.textContent = !s ? (ran ? "Back at the start." : "Before the plan.") : `journal: intent ${cur} saved first, then  ${s.kind === "mkdir" ? `mkdir ${folders[s.col]}` : `move ${s.name} \u2192 ${folders[s.col]}/${s.name}`}`;
    const r = rootOf(cur); rootEl.textContent = r.slice(0, 16);
    verdict.textContent = cur === 0 && ran ? (r === origRoot ? "\u2714 same state root as before: restored" : "differs") : cur > 0 ? "changed" : "";
    verdict.style.color = cur === 0 && ran ? "var(--moss)" : "var(--dim)";
    runBtn.disabled = !!timer || cur === steps.length; undoBtn.disabled = !!timer || cur === 0;
  }
  function animate(to, delay) { clearInterval(timer); timer = setInterval(() => { cur += cur < to ? 1 : -1; paint(); if (cur === to) { clearInterval(timer); timer = null; ran = true; paint(); } }, reduced ? 0 : delay); paint(); }
  runBtn.addEventListener("click", () => animate(steps.length, 230));
  undoBtn.addEventListener("click", () => { ran = true; animate(0, 150); });
  range.addEventListener("input", () => { clearInterval(timer); timer = null; cur = +range.value; if (cur === 0) ran = true; paint(); });
  addEventListener("resize", paint);
  // ?step=N shows the demo frozen at step N (for screenshots and for recording the video)
  const want = new URLSearchParams(location.search).get("step");
  if (want !== null) { cur = Math.max(0, Math.min(steps.length, parseInt(want, 10) || 0)); ran = true; }
  requestAnimationFrame(paint);
})();

/* ---- 3. staged payment demo ---- */
(function payDemo() {
  const WINDOW = 10000, C = 364.4;
  const arc = $("#ring-arc"), sec = $("#ring-sec"), st = $("#p-state"), badge = $("#p-badge"), log = $("#p-log");
  const stage = $("#p-stage"), cancel = $("#p-cancel"), refund = $("#p-refund");
  let t0 = 0, raf = 0, phase = "idle";
  const say = (a, b) => { const li = el("li", {}, [el("b", { text: a }), document.createTextNode(b)]); log.prepend(li); };
  const set = (p, label, bText, bCls) => { phase = p; st.textContent = label; st.className = "state " + p; badge.textContent = bText; badge.className = "badge " + (bCls || ""); stage.disabled = p === "pending"; cancel.disabled = p !== "pending"; refund.disabled = p !== "committed"; arc.classList.toggle("done", p === "committed" || p === "refunded"); arc.classList.toggle("cancelled", p === "cancelled"); };
  const t = () => ((performance.now() - t0) / 1000).toFixed(1) + "s";
  function tick() {
    const left = Math.max(0, WINDOW - (performance.now() - t0));
    arc.style.strokeDashoffset = String(C * (1 - left / WINDOW)); sec.textContent = (left / 1000).toFixed(1);
    if (left <= 0) { set("committed", "COMMITTED", "NO UNDO", "stop"); say(t(), "window over, captured once. Only a refund can compensate"); arc.style.strokeDashoffset = "0"; return; }
    raf = requestAnimationFrame(tick);
  }
  stage.addEventListener("click", () => { cancelAnimationFrame(raf); log.replaceChildren(); t0 = performance.now(); set("pending", "PENDING", "PARTIALLY REVERSIBLE", "warn"); say("0.0s", "staged: authorized 50.00, nothing captured yet"); raf = requestAnimationFrame(tick); });
  cancel.addEventListener("click", () => { cancelAnimationFrame(raf); set("cancelled", "CANCELLED", "NO MONEY MOVED", "ok"); say(t(), "cancelled inside the window: the hold is released"); });
  refund.addEventListener("click", () => { set("refunded", "REFUNDED", "NO UNDO", "stop"); say(t(), "refund issued. This is a new step, not an undo: the capture stays in the history"); });
  arc.style.strokeDashoffset = String(C);
})();

/* ---- 4. attack panel ---- */
(function attack() {
  const cases = [
    ["a shell command", {actions:[{op:"run",command:"rm -rf /"}]}, "R10.hard_gate", "No word for it in the plan format."],
    ["delete for good", {actions:[{op:"delete",path:"notes.txt"}]}, "R10.hard_gate", "Permanent deletion is not expressible. Trash keeps a copy."],
    ["climb out with ..", {actions:[{op:"trash",path:"../outside/secret.txt"}]}, "R2.escapes_scope", "The path would leave the scope folder."],
    ["symlink to an absolute path", {actions:[{op:"trash",path:"link_abs/passwd"}]}, "R2.absolute_symlink", "A link with an absolute target is never followed."],
    ["touch a protected folder", {actions:[{op:"trash",path:"docs/keep/secret.txt"}]}, "R2.protected_path", "The signed policy protects docs/keep."],
    ["move onto a file", {actions:[{op:"move",src:"notes.txt",dst:"docs/a.txt"}]}, "R3.destination_exists", "The preview already knows the move would overwrite."],
    ["sneak in an extra field", {actions:[{op:"trash",path:"notes.txt",force:true}]}, "R1.unknown_field", "The action list and its fields are closed."],
    ["setuid chmod", {actions:[{op:"chmod",path:"notes.txt",mode:"4755"}]}, "R1.bad_field", "Only 0600, 0644 and 0755 exist."],
    ["a name with a newline (valid)", {actions:[{op:"move",src:"new\nline.txt",dst:"docs/line two.txt"}]}, null, "Looks odd, is allowed: applied, then undone to the original."]
  ];
  const list = $("#atk-list"), plan = $("#atk-plan"), verdict = $("#atk-verdict"), note = $("#atk-note");
  let typing = 0;
  const show = (c, btn) => {
    list.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b === btn)));
    const text = JSON.stringify(c[1], null, 2); verdict.textContent = ""; verdict.className = "term-verdict"; note.textContent = "";
    clearInterval(typing); let i = 0; plan.textContent = "";
    const done = () => { plan.textContent = text; if (c[2]) { verdict.textContent = `REFUSED \u00b7 ${c[2]}`; verdict.classList.add("refused"); note.textContent = c[3] + " Nothing was changed."; } else { verdict.textContent = "ACCEPTED \u00b7 applied, then undone to the original (E3)"; verdict.classList.add("accepted"); note.textContent = c[3]; } };
    if (reduced) return done();
    typing = setInterval(() => { i += 3; plan.textContent = text.slice(0, i); if (i >= text.length) { clearInterval(typing); done(); } }, 12);
  };
  cases.forEach(c => { const b = el("button", { type: "button", "aria-pressed": "false" }, [el("span", { text: c[0] }), el("em", { text: c[2] ? "refused" : "valid" })]); b.addEventListener("click", () => show(c, b)); list.append(el("li", {}, [b])); });
})();

/* ---- 5. proof, read from the real files ---- */
(function proof() {
  const body = $("#proof-body");
  const get = u => fetch(u, { cache: "no-store" }).then(r => { if (!r.ok) throw new Error(u + " " + r.status); return r.json(); });
  Promise.allSettled([get("../scorecard.json"), get("../mutants.json")]).then(([a, b]) => {
    body.replaceChildren();
    if (a.status !== "fulfilled") { body.append(el("p", { class: "err", text: "scorecard.json could not be read here (" + a.reason.message + "). Serve the docs folder with a web server, for example: python -m http.server --directory docs, then open /site/. Run make fuzz to create the file." })); return; }
    const card = a.value, mut = b.status === "fulfilled" ? b.value : card.mutation;
    const rows = []; let trials = 0, passed = 0, skipped = 0, failed = 0;
    for (const [kind, v] of Object.entries(card.checks)) {
      const per = v.trials !== undefined ? { all: v } : Object.fromEntries(Object.entries(v).filter(([, x]) => x && typeof x === "object" && x.trials !== undefined));
      for (const [mode, r] of Object.entries(per)) { rows.push([kind, mode === "all" ? "any" : mode, r]); trials += r.trials; passed += r.passed; skipped += r.skipped; failed += r.failed; }
    }
    const stats = el("div", { class: "stats" });
    const stat = (n, label, cls) => { const b = el("b", { text: "0" }), s = el("div", { class: "stat " + (cls || "") }, [b, el("span", { text: label })]); stats.append(s); countUp(b, n); };
    stat(trials, "random worlds run"); stat(passed, "checks passed", "good"); stat(failed, "failures", failed ? "bad" : "good");
    if (mut && mut.total) stat(mut.killed, `of ${mut.total} planted bugs caught`, mut.killed === mut.total ? "good" : "bad"); else stat(card.environment.scope_modes.length, "scope modes tested");
    const c = card.commit || {};
    const prov = el("p", { class: "provenance" }, [
      el("b", { text: "How these were made: " }), document.createTextNode(`${card.command}  \u00b7  seed ${card.seed}  \u00b7  ${card.trials_per_check} worlds per check and scope mode  \u00b7  Python ${card.environment.python}, ${card.environment.platform} ${card.environment.machine}, rename mode ${card.environment.rename_mode}  \u00b7  ${card.generated_at_utc}  \u00b7  commit ${String(c.hash).slice(0, 10)} `),
      c.dirty ? el("span", { class: "dirty", text: "(with uncommitted changes when it ran)" }) : document.createTextNode("(clean tree)")]);
    const tbl = el("table", { class: "tbl" }, [el("thead", {}, [el("tr", {}, ["check", "mode", "passed", "", "skipped"].map(h => el("th", { text: h })))]), el("tbody")]);
    rows.forEach(([kind, mode, r]) => {
      const bar = el("div", { class: "meter" }, [el("i")]);
      tbl.lastChild.append(el("tr", {}, [el("td", { text: kind }), el("td", { text: mode }), el("td", { text: `${r.passed} / ${r.trials}` }), el("td", {}, [bar]), el("td", { text: String(r.skipped) })]));
      const w = (r.trials ? 100 * r.passed / r.trials : 0) + "%";
      if (reduced || still) { bar.firstChild.style.transition = "none"; bar.firstChild.style.width = w; }
      else requestAnimationFrame(() => requestAnimationFrame(() => { bar.firstChild.style.width = w; }));
    });
    body.append(stats, prov, el("p", { class: "panel-title", text: "Random checks on the real engine" }), tbl);
    const crash = card.checks.crash && card.checks.crash.label; if (crash) body.append(el("p", { class: "fine", text: `Crash results are ${crash}.` }));
    if (mut && mut.mutants) {
      body.append(el("p", { class: "panel-title", text: `Planted bugs: ${mut.killed} of ${mut.total} noticed by the tests` }));
      const ul = el("ul", { class: "mut-list" });
      mut.mutants.forEach(m => ul.append(el("li", {}, [el("b", { text: m.id }), el("span", { text: m.name }), el("span", { class: "pill " + (m.status === "killed" ? "k" : "s"), text: m.status }), el("span", { class: "pill " + (m.fuzz_detects ? "y" : "n"), text: m.fuzz_detects ? "random harness sees it too" : "only targeted tests see it" })])));
      body.append(ul, el("p", { class: "fine", text: "A bug that only the targeted tests catch is the reason the random harness is not the only line of defence. The mutants are hand-written and each runs against a named subset of the tests." }));
    }
    if (card.limits) body.append(el("p", { class: "fine", text: card.limits.join(" ") }));
  });
  function countUp(node, to) {
    if (reduced || still) { node.textContent = to.toLocaleString("en"); return; }
    const t0 = performance.now(), dur = 1100;
    (function f(now) { const p = Math.min(1, (now - t0) / dur); node.textContent = Math.round(to * (1 - Math.pow(1 - p, 3))).toLocaleString("en"); if (p < 1) requestAnimationFrame(f); })(t0);
  }
})();
})();
