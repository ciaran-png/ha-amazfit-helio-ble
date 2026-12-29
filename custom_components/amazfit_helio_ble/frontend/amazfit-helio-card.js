/*
 * Helio Strap card for Home Assistant.
 * Part of ha-amazfit-helio-ble (MIT). One plain file, no build step, no
 * outside requests. Served by the integration itself, see frontend.py.
 */
(() => {
  const DOMAIN = "amazfit_helio_ble";
  const TAG = "amazfit-helio-card";
  const EDITOR_DOCS = "https://github.com/ciaran-png/ha-amazfit-helio-ble#the-dashboard-card";
  const GAP_MIN_MS = 15 * 60 * 1000;
  const FRESH_MS = 2 * 60 * 1000;

  // How each part of the strap is found among the device's entities.
  // Order of checks: translation key, entity name, entity id ending, device class.
  const PARTS = {
    heart_rate: { d: "sensor", tk: ["heart_rate"], n: ["heart rate"], s: ["_heart_rate"] },
    resting: {
      d: "sensor",
      tk: ["resting_heart_rate"],
      n: ["resting heart rate baseline", "resting heart rate"],
      s: ["_resting_heart_rate_baseline", "_resting_heart_rate"],
    },
    battery: { d: "sensor", tk: ["battery"], n: ["battery"], s: ["_battery"], dc: "battery" },
    charging: { d: "binary_sensor", tk: ["charging"], n: ["charging"], s: ["_charging"], dc: "battery_charging" },
    steps: { d: "sensor", tk: ["steps"], n: ["steps"], s: ["_steps"] },
    distance: { d: "sensor", tk: ["distance"], n: ["distance"], s: ["_distance"], dc: "distance" },
    calories: { d: "sensor", tk: ["active_calories"], n: ["active calories"], s: ["_active_calories"] },
    stress: { d: "sensor", tk: ["stress_score"], n: ["stress score"], s: ["_stress_score"] },
    asleep: { d: "binary_sensor", tk: ["asleep"], n: ["asleep"], s: ["_asleep"] },
    worn: { d: "binary_sensor", tk: ["worn_on_wrist"], n: ["worn on wrist"], s: ["_worn_on_wrist"] },
    in_range: {
      d: "binary_sensor",
      tk: ["in_range"],
      n: ["in bluetooth range", "in range"],
      s: ["_in_bluetooth_range", "_in_range"],
      dc: "connectivity",
    },
    live: {
      d: "switch",
      tk: ["continuous", "continuous_hr", "continuous_stream", "continuous_1_hz_stream"],
      n: ["continuous 1 hz stream", "live heart rate"],
      s: ["_continuous_1_hz_stream", "_continuous"],
    },
    buzz: {
      d: "button",
      tk: ["vibrate", "vibrate_wrist", "buzz_wrist"],
      n: ["vibrate wrist", "buzz wrist"],
      s: ["_vibrate_wrist", "_buzz_wrist"],
    },
    sync: { d: "button", tk: ["sync_now", "refresh"], n: ["sync now"], s: ["_sync_now"] },
    pause: { d: "switch", tk: ["phone_pause"], n: ["pause for phone app"], s: ["_pause_for_phone_app"] },
    last_sync: { d: "sensor", tk: ["last_sync"], n: ["last sync"], s: ["_last_sync"] },
  };

  const BAD = new Set(["unknown", "unavailable", "", undefined, null]);

  // When a value was last heard. last_reported moves even when the value repeats.
  const seen = (s) => new Date(s.last_reported || s.last_updated).getTime();

  const esc = (v) =>
    String(v).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

  function strapDevices(hass) {
    const ids = [];
    for (const ent of Object.values((hass && hass.entities) || {})) {
      if (ent.platform === DOMAIN && ent.device_id && !ids.includes(ent.device_id)) ids.push(ent.device_id);
    }
    return ids;
  }

  function findParts(hass, deviceId) {
    const mine = Object.values(hass.entities || {}).filter(
      (e) => e.device_id === deviceId && e.platform === DOMAIN && !e.hidden
    );
    const out = {};
    const taken = new Set();
    const pick = (key, test) => {
      if (out[key]) return;
      const spec = PARTS[key];
      const hit = mine.find((e) => !taken.has(e.entity_id) && e.entity_id.startsWith(spec.d + ".") && test(e, spec));
      if (hit) {
        out[key] = hit.entity_id;
        taken.add(hit.entity_id);
      }
    };
    const keys = Object.keys(PARTS);
    // Most specific checks first, so "resting heart rate" never lands on "heart rate".
    keys.forEach((k) => pick(k, (e, s) => e.translation_key && s.tk.includes(e.translation_key)));
    keys.forEach((k) => pick(k, (e, s) => e.name && s.n.includes(String(e.name).toLowerCase())));
    keys.forEach((k) => pick(k, (e, s) => s.s.some((end) => e.entity_id.endsWith(end) && !(k === "heart_rate" && e.entity_id.endsWith("resting_heart_rate")))));
    keys.forEach((k) =>
      pick(k, (e, s) => s.dc && hass.states[e.entity_id] && hass.states[e.entity_id].attributes.device_class === s.dc)
    );
    return out;
  }

  class AmazfitHelioCard extends HTMLElement {
    static getConfigForm() {
      return {
        schema: [
          { name: "device", required: true, selector: { device: { filter: { integration: DOMAIN } } } },
          { name: "name", selector: { text: {} } },
          {
            type: "grid",
            name: "",
            schema: [
              {
                name: "layout",
                selector: {
                  select: {
                    mode: "dropdown",
                    options: [
                      { value: "full", label: "Full" },
                      { value: "compact", label: "Compact" },
                    ],
                  },
                },
              },
              {
                name: "trace_minutes",
                selector: {
                  select: {
                    mode: "dropdown",
                    options: [
                      { value: "15", label: "15 minutes" },
                      { value: "30", label: "30 minutes" },
                      { value: "60", label: "1 hour" },
                      { value: "120", label: "2 hours" },
                    ],
                  },
                },
              },
            ],
          },
          { name: "hide_actions", selector: { boolean: {} } },
        ],
        computeLabel: (s) =>
          ({
            device: "Strap",
            name: "Name",
            layout: "Layout",
            trace_minutes: "Heart rate history",
            hide_actions: "Hide the buttons",
          })[s.name],
        computeHelper: (s) =>
          ({
            name: "Leave empty to use the strap's name.",
            layout: "Compact shows heart rate and battery only.",
            hide_actions: "Hides Buzz wrist, Sync now and Live.",
          })[s.name],
        assertConfig: (c) => {
          if (!c.device) throw new Error("Pick your strap.");
        },
      };
    }

    static getStubConfig(hass) {
      return { type: `custom:${TAG}`, device: strapDevices(hass)[0] || "", layout: "full", trace_minutes: "30" };
    }

    constructor() {
      super();
      this._root = this.attachShadow({ mode: "open" });
      this._sig = {};
      this._history = [];
      this._histKey = "";
      this._visible = true;
      this._feedback = {};
      this._busy = {};
    }

    setConfig(config) {
      if (!config) throw new Error("Invalid configuration");
      this._config = {
        layout: "full",
        trace_minutes: 30,
        ...config,
      };
      this._config.trace_minutes = Number(this._config.trace_minutes) || 30;
      this._sig = {};
      this._built = false;
      this._histKey = "";
      if (this._hass) this._update();
    }

    set hass(hass) {
      this._hass = hass;
      if (this._built && !this._active()) {
        return;
      }
      if (hass.entities !== this._entsRef || this._config?.device !== this._partsDev) {
        this._entsRef = hass.entities;
        this._partsDev = this._config?.device;
        this._parts = this._config?.device ? findParts(hass, this._config.device) : {};
      }
      this._update();
    }

    getCardSize() {
      return this._config?.layout === "compact" ? 2 : 6;
    }

    getGridOptions() {
      return this._config?.layout === "compact"
        ? { columns: 6, rows: 2, min_columns: 3, min_rows: 2 }
        : { columns: 12, rows: "auto", min_columns: 6, min_rows: 4 };
    }

    connectedCallback() {
      this._io = new IntersectionObserver((entries) => {
        this._visible = entries.some((e) => e.isIntersecting);
        this._syncTimers();
      });
      this._io.observe(this);
      this._onVis = () => this._syncTimers();
      document.addEventListener("visibilitychange", this._onVis);
      this._syncTimers();
    }

    disconnectedCallback() {
      this._io?.disconnect();
      document.removeEventListener("visibilitychange", this._onVis);
      clearInterval(this._tick);
      this._tick = null;
    }

    _active() {
      return this.isConnected && this._visible && document.visibilityState !== "hidden";
    }

    _syncTimers() {
      const on = this._active();
      this.toggleAttribute("paused", !on);
      if (on && !this._tick) {
        this._tick = setInterval(() => {
          this._sig = { ...this._sig, header: null, chips: null, trace: null, hero: null };
          this._update();
        }, 30000);
        this._sig = {};
        if (this._hass) this.hass = this._hass;
      } else if (!on && this._tick) {
        clearInterval(this._tick);
        this._tick = null;
      }
    }

    // ---------- data helpers ----------
    _st(key) {
      const id = this._parts[key];
      return id ? this._hass.states[id] : undefined;
    }
    _val(key) {
      const s = this._st(key);
      return s && !BAD.has(s.state) ? s.state : undefined;
    }
    _num(key) {
      const v = this._val(key);
      const n = v === undefined ? NaN : Number(v);
      return Number.isFinite(n) ? n : undefined;
    }
    _on(key) {
      const v = this._val(key);
      return v === undefined ? undefined : v === "on";
    }
    _lang() {
      return this._hass?.locale?.language || this._hass?.language || navigator.language;
    }
    _fmtNum(n, digits = 0) {
      return n.toLocaleString(this._lang(), { maximumFractionDigits: digits });
    }
    _fmtState(key) {
      const s = this._st(key);
      if (!s || BAD.has(s.state)) return undefined;
      try {
        if (this._hass.formatEntityState) return this._hass.formatEntityState(s);
      } catch (e) {
        /* fall through */
      }
      const u = s.attributes.unit_of_measurement;
      return `${s.state}${u ? " " + u : ""}`;
    }
    _distance() {
      const s = this._st("distance");
      const v = this._num("distance");
      if (!s || v === undefined) return undefined;
      const u = s.attributes.unit_of_measurement || "";
      const conv = { ft: [5280, "mi"], yd: [1760, "mi"], m: [1000, "km"], in: [63360, "mi"] }[u];
      if (conv && v >= conv[0] / 10) return `${this._fmtNum(v / conv[0], 1)} ${conv[1]}`;
      return `${this._fmtNum(v, u === "km" || u === "mi" ? 1 : 0)} ${u}`.trim();
    }
    _time(d) {
      const tf = this._hass?.locale?.time_format;
      const opts = { hour: "numeric", minute: "2-digit" };
      if (tf === "12") opts.hour12 = true;
      if (tf === "24") opts.hour12 = false;
      return d.toLocaleTimeString(this._lang(), opts);
    }
    _ago(d) {
      const s = (Date.now() - d.getTime()) / 1000;
      if (s < 45) return "just now";
      if (s < 3600) return `${Math.max(1, Math.round(s / 60))} min ago`;
      if (s < 86400) return `${Math.round(s / 3600)} h ago`;
      return `on ${d.toLocaleDateString(this._lang(), { month: "short", day: "numeric" })}`;
    }
    _since(d) {
      const sameDay = new Date().toDateString() === d.toDateString();
      return sameDay ? this._time(d) : `${d.toLocaleDateString(this._lang(), { month: "short", day: "numeric" })}, ${this._time(d)}`;
    }
    _lastData() {
      const ls = this._val("last_sync");
      if (ls) {
        const d = new Date(ls);
        if (!isNaN(d)) return d;
      }
      let best = 0;
      for (const k of ["heart_rate", "steps", "battery", "stress", "calories"]) {
        const s = this._st(k);
        if (s && !BAD.has(s.state)) best = Math.max(best, seen(s));
      }
      return best ? new Date(best) : undefined;
    }

    _mode() {
      const all = Object.keys(this._parts);
      if (!this._config.device) return "nodevice";
      if (!all.length) return "missing";
      const states = all.map((k) => this._st(k)).filter(Boolean);
      if (!states.length || states.every((s) => s.state === "unavailable")) return "unavailable";
      return "ok";
    }

    _setupUnfinished() {
      const b = this._st("buzz");
      return !b || (b.state === "unavailable" && b.attributes.restored);
    }

    // ---------- render ----------
    _update() {
      if (!this._hass || !this._config) return;
      if (!this._built) this._build();
      const mode = this._mode();
      this._card.dataset.mode = mode;
      this._card.dataset.layout = this._config.layout;
      if (mode !== "ok") {
        this._renderEmpty(mode);
        return;
      }
      this._emptyEl.hidden = true;
      this._renderHeader();
      this._renderHero();
      if (this._config.layout !== "compact") {
        this._renderTrace();
        this._renderStats();
        this._renderChips();
        this._renderActions();
      }
    }

    _build() {
      this._built = true;
      this._root.innerHTML = `<style>${CSS}</style>
        <ha-card>
          <div class="card">
            <div class="empty" hidden></div>
            <div class="header"></div>
            <div class="hero"></div>
            <div class="trace"></div>
            <div class="stats"></div>
            <div class="chips"></div>
            <div class="setup" hidden></div>
            <div class="actions"></div>
            <div class="sr" aria-live="polite"></div>
          </div>
        </ha-card>`;
      const q = (s) => this._root.querySelector(s);
      this._card = q(".card");
      this._emptyEl = q(".empty");
      this._els = {
        header: q(".header"),
        hero: q(".hero"),
        trace: q(".trace"),
        stats: q(".stats"),
        chips: q(".chips"),
        setup: q(".setup"),
        actions: q(".actions"),
      };
      this._live = q(".sr");
      this._card.addEventListener("click", (ev) => this._onClick(ev));
      this._sig = {};
    }

    _put(block, sig, html) {
      if (this._sig[block] === sig) return false;
      this._sig[block] = sig;
      this._els[block].innerHTML = html;
      return true;
    }

    _renderEmpty(mode) {
      for (const el of Object.values(this._els)) el.innerHTML = "";
      this._sig = {};
      const msg = {
        nodevice: strapDevices(this._hass).length
          ? ["Pick your strap", "Open the card settings and choose your Helio Strap."]
          : ["No Helio Strap yet", "Add the strap in Settings, Devices and services. It shows up there by itself when it is nearby."],
        missing: ["Strap not found", "This strap was removed. Open the card settings and pick it again."],
        unavailable: ["Not available right now", "Home Assistant cannot reach the strap. Check that it is charged and near a Bluetooth adapter or proxy."],
      }[mode];
      this._emptyEl.hidden = false;
      this._emptyEl.innerHTML = `
        <div class="icon off">${ICON_STRAP}</div>
        <div class="title"><div class="name">${esc(this._name())}</div>
        <div class="sub strong">${esc(msg[0])}</div><div class="sub">${esc(msg[1])}</div></div>`;
    }

    _name() {
      if (this._config.name) return this._config.name;
      const dev = this._hass.devices?.[this._config.device];
      return (dev && (dev.name_by_user || dev.name)) || "Helio Strap";
    }

    _status() {
      // First, for while the phone has the strap it is often not heard here
      if (this._on("pause")) return { text: "Left to your phone", tone: "idle" };
      const inRange = this._on("in_range");
      const r = this._st("in_range");
      if (inRange === false && r) return { text: `Out of range since ${this._since(new Date(r.last_changed))}`, tone: "away" };
      const hr = this._st("heart_rate");
      if (this._on("live") && hr && !BAD.has(hr.state) && Date.now() - seen(hr) < 60000)
        return { text: "Live", tone: "live" };
      const last = this._lastData();
      if (!last) return { text: "Waiting for the first sync", tone: "idle" };
      const stale = Date.now() - last.getTime() > 30 * 60 * 1000;
      return { text: `Synced ${this._ago(last)}`, tone: stale ? "stale" : "ok" };
    }

    _renderHeader() {
      const st = this._status();
      const bat = this._num("battery");
      const chg = this._on("charging");
      const sig = [this._name(), st.text, st.tone, bat, chg, this._config.layout].join("|");
      this._card.dataset.tone = st.tone;
      const compact = this._config.layout === "compact";
      const batChip = compact ? "" : this._batChip(bat, chg);
      this._put(
        "header",
        sig,
        `<div class="icon">${ICON_STRAP}</div>
         <div class="title"><div class="name">${esc(this._name())}</div>
           <div class="sub status ${st.tone}">${st.tone === "live" ? '<span class="dot"></span>' : ""}<span class="ell">${esc(st.text)}</span></div></div>
         ${batChip}`
      );
    }

    _batChip(bat, chg) {
      return bat === undefined
          ? ""
          : `<button class="chip bat ${bat <= 15 ? "low" : ""}" data-more="battery"
               aria-label="Battery ${bat} percent${chg ? ", charging" : ""}">
               ${chg ? ICON_BOLT : batteryIcon(bat)}<span>${Math.round(bat)}%</span></button>`;
    }

    _renderHero() {
      const hr = this._num("heart_rate");
      const hrS = this._st("heart_rate");
      const worn = this._on("worn");
      const fresh = hrS && Date.now() - seen(hrS) < FRESH_MS;
      const rest = this._num("resting");
      let main;
      if (worn === false) main = `<div class="hero-word">Not on wrist</div>`;
      else if (hr === undefined) main = `<div class="hero-word">${this._parts.heart_rate ? "Waiting for heart rate" : "Heart rate not shown"}</div>`;
      else {
        const age = hrS ? this._ago(new Date(seen(hrS))) : "";
        main = `<button class="hero-num" data-more="heart_rate"
            aria-label="Heart rate ${Math.round(hr)} beats per minute, updated ${esc(age)}">
            <span class="bpm">${Math.round(hr)}</span><span class="unit">bpm</span></button>`;
      }
      const restHtml =
        rest !== undefined && this._config.layout !== "compact"
          ? `<button class="rest" data-more="resting" aria-label="Resting heart rate ${Math.round(rest)} beats per minute">
               <span class="k">Resting</span><span class="v">${Math.round(rest)}</span></button>`
          : "";
      const beating = hr !== undefined && fresh && worn !== false && this._on("in_range") !== false && !this._on("pause");
      const compact = this._config.layout === "compact";
      const bat = compact ? this._num("battery") : undefined;
      const chg = compact ? this._on("charging") : undefined;
      this._put(
        "hero",
        [hr, worn, rest, beating, this._config.layout, bat, chg].join("|"),
        `<span class="heart ${beating ? "beat" : ""}" aria-hidden="true">${ICON_HEART}</span>${main}${restHtml}${
          compact && bat !== undefined ? `<span class="push">${this._batChip(bat, chg)}</span>` : ""}`
      );
      const heart = this._els.hero.querySelector(".heart");
      if (heart && hr) heart.style.setProperty("--beat", `${(60 / Math.min(220, Math.max(30, hr))).toFixed(3)}s`);
    }

    // ---- heart trace ----
    async _loadHistory() {
      const id = this._parts.heart_rate;
      if (!id || !this._hass.callWS) return;
      const mins = this._config.trace_minutes;
      const key = `${id}|${mins}`;
      const now = Date.now();
      if (this._histKey === key && now - this._histAt < 5 * 60 * 1000) return;
      this._histKey = key;
      this._histAt = now;
      try {
        const res = await this._hass.callWS({
          type: "history/history_during_period",
          start_time: new Date(now - mins * 60000).toISOString(),
          end_time: new Date(now + 60000).toISOString(),
          entity_ids: [id],
          minimal_response: true,
          no_attributes: true,
          significant_changes_only: false,
        });
        const rows = (res && res[id]) || [];
        const pts = [];
        for (const r of rows) {
          const v = Number(r.s);
          const t = (r.lu ?? r.lc) * 1000;
          pts.push([t, Number.isFinite(v) && !BAD.has(r.s) ? v : null]);
        }
        this._history = pts;
      } catch (e) {
        this._history = [];
      }
      this._histReady = true;
      this._sig.trace = null;
      this._renderTrace();
    }

    _points() {
      const mins = this._config.trace_minutes;
      const from = Date.now() - mins * 60000;
      const pts = this._history.slice();
      const hrS = this._st("heart_rate");
      if (hrS) {
        const t = new Date(hrS.last_updated).getTime();
        const v = Number(hrS.state);
        const last = pts[pts.length - 1];
        if (!last || t > last[0]) pts.push([t, Number.isFinite(v) && !BAD.has(hrS.state) ? v : null]);
        this._history = pts.filter((p) => p[0] >= from - 60000);
      }
      return { from, pts: pts.filter((p) => p[0] >= from - GAP_MIN_MS) };
    }

    _renderTrace() {
      if (!this._parts.heart_rate || this._on("worn") === false && !this._history.length) {
        this._put("trace", "none", "");
        return;
      }
      if (this._active()) this._loadHistory();
      const now = Date.now();
      if (this._sig.trace && now - (this._traceAt || 0) < 2000) return;
      const { from, pts } = this._points();
      const vals = pts.map((p) => p[1]).filter((v) => v !== null);
      const sig = `${pts.length}|${pts.length ? pts[pts.length - 1][0] : 0}|${Math.floor(now / 30000)}`;
      if (this._sig.trace === sig) return;
      this._traceAt = now;
      if (vals.length < 2) {
        this._put("trace", sig, `<div class="trace-empty">${
          this._histReady ? "The heart rate line fills in as readings come in." : "Loading the last readings"}</div>`);
        return;
      }
      const rest = this._num("resting");
      let lo = Math.min(...vals, rest ?? Infinity);
      let hi = Math.max(...vals, rest ?? -Infinity);
      const pad = Math.max(4, (hi - lo) * 0.15);
      lo -= pad;
      hi += pad;
      const W = 300;
      const H = 64;
      const span = now - from;
      const x = (t) => Math.max(0, Math.min(W, ((t - from) / span) * W));
      const y = (v) => H - ((v - lo) / (hi - lo)) * H;
      // Downsample to about one point per pixel pair, then split at gaps.
      const bucket = span / 150;
      // A gap is a missing reading, or a silence much longer than the usual spacing.
      const steps = [];
      for (let i = 1; i < pts.length; i++) steps.push(pts[i][0] - pts[i - 1][0]);
      steps.sort((a, b) => a - b);
      const GAP_MS = Math.max(GAP_MIN_MS, 3 * (steps[Math.floor(steps.length / 2)] || 0));
      const segs = [];
      let seg = [];
      let prevT = null;
      let acc = null;
      for (const [t, v] of pts) {
        if (v === null || (prevT !== null && t - prevT > GAP_MS)) {
          if (acc) seg.push(acc), (acc = null);
          if (seg.length) segs.push(seg);
          seg = [];
          if (v === null) {
            prevT = null;
            continue;
          }
        }
        if (acc && t - acc.t0 < bucket) {
          acc.sum += v;
          acc.n += 1;
          acc.t = t;
        } else {
          if (acc) seg.push(acc);
          acc = { t0: t, t, sum: v, n: 1 };
        }
        prevT = t;
      }
      if (acc) seg.push(acc);
      if (seg.length) segs.push(seg);
      // Extend the last segment to now while the value is fresh.
      const lastSeg = segs[segs.length - 1];
      if (lastSeg && this._num("heart_rate") !== undefined && now - lastSeg[lastSeg.length - 1].t < GAP_MS) {
        const l = lastSeg[lastSeg.length - 1];
        lastSeg.push({ t: now, sum: l.sum / l.n, n: 1 });
      }
      let line = "";
      let area = "";
      for (const s of segs) {
        const p = s.map((a) => [x(a.t), y(a.sum / a.n)]);
        if (p.length === 1) p.push([Math.min(W, p[0][0] + 1.5), p[0][1]]);
        const d = smooth(p);
        line += d;
        if (p.length > 2) area += `${d}L${p[p.length - 1][0].toFixed(1)},${H}L${p[0][0].toFixed(1)},${H}Z`;
      }
      const restY = rest !== undefined ? y(rest) : null;
      const mins = this._config.trace_minutes;
      const span_ = mins >= 60 ? `${mins / 60} ${mins === 60 ? "hour" : "hours"}` : `${mins} minutes`;
      const summary = `Last ${span_}: ${Math.round(Math.min(...vals))} to ${Math.round(Math.max(...vals))}`;
      this._put(
        "trace",
        sig,
        `<button class="trace-btn" data-more="heart_rate" aria-label="${esc(summary)} beats per minute. Open heart rate history.">
          <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true">
            <defs><linearGradient id="g" x1="0" x2="0" y1="0" y2="1">
              <stop offset="0" stop-color="var(--hc-accent)" stop-opacity=".24"/>
              <stop offset="1" stop-color="var(--hc-accent)" stop-opacity="0"/></linearGradient></defs>
            ${restY !== null ? `<line class="rest-line" x1="0" x2="${W}" y1="${restY.toFixed(1)}" y2="${restY.toFixed(1)}"/>` : ""}
            <path class="area" d="${area}" fill="url(#g)"/>
            <path class="line" d="${line}"/>
          </svg>
        </button>
        <div class="trace-meta"><span>${esc(summary)}</span><span>now</span></div>`
      );
    }

    _renderStats() {
      if (this._setupUnfinished()) {
        this._put("stats", "setup", "");
        return;
      }
      const tiles = [];
      const steps = this._num("steps");
      if (steps !== undefined) {
        const dist = this._distance();
        tiles.push(
          `<button class="tile" data-more="steps" aria-label="Steps today ${this._fmtNum(steps)}${dist ? ", " + esc(dist) : ""}">
            <span class="k">${ICON_STEPS}Steps</span><span class="v">${this._fmtNum(steps)}</span>
            ${dist ? `<span class="s">${esc(dist)}</span>` : ""}</button>`
        );
      }
      const stress = this._num("stress");
      if (stress !== undefined) {
        const pct = Math.max(1, Math.min(100, stress));
        tiles.push(
          `<button class="tile" data-more="stress" aria-label="Stress ${Math.round(stress)} out of 100">
            <span class="k">${ICON_STRESS}Stress</span><span class="v">${Math.round(stress)}</span>
            <span class="bar" aria-hidden="true"><i style="width:${pct}%"></i></span></button>`
        );
      }
      const cal = this._num("calories");
      if (cal !== undefined) {
        tiles.push(
          `<button class="tile" data-more="calories" aria-label="Active calories ${this._fmtNum(cal)}">
            <span class="k">${ICON_FIRE}Calories</span><span class="v">${this._fmtNum(cal)}</span>
            <span class="s">active</span></button>`
        );
      }
      this._els.stats.style.setProperty("--n", tiles.length || 1);
      this._put("stats", tiles.join(""), tiles.join(""));
    }

    _renderChips() {
      const unfinished = this._setupUnfinished();
      this._els.setup.hidden = !unfinished;
      if (unfinished && !this._els.setup.innerHTML) {
        this._els.setup.innerHTML = `<a href="/config/integrations/integration/${DOMAIN}" class="setup-link">
          ${ICON_KEY}<span><b>Add the key to see steps, stress and sleep.</b>
          <span class="sub">Tap here. On the row with the gear, open the three-dot menu and choose Reconfigure.</span></span>${ICON_CHEVRON}</a>`;
        this._els.setup.querySelector("a").addEventListener("click", (ev) => {
          ev.preventDefault();
          history.pushState(null, "", ev.currentTarget.getAttribute("href"));
          window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
        });
      }
      const chips = [];
      if (!unfinished) {
        const asleep = this._on("asleep");
        const a = this._st("asleep");
        if (asleep === true)
          chips.push(`<button class="chip sleep" data-more="asleep">${ICON_SLEEP}Asleep since ${esc(this._since(new Date(a.last_changed)))}</button>`);
        else if (asleep === false) chips.push(`<button class="chip" data-more="asleep">${ICON_SUN}Awake</button>`);
        const worn = this._on("worn");
        if (worn !== undefined)
          chips.push(`<button class="chip ${worn ? "" : "muted"}" data-more="worn">${ICON_WRIST}${worn ? "On wrist" : "Not on wrist"}</button>`);
      }
      this._put("chips", chips.join(""), chips.join(""));
    }

    _renderActions() {
      if (this._config.hide_actions || this._config.show_actions === false) {
        this._put("actions", "off", "");
        return;
      }
      const btns = [];
      const unfinished = this._setupUnfinished();
      const ok = (k) => this._parts[k] && this._st(k) && this._st(k).state !== "unavailable";
      const fb = this._feedback;
      const b = this._busy;
      if (!unfinished && ok("buzz") && this._on("in_range") !== false)
        btns.push(`<button class="act" data-press="buzz" aria-label="${esc(fb.buzz || "Buzz wrist")}" title="${esc(fb.buzz || "Buzz wrist")}" ${b.buzz ? "disabled" : ""}>${b.buzz ? SPINNER : ICON_VIBRATE}<span>${esc(fb.buzz || "Buzz wrist")}</span></button>`);
      if (ok("sync"))
        btns.push(`<button class="act" data-press="sync" aria-label="${esc(fb.sync || "Sync now")}" title="${esc(fb.sync || "Sync now")}" ${b.sync ? "disabled" : ""}>${b.sync ? SPINNER : ICON_SYNC}<span>${esc(fb.sync || "Sync now")}</span></button>`);
      let toggle = "";
      if (ok("live")) {
        const on = this._on("live");
        toggle = `<button class="toggle" role="switch" aria-checked="${on ? "true" : "false"}" data-toggle="live"
          title="Live heart rate every second. Uses more battery.">
          <span class="lbl">Live</span><span class="track"><span class="knob"></span></span></button>`;
      }
      const err = fb.error ? `<div class="err" role="status">${esc(fb.error)}</div>` : "";
      const html = btns.length || toggle ? `<div class="btns">${btns.join("")}</div>${toggle}${err}` : err;
      this._put("actions", html, html);
    }

    // ---------- events ----------
    _onClick(ev) {
      const path = ev.composedPath();
      const el = path.find((n) => n instanceof HTMLElement && (n.dataset?.more || n.dataset?.press || n.dataset?.toggle));
      if (!el) return;
      if (el.dataset.more) {
        const id = this._parts[el.dataset.more];
        if (id) this.dispatchEvent(new CustomEvent("hass-more-info", { bubbles: true, composed: true, detail: { entityId: id } }));
      } else if (el.dataset.press) this._press(el.dataset.press);
      else if (el.dataset.toggle) this._toggle(el.dataset.toggle);
    }

    async _press(key) {
      const id = this._parts[key];
      if (!id || this._busy[key]) return;
      this._busy[key] = true;
      this._feedback.error = "";
      this._sig.actions = null;
      this._renderActions();
      const done = { buzz: "Buzzed", sync: "Synced" }[key];
      try {
        await this._hass.callService("button", "press", { entity_id: id });
        this._feedback[key] = done;
        this._live.textContent = done === "Buzzed" ? "Your wrist buzzed." : "Sync finished.";
      } catch (e) {
        // The raw error can carry addresses and technical words; say it plainly.
        this._feedback.error =
          this._on("pause") ? "The strap is left to your phone right now. Turn off Pause for Phone App first."
          : key === "buzz" ? "Could not buzz the strap. Bring it closer and try again."
          : "Could not reach the strap. Bring it closer and try again.";
        this._live.textContent = this._feedback.error;
      }
      this._busy[key] = false;
      this._sig.actions = null;
      this._renderActions();
      clearTimeout(this._fbT);
      this._fbT = setTimeout(() => {
        this._feedback = {};
        this._sig.actions = null;
        this._renderActions();
      }, this._feedback.error ? 8000 : 2500);
    }

    async _toggle(key) {
      const id = this._parts[key];
      if (!id) return;
      try {
        await this._hass.callService("switch", "toggle", { entity_id: id });
      } catch (e) {
        this._feedback.error = "Could not change Live. Try again.";
        this._sig.actions = null;
        this._renderActions();
      }
    }
  }

  // Catmull-Rom to cubic Bezier, gentle tension, clamped to the box.
  function smooth(p) {
    let d = `M${p[0][0].toFixed(1)},${p[0][1].toFixed(1)}`;
    for (let i = 0; i < p.length - 1; i++) {
      const p0 = p[i - 1] || p[i];
      const p1 = p[i];
      const p2 = p[i + 1];
      const p3 = p[i + 2] || p2;
      const k = 0.18;
      const c1 = [p1[0] + (p2[0] - p0[0]) * k, p1[1] + (p2[1] - p0[1]) * k];
      const c2 = [p2[0] - (p3[0] - p1[0]) * k, p2[1] - (p3[1] - p1[1]) * k];
      d += `C${c1[0].toFixed(1)},${c1[1].toFixed(1)} ${c2[0].toFixed(1)},${c2[1].toFixed(1)} ${p2[0].toFixed(1)},${p2[1].toFixed(1)}`;
    }
    return d;
  }

  const svg = (d, cls = "i") => `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>`;
  // Material Design Icons paths (Apache 2.0, Pictogrammers).
  const ICON_HEART = svg("M12,21.35L10.55,20.03C5.4,15.36 2,12.27 2,8.5C2,5.41 4.42,3 7.5,3C9.24,3 10.91,3.81 12,5.08C13.09,3.81 14.76,3 16.5,3C19.58,3 22,5.41 22,8.5C22,12.27 18.6,15.36 13.45,20.03L12,21.35Z", "h");
  const ICON_STRAP = svg("M12,20A8,8 0 0,1 4,12A8,8 0 0,1 12,4A8,8 0 0,1 20,12A8,8 0 0,1 12,20M12,6A6,6 0 0,0 6,12A6,6 0 0,0 12,18A6,6 0 0,0 18,12A6,6 0 0,0 12,6M8.5,11.2H10L11.2,9L12.8,14L14,11.2H15.5V12.8H15L13,17L11.2,11.8L10.8,12.8H8.5V11.2M7,2H17V4H7V2M7,20H17V22H7V20Z");
  const ICON_BOLT = svg("M11,15H6L13,1V9H18L11,23V15Z");
  const ICON_STEPS = svg("M14.12,10H19V8.2H15.38L13.38,4.87C13.08,4.37 12.54,4.03 11.92,4.03C11.74,4.03 11.58,4.06 11.42,4.11L6,5.8V11H7.8V7.33L9.91,6.67L6,22H7.8L10.67,13.89L13,17V22H14.8V15.59L12.31,11.05L13.04,8.18M14,3.8C15,3.8 15.8,3 15.8,2C15.8,1 15,0.2 14,0.2C13,0.2 12.2,1 12.2,2C12.2,3 13,3.8 14,3.8Z");
  const ICON_STRESS = svg("M3,13H5.79L10.1,4.79L11.28,13.75L14.5,9.66L17.83,13H21V15H17L14.67,12.67L9.92,18.73L8.94,11.31L7,15H3V13Z");
  const ICON_FIRE = svg("M17.66,11.2C17.43,10.9 17.15,10.64 16.89,10.38C16.22,9.78 15.46,9.35 14.82,8.72C13.33,7.26 13,4.85 13.95,3C13,3.23 12.17,3.75 11.46,4.32C8.87,6.4 7.85,10.07 9.07,13.22C9.11,13.32 9.15,13.42 9.15,13.55C9.15,13.77 9,13.97 8.8,14.05C8.57,14.15 8.33,14.09 8.14,13.93C8.08,13.88 8.04,13.83 8,13.76C6.87,12.33 6.69,10.28 7.45,8.64C5.78,10 4.87,12.3 5,14.47C5.06,14.97 5.12,15.47 5.29,15.97C5.43,16.57 5.7,17.17 6,17.7C7.08,19.43 8.95,20.67 10.96,20.92C13.1,21.19 15.39,20.8 17.03,19.32C18.86,17.66 19.5,15 18.56,12.72L18.43,12.46C18.22,12 17.66,11.2 17.66,11.2Z");
  const ICON_SLEEP = svg("M17.75,4.09L15.22,6.03L16.13,9.09L13.5,7.28L10.87,9.09L11.78,6.03L9.25,4.09L12.44,4L13.5,1L14.56,4L17.75,4.09M21.25,11L19.61,12.25L20.2,14.23L18.5,13.06L16.8,14.23L17.39,12.25L15.75,11L17.81,10.95L18.5,9L19.19,10.95L21.25,11M18.97,15.95C19.8,15.87 20.69,17.05 20.16,17.8C19.84,18.25 19.5,18.67 19.08,19.07C15.17,23 8.84,23 4.94,19.07C1.03,15.17 1.03,8.83 4.94,4.93C5.34,4.53 5.76,4.17 6.21,3.85C6.96,3.32 8.14,4.21 8.06,5.04C7.79,7.9 8.75,10.87 10.95,13.06C13.14,15.26 16.1,16.22 18.97,15.95Z");
  const ICON_SUN = svg("M12,8A4,4 0 0,0 8,12A4,4 0 0,0 12,16A4,4 0 0,0 16,12A4,4 0 0,0 12,8M12,18A6,6 0 0,1 6,12A6,6 0 0,1 12,6A6,6 0 0,1 18,12A6,6 0 0,1 12,18M20,8.69V4H15.31L12,0.69L8.69,4H4V8.69L0.69,12L4,15.31V20H8.69L12,23.31L15.31,20H20V15.31L23.31,12L20,8.69Z");
  const ICON_WRIST = svg("M6,0H18V4.5A7.5,7.5 0 0,1 18,19.5V24H6V19.5A7.5,7.5 0 0,1 6,4.5V0M12,6A6,6 0 0,0 6,12A6,6 0 0,0 12,18A6,6 0 0,0 18,12A6,6 0 0,0 12,6M11,8H12.5V11.5L15,13L14.25,14.25L11,12.25V8Z");
  const ICON_VIBRATE = svg("M16,19H8V5H16M16.5,3H7.5A1.5,1.5 0 0,0 6,4.5V19.5A1.5,1.5 0 0,0 7.5,21H16.5A1.5,1.5 0 0,0 18,19.5V4.5A1.5,1.5 0 0,0 16.5,3M19,17H21V7H19M22,9V15H24V9M3,17H5V7H3M0,15H2V9H0V15Z");
  const ICON_SYNC = svg("M12,18A6,6 0 0,1 6,12C6,11 6.25,10.03 6.7,9.2L5.24,7.74C4.46,8.97 4,10.43 4,12A8,8 0 0,0 12,20V23L16,19L12,15M12,4V1L8,5L12,9V6A6,6 0 0,1 18,12C18,13 17.75,13.97 17.3,14.8L18.76,16.26C19.54,15.03 20,13.57 20,12A8,8 0 0,0 12,4Z");
  const ICON_KEY = svg("M7,14A2,2 0 0,1 5,12A2,2 0 0,1 7,10A2,2 0 0,1 9,12A2,2 0 0,1 7,14M12.65,10C11.83,7.67 9.61,6 7,6A6,6 0 0,0 1,12A6,6 0 0,0 7,18C9.61,18 11.83,16.33 12.65,14H17V18H21V14H23V10H12.65Z");
  const ICON_CHEVRON = svg("M8.59,16.58L13.17,12L8.59,7.41L10,6L16,12L10,18L8.59,16.58Z", "i chev");
  const SPINNER = `<span class="spin" aria-hidden="true"></span>`;
  function batteryIcon(p) {
    const h = Math.max(1, Math.min(14, Math.round((p / 100) * 14)));
    return `<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M16,4H15V2H9V4H8A2,2 0 0,0 6,6V20A2,2 0 0,0 8,22H16A2,2 0 0,0 18,20V6A2,2 0 0,0 16,4M16,20H8V6H16V20Z"/><rect x="9" y="${19 - h}" width="6" height="${h}" rx=".5"/></svg>`;
  }

  const CSS = `
    :host { display: block; --hc-accent: var(--red-color, #f44336);
      --hc-space: var(--ha-space-4, 16px); --hc-gap: var(--ha-space-3, 12px);
      --hc-fast: var(--ha-animation-duration-fast, 150ms); container-type: inline-size; }
    ha-card { height: 100%; overflow: hidden; }
    .card { padding: var(--hc-space); display: flex; flex-direction: column; gap: var(--hc-gap);
      color: var(--primary-text-color); font-family: var(--ha-font-family-body, inherit); }
    [hidden] { display: none !important; }
    button { font: inherit; color: inherit; background: none; border: 0; padding: 0; margin: 0; cursor: pointer; text-align: inherit; }
    button:focus-visible, a:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; border-radius: 8px; }
    .i { width: 18px; height: 18px; fill: currentColor; flex: none; }
    .header, .empty { display: flex; align-items: center; gap: var(--hc-gap); min-width: 0; }
    .icon { width: 40px; height: 40px; border-radius: 50%; display: grid; place-items: center; flex: none;
      color: var(--hc-accent); background: color-mix(in srgb, var(--hc-accent) 16%, transparent); }
    .icon .i { width: 22px; height: 22px; }
    .icon.off, [data-tone="away"] .header .icon { color: var(--disabled-text-color, #9e9e9e);
      background: color-mix(in srgb, var(--disabled-text-color, #9e9e9e) 18%, transparent); }
    .title { flex: 1; min-width: 0; }
    .name { font-size: var(--ha-font-size-l, 16px); font-weight: var(--ha-font-weight-medium, 500); line-height: 1.3;
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .sub { font-size: var(--ha-font-size-s, 12px); color: var(--secondary-text-color); line-height: 1.4; }
    .sub.strong { color: var(--primary-text-color); font-size: var(--ha-font-size-m, 14px); margin-top: 2px; }
    .status { display: flex; align-items: center; gap: 6px; min-width: 0; }
    .ell { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
    .status.live { color: var(--hc-accent); font-weight: var(--ha-font-weight-medium, 500); }
    .status.away { color: var(--secondary-text-color); }
    .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--hc-accent); flex: none; }
    .chip { display: inline-flex; align-items: center; gap: 6px; min-height: 32px; padding: 0 12px; border-radius: 16px;
      font-size: var(--ha-font-size-s, 12px); font-weight: var(--ha-font-weight-medium, 500); white-space: nowrap;
      color: var(--secondary-text-color); background: color-mix(in srgb, var(--primary-text-color) 6%, transparent); }
    .chip .i { width: 16px; height: 16px; }
    .bat { flex: none; color: var(--primary-text-color); }
    .bat.low { color: var(--error-color, #db4437); background: color-mix(in srgb, var(--error-color, #db4437) 14%, transparent); }
    .chip.sleep { color: var(--primary-text-color); background: color-mix(in srgb, var(--primary-color) 14%, transparent); }
    .chip.sleep .i { color: var(--primary-color); }
    .chip.muted { color: var(--disabled-text-color, #9e9e9e); }
    .hero { display: flex; align-items: center; gap: 10px; min-height: 64px; }
    .heart { color: var(--hc-accent); display: grid; place-items: center; }
    .heart .h { width: 30px; height: 30px; fill: currentColor; }
    @media (prefers-reduced-motion: no-preference) {
      .heart.beat .h { animation: beat var(--beat, 1s) ease-out infinite; transform-origin: 50% 60%; }
      .status.live .dot { animation: glow 2s ease-in-out infinite; }
      .spin { animation: spin 0.9s linear infinite; }
      .trace .line { transition: d var(--ha-animation-duration-normal, 250ms) ease; }
      .hero-num .bpm { transition: opacity var(--hc-fast); }
    }
    :host([paused]) .heart .h, :host([paused]) .dot { animation-play-state: paused !important; }
    @keyframes beat { 0% { transform: scale(1); } 14% { transform: scale(1.2); } 28% { transform: scale(0.97); } 42%, 100% { transform: scale(1); } }
    @keyframes glow { 50% { opacity: 0.35; } }
    @keyframes spin { to { transform: rotate(360deg); } }
    .hero-num { display: flex; align-items: baseline; gap: 6px; border-radius: 8px; }
    .bpm { font-size: calc(var(--ha-font-size-4xl, 32px) * 1.5); font-weight: var(--ha-font-weight-bold, 700);
      line-height: 1; letter-spacing: -0.02em; font-variant-numeric: tabular-nums; }
    .unit { font-size: var(--ha-font-size-m, 14px); color: var(--secondary-text-color); font-weight: var(--ha-font-weight-medium, 500); }
    .hero-word { font-size: var(--ha-font-size-xl, 20px); font-weight: var(--ha-font-weight-medium, 500); color: var(--secondary-text-color); }
    .push { margin-left: auto; }
    .rest { margin-left: auto; display: flex; flex-direction: column; align-items: flex-end; min-height: 44px; justify-content: center; }
    .rest .k, .tile .k { font-size: var(--ha-font-size-s, 12px); color: var(--secondary-text-color); }
    .rest .v { font-size: var(--ha-font-size-xl, 20px); font-weight: var(--ha-font-weight-medium, 500); font-variant-numeric: tabular-nums; }
    [data-layout="compact"] { gap: 8px; }
    [data-layout="compact"] .hero { min-height: 0; gap: 8px; }
    [data-layout="compact"] .bpm { font-size: var(--ha-font-size-4xl, 32px); }
    [data-layout="compact"] .heart .h { width: 22px; height: 22px; }
    [data-layout="compact"] .hero-word { font-size: var(--ha-font-size-l, 16px); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
    [data-layout="compact"] .trace, [data-layout="compact"] .stats, [data-layout="compact"] .chips,
    [data-layout="compact"] .actions, [data-layout="compact"] .setup { display: none; }
    .trace:empty, .stats:empty, .chips:empty, .actions:empty { display: none; }
    .trace-btn { display: block; width: 100%; border-radius: 8px; }
    .trace svg { display: block; width: 100%; height: 64px; overflow: visible; }
    .trace .line { fill: none; stroke: var(--hc-accent); stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; vector-effect: non-scaling-stroke; }
    .trace .rest-line { stroke: var(--secondary-text-color); stroke-width: 1; stroke-dasharray: 3 4; opacity: 0.6; vector-effect: non-scaling-stroke; }
    .trace-meta { display: flex; justify-content: space-between; font-size: var(--ha-font-size-s, 12px); color: var(--secondary-text-color); margin-top: 4px; }
    .trace-empty { font-size: var(--ha-font-size-s, 12px); color: var(--secondary-text-color); padding: 20px 0; text-align: center;
      border: 1px dashed var(--divider-color); border-radius: 8px; }
    .stats { display: grid; grid-template-columns: repeat(var(--n, 3), minmax(0, 1fr)); gap: 8px; }
    .tile { display: flex; flex-direction: column; gap: 2px; padding: 10px 12px; border-radius: 12px; min-height: 44px; min-width: 0;
      background: color-mix(in srgb, var(--primary-text-color) 4%, transparent); }
    .tile .k { display: flex; align-items: center; gap: 4px; }
    .tile .k .i { width: 14px; height: 14px; }
    .tile .v { font-size: var(--ha-font-size-xl, 20px); font-weight: var(--ha-font-weight-bold, 700); font-variant-numeric: tabular-nums;
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .tile .s { font-size: var(--ha-font-size-s, 12px); color: var(--secondary-text-color); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .bar { display: block; height: 4px; border-radius: 2px; margin-top: 6px; background: color-mix(in srgb, var(--primary-text-color) 10%, transparent); overflow: hidden; }
    .bar i { display: block; height: 100%; border-radius: 2px; background: var(--warning-color, #ffa600); }
    .chips { display: flex; flex-wrap: wrap; gap: 8px; }
    .setup-link { display: flex; align-items: center; gap: 12px; padding: 12px; border-radius: 12px; text-decoration: none;
      color: var(--primary-text-color); background: color-mix(in srgb, var(--primary-color) 10%, transparent); font-size: var(--ha-font-size-m, 14px); }
    .setup-link > .i:first-child { color: var(--primary-color); }
    .setup-link > span { flex: 1; display: flex; flex-direction: column; gap: 2px; }
    .setup-link b { font-weight: var(--ha-font-weight-medium, 500); }
    .chev { color: var(--secondary-text-color); }
    .actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; border-top: 1px solid var(--divider-color); padding-top: var(--hc-gap); }
    .btns { display: flex; gap: 8px; flex-wrap: wrap; }
    .act { display: inline-flex; align-items: center; gap: 8px; min-height: 40px; padding: 0 14px; border-radius: 20px;
      font-size: var(--ha-font-size-m, 14px); font-weight: var(--ha-font-weight-medium, 500); color: var(--primary-text-color);
      border: 1px solid var(--divider-color); transition: background var(--hc-fast); }
    .act:hover { background: color-mix(in srgb, var(--primary-text-color) 6%, transparent); }
    .act[disabled] { cursor: progress; }
    .toggle { margin-left: auto; display: inline-flex; align-items: center; gap: 10px; min-height: 44px; padding: 0 2px;
      font-size: var(--ha-font-size-m, 14px); font-weight: var(--ha-font-weight-medium, 500); }
    .track { width: 36px; height: 20px; border-radius: 10px; position: relative; transition: background var(--hc-fast);
      background: color-mix(in srgb, var(--primary-text-color) 22%, transparent); }
    .knob { position: absolute; top: 2px; left: 2px; width: 16px; height: 16px; border-radius: 50%; background: var(--card-background-color, #fff);
      box-shadow: 0 1px 2px rgb(0 0 0 / 0.3); transition: transform var(--hc-fast); }
    .toggle[aria-checked="true"] .track { background: var(--hc-accent); }
    .toggle[aria-checked="true"] .knob { transform: translateX(16px); }
    .err { flex-basis: 100%; font-size: var(--ha-font-size-s, 12px); color: var(--error-color, #db4437); }
    .spin { width: 16px; height: 16px; border-radius: 50%; border: 2px solid currentColor; border-right-color: transparent; flex: none; }
    .sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
    [data-tone="stale"] .hero, [data-tone="stale"] .stats, [data-tone="away"] .hero, [data-tone="away"] .stats { opacity: 0.6; }
    .empty { align-items: flex-start; }
    .card:not([data-mode="ok"]) > :not(.empty):not(.sr) { display: none !important; }
    [data-layout="compact"] .empty .sub:not(.strong) { display: none; }
    @container (max-width: 250px) {
      .hero .unit { display: none; }
      .push .chip { padding: 0 8px; gap: 4px; }
      .push .chip .i { display: none; }
    }
    @container (max-width: 340px) {
      .bpm { font-size: calc(var(--ha-font-size-4xl, 32px) * 1.25); }
      .stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .stats .tile:nth-child(3) { grid-column: span 2; }
      .act span { display: none; }
      .act { padding: 0 11px; min-width: 44px; justify-content: center; }
    }
  `;

  if (!customElements.get(TAG)) customElements.define(TAG, AmazfitHelioCard);

  window.customCards = window.customCards || [];
  if (!window.customCards.some((c) => c.type === TAG)) {
    window.customCards.push({
      type: TAG,
      name: "Helio Strap",
      description: "Heart rate with a live trace, steps, stress, sleep and a wrist buzz for your Amazfit Helio Strap.",
      preview: true,
      documentationURL: EDITOR_DOCS,
      getEntitySuggestion: (hass, entityId) => {
        const e = hass && hass.entities && hass.entities[entityId];
        return e && e.platform === DOMAIN && e.device_id
          ? { config: { type: `custom:${TAG}`, device: e.device_id, layout: "full", trace_minutes: "30" } }
          : null;
      },
    });
  }
})();
