/* RMB // IMAGE STUDIO — front end (no build step, no dependencies) */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* private mode */ } },
  };
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const enc = (p) => String(p).split("/").map(encodeURIComponent).join("/");

  // ------------------------------------------------------------------ state
  const S = {
    lang: store.get("rmbi.lang", (navigator.language || "").toLowerCase().startsWith("th") ? "th" : "en"),
    mode: store.get("rmbi.mode", "generate"),
    app: null,                       // /api/state
    status: null,                    // last tick
    slots: store.get("rmbi.slots", [null, null, null, null, null]),   // {name, w, h}
    batch: 1, mp: null,
    job: null,                       // job object being watched
    sel: 0,                          // selected variant
    cmp: "single",
    view: null,                      // {file, meta} shown on the stage when no job
    outputs: [], inputs: [], favs: new Set(), filter: "all",
    logs: [], logLevel: "all", logSrc: "all",
  };
  const t = (k, vars) => {
    let s = (I18N[S.lang] && I18N[S.lang][k]) || I18N.en[k] || k;
    if (vars) for (const [a, b] of Object.entries(vars)) s = s.replace("{" + a + "}", b);
    return s;
  };

  async function api(path, opts = {}) {
    const o = { ...opts };
    if (o.json !== undefined) { o.method = o.method || "POST"; o.headers = { "Content-Type": "application/json" }; o.body = JSON.stringify(o.json); delete o.json; }
    const r = await fetch(path, o);
    let data = null;
    try { data = await r.json(); } catch (e) { data = null; }
    if (!r.ok) throw new Error((data && data.error) || ("HTTP " + r.status));
    return data;
  }
  let toastTimer = null;
  function toast(msg, err) {
    const el = $("toast");
    el.textContent = msg; el.classList.toggle("err", !!err); el.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(() => { el.hidden = true; }, err ? 7000 : 3500);
  }

  // ------------------------------------------------------------------ i18n + theme
  function applyLang() {
    document.documentElement.lang = S.lang;
    document.querySelectorAll("[data-i18n]").forEach((el) => { el.textContent = t(el.dataset.i18n); });
    document.querySelectorAll("[data-i18n-ph]").forEach((el) => { el.placeholder = t(el.dataset.i18nPh); });
    document.querySelectorAll("[data-i18n-title]").forEach((el) => { el.title = t(el.dataset.i18nTitle); });
    document.querySelectorAll("#lang-switch button").forEach((b) => b.classList.toggle("on", b.dataset.lang === S.lang));
    if (S.app) { renderPresets(); renderSlots(); renderModeBits(); renderGuard(); renderDashboard(); }
  }
  function applyTheme(th) {
    document.documentElement.dataset.theme = th; store.set("rmbi.theme", th);
    try { localStorage.setItem("rmbi.theme", th); } catch (e) { /* */ }
    document.querySelectorAll("#theme-switch button").forEach((b) => b.classList.toggle("on", b.dataset.themeSet === th));
  }
  $("lang-switch").addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; S.lang = b.dataset.lang; store.set("rmbi.lang", S.lang); applyLang(); });
  $("theme-switch").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) applyTheme(b.dataset.themeSet); });
  applyTheme(document.documentElement.dataset.theme || "punk");

  // ------------------------------------------------------------------ presets / mode
  const lab = (v) => (v && typeof v === "object") ? (v[S.lang] || v.en || v.th || "") : String(v || "");
  const presetKeys = () => Object.keys(S.app.presets).filter((k) => S.app.presets[k].mode === S.mode);
  function curKey() {
    const keys = presetKeys();
    const saved = store.get("rmbi.preset." + S.mode, null);
    return keys.includes($("preset").value) ? $("preset").value : (keys.includes(saved) ? saved : keys[0]);
  }
  const P = () => S.app.presets[curKey()] || {};
  const hw = () => P().hw || {};

  function renderPresets() {
    const sel = $("preset"); const key = curKey();
    sel.innerHTML = presetKeys().map((k) => `<option value="${esc(k)}">${esc(lab(S.app.presets[k].label))}</option>`).join("");
    if (key) sel.value = key;
    const p = P(); const ready = (S.app.models.presets[sel.value] || {}).ready;
    const badge = $("preset-ready");
    badge.textContent = ready ? "Ready" : "Missing " + ((S.app.models.presets[sel.value] || {}).missing || []).length;
    badge.className = "badge " + (ready ? "ok" : "bad");
    badge.title = ready ? "" : ((S.app.models.presets[sel.value] || {}).missing || []).join("\n");
    $("license-note").innerHTML = esc(lab(p.license_note)) + (p.license_url ? ` <a href="${esc(p.license_url)}" target="_blank" rel="noopener">LICENSE ↗</a>` : "") +
      (S.app.gpu === "T4" ? " · " + esc(t("t4")) : "");
    // aspect + megapixels
    const res = p.resolution || {};
    const asp = $("aspect"); const keepA = store.get("rmbi.aspect", res.default_aspect);
    asp.innerHTML = (res.aspects || []).map((a) => `<option>${esc(a)}</option>`).join("");
    asp.value = (res.aspects || []).includes(keepA) ? keepA : res.default_aspect;
    const maxMp = hw().max_mp || 99;
    const mps = (res.megapixels || [1, 2, 4]).filter((m) => m <= maxMp);
    if (!mps.includes(S.mp)) S.mp = hw().default_mp || res.default_mp || mps[0];
    if (!mps.includes(S.mp)) S.mp = mps[mps.length - 1];
    $("mp-seg").innerHTML = mps.map((m) => `<button type="button" data-mp="${m}" class="${m === S.mp ? "on" : ""}">${m} MP</button>`).join("");
    const bmax = (p.capabilities || {}).batch_max || 4;
    document.querySelectorAll("#batch-seg button").forEach((b) => { b.hidden = +b.dataset.n > bmax; });
    const sm = p.sampling || {};
    $("sched-info").textContent = `Ideogram 4 Scheduler · ${sm.sampler || "euler"} · mu ${sm.mu} · std ${sm.std} · alpha ${sm.alpha} · no CFG`;
    if (!$("steps").dataset.touched) $("steps").value = sm.steps || 12;
    const magicDefault = hw().magic_prompt === false ? false : !!(p.magic_prompt || {}).default;
    const savedMagic = store.get("rmbi.magic." + S.mode, null);
    $("magic").checked = savedMagic === null ? magicDefault : savedMagic;
    const snap = (p.capabilities || {}).snapback;
    if (snap && typeof snap === "object" && !$("snap-th").dataset.touched) {
      $("snap-th").value = snap.change_threshold; $("snap-blur").value = snap.blur; $("snap-feather").value = snap.feather;
      $("snap-shade").checked = !!snap.shade_match; $("snap-on").checked = snap.default !== false;
    }
    syncSnapOutputs();
    renderChips();
  }
  $("preset").addEventListener("change", () => { store.set("rmbi.preset." + S.mode, $("preset").value); renderPresets(); renderGuard(); });
  $("aspect").addEventListener("change", () => { store.set("rmbi.aspect", $("aspect").value); renderGuard(); });
  $("mp-seg").addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; S.mp = +b.dataset.mp; renderPresets(); renderGuard(); });
  $("batch-seg").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return; S.batch = +b.dataset.n;
    document.querySelectorAll("#batch-seg button").forEach((x) => x.classList.toggle("on", x === b)); renderGuard();
  });
  $("magic").addEventListener("change", () => { store.set("rmbi.magic." + S.mode, $("magic").checked); renderGuard(); });
  $("steps").addEventListener("input", () => { $("steps").dataset.touched = "1"; renderGuard(); });

  function setMode(m) {
    S.mode = m; store.set("rmbi.mode", m);
    document.querySelectorAll("#mode-switch button").forEach((b) => b.classList.toggle("on", b.dataset.mode === m));
    renderPresets(); renderModeBits(); renderGuard();
  }
  function renderModeBits() {
    const edit = S.mode === "edit";
    $("refs-group").hidden = !edit; $("snap-group").hidden = !edit; $("chain-box").hidden = !edit; $("size-group").hidden = edit;
    $("prompt-label").textContent = edit ? t("promptEdit") : t("prompt");
    $("prompt").placeholder = edit ? t("promptEditPh") : t("promptPh");
    renderSlots();
  }
  $("mode-switch").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) setMode(b.dataset.mode); });

  function renderChips() {
    const list = (S.mode === "edit" ? S.app.edit_chips : S.app.chips) || [];
    $("chips").innerHTML = list.map((c, i) => `<button type="button" class="chip" data-i="${i}">${esc(c.label)}</button>`).join("");
  }
  $("chips").addEventListener("click", (e) => {
    const b = e.target.closest(".chip"); if (!b) return;
    const c = ((S.mode === "edit" ? S.app.edit_chips : S.app.chips) || [])[+b.dataset.i]; if (!c) return;
    insertText(S.mode === "edit" ? "\n" + c.text : (($("prompt").value.trim() ? ", " : "") + c.text));
  });
  function insertText(s) {
    const ta = $("prompt"); const a = ta.selectionStart ?? ta.value.length; const b = ta.selectionEnd ?? a;
    ta.value = ta.value.slice(0, a) + s + ta.value.slice(b);
    ta.selectionStart = ta.selectionEnd = a + s.length; ta.focus(); saveDraft();
  }
  const saveDraft = () => store.set("rmbi.draft." + S.mode, $("prompt").value);
  $("prompt").addEventListener("input", () => { saveDraft(); });

  // ------------------------------------------------------------------ slots (image 1–5)
  const maxRefs = () => { const r = (P().capabilities || {}).refs || {}; return Math.min(5, hw().max_refs || r.max || 5); };
  const tokenOf = (s) => s ? Math.floor(s.w / 32) * Math.floor(s.h / 32) : 0;
  function renderSlots() {
    if (!S.app) return;
    const n = maxRefs();
    $("slots").innerHTML = S.slots.slice(0, 5).map((s, i) => {
      const disabled = i >= n;
      const tag = `<span class="tag">image ${i + 1}</span>`;
      if (!s) return `<div class="slot ${i === 0 ? "source" : ""}" data-i="${i}" ${disabled ? "hidden" : ""} draggable="false" tabindex="0">${tag}<span>${esc(i === 0 ? t("sourceSlot") : t("addImage"))}</span></div>`;
      return `<div class="slot filled ${i === 0 ? "source" : ""}" data-i="${i}" ${disabled ? "hidden" : ""} draggable="true" tabindex="0" title="${esc(s.name)}">
        <img src="/api/inputs/${enc(s.name)}?thumb=256" alt="">${tag}<button class="x" type="button" data-x="${i}" aria-label="remove">✕</button>
        <span class="dim">${s.w}×${s.h}</span></div>`;
    }).join("");
    const used = S.slots.slice(0, n).reduce((a, s) => a + tokenOf(s), 0);
    const limit = (((P().capabilities || {}).refs) || {}).token_budget || 20480;
    const ratio = used / limit;
    $("token-fill").style.width = Math.min(100, ratio * 100) + "%";
    $("token-meter").className = "meter" + (ratio > 1 ? " bad" : ratio > 0.8 ? " warn" : "");
    $("token-text").textContent = t("tokens", { used: used.toLocaleString(), limit: limit.toLocaleString() });
    store.set("rmbi.slots", S.slots);
    renderGuard();
  }
  let pickTarget = 0;
  $("slots").addEventListener("click", (e) => {
    const x = e.target.closest("[data-x]");
    if (x) { S.slots[+x.dataset.x] = null; compactSlots(); renderSlots(); return; }
    const sl = e.target.closest(".slot"); if (!sl) return;
    const i = +sl.dataset.i;
    if (S.slots[i]) { insertText((($("prompt").value && !/\s$/.test($("prompt").value)) ? " " : "") + `image ${i + 1}`); return; }
    pickTarget = i; $("file-pick").click();
  });
  $("refs-clear").addEventListener("click", () => { S.slots = [null, null, null, null, null]; renderSlots(); });
  function compactSlots() {
    const src = S.slots[0]; const rest = S.slots.slice(1).filter(Boolean);
    S.slots = [src || null, ...rest, null, null, null, null].slice(0, 5);
  }
  $("file-pick").addEventListener("change", async () => {
    const files = [...$("file-pick").files]; $("file-pick").value = "";
    await addFiles(files, pickTarget);
  });
  async function addFiles(files, start) {
    let i = start ?? S.slots.findIndex((s) => !s);
    for (const f of files) {
      if (!f.type.startsWith("image/")) continue;
      if (i < 0 || i >= maxRefs()) { toast("max " + maxRefs(), true); break; }
      const fd = new FormData(); fd.append("role", i === 0 ? "source" : "ref"); fd.append("file", f, f.name || "paste.png");
      try {
        const r = await api("/api/upload", { method: "POST", body: fd });
        S.slots[i] = { name: r.name, w: r.width, h: r.height };
      } catch (err) { toast(err.message, true); }
      i = S.slots.findIndex((s) => !s);
    }
    if (S.mode !== "edit") setMode("edit");
    renderSlots(); loadInputs();
  }
  // drag & drop: files from the OS, or slot → slot reorder
  let dragFrom = null;
  $("slots").addEventListener("dragstart", (e) => { const sl = e.target.closest(".slot"); if (sl) { dragFrom = +sl.dataset.i; e.dataTransfer.effectAllowed = "move"; } });
  $("slots").addEventListener("dragover", (e) => { e.preventDefault(); const sl = e.target.closest(".slot"); document.querySelectorAll(".slot.drag").forEach((x) => x.classList.remove("drag")); if (sl) sl.classList.add("drag"); });
  $("slots").addEventListener("dragleave", () => document.querySelectorAll(".slot.drag").forEach((x) => x.classList.remove("drag")));
  $("slots").addEventListener("drop", async (e) => {
    e.preventDefault(); document.querySelectorAll(".slot.drag").forEach((x) => x.classList.remove("drag"));
    const sl = e.target.closest(".slot"); const to = sl ? +sl.dataset.i : null;
    if (e.dataTransfer.files && e.dataTransfer.files.length) { await addFiles([...e.dataTransfer.files], to ?? undefined); return; }
    const lib = e.dataTransfer.getData("text/rmb-input");
    if (lib && to !== null) { await useInput(lib, to); return; }
    if (dragFrom !== null && to !== null && dragFrom !== to) {
      const tmp = S.slots[to]; S.slots[to] = S.slots[dragFrom]; S.slots[dragFrom] = tmp; renderSlots();
    }
    dragFrom = null;
  });
  document.addEventListener("paste", (e) => {
    if (e.target && (e.target.tagName === "TEXTAREA" || e.target.tagName === "INPUT")) return;
    const files = [...(e.clipboardData || {}).files || []].filter((f) => f.type.startsWith("image/"));
    if (files.length) { e.preventDefault(); addFiles(files); }
  });
  async function useInput(name, slot) {
    try {
      const r = await api("/api/token-budget", { json: { source: name, refs: [] } });
      const img = new Image(); img.src = "/api/inputs/" + enc(name);
      await img.decode().catch(() => {});
      const i = slot ?? (S.slots[0] ? S.slots.findIndex((s) => !s) : 0);
      if (i < 0 || i >= maxRefs()) { toast("max " + maxRefs(), true); return; }
      S.slots[i] = { name, w: img.naturalWidth, h: img.naturalHeight };
      void r; if (S.mode !== "edit") setMode("edit"); renderSlots();
    } catch (err) { toast(err.message, true); }
  }

  // ------------------------------------------------------------------ snapback controls
  function syncSnapOutputs() {
    $("snap-th-v").textContent = $("snap-th").value; $("snap-blur-v").textContent = $("snap-blur").value; $("snap-feather-v").textContent = $("snap-feather").value;
    $("snap-sum").textContent = $("snap-on").checked ? `${$("snap-th").value} / ${$("snap-blur").value} / ${$("snap-feather").value}` : "off";
    if (S.cmp === "diff") drawDiff();
  }
  ["snap-th", "snap-blur", "snap-feather"].forEach((id) => $(id).addEventListener("input", () => { $(id).dataset.touched = "1"; $("snap-th").dataset.touched = "1"; syncSnapOutputs(); }));
  ["snap-on", "snap-shade"].forEach((id) => $(id).addEventListener("change", syncSnapOutputs));

  // ------------------------------------------------------------------ seed
  $("seed-dice").addEventListener("click", () => { $("seed").value = Math.floor(Math.random() * 2 ** 31); });

  // ------------------------------------------------------------------ guard (VRAM + ETA)
  function fmtS(s) { s = Math.round(s); return s >= 90 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${s}s`; }
  function renderGuard() {
    if (!S.app) return;
    const g = S.app.guard || {}; const fam = ((g.families || {})[P().family]) || { green_mp: 2.2, yellow_mp: 4.5, ref_weight: 0.35, s_per_mp: 30 };
    let mp, extra = 0;
    if (S.mode === "edit") {
      const s = S.slots[0]; mp = s ? (s.w * s.h) / 1048576 : 1;
      extra = S.slots.slice(1, maxRefs()).filter(Boolean).length;
    } else mp = S.mp || 2;
    let load = mp * (1 + (fam.ref_weight || 0.35) * extra);
    if (S.app.gpu === "T4") load *= 2;
    const lvl = load <= fam.green_mp ? "ok" : load <= fam.yellow_mp ? "warn" : "down";
    const timing = (S.app.timing || {})[curKey()];
    const spm = timing ? timing.s_per_mp : fam.s_per_mp || 30;
    const steps = +$("steps").value || 12; const n = $("chain-on").checked && S.mode === "edit" ? Math.max(1, $("prompt").value.split("\n").filter((x) => x.trim()).length) : S.batch;
    let eta = spm * mp * (steps / 12) * n + ($("magic").checked ? (g.magic_prompt_s || 45) : 0);
    $("guard-led").className = "led led-mini " + lvl;
    const gpu = S.app.gpu || "GPU";
    $("guard-text").textContent = t(lvl === "ok" ? "guardGreen" : lvl === "warn" ? "guardYellow" : "guardRed", { gpu }) + " · " + t("eta", { s: fmtS(eta) }) + (timing ? ` (n=${timing.n})` : "");
  }
  $("chain-on").addEventListener("change", renderGuard);

  // ------------------------------------------------------------------ Magic Prompt preview
  $("magic-preview").addEventListener("click", async () => {
    const body = { preset: curKey(), prompt: $("prompt").value, magic_seed: +$("magic-seed").value || 42, aspect: $("aspect").value, megapixels: S.mp };
    if (S.mode === "edit") {
      if (!S.slots[0]) { toast(t("needSource"), true); return; }
      body.source = S.slots[0].name; body.refs = S.slots.slice(1, maxRefs()).filter(Boolean).map((s) => s.name);
    }
    const btn = $("magic-preview"); btn.disabled = true; toast(t("magicBusy"));
    try {
      const r = await api("/api/magic-preview", { json: body });
      let txt = r.caption; try { txt = JSON.stringify(JSON.parse(r.caption), null, 1); } catch (e) { /* keep raw */ }
      $("caption").value = txt; $("caption-box").hidden = false; toast(t("captionReady"));
    } catch (err) { toast(err.message, true); } finally { btn.disabled = false; }
  });
  $("caption-drop").addEventListener("click", () => { $("caption").value = ""; $("caption-box").hidden = true; });

  // ------------------------------------------------------------------ AI enhance
  $("ai-enhance").addEventListener("click", async () => {
    const txt = $("prompt").value.trim(); if (!txt) return;
    const b = $("ai-enhance"); b.disabled = true;
    try { const r = await api("/api/ai/enhance", { json: { text: txt, preset: curKey() } }); $("prompt").value = r.text; saveDraft(); toast(r.engine === "gemini" ? "Gemini ✓" : "Google Translate ✓"); }
    catch (err) { toast(err.message, true); } finally { b.disabled = false; }
  });

  // ------------------------------------------------------------------ generate
  async function generate() {
    const body = { preset: curKey(), prompt: $("prompt").value, magic: $("magic").checked, magic_seed: +$("magic-seed").value || 42,
      steps: +$("steps").value || 12, batch: S.batch, seed: +$("seed").value, seed_mode: $("seed-mode").value };
    if (!$("caption-box").hidden && $("caption").value.trim()) body.caption = $("caption").value.trim();
    if (S.mode === "generate") { body.aspect = $("aspect").value; body.megapixels = S.mp; }
    else {
      if (!S.slots[0]) { toast(t("needSource"), true); return; }
      body.source = S.slots[0].name; body.refs = S.slots.slice(1, maxRefs()).filter(Boolean).map((s) => s.name);
      body.snapback = { enabled: $("snap-on").checked, change_threshold: +$("snap-th").value, blur: +$("snap-blur").value,
        feather: +$("snap-feather").value, shade_match: $("snap-shade").checked };
      if ($("chain-on").checked) body.chain = $("prompt").value.split("\n").map((x) => x.trim()).filter(Boolean);
    }
    try {
      const job = await api("/api/jobs", { json: body });
      watch(job); S.sel = 0;
      if (!$("seed-lock").checked && +$("seed").value >= 0) $("seed").value = -1;
    } catch (err) { toast(err.message, true); }
  }
  $("generate").addEventListener("click", generate);

  function watch(job) { S.job = job; S.view = null; sendWatch(); renderJob(); }
  function sendWatch() { if (ws && ws.readyState === 1) ws.send(JSON.stringify({ job: S.job ? S.job.id : null })); }

  // ------------------------------------------------------------------ stage
  const curVariant = () => S.job && S.job.variants ? S.job.variants[S.sel] : null;
  function current() {
    const v = curVariant();
    if (v && v.file) {
      const req = S.job.request;
      const before = req.mode === "edit" ? (req.chain && req.chain.length && S.sel > 0 ? { out: S.job.variants[S.sel - 1].file } : { input: req.source }) : null;
      return { file: v.file, meta: { ...req, prompt: v.prompt, seed: v.seed, caption: v.caption, size: v.size, render_s: v.render_s, job: S.job.id }, before };
    }
    if (S.view) return S.view;
    return null;
  }
  const outUrl = (f) => "/api/outputs/" + enc(f);
  const beforeUrl = (b) => b ? (b.input ? "/api/inputs/" + enc(b.input) : b.out ? outUrl(b.out) : null) : null;

  function renderJob() {
    const j = S.job;
    const vs = j ? j.variants : [];
    $("variants").innerHTML = vs.map((v, i) => `<button type="button" data-v="${i}" class="${i === S.sel ? "on" : ""} ${v.status === "error" ? "err" : ""}">${j.request.chain && j.request.chain.length ? "#" : "v"}${i + 1}</button>`).join("");
    const running = j && (j.status === "running" || j.status === "queued");
    $("generate").classList.toggle("busy", !!running);
    $("act-cancel").hidden = !running;
    $("progress").hidden = !running;
    if (running) {
      const pr = j.progress || {};
      $("prog-text").textContent = j.status === "queued" ? t("queued") : `${pr.step || 0}/${pr.steps || j.request.steps}`;
      $("prog-node").textContent = (vs.length > 1 ? `v${(pr.variant || 0) + 1}/${vs.length} · ` : "") + (pr.node || "");
    }
    if (j && j.status === "error") toastOnce(j.id + "err", j.error || "error", true);
    renderStage();
  }
  const toasted = new Set();
  function toastOnce(k, m, e) { if (!toasted.has(k)) { toasted.add(k); toast(m, e); } }
  $("variants").addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; S.sel = +b.dataset.v; renderJob(); });

  function renderStage() {
    const c = current();
    const has = !!(c && c.file);
    $("stage-empty").hidden = has || !$("progress").hidden;
    ["img-main", "cmp", "side", "diff", "grid4"].forEach((id) => { $(id).hidden = true; });
    ["act-reuse", "act-edit", "act-video", "act-fav"].forEach((id) => { $(id).disabled = !has; });
    $("act-dl").setAttribute("aria-disabled", has ? "false" : "true");
    $("caption-out").hidden = !(has && c.meta && c.meta.caption && c.meta.caption !== c.meta.prompt);
    if (!has) { $("meta-line").textContent = ""; return; }
    $("act-dl").href = outUrl(c.file) + "?download=1";
    $("act-fav").textContent = S.favs.has(c.file) ? "★" : "☆";
    $("caption-text").textContent = c.meta.caption || "";
    const m = c.meta;
    $("meta-line").textContent = [c.file, m.size ? m.size.join("×") : "", "seed " + m.seed, m.render_s ? m.render_s + " s" : "", m.mode].filter(Boolean).join(" · ");
    const bu = beforeUrl(c.before);
    let mode = S.cmp;
    if ((mode === "slider" || mode === "side" || mode === "diff") && !bu) mode = "single";
    if (mode === "grid" && !(S.job && S.job.variants.length > 1)) mode = "single";
    if (mode === "single") { $("img-main").src = outUrl(c.file); $("img-main").hidden = false; }
    else if (mode === "slider") { $("cmp-before").src = bu; $("cmp-after").src = outUrl(c.file); $("cmp").hidden = false; setCmp(+$("cmp-range").value); }
    else if (mode === "side") { $("side-a").src = bu; $("side-b").src = outUrl(c.file); $("side").hidden = false; }
    else if (mode === "diff") { $("diff").hidden = false; drawDiff(); }
    else if (mode === "grid") {
      $("grid4").innerHTML = S.job.variants.map((v, i) => v.file ? `<button type="button" data-v="${i}" class="${i === S.sel ? "on" : ""}"><img src="${outUrl(v.file)}?thumb=1024" alt=""><b>v${i + 1}</b></button>` : "").join("");
      $("grid4").hidden = false;
    }
  }
  $("grid4").addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; S.sel = +b.dataset.v; S.cmp = "single"; setCmpMode("single"); });
  function setCmpMode(m) { S.cmp = m; document.querySelectorAll("#cmp-mode button").forEach((b) => b.classList.toggle("on", b.dataset.cmp === m)); renderJob(); }
  $("cmp-mode").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) setCmpMode(b.dataset.cmp); });
  function setCmp(v) { $("cmp-after-wrap").style.clipPath = `inset(0 0 0 ${v}%)`; $("cmp").style.setProperty("--x", v + "%"); }
  $("cmp-range").addEventListener("input", (e) => setCmp(+e.target.value));

  // Diff: pixels whose blurred mean RGB change is above the Snapback threshold glow magenta
  async function drawDiff() {
    const c = current(); const bu = c && beforeUrl(c.before); if (!bu) return;
    const load = (src) => new Promise((ok, no) => { const im = new Image(); im.onload = () => ok(im); im.onerror = no; im.src = src; });
    try {
      const [a, b] = await Promise.all([load(bu), load(outUrl(c.file))]);
      const W = Math.min(1024, b.naturalWidth); const H = Math.round(W * b.naturalHeight / b.naturalWidth);
      const cv = $("diff"); cv.width = W; cv.height = H; const ctx = cv.getContext("2d", { willReadFrequently: true });
      const blur = +$("snap-blur").value * (W / b.naturalWidth);
      ctx.filter = blur > 0 ? `blur(${blur}px)` : "none";
      ctx.drawImage(a, 0, 0, W, H); const da = ctx.getImageData(0, 0, W, H).data;
      ctx.drawImage(b, 0, 0, W, H); const db = ctx.getImageData(0, 0, W, H).data;
      ctx.filter = "none"; ctx.drawImage(b, 0, 0, W, H); const out = ctx.getImageData(0, 0, W, H); const o = out.data;
      const th = +$("snap-th").value;
      for (let i = 0; i < o.length; i += 4) {
        const d = (Math.abs(da[i] - db[i]) + Math.abs(da[i + 1] - db[i + 1]) + Math.abs(da[i + 2] - db[i + 2])) / 3;
        if (d >= th) { o[i] = 255; o[i + 1] = o[i + 1] * 0.25 + 10; o[i + 2] = 133; }
        else { o[i] *= 0.35; o[i + 1] *= 0.35; o[i + 2] *= 0.35; }
      }
      ctx.putImageData(out, 0, 0);
    } catch (e) { /* images not ready */ }
  }

  // ------------------------------------------------------------------ actions
  $("act-cancel").addEventListener("click", async () => { if (S.job) { await api(`/api/jobs/${S.job.id}/cancel`, { method: "POST" }).catch(() => {}); } });
  $("act-reuse").addEventListener("click", () => {
    const c = current(); if (!c) return; const m = c.meta;
    setMode(m.mode === "edit" ? "edit" : "generate");
    if (m.preset && S.app.presets[m.preset]) { $("preset").value = m.preset; renderPresets(); }
    $("prompt").value = (m.chain && m.chain.length) ? m.chain.join("\n") : (m.prompt || ""); saveDraft();
    $("seed").value = m.seed ?? -1; $("seed-lock").checked = true;
    if (m.magic !== undefined) $("magic").checked = !!m.magic;
    if (m.magic_seed !== undefined) $("magic-seed").value = m.magic_seed;
    if (m.aspect) { $("aspect").value = m.aspect; } if (m.megapixels) { S.mp = m.megapixels; renderPresets(); }
    if (m.snapback) { $("snap-on").checked = m.snapback.enabled; $("snap-th").value = m.snapback.change_threshold; $("snap-blur").value = m.snapback.blur; $("snap-feather").value = m.snapback.feather; $("snap-shade").checked = m.snapback.shade_match; syncSnapOutputs(); }
    if (m.caption && m.caption !== m.prompt) { $("caption").value = m.caption; $("caption-box").hidden = false; }
    if (m.mode === "edit" && m.source) {
      S.slots = [null, null, null, null, null];
      [m.source, ...(m.refs || [])].forEach((n, i) => { if (i < 5) S.slots[i] = { name: n, w: 0, h: 0 }; });
      Promise.all(S.slots.map((s) => s ? new Promise((ok) => { const im = new Image(); im.onload = () => { s.w = im.naturalWidth; s.h = im.naturalHeight; ok(); }; im.onerror = ok; im.src = "/api/inputs/" + enc(s.name); }) : null)).then(renderSlots);
    }
    renderGuard(); toast(t("reuse") + " ✓");
  });
  $("act-edit").addEventListener("click", async () => {
    const c = current(); if (!c) return;
    try {
      const r = await api("/api/inputs/from-output", { json: { file: c.file } });
      S.slots = [{ name: r.name, w: r.width, h: r.height }, null, null, null, null];
      setMode("edit"); $("prompt").value = store.get("rmbi.draft.edit", ""); $("caption").value = ""; $("caption-box").hidden = true;
      $("prompt").focus(); loadInputs();
    } catch (err) { toast(err.message, true); }
  });
  $("act-video").addEventListener("click", async () => {
    const c = current(); if (!c) return;
    try { const r = await api("/api/send-to-video", { json: { file: c.file, fit: $("video-fit").value || null } }); toast(t("sent") + r.refmods_name); }
    catch (err) { toast(err.message, true); }
  });
  $("act-fav").addEventListener("click", async () => {
    const c = current(); if (!c) return;
    const r = await api("/api/favorites", { json: { file: c.file } }).catch((e) => { toast(e.message, true); return null; });
    if (r) { S.favs = new Set(r.files); renderStage(); renderStrip(); }
  });

  // ------------------------------------------------------------------ library
  async function loadOutputs() {
    try { const r = await api("/api/outputs?limit=200"); S.outputs = r.files; S.favs = new Set(r.files.filter((f) => f.fav).map((f) => f.file)); renderStrip(); } catch (e) { /* offline */ }
  }
  async function loadInputs() { try { S.inputs = (await api("/api/inputs")).files; if (S.filter === "inputs") renderStrip(); } catch (e) { /* */ } }
  function renderStrip() {
    let items;
    if (S.filter === "inputs") {
      items = S.inputs.map((f) => `<button type="button" data-in="${esc(f.name)}" draggable="true" title="${esc(f.name)}"><img loading="lazy" src="/api/inputs/${enc(f.name)}?thumb=256" alt=""></button>`);
    } else {
      const list = S.filter === "fav" ? S.outputs.filter((f) => S.favs.has(f.file)) : S.outputs;
      const cur = current();
      items = list.map((f) => `<button type="button" data-out="${esc(f.file)}" class="${cur && cur.file === f.file ? "on" : ""}" title="${esc(f.prompt || f.file)}"><img loading="lazy" src="${outUrl(f.file)}?thumb=256" alt="">${S.favs.has(f.file) ? '<span class="star">★</span>' : ""}<span class="mode">${esc((f.mode || "").slice(0, 4))}</span></button>`);
    }
    $("strip").innerHTML = items.join("");
  }
  $("lib-filter").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return; S.filter = b.dataset.f;
    document.querySelectorAll("#lib-filter button").forEach((x) => x.classList.toggle("on", x === b));
    if (S.filter === "inputs") loadInputs(); renderStrip();
  });
  $("strip").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.in) { useInput(b.dataset.in); return; }
    const f = S.outputs.find((x) => x.file === b.dataset.out); if (!f) return;
    S.job = null; sendWatch();
    S.view = { file: f.file, meta: f, before: f.mode === "edit" && f.source ? { input: f.source } : null };
    renderJob(); renderStrip();
  });
  $("strip").addEventListener("dragstart", (e) => { const b = e.target.closest("[data-in]"); if (b) e.dataTransfer.setData("text/rmb-input", b.dataset.in); });

  // ------------------------------------------------------------------ dashboard
  function renderDashboard() {
    if (!S.app) return;
    const files = S.app.models.files || {};
    $("models-tbl").innerHTML = `<tr><th>${t("file")}</th><th>${t("folder")}</th><th>${t("size")}</th><th>${t("status")}</th></tr>` +
      Object.values(files).map((f) => `<tr><td class="mono small">${esc(f.file)}</td><td>${esc(f.folder)}</td><td class="mono">${f.size_gb ?? ""} GB</td>
        <td class="${f.ready ? "ok-t" : "bad-t"}">${f.ready ? (f.local ? "Ready · local" : "Ready · Drive") : "Missing"}</td></tr>`).join("");
  }
  async function loadJobs() {
    try {
      const r = await api("/api/jobs");
      $("jobs-tbl").innerHTML = `<tr><th>${t("job")}</th><th>${t("mode")}</th><th>${t("images")}</th><th>${t("status")}</th><th>${t("time")}</th><th></th></tr>` +
        r.jobs.map((j) => `<tr><td class="mono small">${esc(j.id)}</td><td>${esc(j.mode)}</td><td class="mono">${j.variants.filter((v) => v.status === "done").length}/${j.variants.length}</td>
        <td class="${j.status === "done" ? "ok-t" : j.status === "error" ? "err-t" : "bad-t"}" title="${esc(j.error || "")}">${esc(j.status)}</td>
        <td class="mono">${j.finished_at && j.started_at ? Math.round(j.finished_at - j.started_at) + " s" : ""}</td>
        <td><button class="btn btn-sm" type="button" data-open="${esc(j.id)}">↗</button></td></tr>`).join("");
    } catch (e) { /* */ }
  }
  $("jobs-tbl").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-open]"); if (!b) return;
    try { const j = await api("/api/jobs/" + encodeURIComponent(b.dataset.open)); S.sel = 0; watch(j); showView("studio"); } catch (err) { toast(err.message, true); }
  });
  function showView(v) {
    $("view-studio").hidden = v !== "studio"; $("view-dashboard").hidden = v !== "dashboard";
    document.querySelectorAll("#view-tabs button").forEach((b) => b.classList.toggle("on", b.dataset.view === v));
    if (v === "dashboard") { loadJobs(); renderDashboard(); }
  }
  $("view-tabs").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) showView(b.dataset.view); });
  $("cu-badge").addEventListener("click", () => showView("dashboard"));
  $("cu-set-btn").addEventListener("click", async () => { const v = parseFloat($("cu-set").value); if (!(v >= 0)) return; await api("/api/cu", { json: { action: "set", balance: v } }).catch((e) => toast(e.message, true)); });
  $("cu-add").addEventListener("click", async () => { await api("/api/cu", { json: { action: "add", amount: 200 } }).catch((e) => toast(e.message, true)); });

  // ------------------------------------------------------------------ monitor drawer
  function openDrawer(open) { $("monitor").hidden = !open; $("monitor-btn").setAttribute("aria-expanded", String(open)); if (open) renderLog(); }
  $("monitor-btn").addEventListener("click", () => openDrawer($("monitor").hidden));
  $("status-pill").addEventListener("click", () => openDrawer($("monitor").hidden));
  $("monitor-close").addEventListener("click", () => openDrawer(false));
  $("log-filter").addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; S.logLevel = b.dataset.l; document.querySelectorAll("#log-filter button").forEach((x) => x.classList.toggle("on", x === b)); renderLog(); });
  $("log-src").addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; S.logSrc = b.dataset.s; document.querySelectorAll("#log-src button").forEach((x) => x.classList.toggle("on", x === b)); renderLog(); });
  function visibleLogs() {
    return S.logs.filter((l) => (S.logLevel === "all" || l[1] === S.logLevel || (S.logLevel === "warn" && l[1] === "error")) && (S.logSrc === "all" || l[2] === S.logSrc));
  }
  function renderLog() {
    if ($("monitor").hidden) return;
    const el = $("log"); const atBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 30;
    el.innerHTML = visibleLogs().slice(-800).map((l) => `<span class="l-${l[1]} s-${l[2]}">${esc(l[3])}</span>`).join("\n");
    if (atBottom) el.scrollTop = el.scrollHeight;
  }
  $("log-copy").addEventListener("click", async () => { try { await navigator.clipboard.writeText(visibleLogs().map((l) => l[3]).join("\n")); toast(t("copied")); } catch (e) { toast(e.message, true); } });
  $("log-diag").addEventListener("click", async () => {
    const d = $("diag"); d.hidden = false; d.textContent = "…";
    try { d.textContent = (await api("/api/ai/diagnose", { method: "POST" })).text; } catch (err) { d.textContent = err.message; }
  });
  $("free-vram").addEventListener("click", async () => { await api("/api/free", { method: "POST" }).catch(() => {}); toast("VRAM ✓"); });

  // ------------------------------------------------------------------ live status
  const gb = (x) => (x == null ? "–" : (+x).toFixed(1));
  function setDot(id, state, tip) { const el = $(id); el.dataset.state = state; if (tip) el.title = tip; }
  function onTick(st) {
    S.status = st;
    const c = st.comfy || {}; const g = st.gpu || {}; const d = st.drive || {};
    setDot("sd-drive", d.ok ? "ok" : d.mounted ? "warn" : "down", `Google Drive · ${d.latency_ms ?? "–"} ms · free ${d.free_gb ?? "–"} GB`);
    const busy = !!(c.render && c.render.prompt_id);
    setDot("sd-comfy", !c.online ? "down" : busy ? "busy" : "ok", `ComfyUI · queue ${(c.queue || {}).running || 0}/${(c.queue || {}).pending || 0}`);
    const hf = st.hf || {};
    setDot("sd-hf", hf.state === "ok" ? "ok" : hf.state === "unknown" ? "off" : "warn", hf.text || "");
    const vr = g.vram_total_gb ? g.vram_used_gb / g.vram_total_gb : 0;
    setDot("sd-gpu", !g.available ? "off" : vr > 0.92 ? "warn" : busy ? "busy" : "ok", `${g.name || "GPU"} · ${gb(g.vram_used_gb)}/${gb(g.vram_total_gb)} GB · ${g.load ?? 0}% · ${g.temp_c ?? "–"}°C`);
    $("sd-gpu-name").textContent = S.app ? S.app.gpu : "GPU";
    // pill
    const job = st.job; let txt, led;
    if (!c.online) { txt = t("offline"); led = "down"; }
    else if (job && job.status === "running") { const p = job.progress || {}; txt = `${t("rendering")} ${p.step || 0}/${p.steps || ""}`; led = "busy"; }
    else if (st.queued) { txt = t("queued") + " " + st.queued; led = "busy"; }
    else if (S.app && !Object.values(S.app.models.presets).some((p) => p.ready)) { txt = t("noModel"); led = "warn"; }
    else { txt = t("ready"); led = "ok"; }
    $("status-text").textContent = txt; $("status-led").className = "led " + led; $("monitor-led").className = "led led-mini " + led;
    $("status-gpu").textContent = g.name ? `${gb(g.vram_used_gb)}/${gb(g.vram_total_gb)} GB` : "";
    // ticker
    const r = c.render || {};
    if (r.s_per_it) { $("ticker").classList.remove("idle"); $("tk-val").textContent = r.s_per_it < 1 ? `⚡ ${(1 / r.s_per_it).toFixed(2)} it/s` : `⚡ ${r.s_per_it.toFixed(2)} s/it · ETA ${r.eta_s ?? "–"}s`; }
    else { $("ticker").classList.add("idle"); const io = st.io || {}; const bps = (io.read_bps || 0) + (io.write_bps || 0); $("tk-val").textContent = bps > 1e6 ? `⇅ ${(bps / 1e6).toFixed(1)} MB/s` : "idle"; }
    // CU
    const cu = st.cu || {};
    if (cu.balance != null) { $("cu-val").textContent = (+cu.balance).toFixed(2); $("cu-rate").textContent = cu.rate ? `~${(+cu.rate).toFixed(2)}/hr` : ""; }
    // dashboard cards
    if (!$("view-dashboard").hidden) {
      $("d-gpu").textContent = `${gb(g.vram_used_gb)} / ${gb(g.vram_total_gb)} GB`; $("d-vram").style.width = (vr * 100) + "%";
      $("d-gpu-sub").textContent = `${g.name || "–"} · load ${g.load ?? 0}% · ${g.temp_c ?? "–"}°C`;
      const s = st.system || {}; $("d-ram").textContent = `${gb(s.ram_used_gb)} / ${gb(s.ram_total_gb)} GB`; $("d-ram-bar").style.width = (s.ram_percent || 0) + "%";
      $("d-disk").textContent = `disk free ${gb(s.disk_free_gb)} GB`;
      $("d-drive").textContent = `${gb(d.free_gb)} GB free`; $("d-drive-sub").textContent = `${d.latency_ms ?? "–"} ms · outputs ${d.outputs_gb ?? "–"} GB`;
      $("d-cu").textContent = cu.balance != null ? (+cu.balance).toFixed(2) + " CU" : "–"; $("d-cu-sub").textContent = cu.gpu ? `${cu.gpu} · ${cu.rate}/hr` : "";
    }
    $("telemetry").innerHTML = [`GPU ${esc(g.name || "–")} ${gb(g.vram_used_gb)}/${gb(g.vram_total_gb)} GB ${g.load ?? 0}%`,
      `RAM ${gb((st.system || {}).ram_used_gb)}/${gb((st.system || {}).ram_total_gb)} GB`, `Disk ${gb((st.system || {}).disk_free_gb)} GB free`,
      `Drive ${d.latency_ms ?? "–"} ms`, `ComfyUI ${c.online ? "online" : "offline"}`].map((x) => `<span>${x}</span>`).join("");
    const up = st.uptime_s ? `${Math.floor(st.uptime_s / 3600)}h ${Math.floor(st.uptime_s % 3600 / 60)}m` : "";
    $("footer").textContent = `RMB Image Studio ${S.app ? S.app.version : ""} · ${S.app && S.app.git.commit ? S.app.git.commit : ""} · up ${up} · CPU ${(st.system || {}).cpu_percent ?? 0}%`;
  }
  let lastPreview = 0;
  function onWatch(job) {
    const prev = S.job; S.job = job;
    if (job.status === "done" && prev && prev.status !== "done") { loadOutputs(); toastOnce(job.id + "ok", "✓ " + job.variants.filter((v) => v.status === "done").length + " " + t("images")); }
    const firstDone = job.variants.findIndex((v) => v.file);
    if (curVariant() && !curVariant().file && firstDone >= 0 && job.status !== "running") S.sel = firstDone;
    renderJob();
    if (job.status === "running" && S.status && S.status.preview_seq !== lastPreview) {
      lastPreview = S.status.preview_seq; $("live-preview").src = "/api/preview?s=" + lastPreview; $("live-preview").hidden = false;
    }
    if (job.status !== "running") $("live-preview").hidden = true;
  }

  let ws = null;
  function connect() {
    ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws/live");
    ws.onopen = sendWatch;
    ws.onmessage = (e) => {
      let m; try { m = JSON.parse(e.data); } catch (err) { return; }
      if (m.status) onTick(m.status);
      if (m.log) { S.logs.push(...m.log); if (S.logs.length > 3000) S.logs = S.logs.slice(-3000); renderLog(); }
      if (m.watch) onWatch(m.watch);
    };
    ws.onclose = () => setTimeout(connect, 2000);
  }

  // ------------------------------------------------------------------ keyboard
  document.addEventListener("keydown", (e) => {
    const typing = e.target && /^(TEXTAREA|INPUT|SELECT)$/.test(e.target.tagName);
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); generate(); return; }
    if (e.altKey && (e.key === "1" || e.key === "2")) { e.preventDefault(); setMode(e.key === "1" ? "generate" : "edit"); return; }
    if (e.key === "Escape") { openDrawer(false); return; }
    if (typing) return;
    if (/^[1-4]$/.test(e.key) && S.job && S.job.variants[+e.key - 1]) { S.sel = +e.key - 1; renderJob(); }
    else if (e.key === "e" || e.key === "E") $("act-edit").click();
    else if (e.key === "v" || e.key === "V") $("act-video").click();
    else if (e.key === " " && !e.repeat) {
      const c = current(); const bu = c && beforeUrl(c.before);
      if (bu) { e.preventDefault(); $("img-main").dataset.after = $("img-main").src; $("img-main").src = bu; }
    }
  });
  document.addEventListener("keyup", (e) => {
    if (e.key === " " && $("img-main").dataset.after) { $("img-main").src = $("img-main").dataset.after; delete $("img-main").dataset.after; }
  });

  // ------------------------------------------------------------------ boot
  async function boot() {
    try { S.app = await api("/api/state"); }
    catch (e) { toast(e.message, true); setTimeout(boot, 3000); return; }
    $("video-fit").innerHTML = `<option value="">${esc(t("fitKeep"))}</option>` + (S.app.video_fits || []).map((f) => `<option>${esc(f)}</option>`).join("");
    setMode(S.mode);
    $("prompt").value = store.get("rmbi.draft." + S.mode, "");
    applyLang();
    connect(); loadOutputs(); loadInputs();
    try { const js = await api("/api/jobs"); const live = js.jobs.find((j) => j.status === "running" || j.status === "queued"); if (live) watch(live); } catch (e) { /* */ }
  }
  boot();
})();
