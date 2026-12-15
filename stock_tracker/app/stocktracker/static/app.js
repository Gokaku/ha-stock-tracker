"use strict";
(() => {
  const $ = (s) => document.querySelector(s);
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const eur = (v) => v == null ? "–" : v.toLocaleString("de-DE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const num = (v, d = 1) => v == null ? "–" : v.toLocaleString("de-DE", { maximumFractionDigits: d });
  const time = (iso) => {
    if (!iso) return "–";
    const d = new Date(iso);
    const today = new Date().toDateString() === d.toDateString();
    return today ? d.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit", second: "2-digit" })
      : d.toLocaleString("de-DE", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  };
  // Nur echte OBI-Links öffnen
  const obiUrl = (u) => (typeof u === "string" && u.startsWith("https://www.obi.de/")) ? u : "";
  const ago = (iso) => {
    if (!iso) return "noch nie";
    const s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
    if (s < 60) return `vor ${s} s`;
    if (s < 3600) return `vor ${Math.round(s / 60)} Min.`;
    return `vor ${Math.round(s / 3600)} Std.`;
  };

  const ICON = {
    warn: '<svg viewBox="0 0 24 24"><path d="M1 21h22L12 2 1 21zm12-3h-2v-2h2v2zm0-4h-2v-4h2v4z"/></svg>',
    info: '<svg viewBox="0 0 24 24"><path d="M11 7h2v2h-2zm0 4h2v6h-2zm1-9a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm0 18a8 8 0 1 1 0-16 8 8 0 0 1 0 16z"/></svg>',
    chev: '<svg class="chev" viewBox="0 0 24 24"><path d="M8.59 16.59 13.17 12 8.59 7.41 10 6l6 6-6 6z"/></svg>',
    refresh: '<svg viewBox="0 0 24 24"><path d="M17.65 6.35A7.95 7.95 0 0 0 12 4a8 8 0 1 0 7.75 10h-2.08A6 6 0 1 1 12 6c1.66 0 3.14.69 4.22 1.78L13 11h7V4z"/></svg>',
  };

  const STATE = {
    bestellbar: { text: "Online bestellbar", cls: "ok" },
    nicht_bestellbar: { text: "Online nicht verfügbar", cls: "muted" },
    seite_offline: { text: "Produktseite offline", cls: "muted" },
    unbekannt: { text: "Status unbekannt", cls: "warn" },
  };
  const RES = {
    reserved: "Reserviert", dry_run_ok: "Testlauf ok", dry_run_login: "Testlauf bis Anmeldung",
    login_ok: "Anmeldung ok", cart_ok: "Im Warenkorb", error: "Fehlgeschlagen", unclear: "Unklar",
  };

  let data = null;
  let busy = false;

  async function api(path, opts = {}) {
    const method = opts.method || "GET";
    const write = method !== "GET";
    // Schreibende Anfragen immer als JSON senden (Server lehnt alles andere ab)
    const res = await fetch(path, {
      method,
      headers: write ? { "Content-Type": "application/json" } : {},
      body: write ? JSON.stringify(opts.body || {}) : undefined,
    });
    const json = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(json.error || `HTTP ${res.status}`);
    return json;
  }

  function toast(msg) {
    const t = $("#toast");
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { t.hidden = true; }, 3000);
  }

  // ------------------------------------------------------------------ Render
  function statusOf(p) {
    const st = p.status || {};
    if (p.blind) return { text: "Tracker blind", cls: "warn" };
    if (st.online_state === "bestellbar") return STATE.bestellbar;
    const inStore = (st.stores || []).filter((s) => s.qty > 0);
    if (st.market_available && inStore.length) {
      return { text: `Im Markt verfügbar · ${inStore.length} ${inStore.length === 1 ? "Markt" : "Märkte"}`, cls: "ok" };
    }
    return STATE[st.online_state] || { text: "Wird geprüft …", cls: "muted" };
  }

  function renderHints() {
    const s = data.settings;
    const hints = [];
    if (data.blocked_until) hints.push(["warn", `OBI blockiert gerade die Abfragen – Pause bis ${esc(time(data.blocked_until))}. Zum Bestellen das Handy über mobile Daten nutzen.`]);
    const blind = data.products.filter((p) => p.blind);
    if (blind.length) hints.push(["warn", `Tracker blind: ${blind.map((p) => esc(p.name || p.article)).join(", ")} – kein gültiger Status.`]);
    if (data.online_errors > 0) hints.push(["warn", `Online-Prüfung zuletzt ${data.online_errors}× fehlgeschlagen – Intervall wird automatisch verlängert.`]);
    if (!data.ha_connected) hints.push(["info", "Keine Verbindung zu Home Assistant – läuft im Entwicklungsmodus."]);
    else if (!s.notify_service) hints.push(["warn", "Kein Notify-Dienst eingetragen – Alarme landen nur als Meldung in Home Assistant."]);
    if (s.market_stock_enabled && !s.postal_code_set) hints.push(["warn", "Marktbestand ist an, aber keine Postleitzahl eingetragen."]);
    if (s.auto_reserve_enabled && s.auto_reserve_dry_run) hints.push(["info", "Auto-Reservierung läuft im Testlauf – hält vor dem letzten Klick an."]);
    if (s.auto_reserve_enabled && !s.obi_login_set) hints.push(["warn", "Auto-Reservierung an, aber kein OBI-Konto hinterlegt."]);
    if (s.online_cart_enabled && !s.obi_login_set) hints.push(["warn", "Online-Warenkorb an, aber kein OBI-Konto hinterlegt."]);
    const el = $("#hints");
    el.hidden = hints.length === 0;
    el.innerHTML = hints.map(([k, t]) => `<div class="hint ${k}"><span class="ico">${k === "warn" ? ICON.warn : ICON.info}</span><span>${t}</span></div>`).join("");
  }

  function renderProduct(p) {
    const st = p.status || {};
    const s = statusOf(p);
    const stores = (st.stores || []).slice().sort((a, b) => (b.qty > 0) - (a.qty > 0) || (a.km ?? 999) - (b.km ?? 999));
    const withStock = stores.filter((x) => x.qty > 0);
    const w = p.windows || {};
    const price = st.price;
    const discount = p.discount_pct ? `Mit Rabatt (${num(p.discount_pct, 1)} %): ${eur(p.effective_price)} €` : "";
    const target = p.max_price ? `Wunschpreis ${eur(p.max_price)} €` : "";
    const bulk = p.bulk_max_price ? `${p.bulk_quantity || 2} Stück bis ${eur(p.bulk_max_price)} €` : "";
    const note = [discount, target, bulk].filter(Boolean).join(" · ");
    const marketsOn = data.settings.market_stock_enabled && data.settings.postal_code_set;
    const noMarkets = marketsOn && st.last_market_check && !stores.length;  // OBI meldet keinen Markt (z. B. Artikel offline)

    return `
    <article class="product" data-id="${p.id}">
      <div class="identity">
        <div>
          <h2>${esc(p.name || "Artikel " + p.article)}</h2>
          <p class="meta">OBI · ${esc(p.article)}${p.active ? "" : " · pausiert"}</p>
          <p class="state ${s.cls}"><span class="dot"></span>${esc(s.text)}</p>
        </div>
        <button class="info-btn" type="button" data-details="${p.id}" aria-label="Details">${ICON.info}</button>
      </div>

      <div class="price-row">
        <span class="value">${eur(price)}</span><span class="unit">€</span>
        ${note ? `<span class="price-note">${esc(note)}</span>` : ""}
      </div>

      <button class="main-action" type="button" data-open="${esc(obiUrl(p.url))}" ${obiUrl(p.url) ? "" : "disabled"}>
        Bei OBI öffnen
      </button>

      <div class="grid">
        <div class="card tile">
          <span class="label">Märkte mit Bestand</span>
          <span class="big">${marketsOn ? withStock.length : "–"}<span class="unit">${!marketsOn ? "aus" : noMarkets ? "gemeldet" : `von ${stores.length}`}</span></span>
          <span class="small">${marketsOn ? `im Umkreis ${data.settings.radius_km} km${data.settings.extra_postal_codes_count ? ` + ${data.settings.extra_postal_codes_count} PLZ` : ""}` : "Marktbestand aus"}</span>
        </div>
        <div class="card tile">
          <span class="label">Verfügbar gewesen</span>
          <span class="big">${w.avg_minutes != null ? num(w.avg_minutes) : "–"}<span class="unit">Min. Ø</span></span>
          <span class="small">${w.count ? `${w.count}× gemessen, kürzeste ${num(w.min_minutes)} Min.` : "noch nicht beobachtet"}</span>
        </div>
        <div class="card tile">
          <span class="label">Letzte Prüfung</span>
          <span class="big">${esc(ago(st.last_check))}</span>
          <span class="small">${st.source ? `Quelle: ${esc(st.source)}` : "&nbsp;"}</span>
        </div>
        <div class="card tile">
          <div class="tile-row">
            <span class="label">Automatik</span>
            <label class="switch" title="Automatik für dieses Produkt: reservieren und Online-Warenkorb">
              <input type="checkbox" data-autores="${p.id}" ${p.auto_reserve ? "checked" : ""} aria-label="Automatik">
              <span class="track"></span>
            </label>
          </div>
          <span class="small">${p.reserved_at ? `Reserviert ${esc(time(p.reserved_at))}` : automatik(p)}</span>
        </div>

        ${marketsOn ? `
        <div class="card wide">
          <p class="list-title"><span>Märkte</span><span>${esc(ago(st.last_market_check))}</span></p>
          <div class="rows">
            ${stores.length ? stores.slice(0, 8).map((x) => `
              <div class="row">
                <div class="r-main"><div class="r-name">${esc(x.name)}</div><div class="r-sub">${x.km != null ? num(x.km) + " km" + (x.km > data.settings.radius_km ? " · außerhalb des Umkreises" : "") : x.ref_km != null ? `${num(x.ref_km)} km von ${esc(x.ref_plz)}` : "Entfernung unbekannt"}</div></div>
                <span class="r-val ${x.qty > 0 ? "" : "muted"}">${x.qty > 0 ? x.qty + " Stück" : "0"}</span>
              </div>`).join("") + (stores.length > 8 ? `<p class="empty">+ ${stores.length - 8} weitere Märkte</p>` : "")
              : `<p class="empty">${st.last_market_check ? "OBI meldet den Artikel gerade in keinem Markt – normal, solange er bei OBI offline ist. Sobald er auftaucht, kommt der Alarm." : "Noch keine Marktdaten."}</p>`}
            ${data.nationwide ? `<p class="empty">Dazu ganz Deutschland: ${Math.max(0, data.store_dir.stores_total - data.store_dir.stores_in_radius)} weitere Märkte werden mitgeprüft und erscheinen hier nur, wenn sie Bestand haben.</p>` : ""}
          </div>
        </div>` : ""}

        <div class="card wide">
          <p class="list-title"><span>Verlauf</span></p>
          <div class="rows">
            ${(p.events || []).slice(0, 5).map((e) => `
              <div class="row"><div class="r-main"><div class="r-name">${esc(e.title)}</div></div><span class="r-val muted">${esc(time(e.ts))}</span></div>`).join("") || `<p class="empty">Noch keine Ereignisse.</p>`}
          </div>
        </div>
      </div>
    </article>`;
  }

  function automatik(p) {
    if (!p.auto_reserve) return "aus";
    const s = data.settings, parts = [];
    if (s.auto_reserve_enabled) parts.push(s.auto_reserve_dry_run ? "Reservieren (Test)" : "Reservieren");
    if (s.online_cart_enabled) parts.push("Warenkorb");
    return parts.length ? parts.join(" · ") : "in den Einstellungen aus";
  }

  function renderReservations() {
    const list = data.reservations || [];
    const el = $("#reservations");
    if (!list.length) { el.innerHTML = ""; return; }
    el.innerHTML = `
      <div class="card wide">
        <p class="list-title"><span>Reservierungen</span></p>
        <div class="rows">
          ${list.map((r) => `
            <div class="row nav" data-shots="${r.id}">
              <div class="r-main"><div class="r-name">${esc(RES[r.result] || r.result)}${r.dry_run && r.result !== "dry_run_ok" ? " (Testlauf)" : ""} · ${esc(r.store_name || "")}</div>
              <div class="r-sub">${esc(time(r.ts))} · ${esc(r.message || "")}</div></div>
              ${ICON.chev}
            </div>`).join("")}
        </div>
      </div>`;
  }

  function renderSettings() {
    const s = data.settings;
    $("#settings").innerHTML = `
      <div class="card wide">
        <p class="list-title"><span>Einstellungen</span><span>in der Add-on-Konfiguration</span></p>
        <div class="chips">
          <span class="chip on">Online tags ${esc(s.day_start)}–${esc(s.day_end)}: alle ${s.day_interval_seconds} s</span>
          <span class="chip on">Online nachts: alle ${s.night_interval_seconds < 120 ? s.night_interval_seconds + " s" : Math.round(s.night_interval_seconds / 60) + " Min."}</span>
          <span class="chip ${s.market_stock_enabled ? "on" : ""}">Marktbestand ${s.market_stock_enabled ? `alle ${Math.round(s.market_interval_seconds / 60)} Min. · ${s.radius_km} km` : "aus"}</span>
          ${s.market_stock_enabled && s.auto_stores ? `<span class="chip ${data.store_dir.stores_in_radius ? "on" : ""}">${data.store_dir.loaded_at ? (data.store_dir.home_known ? `${data.store_dir.stores_in_radius} Märkte im Umkreis` : "PLZ unbekannt – nur Heim-PLZ") : "Marktliste wird geladen"}</span>` : ""}
          ${s.market_stock_enabled && s.nationwide ? `<span class="chip ${data.nationwide ? "on" : ""}">${data.nationwide ? `Ganz Deutschland: ${data.store_dir.stores_total} Märkte, komplett alle ${s.nationwide_interval_minutes} Min. (nachts ${2 * s.nationwide_interval_minutes})${s.nationwide_reserve ? "" : " (nur Alarm)"}` : "Ganz Deutschland: wartet auf Marktliste"}</span>` : ""}
          ${data.login_ok_at ? `<span class="chip on">OBI angemeldet (geprüft ${esc(ago(data.login_ok_at))})</span>` : ""}
          <span class="chip ${s.proxy_set ? "on" : ""}">${s.proxy_set ? "über Proxy" : "direkt, ohne Proxy"}</span>
          <span class="chip on">Pause bei Sperre: ${s.block_pause_minutes} Min.</span>
          <span class="chip ${s.notify_service ? "on" : ""}">${s.notify_service ? "notify." + esc(s.notify_service) : "kein Notify-Dienst"}</span>
          <span class="chip ${s.auto_reserve_enabled ? "on" : ""}">Auto-Reservierung ${s.auto_reserve_enabled ? (s.auto_reserve_dry_run ? "Testlauf" : "scharf") : "aus"}</span>
          <span class="chip ${s.online_cart_enabled ? "on" : ""}">Online-Warenkorb ${s.online_cart_enabled ? "an" : "aus"}</span>
        </div>
        <div class="btn-row"><button class="pill" type="button" id="btn-test-push">Test-Push senden</button>
          ${s.obi_login_set ? `<button class="pill" type="button" id="btn-login-test">Anmeldung testen</button>` : ""}</div>
      </div>`;
  }

  function render() {
    if (!data) return;
    const s = data.settings;
    const n = data.products.length;
    $("#subline").textContent = data.blocked_until
      ? `${n} ${n === 1 ? "Produkt" : "Produkte"} · pausiert bis ${time(data.blocked_until)}`
      : `${n} ${n === 1 ? "Produkt" : "Produkte"} · nächste Prüfung ${data.next_online ? time(data.next_online) : "–"}`;
    renderHints();
    $("#products").innerHTML = n ? data.products.map(renderProduct).join("")
      : `<div class="card"><p class="empty">Noch kein Produkt. Füge unten deinen ersten Artikel hinzu.</p></div>`;
    renderReservations();
    renderSettings();
    $("#foot").textContent = `Stock Tracker ${data.version}`;
  }

  async function load() {
    try {
      data = await api("api/state");
      render();
    } catch (e) {
      $("#subline").textContent = "Keine Verbindung zum Add-on";
    }
  }

  // ------------------------------------------------------------------ Sheets
  function openSheet(title, html) {
    $("#sheet-title").textContent = title;
    $("#sheet-body").innerHTML = html;
    $("#sheet").hidden = false;
  }
  function closeSheet() { $("#sheet").hidden = true; }

  function addSheet() {
    openSheet("Produkt hinzufügen", `
      <p class="error" id="add-err" hidden></p>
      <div class="field"><label for="f-input">OBI-Link oder Artikelnummer</label>
        <input id="f-input" inputmode="url" autocomplete="off" placeholder="https://www.obi.de/p/…"></div>
      <div class="field"><label for="f-query">Suchbegriff</label>
        <input id="f-query" autocomplete="off" placeholder="z. B. portasplit">
        <span class="help">Damit findet der Tracker die Produktkachel. Leer lassen = aus dem Link ableiten.</span></div>
      <div class="field-row">
        <div class="field"><label for="f-max">Wunschpreis (€)</label><input id="f-max" inputmode="decimal" placeholder="optional"></div>
        <div class="field"><label for="f-disc">Rabatt (%)</label><input id="f-disc" inputmode="decimal" placeholder="0"></div>
      </div>
      <div class="field-row">
        <div class="field"><label for="f-bulk-max">Mehr Stück bis Preis (€)</label><input id="f-bulk-max" inputmode="decimal" placeholder="optional"></div>
        <div class="field"><label for="f-bulk-qty">Stückzahl</label><input id="f-bulk-qty" inputmode="numeric" placeholder="2"></div>
      </div>
      <span class="help block-help">Liegt der Preis (ohne Rabatt) bis zu dieser Grenze, wird diese Stückzahl reserviert, sonst 1.</span>
      <div class="toggle-field"><div><div>Automatisch reservieren</div><div class="help">Nur wenn es auch in den Add-on-Einstellungen an ist.</div></div>
        <label class="switch"><input type="checkbox" id="f-auto" aria-label="Automatisch reservieren"><span class="track"></span></label></div>
      <div class="btn-row"><button class="pill primary" type="button" id="f-save">Hinzufügen</button></div>`);
    $("#f-input").focus();
  }

  function detailsSheet(id) {
    const p = data.products.find((x) => x.id === id);
    if (!p) return;
    const st = p.status || {};
    openSheet(p.name || p.article, `
      <dl class="kv">
        <dt>Artikel</dt><dd>${esc(p.article)}</dd>
        <dt>Online</dt><dd>${esc((STATE[st.online_state] || {}).text || "–")} seit ${esc(time(st.online_since))}</dd>
        <dt>Beleg</dt><dd>${esc(st.evidence || "–")}</dd>
        <dt>Quelle</dt><dd>${esc(st.source || "–")}</dd>
        <dt>Letzter Fehler</dt><dd>${esc(st.last_error || "–")}</dd>
        <dt>Link</dt><dd>${esc(p.url || "–")}</dd>
        <dt>Menge jetzt</dt><dd>${esc(p.wanted_quantity ?? 1)} Stück</dd>
      </dl>
      <p class="error" id="ed-err" hidden></p>
      <div class="field"><label for="e-query">Suchbegriff</label><input id="e-query" value="${esc(p.search_query || "")}"></div>
      <div class="field-row">
        <div class="field"><label for="e-max">Wunschpreis (€)</label><input id="e-max" inputmode="decimal" value="${p.max_price ?? ""}"></div>
        <div class="field"><label for="e-disc">Rabatt (%)</label><input id="e-disc" inputmode="decimal" value="${p.discount_pct || ""}"></div>
      </div>
      <div class="field-row">
        <div class="field"><label for="e-bulk-max">Mehr Stück bis Preis (€)</label><input id="e-bulk-max" inputmode="decimal" value="${p.bulk_max_price ?? ""}"></div>
        <div class="field"><label for="e-bulk-qty">Stückzahl</label><input id="e-bulk-qty" inputmode="numeric" value="${p.bulk_quantity ?? 2}"></div>
      </div>
      <div class="toggle-field"><div>Überwachung aktiv</div>
        <label class="switch"><input type="checkbox" id="e-active" ${p.active ? "checked" : ""} aria-label="Überwachung aktiv"><span class="track"></span></label></div>
      <div class="btn-row">
        <button class="pill primary" type="button" data-save="${p.id}">Speichern</button>
        <button class="pill" type="button" data-restest="${p.id}">Reservierung testen</button>
        ${data.settings.obi_login_set ? `<button class="pill quiet" type="button" data-resreal="${p.id}">Echt reservieren</button>
        <button class="pill quiet" type="button" data-carttest="${p.id}">In Online-Warenkorb legen</button>` : ""}
        ${p.reserved_at ? `<button class="pill quiet" type="button" data-unreserve="${p.id}">Reserviert-Markierung löschen</button>` : ""}
        <button class="pill quiet" type="button" data-delete="${p.id}">Entfernen</button>
      </div>`);
  }

  async function shotsSheet(rid) {
    const r = (data.reservations || []).find((x) => x.id === rid);
    openSheet(`${RES[r?.result] || "Reservierung"}${r?.dry_run ? " (Testlauf)" : ""}`, `<p class="empty">Lädt …</p>`);
    try {
      const { files } = await api(`api/reservations/${rid}/shots`);
      $("#sheet-body").innerHTML = `<p class="sub shots-msg">${esc(r?.message || "")}</p>` + (files.length
        ? `<div class="shots">${files.map((f) => `<figure><img loading="lazy" src="api/reservations/${rid}/shots/${encodeURIComponent(f)}" alt="${esc(f)}"><figcaption>${esc(f.replace(/\.png$/, ""))}</figcaption></figure>`).join("")}</div>`
        : `<p class="empty">Keine Bildschirmfotos.</p>`);
    } catch (e) {
      $("#sheet-body").innerHTML = `<p class="error">${esc(e.message)}</p>`;
    }
  }

  // ------------------------------------------------------------------ Events
  document.addEventListener("click", async (ev) => {
    const t = ev.target.closest("button, [data-shots], [data-close]");
    if (!t) { if (ev.target === $("#sheet")) closeSheet(); return; }
    if (t.matches("[data-close]")) return closeSheet();
    if (t.id === "btn-add") return addSheet();
    if (t.id === "btn-refresh") {
      try { await api("api/check", { method: "POST" }); toast("Prüfung gestartet"); setTimeout(load, 4000); }
      catch (e) { toast(e.message); }
      return;
    }
    if (t.id === "btn-login-test") {
      t.disabled = true; t.textContent = "Anmeldung läuft …";
      try { const r = await api("api/login-test", { method: "POST" }); toast(`${RES[r.result] || r.result}: ${r.message || ""}`); load(); }
      catch (e) { toast(e.message); }
      finally { t.disabled = false; t.textContent = "Anmeldung testen"; }
      return;
    }
    if (t.id === "btn-test-push") {
      const r = await api("api/notify-test", { method: "POST" }).catch(() => ({ ok: false }));
      toast(r.ok ? "Test-Push gesendet" : "Push fehlgeschlagen – Notify-Dienst prüfen"); return;
    }
    if (t.dataset.open) { if (obiUrl(t.dataset.open)) window.open(t.dataset.open, "_blank", "noopener"); return; }
    if (t.dataset.details) return detailsSheet(Number(t.dataset.details));
    if (t.dataset.shots) return shotsSheet(Number(t.dataset.shots));
    if (t.id === "f-save") {
      if (busy) return; busy = true; t.disabled = true;
      try {
        await api("api/products", { method: "POST", body: {
          input: $("#f-input").value, search_query: $("#f-query").value,
          max_price: $("#f-max").value, discount_pct: $("#f-disc").value, auto_reserve: $("#f-auto").checked,
          bulk_max_price: $("#f-bulk-max").value, bulk_quantity: $("#f-bulk-qty").value,
        } });
        closeSheet(); toast("Hinzugefügt – wird geprüft"); load(); setTimeout(load, 5000);
      } catch (e) { const el = $("#add-err"); el.textContent = e.message; el.hidden = false; }
      finally { busy = false; t.disabled = false; }
      return;
    }
    if (t.dataset.save) {
      try {
        await api(`api/products/${t.dataset.save}`, { method: "PATCH", body: {
          search_query: $("#e-query").value, max_price: $("#e-max").value,
          discount_pct: $("#e-disc").value, active: $("#e-active").checked,
          bulk_max_price: $("#e-bulk-max").value, bulk_quantity: $("#e-bulk-qty").value,
        } });
        closeSheet(); toast("Gespeichert"); load();
      } catch (e) { const el = $("#ed-err"); el.textContent = e.message; el.hidden = false; }
      return;
    }
    if (t.dataset.unreserve) {
      try { await api(`api/products/${t.dataset.unreserve}`, { method: "PATCH", body: { reset_reserved: true } }); closeSheet(); load(); }
      catch (e) { toast(e.message); }
      return;
    }
    if (t.dataset.delete) {
      if (!confirm("Produkt wirklich entfernen?")) return;
      try { await api(`api/products/${t.dataset.delete}`, { method: "DELETE" }); closeSheet(); toast("Entfernt"); load(); }
      catch (e) { toast(e.message); }
      return;
    }
    if (t.dataset.carttest) {
      t.disabled = true; t.textContent = "Lege in den Warenkorb …";
      try {
        const r = await api(`api/products/${t.dataset.carttest}/cart-test`, { method: "POST" });
        toast(`${RES[r.result] || r.result}: ${r.message || ""}`);
        closeSheet(); load();
      } catch (e) { const el = $("#ed-err"); el.textContent = e.message; el.hidden = false; t.disabled = false; t.textContent = "In Online-Warenkorb legen"; }
      return;
    }
    if (t.dataset.resreal) {
      if (!confirm("Wirklich ECHT reservieren? Im nächsten Markt mit Bestand, mit deinem OBI-Konto. Stornieren musst du danach selbst (oder nicht abholen – verfällt nach 3 Werktagen).")) return;
      t.disabled = true; t.textContent = "Reserviert …";
      try {
        const r = await api(`api/products/${t.dataset.resreal}/reserve-test`, { method: "POST", body: { real: true } });
        toast(`${RES[r.result] || r.result}: ${r.message || ""}`);
        closeSheet(); load();
      } catch (e) { const el = $("#ed-err"); el.textContent = e.message; el.hidden = false; t.disabled = false; t.textContent = "Echt reservieren"; }
      return;
    }
    if (t.dataset.restest) {
      t.disabled = true; t.textContent = "Testlauf läuft …";
      try {
        const r = await api(`api/products/${t.dataset.restest}/reserve-test`, { method: "POST" });
        toast(`${RES[r.result] || r.result}: ${r.message || ""}`);
        closeSheet(); load();
      } catch (e) { const el = $("#ed-err"); el.textContent = e.message; el.hidden = false; t.disabled = false; t.textContent = "Reservierung testen"; }
      return;
    }
  });

  document.addEventListener("change", async (ev) => {
    const el = ev.target;
    if (el.dataset && el.dataset.autores) {
      try {
        await api(`api/products/${el.dataset.autores}`, { method: "PATCH", body: { auto_reserve: el.checked } });
        toast(el.checked ? "Auto-Reservierung an" : "Auto-Reservierung aus");
      } catch (e) { toast(e.message); }
      load();
    }
  });
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closeSheet(); });

  load();
  setInterval(() => { if ($("#sheet").hidden) load(); }, 10000);
})();
