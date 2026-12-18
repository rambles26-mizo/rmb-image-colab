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
    logs: [], logLevel: "all", logSrc: store.get("rmbi.logSrc", "all"), logFollow: true, logCleared: { all: 0, comfy: 0, studio: 0, job: 0 },
    settings: {}, capOrig: null, capPrompt: null,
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
        <img src="api/inputs/${enc(s.name)}?thumb=256" alt="">${tag}<button class="x" type="button" data-x="${i}" aria-label="remove">✕</button>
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
        const r = await api("api/upload", { method: "POST", body: fd });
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
      const r = await api("api/token-budget", { json: { source: name, refs: [] } });
      const img = new Image(); img.src = "api/inputs/" + enc(name);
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
      const r = await api("api/magic-preview", { json: body });
      let txt = r.caption; try { txt = JSON.stringify(JSON.parse(r.caption), null, 1); } catch (e) { /* keep raw */ }
      setCaption(txt, true); toast(t("captionReady"));
    } catch (err) { toast(err.message, true); } finally { btn.disabled = false; }
  });
  $("caption-drop").addEventListener("click", () => { $("caption").value = ""; $("caption-box").hidden = true; S.capOrig = null; S.capPrompt = null; });

  // ------------------------------------------------------------------ AI enhance
  $("ai-enhance").addEventListener("click", async () => {
    const txt = $("prompt").value.trim(); if (!txt) return;
    const b = $("ai-enhance"); b.disabled = true;
    try { const r = await api("api/ai/enhance", { json: { text: txt, preset: curKey() } }); $("prompt").value = r.text; saveDraft(); toast(r.engine === "gemini" ? "Gemini ✓" : "Google Translate ✓"); }
    catch (err) { toast(err.message, true); } finally { b.disabled = false; }
  });

  // ------------------------------------------------------------------ generate
  async function generate() {
    const body = { preset: curKey(), prompt: $("prompt").value, magic: $("magic").checked, magic_seed: +$("magic-seed").value || 42,
      steps: +$("steps").value || 12, batch: S.batch, seed: +$("seed").value, seed_mode: $("seed-mode").value };
    if (!$("caption-box").hidden && $("caption").value.trim()) {
      const ci = capInfo();
      if (ci.bad && !confirm(t("capInvalidAsk") + "\n" + ci.msg)) { $("caption").focus(); return; }
      body.caption = $("caption").value.trim(); saveCapHist();
    }
    if (S.mode === "generate") { body.aspect = $("aspect").value; body.megapixels = S.mp; }
    else {
      if (!S.slots[0]) { toast(t("needSource"), true); return; }
      body.source = S.slots[0].name; body.refs = S.slots.slice(1, maxRefs()).filter(Boolean).map((s) => s.name);
      body.snapback = { enabled: $("snap-on").checked, change_threshold: +$("snap-th").value, blur: +$("snap-blur").value,
        feather: +$("snap-feather").value, shade_match: $("snap-shade").checked };
      if ($("chain-on").checked) body.chain = $("prompt").value.split("\n").map((x) => x.trim()).filter(Boolean);
    }
    try {
      const job = await api("api/jobs", { json: body });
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
      if (req.mode === "upscale") {
        const o = S.outputs.find((x) => x.file === v.file) || {};
        return { file: v.file, meta: { ...o, mode: "upscale", prompt: v.prompt, seed: v.seed, size: v.size, render_s: v.render_s, factor: v.factor,
          upscaler: req.upscaler, upscaled_from: v.source_file, job: S.job.id, sent: o.sent || (v.sent ? [v.sent] : null) }, before: { out: v.source_file } };
      }
      const before = req.mode === "edit" ? (req.chain && req.chain.length && S.sel > 0 ? { out: S.job.variants[S.sel - 1].file } : { input: req.source }) : null;
      const o = S.outputs.find((x) => x.file === v.file) || {};
      return { file: v.file, meta: { ...req, prompt: v.prompt, seed: v.seed, caption: v.caption, size: v.size, render_s: v.render_s, job: S.job.id, sent: o.sent }, before };
    }
    if (S.view) return S.view;
    return null;
  }
  const outUrl = (f) => "api/outputs/" + enc(f);
  const beforeUrl = (b) => b ? (b.input ? "api/inputs/" + enc(b.input) : b.out ? outUrl(b.out) : null) : null;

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
      const stTxt = t("st_" + (pr.stage || "prep"));
      $("prog-text").textContent = j.status === "queued" ? t("queued") : pr.stage === "render" && pr.steps ? `${pr.step || 0}/${pr.steps}` : `${Math.round(pr.pct || 0)}%`;
      $("prog-node").textContent = (vs.length > 1 ? `v${(pr.variant || 0) + 1}/${vs.length} · ` : "") + (j.status === "queued" ? "" : stTxt);
    }
    renderStepline(j);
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
    ["act-reuse", "act-edit", "act-video", "act-fav", "act-up", "act-del"].forEach((id) => { $(id).disabled = !has; });
    const running = S.job && (S.job.status === "running" || S.job.status === "queued");
    if (running && S.job.variants.some((v) => v.file === (c && c.file))) $("act-del").disabled = true;
    renderSent(c);
    $("act-dl").setAttribute("aria-disabled", has ? "false" : "true");
    $("caption-out").hidden = !(has && c.meta && c.meta.caption && c.meta.caption !== c.meta.prompt);
    if (!has) { $("meta-line").textContent = ""; return; }
    $("act-dl").href = outUrl(c.file) + "?download=1";
    $("act-fav").textContent = S.favs.has(c.file) ? "★" : "☆";
    $("caption-text").textContent = c.meta.caption || "";
    const m = c.meta;
    $("meta-line").textContent = [c.file, m.size ? m.size.join("×") : "", m.seed != null ? "seed " + m.seed : "", m.render_s ? m.render_s + " s" : "",
      m.mode === "upscale" ? `✨ ×${m.factor || ""} ${m.upscaler || ""}` : m.mode].filter(Boolean).join(" · ");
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
  $("act-cancel").addEventListener("click", async () => { if (S.job) { await api(`api/jobs/${S.job.id}/cancel`, { method: "POST" }).catch(() => {}); } });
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
    if (m.caption && m.caption !== m.prompt) { let cap = m.caption; try { cap = JSON.stringify(JSON.parse(cap), null, 1); } catch (e) { /* raw */ } setCaption(cap, false); S.capOrig = cap; S.capPrompt = null; }
    if (m.mode === "edit" && m.source) {
      S.slots = [null, null, null, null, null];
      [m.source, ...(m.refs || [])].forEach((n, i) => { if (i < 5) S.slots[i] = { name: n, w: 0, h: 0 }; });
      Promise.all(S.slots.map((s) => s ? new Promise((ok) => { const im = new Image(); im.onload = () => { s.w = im.naturalWidth; s.h = im.naturalHeight; ok(); }; im.onerror = ok; im.src = "api/inputs/" + enc(s.name); }) : null)).then(renderSlots);
    }
    renderGuard(); toast(t("reuse") + " ✓");
  });
  $("act-edit").addEventListener("click", async () => {
    const c = current(); if (!c) return;
    try {
      const r = await api("api/inputs/from-output", { json: { file: c.file } });
      S.slots = [{ name: r.name, w: r.width, h: r.height }, null, null, null, null];
      setMode("edit"); $("prompt").value = store.get("rmbi.draft.edit", ""); $("caption").value = ""; $("caption-box").hidden = true;
      $("prompt").focus(); loadInputs();
    } catch (err) { toast(err.message, true); }
  });
  $("act-video").addEventListener("click", () => { const c = current(); if (c) openSend(c.file); });
  $("act-up").addEventListener("click", () => { const c = current(); if (c) openUpscale([c.file]); });
  $("act-del").addEventListener("click", () => { const c = current(); if (c) askDelete({ file: c.file }); });
  $("act-fav").addEventListener("click", async () => {
    const c = current(); if (!c) return;
    const r = await api("api/favorites", { json: { file: c.file } }).catch((e) => { toast(e.message, true); return null; });
    if (r) { S.favs = new Set(r.files); renderStage(); renderStrip(); }
  });

  // ------------------------------------------------------------------ library
  async function loadOutputs() {
    try { const r = await api("api/outputs?limit=200"); S.outputs = r.files; S.favs = new Set(r.files.filter((f) => f.fav).map((f) => f.file)); renderStrip(); } catch (e) { /* offline */ }
  }
  async function loadInputs() { try { S.inputs = (await api("api/inputs")).files; if (S.filter === "inputs") renderStrip(); } catch (e) { /* */ } }
  function renderStrip() {
    let items;
    if (S.filter === "inputs") {
      items = S.inputs.map((f) => `<button type="button" data-in="${esc(f.name)}" draggable="true" title="${esc(f.name)}"><img loading="lazy" src="api/inputs/${enc(f.name)}?thumb=256" alt=""></button>`);
    } else {
      const list = S.filter === "fav" ? S.outputs.filter((f) => S.favs.has(f.file)) : S.filter === "up" ? S.outputs.filter((f) => f.mode === "upscale")
        : S.filter === "sent" ? S.outputs.filter((f) => f.sent) : S.outputs;
      const cur = current();
      items = list.map((f) => `<div class="tile ${cur && cur.file === f.file ? "on" : ""}" data-out="${esc(f.file)}">
        <button type="button" class="tile-open" title="${esc(f.prompt || f.file)}"><img loading="lazy" src="${outUrl(f.file)}?thumb=256" alt=""></button>
        ${S.favs.has(f.file) ? '<span class="star">★</span>' : ""}<span class="mode">${f.mode === "upscale" ? "✨×" + (f.factor || "") : esc((f.mode || "").slice(0, 4))}</span>
        ${f.sent ? `<span class="tile-sent" title="${esc(t("sentBadge") + " · " + f.sent[0].mention)}">🎬</span>` : ""}
        <div class="tile-acts"><button type="button" data-a="up" title="${esc(t("upscale"))}">✨</button><button type="button" data-a="send" title="${esc(t("sendVideo"))}">📤</button><button type="button" data-a="del" title="${esc(t("delete"))}">🗑</button></div></div>`);
      if (!items.length) items = [`<p class="hint">${esc(t(S.filter === "all" ? "libEmpty" : "libEmptyFilter"))}</p>`];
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
    const tile = b.closest(".tile"); if (!tile) return;
    const f = S.outputs.find((x) => x.file === tile.dataset.out); if (!f) return;
    const a = b.dataset.a;
    if (a === "up") { openUpscale([f.file]); return; }
    if (a === "send") { openSend(f.file); return; }
    if (a === "del") { askDelete({ file: f.file }); return; }
    showOutput(f);
  });
  function showOutput(f) {
    S.job = null; sendWatch();
    S.view = { file: f.file, meta: f, before: f.mode === "edit" && f.source ? { input: f.source } : f.mode === "upscale" && f.upscaled_from ? { out: f.upscaled_from } : null };
    renderJob(); renderStrip();
  }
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
      const r = await api("api/jobs");
      $("jobs-tbl").innerHTML = `<tr><th>${t("job")}</th><th>${t("mode")}</th><th>${t("images")}</th><th>${t("status")}</th><th>${t("time")}</th><th></th></tr>` +
        r.jobs.map((j) => `<tr><td class="mono small">${esc(j.id)}</td><td>${esc(j.mode)}</td><td class="mono">${j.variants.filter((v) => v.status === "done").length}/${j.variants.length}</td>
        <td class="${j.status === "done" ? "ok-t" : j.status === "error" ? "err-t" : "bad-t"}" title="${esc(j.error || "")}">${esc(j.status)}</td>
        <td class="mono">${j.finished_at && j.started_at ? Math.round(j.finished_at - j.started_at) + " s" : ""}</td>
        <td class="nowrap"><button class="btn btn-sm" type="button" data-open="${esc(j.id)}" title="${esc(t("open"))}">↗</button>
          <button class="btn btn-sm btn-ghost btn-del" type="button" data-deljob="${esc(j.id)}" title="${esc(t("delete"))}" ${j.status === "running" || j.status === "queued" ? "disabled" : ""}>🗑</button></td></tr>`).join("");
      S.jobsList = r.jobs;
    } catch (e) { /* */ }
  }
  $("jobs-tbl").addEventListener("click", async (e) => {
    const d = e.target.closest("[data-deljob]");
    if (d) { const j = (S.jobsList || []).find((x) => x.id === d.dataset.deljob); if (j) askDelete({ job: j }); return; }
    const b = e.target.closest("[data-open]"); if (!b) return;
    try { const j = await api("api/jobs/" + encodeURIComponent(b.dataset.open)); S.sel = 0; watch(j); showView("studio"); } catch (err) { toast(err.message, true); }
  });
  function showView(v) {
    $("view-studio").hidden = v !== "studio"; $("view-dashboard").hidden = v !== "dashboard";
    document.querySelectorAll("#view-tabs button").forEach((b) => b.classList.toggle("on", b.dataset.view === v));
    if (v === "dashboard") { loadJobs(); renderDashboard(); }
    store.set("rmbi.view", v);
  }
  $("view-tabs").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) showView(b.dataset.view); });
  $("cu-badge").addEventListener("click", () => showView("dashboard"));
  $("cu-set-btn").addEventListener("click", async () => { const v = parseFloat($("cu-set").value); if (!(v >= 0)) return; await api("api/cu", { json: { action: "set", balance: v } }).catch((e) => toast(e.message, true)); });
  $("cu-add").addEventListener("click", async () => { await api("api/cu", { json: { action: "add", amount: 200 } }).catch((e) => toast(e.message, true)); });

  // ------------------------------------------------------------------ monitor drawer
  function openDrawer(open) {
    $("monitor").hidden = !open; $("monitor-btn").setAttribute("aria-expanded", String(open)); $("monitor-btn").classList.toggle("on", open);
    if (open) { $("log-dot").hidden = true; setFollow(true); renderLog(); }
  }
  $("monitor-btn").addEventListener("click", () => openDrawer($("monitor").hidden));
  $("status-pill").addEventListener("click", () => openDrawer($("monitor").hidden));
  $("monitor-close").addEventListener("click", () => openDrawer(false));
  $("log-filter").addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; S.logLevel = b.dataset.l; document.querySelectorAll("#log-filter button").forEach((x) => x.classList.toggle("on", x === b)); renderLog(); });
  function pickLogSrc(v) { S.logSrc = v; store.set("rmbi.logSrc", v); document.querySelectorAll("#log-src button").forEach((x) => x.classList.toggle("on", x.dataset.s === v)); setFollow(true); renderLog(); }
  $("log-src").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) pickLogSrc(b.dataset.s); });
  const jobLevel = (txt) => /❌|error|traceback/i.test(txt) ? "error" : /⚠️|warn/i.test(txt) ? "warn" : "info";
  function jobLogLines() {
    const lines = (S.job && S.job.log) || [];
    return lines.map((txt, i) => [i + 1, jobLevel(txt), "job", txt]);
  }
  function visibleLogs() {
    const src = S.logSrc;
    const base = src === "job" ? jobLogLines() : S.logs.filter((l) => src === "all" || l[2] === src);
    const cut = S.logCleared[src] || 0;
    return base.filter((l) => l[0] > cut && (S.logLevel === "all" || l[1] === S.logLevel || (S.logLevel === "warn" && l[1] === "error")));
  }
  let logRaf = 0;
  function renderLog() {
    if ($("monitor").hidden || logRaf) return;
    logRaf = requestAnimationFrame(() => {
      logRaf = 0;
      const el = $("log"); const list = visibleLogs().slice(-800);
      el.innerHTML = list.length ? list.map((l) => `<span class="l-${l[1]} s-${l[2]}">${esc(l[3])}</span>`).join("\n") : `<span class="muted">${esc(t(S.logSrc === "job" ? "logEmptyJob" : "logEmpty"))}</span>`;
      if (S.logFollow) el.scrollTop = el.scrollHeight;
    });
  }
  function setFollow(on) { S.logFollow = on; $("log-follow").classList.toggle("on", on); $("log-follow").setAttribute("aria-pressed", String(on)); $("log-follow").textContent = on ? "⤓ " + t("follow") : "⤓ " + t("toLatest"); if (on) { const el = $("log"); el.scrollTop = el.scrollHeight; } }
  $("log").addEventListener("scroll", () => { const el = $("log"); const atEnd = el.scrollTop + el.clientHeight >= el.scrollHeight - 24; if (atEnd !== S.logFollow) setFollow(atEnd); }, { passive: true });
  $("log-follow").addEventListener("click", () => setFollow(true));
  $("log-clear").addEventListener("click", () => {
    const src = S.logSrc;
    S.logCleared[src] = src === "job" ? jobLogLines().length : (S.logs.length ? S.logs[S.logs.length - 1][0] : 0);
    renderLog(); toast(t("logCleared"));
  });
  $("log-copy").addEventListener("click", async () => { try { await navigator.clipboard.writeText(visibleLogs().map((l) => l[3]).join("\n")); toast(t("copied")); } catch (e) { toast(e.message, true); } });
  $("log-diag").addEventListener("click", async () => {
    const d = $("diag"); d.hidden = false; d.textContent = "…";
    try { d.textContent = (await api("api/ai/diagnose", { method: "POST" })).text; } catch (err) { d.textContent = err.message; }
  });
  async function freeVram(btn) {
    const before = S.status && S.status.gpu ? S.status.gpu.vram_used_gb : null;
    if (btn) { btn.disabled = true; btn.classList.add("spin"); }
    try {
      await api("api/free", { method: "POST" });
      setTimeout(() => {
        const after = S.status && S.status.gpu ? S.status.gpu.vram_used_gb : null;
        toast(before != null && after != null ? t("freed", { a: (+before).toFixed(1), b: (+after).toFixed(1) }) : t("freedPlain"));
      }, 2500);
    } catch (err) { toast(t("freeFail") + err.message, true); }
    finally { setTimeout(() => { if (btn) { btn.disabled = false; btn.classList.remove("spin"); } }, 2500); }
  }
  $("free-vram").addEventListener("click", (e) => freeVram(e.currentTarget));
  $("mh-free").addEventListener("click", (e) => freeVram(e.currentTarget));

  // ------------------------------------------------------------------ live status
  const gb = (x) => (x == null ? "–" : (+x).toFixed(1));
  function setDot(id, state, tip) { const el = $(id); el.dataset.state = state; if (tip) el.title = tip; }
  function onTick(st) {
    S.status = st;
    const c = st.comfy || {}; const g = st.gpu || {}; const d = st.drive || {};
    // ไฟสถานะตามผลจริง: เขียว = ใช้ได้ (กะพริบ = กำลังทำงาน) · ส้ม = ใช้ได้แต่มีปัญหา · แดง = ใช้ไม่ได้ · เทา = ยังไม่ได้ตรวจ/ไม่ได้ตั้ง
    const busy = !!(c.render && c.render.prompt_id) || !!st.busy;
    const dmin = (S.app && S.app.drive_min_gb) || 3;
    if (!d.checked_at) setDot("sd-drive", "off", t("dotChecking"));
    else if (!d.mounted || !d.ok) setDot("sd-drive", "down", d.mounted ? t("driveWriteFail") : t("driveNotMounted"));
    else if ((d.latency_ms || 0) > 2000 || (d.free_gb != null && d.free_gb < dmin)) setDot("sd-drive", "warn", `Google Drive · ${d.latency_ms} ms · free ${d.free_gb ?? "–"} GB · ${t("driveSlow")}`);
    else setDot("sd-drive", "ok", `Google Drive · ${d.latency_ms ?? "–"} ms · free ${d.free_gb ?? "–"} GB`);
    const q = c.queue || {};
    if (!c.online) setDot("sd-comfy", "down", t("comfyDown"));
    else if (!c.ws) setDot("sd-comfy", "warn", t("comfyNoWs"));
    else setDot("sd-comfy", busy ? "busy" : "ok", `ComfyUI · ${busy ? t("rendering") : t("ready")} · queue ${q.running || 0}/${q.pending || 0}`);
    const hf = st.hf || {};
    setDot("sd-hf", hf.state === "ok" ? "ok" : hf.state === "unknown" ? "off" : "warn", hf.text || "");
    const vr = g.vram_total_gb ? g.vram_used_gb / g.vram_total_gb : 0;
    const gtip = `${g.name || "GPU"} · VRAM ${gb(g.vram_used_gb)}/${gb(g.vram_total_gb)} GB · ${g.load ?? 0}% · ${g.temp_c ?? "–"}°C`;
    if (!g.available) setDot("sd-gpu", c.online ? "down" : "off", t("noGpu"));
    else if (vr > 0.92 || (g.temp_c || 0) >= 85) setDot("sd-gpu", "warn", gtip + " · " + t("gpuHot"));
    else setDot("sd-gpu", busy ? "busy" : "ok", gtip);
    $("sd-gpu-name").textContent = S.app ? S.app.gpu : "GPU";
    const gm = st.gemini || {};
    const gmState = gm.state === "ok" ? "ok" : gm.state === "warn" ? "warn" : gm.state === "bad" ? "down" : "off";
    setDot("sd-gemini", gmState, gm.state === "off" ? t("geminiOff") : gm.state === "checking" ? t("dotChecking") : `Gemini · ${gm.text || gm.state}${gm.via === "call" ? " · " + t("lastCall") : ""}`);
    renderMem(st);
    // pill
    const job = st.job; let txt, led;
    if (!c.online) { txt = t("offline"); led = "down"; }
    else if (job && job.status === "running") { const p = job.progress || {}; txt = `${t("st_" + (p.stage || "prep"))} ${p.stage === "render" && p.steps ? `${p.step || 0}/${p.steps}` : Math.round(p.pct || 0) + "%"}`; led = "busy"; }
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
    const pj = st.job;
    $("topprog").hidden = !(pj && pj.status === "running");
    if (pj && pj.status === "running") $("topprog-fill").style.width = Math.max(2, (pj.progress || {}).pct || 0) + "%";
    cardDots();
  }
  let lastPreview = 0;
  function onWatch(job) {
    const prev = S.job; S.job = job;
    if (job.status === "done" && prev && prev.status !== "done") {
      loadOutputs(); toastOnce(job.id + "ok", "✓ " + job.variants.filter((v) => v.status === "done").length + " " + t("images") + (job.mode === "upscale" && job.request.then_send ? " · 📤 RMB Video" : ""));
    }
    if (S.logSrc === "job") renderLog();
    const firstDone = job.variants.findIndex((v) => v.file);
    if (curVariant() && !curVariant().file && firstDone >= 0 && job.status !== "running") S.sel = firstDone;
    renderJob();
    if (job.status === "running" && S.status && S.status.preview_seq !== lastPreview) {
      lastPreview = S.status.preview_seq; $("live-preview").src = "api/preview?s=" + lastPreview; $("live-preview").hidden = false;
    }
    if (job.status !== "running") $("live-preview").hidden = true;
  }

  // สถานะสด: WebSocket เป็นหลัก ถ้า proxy (Colab *.colab.dev / trycloudflare) ส่ง WebSocket ไม่ผ่าน
  // หรือเปิดได้แต่ไม่มีข้อมูลเกิน 4 วินาที จะดึง api/live แบบ HTTP ทุก 1.5 วินาทีแทน ไฟสถานะจึงไม่ค้างที่ "–"
  let ws = null; let wsLast = 0; let pollBusy = false; let liveSeq = -1;
  function onLive(m) {
    if (m.status) onTick(m.status);
    if (m.log && m.log.length) {
      const fresh = m.log.filter((l) => l[0] > (S.logs.length ? S.logs[S.logs.length - 1][0] : -1));
      if (fresh.length) {
        S.logs.push(...fresh); if (S.logs.length > 3000) S.logs = S.logs.slice(-3000);
        if ($("monitor").hidden && fresh.some((l) => l[1] === "error")) $("log-dot").hidden = false;
        renderLog();
      }
      liveSeq = Math.max(liveSeq, m.log[m.log.length - 1][0]);
    }
    if (m.watch) onWatch(m.watch);
  }
  function connect() {
    try { ws = new WebSocket(new URL("ws/live", location.href).href.replace(/^http/, "ws")); }
    catch (e) { ws = null; setTimeout(connect, 15000); return; }
    ws.onopen = sendWatch;
    ws.onmessage = (e) => {
      let m; try { m = JSON.parse(e.data); } catch (err) { return; }
      wsLast = Date.now(); onLive(m);
    };
    ws.onerror = () => {};
    ws.onclose = () => { ws = null; setTimeout(connect, Date.now() - wsLast < 10000 ? 2000 : 15000); };
  }
  async function poll() {
    if (!S.app || pollBusy || Date.now() - wsLast < 4000) return;
    pollBusy = true;
    try {
      const q = new URLSearchParams({ since: String(liveSeq) });
      if (S.job) q.set("job", S.job.id);
      onLive(await api("api/live?" + q));
    } catch (e) { /* server ยังไม่ตอบ ลองรอบหน้า */ }
    finally { pollBusy = false; }
  }
  setInterval(poll, 1500);

  // ------------------------------------------------------------------ keyboard
  document.addEventListener("keydown", (e) => {
    const typing = e.target && /^(TEXTAREA|INPUT|SELECT)$/.test(e.target.tagName);
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); generate(); return; }
    if (e.altKey && (e.key === "1" || e.key === "2")) { e.preventDefault(); setMode(e.key === "1" ? "generate" : "edit"); return; }
    if (e.key === "Escape") { if (!$("modal-bg").hidden) { closeModal(); return; } openDrawer(false); return; }
    if (!$("modal-bg").hidden) return;
    if (typing) return;
    if (/^[1-4]$/.test(e.key) && S.job && S.job.variants[+e.key - 1]) { S.sel = +e.key - 1; renderJob(); }
    else if (e.key === "e" || e.key === "E") $("act-edit").click();
    else if (e.key === "v" || e.key === "V") $("act-video").click();
    else if (e.key === "u" || e.key === "U") $("act-up").click();
    else if (e.key === "Delete") $("act-del").click();
    else if (e.key === "l" || e.key === "L") openDrawer($("monitor").hidden);
    else if (e.key === " " && !e.repeat) {
      const c = current(); const bu = c && beforeUrl(c.before);
      if (bu) { e.preventDefault(); $("img-main").dataset.after = $("img-main").src; $("img-main").src = bu; }
    }
  });
  document.addEventListener("keyup", (e) => {
    if (e.key === " " && $("img-main").dataset.after) { $("img-main").src = $("img-main").dataset.after; delete $("img-main").dataset.after; }
  });

  // ------------------------------------------------------------------ step line (Progress) during a job
  const STEP_UI = ["prep", "load", "render", "save"];
  const fmtDur = (s) => { s = Math.max(0, Math.round(s)); return s >= 60 ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` : `${s}s`; };
  let stepTimer = null;
  function renderStepline(j) {
    const box = $("stepline");
    if (!j || j.status === "error" && !j.started_at) { box.hidden = true; return; }
    box.hidden = false;
    const pr = j.progress || {}; const st = pr.stages || {};
    const running = j.status === "running" || j.status === "queued";
    const ui = (k) => k === "prep" ? (st.magic === "active" || st.prep === "active" ? "active" : (st.prep || st.magic) ? "done" : "") : (st[k] || "");
    box.querySelectorAll("#steps-ol li").forEach((li) => {
      let s = ui(li.dataset.st);
      if (!running && j.status === "done") s = s === "cached" ? "cached" : s ? "done" : "cached";
      if (!running && j.status !== "done" && s === "active") s = "fail";
      li.className = s;
      li.title = s === "cached" ? t("stCached") : "";
    });
    const prepLi = box.querySelector('[data-st="prep"] span');
    prepLi.textContent = st.magic === "active" ? t("st_magic") : t("stPrep");
    $("st-steps").textContent = pr.stage === "render" && pr.steps ? `${pr.step || 0}/${pr.steps}` : "";
    const pct = j.status === "done" ? 100 : Math.round(pr.pct || 0);
    $("sl-fill").style.width = pct + "%";
    box.classList.toggle("is-done", j.status === "done"); box.classList.toggle("is-err", j.status === "error" || j.status === "cancelled");
    const n = j.variants.length;
    const label = j.mode === "upscale" ? "✨ Upscale" : j.request.chain && j.request.chain.length ? "Chain" : j.mode === "edit" ? "Precise Edit" : "Generate";
    $("sl-text").textContent = j.status === "queued" ? t("queued") : j.status === "done" ? `✅ ${label} · ${n} ${t("images")}` :
      j.status === "error" ? `❌ ${t("failed")}` : j.status === "cancelled" ? `■ ${t("cancelled")}` :
      `${label}${n > 1 ? ` · v${(pr.variant || 0) + 1}/${n}` : ""} · ${t("st_" + (pr.stage || "prep"))}${pr.node ? " · " + pr.node : ""} · ${pct}%`;
    const tick = () => {
      const jj = S.job; if (!jj || jj.id !== j.id) return;
      const end = jj.finished_at || Date.now() / 1000; const el = jj.started_at ? end - jj.started_at : 0;
      const eta = S.status && S.status.comfy && S.status.comfy.render ? S.status.comfy.render.eta_s : null;
      $("sl-time").textContent = jj.started_at ? `⏱ ${fmtDur(el)}${eta && jj.status === "running" && (jj.progress || {}).stage === "render" ? ` · ETA ~${fmtDur(eta)}` : ""}` : "";
    };
    tick(); clearInterval(stepTimer); if (running) stepTimer = setInterval(tick, 1000);
    const log = j.log || [];
    $("sl-last").textContent = log.length ? log[log.length - 1].replace(/^\d\d:\d\d:\d\d /, "") : "";
    if ($("sl-log").open) { const pre = $("sl-log-pre"); const end = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 20; pre.textContent = log.join("\n"); if (end) pre.scrollTop = pre.scrollHeight; }
  }
  $("sl-log").addEventListener("toggle", () => { store.set("rmbi.slLog", $("sl-log").open); if (S.job) renderStepline(S.job); const pre = $("sl-log-pre"); pre.scrollTop = pre.scrollHeight; });
  $("sl-log").open = !!store.get("rmbi.slLog", false);

  // ------------------------------------------------------------------ RAM / VRAM HUD
  function renderMem(st) {
    const g = st.gpu || {}, sy = st.system || {};
    const hot = (p) => (p >= 90 ? "hot" : p >= 75 ? "warm" : "");
    const rp = sy.ram_total_gb ? (100 * sy.ram_used_gb) / sy.ram_total_gb : 0;
    const vp = g.vram_total_gb ? (100 * g.vram_used_gb) / g.vram_total_gb : 0;
    $("mh-ram").textContent = sy.ram_total_gb ? `${gb(sy.ram_used_gb)}/${Math.round(sy.ram_total_gb)}G` : "–";
    $("mh-vram").textContent = g.available ? `${gb(g.vram_used_gb)}/${Math.round(g.vram_total_gb)}G` : t("noGpuShort");
    $("mh-ram-bar").style.width = rp.toFixed(1) + "%"; $("mh-ram-bar").className = hot(rp);
    $("mh-vram-bar").style.width = vp.toFixed(1) + "%"; $("mh-vram-bar").className = hot(vp);
    $("memhud").title = `System RAM ${sy.ram_used_gb ?? "?"} / ${sy.ram_total_gb ?? "?"} GB (${rp.toFixed(0)}%)\n` +
      (g.available ? `GPU VRAM ${g.vram_used_gb} / ${g.vram_total_gb} GB (${vp.toFixed(0)}%) · ${g.name}` : t("noGpu"));
    const busy = !!st.busy;
    $("mh-free").disabled = busy || !(st.comfy || {}).online; $("free-vram").disabled = $("mh-free").disabled;
    $("mh-free").title = busy ? t("freeBusy") : t("freeVramTip");
  }

  // ------------------------------------------------------------------ card status dots
  // เขียวกะพริบ = กำลังทำงาน/ใช้งานอยู่ · ม่วง = พร้อมใช้ · ส้ม = ไฟล์ไม่ครบ/ตั้งค่าขาด
  function setCd(key, state, tip) {
    document.querySelectorAll(`.cdot[data-cd="${key}"]`).forEach((d) => {
      const live = state === "on" && rendering();
      const cls = `cdot st-${state}${live ? " live" : ""}`;
      if (d.className !== cls) d.className = cls;
      d.title = tip || t("cd_" + state);
    });
  }
  const rendering = () => !!(S.job && (S.job.status === "running" || S.job.status === "queued"));
  function cardDots() {
    if (!S.app) return;
    const key = curKey(); const ms = (S.app.models.presets || {})[key] || {};
    const busy = rendering(); const mode = S.job && S.job.mode;
    if (ms.missing && ms.missing.length) setCd("model", "warn", t("cdModelMissing", { n: ms.missing.length }));
    else setCd("model", busy && mode !== "upscale" ? "on" : "idle", busy ? t("rendering") : t("cd_idle"));
    if (S.mode === "edit") {
      const used = S.slots.slice(0, maxRefs()).reduce((a, s) => a + tokenOf(s), 0);
      const limit = (((P().capabilities || {}).refs) || {}).token_budget || 20480;
      if (!S.slots[0]) setCd("refs", "warn", t("needSource"));
      else if (used > limit) setCd("refs", "warn", t("cdTokens"));
      else setCd("refs", busy ? "on" : "idle", t("cdRefs", { n: S.slots.filter(Boolean).length }));
    }
    const txt = $("prompt").value.trim();
    setCd("prompt", !txt && !captionText() ? "warn" : busy ? "on" : "idle", !txt ? t("cdPromptEmpty") : undefined);
    const magicOn = $("magic").checked;
    const capBad = !$("caption-box").hidden && capInfo().bad;
    const loraMissing = (((S.app.models || {}).files || {}).ideo46_magic_lora || {}).ready === false;
    if (capBad) setCd("magic", "warn", t("capInvalid"));
    else if (magicOn && loraMissing) setCd("magic", "warn", t("cdLoraMissing"));
    else if (!$("caption-box").hidden && S.capPrompt !== null && S.capPrompt !== $("prompt").value) setCd("magic", "warn", t("capStale"));
    else setCd("magic", magicOn || captionText() ? (busy && ((S.job.progress || {}).stages || {}).magic === "active" ? "on" : "idle") : "idle",
      captionText() ? t("cdCaption") : magicOn ? t("cdMagicOn") : t("cdMagicOff"));
    if (S.mode === "generate") setCd("size", busy ? "on" : "idle");
    const c = current();
    setCd("output", busy ? "on" : c && c.file ? "idle" : "idle", busy ? t("rendering") : undefined);
    const ups = S.app.upscalers || [];
    setCd("library", ups.length && ups.every((u) => !u.ready) ? "warn" : "idle", ups.length && ups.every((u) => !u.ready) ? t("cdUpMissing") : t("cdLibrary", { n: S.outputs.length }));
  }
  setInterval(() => { if (!document.hidden) cardDots(); }, 1000);

  // ------------------------------------------------------------------ modal
  let modalClose = null;
  function openModal(title, body, buttons, onClose) {
    if ($("prefs").parentNode !== $("prefs-holder")) $("prefs-holder").appendChild($("prefs"));
    $("modal-title").textContent = title; $("modal-body").innerHTML = body; $("modal-foot").innerHTML = "";
    buttons.forEach((b) => {
      const el = document.createElement("button"); el.type = "button"; el.className = "btn " + (b.cls || ""); el.textContent = b.label;
      if (b.id) el.id = b.id;
      el.addEventListener("click", () => b.on(el)); $("modal-foot").appendChild(el);
    });
    $("modal-bg").hidden = false; modalClose = onClose || null;
    const f = $("modal").querySelector("[autofocus]") || $("modal-foot").lastElementChild; if (f) setTimeout(() => f.focus(), 30);
  }
  function closeModal() {
    if ($("prefs").parentNode !== $("prefs-holder")) $("prefs-holder").appendChild($("prefs"));
    $("modal-bg").hidden = true; $("modal-body").innerHTML = ""; if (modalClose) { const f = modalClose; modalClose = null; f(); }
  }
  $("modal-x").addEventListener("click", closeModal);
  $("modal-bg").addEventListener("click", (e) => { if (e.target === $("modal-bg")) closeModal(); });
  const thumb = (f) => `<img class="m-thumb" src="${outUrl(f)}?thumb=384" alt="">`;

  // ------------------------------------------------------------------ 🗑 delete in 2 steps
  function askDelete(target) {
    const files = target.job ? target.job.variants.filter((v) => v.file).map((v) => v.file) : [target.file];
    const title = target.job ? t("delJobTitle", { id: target.job.id }) : t("delTitle");
    const list = files.slice(0, 6).map((f) => `<figure>${thumb(f)}<figcaption class="mono small">${esc(f)}</figcaption></figure>`).join("") +
      (files.length > 6 ? `<p class="hint">+${files.length - 6}</p>` : "") + (!files.length ? `<p class="hint">${esc(t("delNoFiles"))}</p>` : "");
    const body = `<div class="m-files">${list}</div>
      <fieldset class="m-opts"><legend class="label">${esc(t("delHow"))}</legend>
        <label class="m-opt"><input type="radio" name="delmode" value="hide" checked> <span><b>🙈 ${esc(t("delHide"))}</b><small>${esc(t("delHideSub"))}</small></span></label>
        <label class="m-opt danger"><input type="radio" name="delmode" value="drive" ${files.length ? "" : "disabled"}> <span><b>🗑 ${esc(t("delDrive"))}</b><small>${esc(t("delDriveSub"))}</small></span></label>
      </fieldset>`;
    openModal(title, body, [
      { label: t("cancel"), cls: "btn-ghost", on: closeModal },
      { label: t("next") + " →", cls: "btn-primary", on: () => {
        const mode = (document.querySelector('input[name="delmode"]:checked') || {}).value || "hide";
        confirmDelete(target, files, mode);
      } },
    ]);
  }
  function confirmDelete(target, files, mode) {
    const drive = mode === "drive";
    const body = `<div class="m-confirm ${drive ? "danger" : ""}">
      <p><b>${esc(drive ? t("delSure", { n: files.length }) : t("hideSure", { n: files.length || 1 }))}</b></p>
      <ul class="mono small">${files.slice(0, 12).map((f) => `<li>outputs/${esc(f)}</li>`).join("")}</ul>
      <p class="hint">${esc(drive ? t("delWarn") : t("hideNote"))}</p></div>`;
    openModal(t("step2"), body, [
      { label: "← " + t("back"), cls: "btn-ghost", on: () => askDelete(target) },
      { label: drive ? "🗑 " + t("delConfirm") : "🙈 " + t("hideConfirm"), cls: drive ? "btn-danger" : "btn-primary", on: async (el) => {
        el.disabled = true;
        try {
          const r = await api("api/delete", { json: target.job ? { job_id: target.job.id, mode } : { file: files[0], mode } });
          closeModal();
          toast(drive ? t("deletedN", { n: r.deleted.length }) : t("hiddenN", { n: (r.hidden || []).length || 1 }));
          const gone = new Set(files);
          if (S.view && gone.has(S.view.file)) S.view = null;
          if (S.job && (target.job ? S.job.id === target.job.id : S.job.variants.length === 1 && gone.has(S.job.variants[0].file))) { S.job = null; sendWatch(); }
          S.outputs = S.outputs.filter((f) => !gone.has(f.file)); renderJob(); renderStrip(); loadOutputs();
          if (!$("view-dashboard").hidden) loadJobs();
        } catch (err) { el.disabled = false; toast(err.message, true); }
      } },
    ]);
  }
  $("unhide").addEventListener("click", async () => {
    try { const r = await api("api/unhide", { method: "POST" }); toast(t("unhidden", { n: r.restored })); loadJobs(); loadOutputs(); } catch (err) { toast(err.message, true); }
  });

  // ------------------------------------------------------------------ 📤 send to RMB Video (Drive handoff)
  const fitOpts = (sel) => `<option value="">${esc(t("fitKeep"))}</option>` + ((S.app && S.app.video_fits) || []).map((f) => `<option ${f === sel ? "selected" : ""}>${esc(f)}</option>`).join("");
  function suggestTag(f) {
    const o = S.outputs.find((x) => x.file === f) || {};
    const w = String(o.prompt || "").replace(/[^A-Za-z0-9ก-๙ ]+/g, " ").trim().split(/\s+/).filter((x) => x.length > 2).slice(0, 2).join("_");
    return w.toLowerCase().slice(0, 24);
  }
  function openSend(file) {
    if (S.app && !S.app.video_root_ok) toast(t("noVideoRoot"), true);
    const o = S.outputs.find((x) => x.file === file) || {};
    const prev = o.sent ? `<p class="sent-badge">✓ ${esc(t("sentBadge"))} · ${esc(o.sent[0].mention)} · ${esc(o.sent[0].at || "")}</p>` : "";
    const body = `<div class="m-files"><figure>${thumb(file)}<figcaption class="mono small">${esc(file)}${o.size ? " · " + o.size.join("×") : ""}</figcaption></figure></div>${prev}
      <label class="label" for="snd-tag">@tag <small class="muted">${esc(t("tagHint"))}</small></label>
      <div class="tag-in"><span>@</span><input id="snd-tag" type="text" maxlength="32" autocomplete="off" autofocus placeholder="${esc(suggestTag(file) || "alice")}"></div>
      <label class="label" for="snd-fit">${esc(t("fitLabel"))}</label><select id="snd-fit">${fitOpts(S.settings.handoff_fit || "")}</select>
      <p class="hint mono small">→ MyDrive/ComfyUI/RMB_Video_Source/refmods/from_image/</p>
      ${o.mode !== "upscale" ? `<p class="hint">${esc(t("sendUpHint"))}</p>` : ""}`;
    openModal("📤 " + t("sendVideo"), body, [
      { label: t("cancel"), cls: "btn-ghost", on: closeModal },
      ...(o.mode !== "upscale" ? [{ label: "✨ " + t("upThenSend"), on: () => { const tag = $("snd-tag").value; closeModal(); openUpscale([file], { send: true, tag }); } }] : []),
      { label: "📤 " + t("send"), cls: "btn-lime-solid", on: (el) => doSend(el, file, $("snd-tag").value, $("snd-fit").value, "ask") },
    ]);
    $("snd-tag").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); $("modal-foot").lastElementChild.click(); } });
  }
  async function doSend(el, file, tag, fit, onExists) {
    el.disabled = true;
    try {
      const r = await api("api/send-to-video", { json: { file, tag: tag || null, fit: fit || null, on_exists: onExists } });
      closeModal(); showSent(r); loadOutputs();
    } catch (err) {
      el.disabled = false;
      if (/มีไฟล์ชื่อ|exists/i.test(err.message) && tag) {
        openModal(t("nameExistsTitle"), `<p>${esc(t("nameExists", { name: tag }))}</p>`, [
          { label: t("cancel"), cls: "btn-ghost", on: closeModal },
          { label: t("addStamp"), on: (b) => doSend(b, file, tag, fit, "stamp") },
          { label: t("replace"), cls: "btn-danger", on: (b) => doSend(b, file, tag, fit, "replace") },
        ]);
      } else toast(err.message, true);
    }
  }
  function showSent(r) {
    toast(`${t("sent")}${r.refmods_name} · ${r.mention}`);
    if (navigator.clipboard) navigator.clipboard.writeText(r.mention).catch(() => {});
  }
  function renderSent(c) {
    const sent = c && c.meta && c.meta.sent;
    $("sent-row").hidden = !(sent && sent.length);
    if (sent && sent.length) $("sent-badge").textContent = `✓ ${t("sentBadge")} · ${sent[sent.length - 1].mention} · refmods/${sent[sent.length - 1].refmods}`;
  }

  // ------------------------------------------------------------------ ✨ Upscale Image (shared model with rmb-video-colab)
  function openUpscale(files, opt = {}) {
    const ups = (S.app && S.app.upscalers) || [];
    if (!ups.length) { toast(t("noUpscaler"), true); return; }
    const u0 = ups.find((u) => u.ready) || ups[0];
    const o = S.outputs.find((x) => x.file === files[0]) || {};
    const size = o.size || null;
    const vram = S.status && S.status.gpu ? S.status.gpu.vram_used_gb : null;
    const fac = S.settings.upscale_factor || u0.default_factor || 2;
    const body = `<div class="m-files">${files.map((f) => `<figure>${thumb(f)}<figcaption class="mono small">${esc(f)}</figcaption></figure>`).join("")}</div>
      <label class="label" for="up-key">${esc(t("upModel"))}</label>
      <select id="up-key">${ups.map((u) => `<option value="${esc(u.key)}" ${u.key === u0.key ? "selected" : ""}>${esc(lab(u.label))}${u.ready ? "" : " · ⚠ " + esc(t("missing"))}</option>`).join("")}</select>
      <p class="hint mono small" id="up-where"></p>
      <span class="label">${esc(t("upFactor"))}</span><div class="seg" id="up-fac"></div>
      <p class="hint mono" id="up-size"></p>
      <p class="hint" id="up-vram"></p>
      <label class="check"><input type="checkbox" id="up-send" ${opt.send ? "checked" : ""}> 📤 ${esc(t("upSendAfter"))}</label>
      <div class="tag-in" id="up-tag-row" ${opt.send ? "" : "hidden"}><span>@</span><input id="up-tag" type="text" maxlength="32" placeholder="${esc(suggestTag(files[0]) || "tag")}" value="${esc(opt.tag || "")}"></div>`;
    openModal("✨ " + t("upscale"), body, [
      { label: t("cancel"), cls: "btn-ghost", on: closeModal },
      { label: "✨ " + t("upStart"), cls: "btn-primary", id: "up-go", on: async (el) => {
        el.disabled = true;
        const send = $("up-send").checked;
        try {
          const job = await api("api/upscale", { json: { files, upscaler: $("up-key").value, factor: +($("up-fac").querySelector(".on") || {}).dataset?.f || 2,
            then_send: send ? { tag: $("up-tag").value || null, fit: S.settings.handoff_fit || null } : null } });
          closeModal(); S.sel = 0; watch(job); showView("studio");
          toast(t("upQueued"));
        } catch (err) { el.disabled = false; toast(err.message, true); }
      } },
    ]);
    let factor = fac;
    const draw = () => {
      const u = ups.find((x) => x.key === $("up-key").value) || u0;
      if (!(u.factors || [2]).includes(factor)) factor = u.default_factor || u.factors[0];
      $("up-fac").innerHTML = (u.factors || [2]).map((f) => `<button type="button" data-f="${f}" class="${f === factor ? "on" : ""}">×${f}</button>`).join("");
      $("up-where").textContent = u.ready ? `📁 ${u.where || ""}${u.shared ? " · " + t("upShared") : ""}` : `⚠ ${t("upMissing", { f: (u.missing || []).join(", ") })}`;
      if (size) {
        const w = size[0] * factor, h = size[1] * factor, mp = (w * h) / 1048576;
        $("up-size").textContent = `${size[0]}×${size[1]} → ${w}×${h} (${mp.toFixed(1)} MP)` + (mp > (u.max_out_mp || 36) ? " · " + t("upTooBig", { mp: u.max_out_mp || 36 }) : "");
      } else $("up-size").textContent = files.length > 1 ? `${files.length} ${t("images")}` : "";
      $("up-vram").textContent = vram != null && vram >= (u.free_before_gb || 4) ? t("upWillFree", { gb: (+vram).toFixed(1) }) : t("upTiles");
      $("up-go").disabled = !u.ready;
    };
    draw();
    $("up-key").addEventListener("change", draw);
    $("up-fac").addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; factor = +b.dataset.f; draw(); api("api/settings", { json: { upscale_factor: factor } }).then((s) => { S.settings = s; }).catch(() => {}); });
    $("up-send").addEventListener("change", () => { $("up-tag-row").hidden = !$("up-send").checked; });
  }

  // ------------------------------------------------------------------ settings + 🎬 RMB Video
  function openSettings(focusVideo) {
    const s = S.settings || {};
    const body = `<label class="label" for="set-video">🎬 RMB Video URL</label>
      <input id="set-video" type="text" inputmode="url" placeholder="https://xxxx.trycloudflare.com" value="${esc(s.video_url || "")}" ${focusVideo ? "autofocus" : ""}>
      <p class="hint">${esc(t("videoUrlHint"))}</p>
      <label class="label" for="set-fit">${esc(t("fitDefault"))}</label><select id="set-fit">${fitOpts(s.handoff_fit || "")}</select>
      <label class="check"><input type="checkbox" id="set-free" ${s.auto_free ? "checked" : ""}> 🧹 ${esc(t("autoFree"))}</label>
      <p class="hint">${esc(t("autoFreeHint"))}</p>`;
    openModal("⚙ " + t("settings"), `<div id="prefs-slot"></div>` + body, [
      { label: t("cancel"), cls: "btn-ghost", on: closeModal },
      { label: t("save"), cls: "btn-primary", on: async (el) => {
        el.disabled = true;
        try {
          S.settings = await api("api/settings", { json: { video_url: $("set-video").value.trim(), handoff_fit: $("set-fit").value, auto_free: $("set-free").checked } });
          closeModal(); toast(t("saved")); renderVideoBtn();
        } catch (err) { el.disabled = false; toast(err.message, true); }
      } },
    ]);
    $("prefs-slot").replaceWith($("prefs"));
  }
  function renderVideoBtn() { const u = (S.settings || {}).video_url; $("open-video").classList.toggle("unset", !u); $("open-video").title = u ? `${t("openVideoTip")} · ${u}` : t("videoUrlMissing"); }
  $("settings-btn").addEventListener("click", () => openSettings(false));
  $("open-video").addEventListener("click", () => {
    const u = (S.settings || {}).video_url;
    if (!u) { openSettings(true); toast(t("videoUrlMissing")); return; }
    window.open(u, "rmb-video", "noopener");
  });

  // ------------------------------------------------------------------ Magic Prompt JSON caption editor
  const captionText = () => (!$("caption-box").hidden && $("caption").value.trim()) || "";
  function capInfo() {
    const v = $("caption").value.trim();
    if (!v) return { kind: "empty" };
    if (!/^[\[{]/.test(v)) return { kind: "text" };
    try { return { kind: "json", obj: JSON.parse(v) }; }
    catch (e) {
      const m = /position (\d+)/.exec(e.message); let where = "";
      if (m) { const pos = +m[1]; const line = v.slice(0, pos).split("\n").length; where = t("capLine", { n: line }); }
      return { kind: "bad", bad: true, msg: where || e.message };
    }
  }
  function renderCapState() {
    const i = capInfo(); const el = $("cap-state");
    el.className = "cap-state mono " + (i.bad ? "bad" : i.kind === "json" ? "ok" : "");
    el.textContent = i.kind === "json" ? "✓ JSON" : i.bad ? "✕ " + t("capInvalidShort") + " " + i.msg : i.kind === "text" ? t("capText") : "";
    $("cap-format").disabled = $("cap-compact").disabled = i.kind !== "json";
    $("cap-revert").disabled = S.capOrig === null || S.capOrig === $("caption").value;
    $("cap-stale").hidden = !(S.capPrompt !== null && S.capPrompt !== $("prompt").value);
    renderCapFields(i);
  }
  let fieldsLock = false;
  function renderCapFields(i) {
    const box = $("cap-fields-box");
    const obj = i.kind === "json" && i.obj && typeof i.obj === "object" && !Array.isArray(i.obj) ? i.obj : null;
    const keys = obj ? Object.keys(obj).filter((k) => typeof obj[k] === "string" || typeof obj[k] === "number") : [];
    box.hidden = !keys.length;
    if (!keys.length || fieldsLock) return;
    $("cap-fields").innerHTML = keys.map((k) => `<label class="cap-f"><span class="mono small">${esc(k)}</span><textarea data-k="${esc(k)}" rows="${String(obj[k]).length > 90 ? 3 : 1}" spellcheck="false">${esc(obj[k])}</textarea></label>`).join("");
  }
  $("cap-fields").addEventListener("input", (e) => {
    const ta = e.target.closest("textarea[data-k]"); if (!ta) return;
    const i = capInfo(); if (i.kind !== "json") return;
    const old = i.obj[ta.dataset.k]; i.obj[ta.dataset.k] = typeof old === "number" && ta.value.trim() !== "" && !isNaN(+ta.value) ? +ta.value : ta.value;
    fieldsLock = true; $("caption").value = JSON.stringify(i.obj, null, 1); renderCapState(); fieldsLock = false; saveCapHist();
  });
  $("caption").addEventListener("input", () => { renderCapState(); });
  $("caption").addEventListener("keydown", (e) => {
    if (e.key === "Tab" && !e.shiftKey) { e.preventDefault(); const ta = $("caption"); const a = ta.selectionStart; ta.setRangeText(" ", a, ta.selectionEnd, "end"); renderCapState(); }
  });
  $("prompt").addEventListener("input", () => { if (!$("caption-box").hidden) renderCapState(); });
  $("cap-format").addEventListener("click", () => { const i = capInfo(); if (i.kind === "json") { $("caption").value = JSON.stringify(i.obj, null, 1); renderCapState(); } });
  $("cap-compact").addEventListener("click", () => { const i = capInfo(); if (i.kind === "json") { $("caption").value = JSON.stringify(i.obj); renderCapState(); } });
  $("cap-revert").addEventListener("click", () => { if (S.capOrig !== null) { $("caption").value = S.capOrig; renderCapState(); } });
  $("cap-reroll").addEventListener("click", () => { $("magic-seed").value = Math.floor(Math.random() * 2 ** 31); $("magic-preview").click(); });
  function capHist() { return store.get("rmbi.capHist", []); }
  function saveCapHist() {
    const v = $("caption").value.trim(); if (!v) return;
    const h = capHist().filter((x) => x.c !== v); h.unshift({ c: v, p: $("prompt").value.slice(0, 60), at: Date.now() });
    store.set("rmbi.capHist", h.slice(0, 10)); renderCapHist();
  }
  function renderCapHist() {
    const h = capHist();
    $("cap-hist").innerHTML = `<option value="">🕘 ${esc(t("capRecent"))} (${h.length})</option>` + h.map((x, i) => `<option value="${i}">${esc(new Date(x.at).toLocaleTimeString().slice(0, 5) + " · " + (x.p || x.c.slice(0, 40)))}</option>`).join("");
  }
  $("cap-hist").addEventListener("change", () => {
    const x = capHist()[+$("cap-hist").value]; if (x) { $("caption").value = x.c; $("caption-box").hidden = false; renderCapState(); }
    $("cap-hist").value = "";
  });
  function setCaption(txt, fromMagic) {
    $("caption").value = txt; $("caption-box").hidden = false;
    if (fromMagic) { S.capOrig = txt; S.capPrompt = $("prompt").value; saveCapHist(); }
    renderCapState();
  }
  renderCapHist();

  // ------------------------------------------------------------------ boot
  async function boot() {
    try { S.app = await api("api/state"); }
    catch (e) { toast(e.message, true); setTimeout(boot, 3000); return; }
    S.settings = S.app.settings || {};
    setMode(S.mode);
    $("prompt").value = store.get("rmbi.draft." + S.mode, "");
    applyLang();
    renderVideoBtn();
    connect(); poll(); loadOutputs(); loadInputs();
    try { const js = await api("api/jobs"); const live = js.jobs.find((j) => j.status === "running" || j.status === "queued"); if (live) watch(live); } catch (e) { /* */ }
  }
  boot();
})();
