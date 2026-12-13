"use strict";
// Hochladen per FTP: je „📤 …“-Album (oder Album mit „#hochladen“ in der Beschreibung) ein Ordner auf dem
// eigenen Server – mit Galerie-Seite und Links zum Weiterschicken.

async function loadUploads() {
  $("#upl-list").replaceChildren(h("p", { class: "empty" }, "Schaue ins Album …"));
  S.upl.data = await api("api/upload");
  S.upl.loaded = true;
  S.upl.prog = S.upl.data.fortschritt;
  renderUploads();
  if (S.upl.prog && S.upl.prog.laeuft) pollUpload();
  loadUploadCounts(!!S.upl.freshCounts);  // ↻ oben: Zugriffe frisch vom Server
  S.upl.freshCounts = false;
}

// ---- Zugriffe (zaehler.php auf dem Webserver, per FTP ausgelesen)
async function loadUploadCounts(fresh = false, btn = null) {
  if (!S.upl.data || !S.upl.data.durchgaenge.some((b) => !b.geloescht)) return;
  if (btn) busy(btn, true);
  try {
    const c = await api("api/upload/zugriffe" + (fresh ? "?frisch=1" : ""));
    S.upl.counts = c.aktiv ? c.ordner : null;
    S.upl.countsAt = c.stand || null;
    renderUploads();
    if (btn) toast("Zugriffe aktualisiert");
  } catch (e) {
    if (btn) toast(e.message, true);  // automatisch: Zahlen sind nett, aber kein Muss
    if (btn) busy(btn, false);
  }
}

function uplCountsFor(ordner) {
  const c = S.upl.counts;
  if (!c) return null;
  if (c[ordner]) return c[ordner];
  const key = Object.keys(c).find((k) => k.replace(/\/+$/, "").endsWith("/" + ordner));
  return key ? c[key] : null;
}

function uplCountsLine(z) {
  if (!z) return "";
  return ` · 👁 ${n(z.besucher, "Besucher", "Besucher")}, ${n(z.seitenaufrufe, "Aufruf", "Aufrufe")}`;
}

function uplCountsTable(b, z) {
  if (!z || !Object.keys(z.dateien || {}).length) {
    return z ? h("p", { class: "muted small" }, "Noch keine Bilder angesehen, Videos abgespielt oder Dateien geladen.") : null;
  }
  const cell = (v) => h("td", {}, v ? String(v) : "–");
  const rows = b.dateien.map((f) => ({ f, c: z.dateien[f.name] || {} }))
    .sort((a, x) => ((x.c.ansehen || 0) + (x.c.abspielen || 0) + (x.c.laden || 0)) - ((a.c.ansehen || 0) + (a.c.abspielen || 0) + (a.c.laden || 0)));
  return h("table", { class: "tbl upl-counts" },
    h("thead", {}, h("tr", {}, h("th", {}, "Datei"), h("th", { title: "im Bildbetrachter angesehen" }, "👁"),
      h("th", { title: "Video abgespielt" }, "▶"), h("th", { title: "heruntergeladen" }, "⬇"), h("th", {}, "zuletzt"))),
    h("tbody", {}, rows.map(({ f, c }) => h("tr", {},
      h("td", { title: f.name }, (f.bild ? "" : "🎬 ") + f.name), cell(c.ansehen), cell(f.bild ? 0 : c.abspielen), cell(c.laden),
      h("td", { class: "muted" }, c.zuletzt ? fmtDateTime(c.zuletzt) : "")))));
}

// ---- Fortschritt: das Hochladen läuft auf dem Server weiter, auch wenn die Seite zu ist
let uplTimer = null;

function fmtEta(sec) {
  if (sec == null) return "";
  if (sec < 60) return `${Math.max(1, Math.round(sec / 5) * 5)} s`;
  if (sec < 3600) return `${Math.round(sec / 60)} Min`;
  return `${Math.floor(sec / 3600)} Std ${Math.round((sec % 3600) / 60)} Min`;
}

function progressCard(p) {
  const pct = p.medien_gesamt ? Math.round((p.fertig / p.medien_gesamt) * 100) : 0;
  const file = p.datei ? `${p.datei}` + (p.schritt === "hochladen" && p.groesse ? ` – ${fmtSize(p.gesendet)} von ${fmtSize(p.groesse)}` : ` – ${p.schritt || ""}`) : "";
  return h("article", { class: "card upl-progress", id: "upl-progress" },
    h("h2", {}, p.abbrechen ? "Wird abgebrochen …" : "Lädt hoch …"),
    h("p", {}, `${p.fertig} von ${n(p.medien_gesamt, "Medium", "Medien")}`
      + (p.events_gesamt > 1 ? ` · Event ${p.event_nr} von ${p.events_gesamt}` : "") + (p.event ? ` · „${p.event}“` : "")
      + (p.fehlgeschlagen ? ` · ${p.fehlgeschlagen} fehlgeschlagen` : "")),
    h("progress", { max: 100, value: pct }),
    h("p", { class: "small upl-eta" }, p.rest_s != null ? `Noch ca. ${fmtEta(p.rest_s)}` : "Restzeit wird berechnet …",
      p.tempo ? ` · ${fmtSize(p.tempo)}/s` : "", p.uebertragen ? ` · ${fmtSize(p.uebertragen)} übertragen` : "",
      p.dauer_s ? ` · läuft seit ${fmtEta(p.dauer_s)}` : ""),
    h("p", { class: "muted small" }, file || "\u00a0"),
    p.galerie ? h("div", { class: "row-gap" }, h("span", { class: "small" }, "Galerie ist schon da und wächst mit:"),
      h("a", { href: p.galerie, target: "_blank", rel: "noopener", class: "small" }, "öffnen ↗"),
      h("button", { type: "button", class: "btn small", onclick: () => copyText(p.galerie, "Galerie-Link") }, "Link kopieren")) : null,
    h("p", { class: "muted small" }, (p.quelle === "automatisch" ? "Automatischer Durchgang. " : "")
      + "Läuft auf dem Server – du kannst die Seite schließen, die Links stehen danach unter „Bisher hochgeladen“."),
    p.abbrechen ? null : h("div", { class: "row-gap" }, h("button", { type: "button", class: "btn small", onclick: (e) => cancelUpload(e.currentTarget) }, "Abbrechen")));
}

function uploadPill(p) {
  let pill = $("#upl-pill");
  if (!p || !p.laeuft) { if (pill) pill.remove(); return; }
  if (!pill) {
    pill = h("button", { type: "button", id: "upl-pill", class: "btn small upl-pill", title: "Zum Hochladen", onclick: () => go("hochladen") });
    $("#status").after(pill);
  }
  pill.textContent = `📤 ${p.fertig}/${p.medien_gesamt}`;
}

async function pollUpload() {
  clearTimeout(uplTimer);
  let p;
  try { p = await api("api/upload/status"); } catch (_) { uplTimer = setTimeout(pollUpload, 5000); return; }
  const was = S.upl.prog && S.upl.prog.laeuft;
  S.upl.prog = p;
  uploadPill(p);
  const card = $("#upl-progress");
  if (p.laeuft) {
    if (card) card.replaceWith(progressCard(p));
    else if (S.upl.loaded && S.upl.data) renderUploads();
    uplTimer = setTimeout(pollUpload, 1500);
    return;
  }
  if (!was) return;
  const files = (p.durchgaenge || []).reduce((a, b) => a + b.dateien.length, 0);
  if (p.fehler) toast(`Hochladen fehlgeschlagen: ${p.fehler}`, true);
  else toast((p.abgebrochen ? "Abgebrochen – " : "") + `${n(files, "Datei", "Dateien")} hochgeladen`);
  S.upl.last = p.durchgaenge || [];
  if (S.upl.loaded) await loadUploads();
}

async function cancelUpload(btn) {
  busy(btn, true);
  try { S.upl.prog = await api("api/upload/abbrechen", { method: "POST" }); } catch (e) { toast(e.message, true); }
  pollUpload();
}

// Kopieren geht im Browser nur über HTTPS direkt – im Heimnetz (HTTP) über ein unsichtbares Textfeld
async function copyText(text, label) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (_) {
    const ta = h("textarea", { style: "position:fixed;opacity:0" }, text);
    document.body.append(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }
  toast(`${label} kopiert`);
}

// Ablauf und Passwort je Galerie (gilt für den ganzen Ordner)
function uplProtectText(sch) {
  if (!sch) return "";
  return (sch.passwort ? " · 🔒 mit Passwort" : "") + (sch.ablauf ? ` · ⏳ bis ${new Date(sch.ablauf + "T12:00").toLocaleDateString("de-DE")}` : "");
}

async function protectGallery(b, btn) {
  const sch = b.schutz || {};
  const when = h("select", {},
    h("option", { value: "keep" }, sch.ablauf ? `bleibt: bis ${new Date(sch.ablauf + "T12:00").toLocaleDateString("de-DE")}` : "bleibt: läuft nicht ab"),
    h("option", { value: "0" }, "läuft nicht ab"),
    ...[7, 14, 30, 90, 365].map((d) => h("option", { value: String(d) }, `in ${d} Tagen löschen`)),
    h("option", { value: "datum" }, "an einem Datum löschen …"));
  const date = h("input", { type: "date", hidden: true, min: new Date().toISOString().slice(0, 10) });
  when.onchange = () => { date.hidden = when.value !== "datum"; };
  const pw = h("input", { type: "password", autocomplete: "new-password", placeholder: sch.passwort ? "leer = bleibt" : "leer = ohne Passwort" });
  const drop = h("input", { type: "checkbox" });
  const ok = await confirmDialog({
    title: `🔒 Schutz & Ablauf: ${b.event || b.titel}`,
    body: [
      h("label", { class: "f" }, "Ablauf", when, date),
      h("p", { class: "muted small" }, "Am Ablauftag löscht das Tool die Galerie samt Dateien vom Server (stündliche Prüfung). Besucher sehen das Datum auf der Seite."),
      h("label", { class: "f" }, sch.passwort ? "Neues Passwort" : "Passwort", pw),
      sch.passwort ? h("label", { class: "toggle" }, drop, " Passwort entfernen (Galerie wieder für alle mit dem Link)") : null,
      h("p", { class: "muted small" }, "Mit Passwort fragt die Galerie danach (braucht PHP auf dem Webserver) und merkt sich die Freigabe 30 Tage. Bei Apache sind dann auch die Dateien selbst gesperrt; der Galerie-Link bleibt gleich. Gilt für den ganzen Ordner."),
    ].filter(Boolean),
    okLabel: "Übernehmen",
  });
  if (!ok) return;
  const body = {};
  if (when.value === "datum") {
    if (!date.value) { toast("Bitte ein Datum wählen", true); return; }
    body.ablauf = date.value;
  } else if (when.value !== "keep") body.ablauf_tage = Number(when.value);
  if (drop.checked) body.passwort_entfernen = true;
  else if (pw.value.trim()) body.passwort = pw.value.trim();
  if (!Object.keys(body).length) return;
  busy(btn, true);
  try {
    await api(`api/upload/${b.id}/schutz`, { method: "POST", body });
    toast("Galerie neu geschrieben");
    await loadUploads();
  } catch (e) { toast(e.message, true); busy(btn, false); }
}

// QR-Code zum Galerie-Link: zum Abscannen vom Bildschirm oder als Bild zum Ausdrucken/Weiterschicken
function showQr(url, title) {
  const src = "api/qr?text=" + encodeURIComponent(url);
  confirmDialog({
    title: "QR-Code: " + title,
    body: [h("img", { src, alt: "QR-Code zu " + url, class: "qr-img" }),
      h("p", { class: "muted small qr-url" }, url),
      h("a", { href: src + "&format=png", download: `QR ${title}.png`, class: "btn small" }, "Als Bild speichern")],
    okLabel: "Schließen",
    cancel: false,
  });
}

function linkBox(b) {
  const links = b.dateien.map((f) => f.url).filter(Boolean);
  const all = (b.galerie ? `Galerie: ${b.galerie}\n\n` : "") + links.join("\n");
  const share = navigator.share && b.galerie
    ? h("button", { type: "button", class: "btn small", onclick: () => navigator.share({ title: b.titel, url: b.galerie }).catch(() => {}) }, "Teilen …") : null;
  if (!links.length) {
    return h("p", { class: "muted small" }, `Ohne „Web-Adresse dieses Ordners“ (⚙ Einstellungen) gibt es keine Links. Auf dem Server: ${b.ordner}`);
  }
  return h("div", { class: "upl-links" },
    b.galerie ? h("div", { class: "row-gap" }, h("a", { href: b.galerie, target: "_blank", rel: "noopener" }, "Galerie öffnen ↗"),
      h("button", { type: "button", class: "btn small primary", onclick: () => copyText(b.galerie, "Galerie-Link") }, "Galerie-Link kopieren"),
      h("button", { type: "button", class: "btn small", onclick: () => copyText(all, `${n(links.length, "Link", "Links")}`) }, "Alle Links kopieren"),
      h("button", { type: "button", class: "btn small", onclick: () => showQr(b.galerie, b.event || b.titel) }, "QR-Code"), share) : null,
    h("textarea", { readonly: true, rows: Math.min(8, links.length + (b.galerie ? 2 : 0)), onfocus: (e) => e.target.select() }, all));
}

function renderUploads() {
  const r = S.upl.data;
  const box = $("#upl-list");
  const waiting = r.events.reduce((a, e) => a + e.medien.length, 0);
  $("#upl-summary").textContent = `${n(r.events.length, "Event", "Events")} · ${n(waiting, "Medium wartet", "Medien warten")}`
    + (r.automatisch ? " · lädt automatisch hoch" : "");
  const parts = [];
  const running = !!(S.upl.prog && S.upl.prog.laeuft);
  if (running) parts.push(progressCard(S.upl.prog));
  else if (S.upl.prog && S.upl.prog.fehler && !S.upl.last) {
    parts.push(h("div", { class: "banner warn" }, `Letzter Durchgang (${fmtDateTime(S.upl.prog.start)}) fehlgeschlagen: ${S.upl.prog.fehler}`));
  }
  if (!r.eingerichtet) {
    parts.push(h("div", { class: "banner warn" }, "Noch kein FTP-Server eingetragen. ",
      h("button", { type: "button", class: "btn small", onclick: () => go("set") }, "Zu den Einstellungen")));
  }
  parts.push(h("details", { class: "upl-howto", open: !r.events.length },
    h("summary", {}, "So wählst du in Immich aus"),
    h("ul", { class: "small" },
      h("li", {}, h("b", {}, `Album „${r.praefix} Name“`), ` anlegen, z. B. „${r.praefix} Geburtstag Oma“, und Fotos/Videos hineinlegen. Nach dem Hochladen kommen sie wieder heraus.`),
      h("li", {}, h("b", {}, `Oder ein bestehendes Album markieren:`), ` in Immich in die Album-Beschreibung „${r.markierung}“ schreiben. Das Album bleibt, wie es ist; neu hinzugefügte Fotos werden beim nächsten Mal nachgeladen.`),
      h("li", {}, "Jedes Album bekommt einen eigenen Ordner auf dem Server mit Galerie-Seite und Links. Videos gehen immer im Original."))));
  if (S.upl.last && S.upl.last.length) {
    parts.push(...S.upl.last.map((b) => h("article", { class: "card upl-done" },
      h("h2", {}, `✓ ${b.event}: ${n(b.dateien.length, "Datei", "Dateien")} hochgeladen`),
      b.abgebrochen ? h("div", { class: "banner warn" }, `Abgebrochen: ${b.abgebrochen}. Was oben ist, ist gespeichert – der Rest wartet im Album und geht beim nächsten Mal mit.`) : null,
      b.fehler.length ? h("div", { class: "banner warn" }, `${b.fehler.length} nicht hochgeladen: ` + b.fehler.map((f) => `${f.dateiname}: ${f.fehler}`).join(" · ")) : null,
      linkBox(b))));
  }
  const open = r.events.filter((e) => e.medien.length);
  if (open.length > 1) {
    parts.push(h("div", { class: "row-gap" }, h("button", { type: "button", class: "btn primary", disabled: !r.eingerichtet || running,
      onclick: (e) => uploadNow(null, e.currentTarget) }, `Alle hochladen (${n(open.length, "Event", "Events")}, ${waiting})`)));
  }
  for (const ev of r.events) {
    const strip = h("div", { class: "strip" }, ev.medien.slice(0, 30).map((m) => thumb(m)));
    strip._list = ev.medien;
    const videos = ev.medien.filter((m) => m.typ === "video").length;
    const marked = ev.alben.every((a) => !a.nur_hochladen);
    parts.push(h("article", { class: "card" },
      h("div", { class: "card-head" }, h("div", {}, h("h2", {}, `📤 ${ev.event}`),
        h("span", { class: "muted" }, `Ordner „${ev.ordner}“ · ` + (ev.medien.length ? `${n(ev.medien.length, "Medium wartet", "Medien warten")}` + (videos ? ` (${videos} Videos)` : "") : "alles oben")
          + (ev.schon_oben ? ` · ${ev.schon_oben} schon hochgeladen` : "") + (marked ? " · markiertes Album, bleibt erhalten" : "")
          + (ev.galerie ? uplProtectText(ev.schutz) + uplCountsLine(uplCountsFor(ev.ordner)) : "")))),
      ev.medien.length ? strip : null,
      ev.medien.length > 30 ? h("p", { class: "muted small" }, `… und ${ev.medien.length - 30} weitere`) : null,
      h("div", { class: "row-gap" },
        ev.medien.length ? h("button", { type: "button", class: "btn small primary", disabled: !r.eingerichtet || running,
          onclick: (e) => uploadNow(ev, e.currentTarget) }, `Hochladen (${ev.medien.length})`) : null,
        ev.galerie ? h("a", { href: ev.galerie, target: "_blank", rel: "noopener", class: "small" }, "Galerie ↗") : null,
        ev.galerie ? h("button", { type: "button", class: "btn small", onclick: () => copyText(ev.galerie, "Galerie-Link") }, "Galerie-Link kopieren") : null,
        ev.galerie ? h("button", { type: "button", class: "btn small", onclick: () => showQr(ev.galerie, ev.event) }, "QR-Code") : null)));
  }
  if (!r.events.length) parts.push(h("p", { class: "empty" }, `Noch keine Alben zum Hochladen gefunden.`));
  if (r.durchgaenge.length) {
    parts.push(h("h2", { class: "stage-head" }, "Bisher hochgeladen"),
      S.upl.counts ? h("div", { class: "row-gap" },
        h("span", { class: "muted small" }, S.upl.countsAt ? `Zugriffe, Stand ${fmtDateTime(S.upl.countsAt)}` : "Zugriffe"),
        h("button", { type: "button", class: "btn small", onclick: (e) => loadUploadCounts(true, e.currentTarget) }, "↻ Zugriffe jetzt holen")) : null,
      ...r.durchgaenge.map((b) => h("details", { class: "card upl-batch" + (b.geloescht ? " gone" : "") },
        h("summary", {}, `${b.event || b.titel} · ${fmtDateTime(b.zeit)} · ${n(b.dateien.length, "Datei", "Dateien")}` + (b.geloescht ? " · vom Server gelöscht" : "") + (b.unvollstaendig ? " · läuft bzw. unterbrochen" : b.abgebrochen ? " · abgebrochen" : "")
          + (b.geloescht ? "" : uplProtectText(b.schutz) + uplCountsLine(uplCountsFor(b.ordner)))),
        b.geloescht ? null : linkBox(b),
        b.geloescht ? null : uplCountsTable(b, uplCountsFor(b.ordner)),
        b.geloescht ? null : h("div", { class: "row-gap" },
          h("button", { type: "button", class: "btn small", title: "Galerie neu schreiben, fehlende Vorschaubilder und Videolängen nachtragen",
            onclick: (e) => refreshGallery(b, e.currentTarget) }, "Galerie auffrischen"),
          h("button", { type: "button", class: "btn small", title: "Ablaufdatum und Passwort dieser Galerie",
            onclick: (e) => protectGallery(b, e.currentTarget) }, "🔒 Schutz & Ablauf"),
          h("button", { type: "button", class: "btn small danger", onclick: (e) => deleteUpload(b, e.currentTarget) }, "Diese Dateien vom Server löschen")))));
  }
  box.replaceChildren(...parts.filter(Boolean));
}

async function uploadNow(ev, btn) {
  const r = S.upl.data;
  const events = ev ? [ev] : r.events.filter((e) => e.medien.length);
  const count = events.reduce((a, e) => a + e.medien.length, 0);
  const all = events.flatMap((e) => e.medien);
  const vidBytes = all.filter((m) => m.typ === "video").reduce((a, m) => a + (m.groesse || 0), 0);
  const picBytes = all.filter((m) => m.typ !== "video").reduce((a, m) => a + (m.groesse || 0), 0);
  // Fotos als JPG: Immichs große Vorschau – meist deutlich kleiner als das Original (grob ein Drittel)
  const estimate = vidBytes + (r.format === "jpg" ? picBytes / 3 : picBytes);
  const ok = await confirmDialog({ title: ev ? `„${ev.event}“ hochladen?` : "Alle Events hochladen?", okLabel: "Hochladen",
    body: [h("p", {}, `${n(count, "Medium wird", "Medien werden")} auf deinen FTP-Server geladen (Fotos ${r.format === "jpg" ? "als JPG" : "im Original"}, Videos im Original)`
      + (ev ? ` – in den Ordner „${ev.ordner}“.` : ` – je Event in einen eigenen Ordner.`)),
    estimate ? h("p", {}, `Ungefähr ${fmtSize(estimate)}` + (vidBytes ? `, davon Videos ${fmtSize(vidBytes)}` : "")
      + ". Wie lange es dauert, hängt vom Upload deines Internetanschlusses ab – die Restzeit siehst du beim Hochladen.") : null,
    h("p", { class: "muted" }, "Wer einen Link hat, kann die Bilder sehen. Löschen geht später hier unter „Bisher hochgeladen“.")] });
  if (!ok) return;
  busy(btn, true);
  try {
    const res = await api("api/upload", { method: "POST", body: ev ? { ordner: [ev.ordner] } : {} });
    S.upl.prog = res.fortschritt;
    S.upl.last = null;
    renderUploads();
    window.scrollTo(0, 0);
    pollUpload();
  } catch (e) { toast(e.message, true); busy(btn, false); }
}

async function refreshGallery(b, btn) {
  busy(btn, true);
  try {
    const r = await api(`api/upload/${b.id}/galerie`, { method: "POST" });
    toast(`Galerie neu geschrieben (${n(r.dateien, "Datei", "Dateien")}` + (r.vorschauen_nachgeladen ? `, ${r.vorschauen_nachgeladen} Vorschaubilder nachgeladen)` : ")"));
  } catch (e) { toast(e.message, true); }
  busy(btn, false);
}

async function deleteUpload(b, btn) {
  const ok = await confirmDialog({ title: "Vom Server löschen?", danger: true, okLabel: "Löschen",
    body: h("p", {}, `${n(b.dateien.length, "Datei", "Dateien")} und die Galerie werden vom FTP-Server gelöscht – die Links funktionieren danach nicht mehr. In Immich bleibt alles.`) });
  if (!ok) return;
  busy(btn, true);
  try {
    await api("api/upload/" + b.id, { method: "DELETE" });
    toast("Vom Server gelöscht");
    if (S.upl.last) S.upl.last = S.upl.last.filter((x) => x.id !== b.id);
    await loadUploads();
  } catch (e) { toast(e.message, true); busy(btn, false); }
}

// Beim Öffnen der Seite nachsehen, ob gerade (z. B. automatisch) hochgeladen wird
setTimeout(() => pollUpload(), 1500);
