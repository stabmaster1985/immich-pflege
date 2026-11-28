"use strict";
// Hochladen per FTP: je „📤 …“-Album (oder Album mit „#hochladen“ in der Beschreibung) ein Ordner auf dem
// eigenen Server – mit Galerie-Seite und Links zum Weiterschicken.

async function loadUploads() {
  $("#upl-list").replaceChildren(h("p", { class: "empty" }, "Schaue ins Album …"));
  S.upl.data = await api("api/upload");
  S.upl.loaded = true;
  renderUploads();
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
      h("button", { type: "button", class: "btn small", onclick: () => copyText(all, `${n(links.length, "Link", "Links")}`) }, "Alle Links kopieren"), share) : null,
    h("textarea", { readonly: true, rows: Math.min(8, links.length + (b.galerie ? 2 : 0)), onfocus: (e) => e.target.select() }, all));
}

function renderUploads() {
  const r = S.upl.data;
  const box = $("#upl-list");
  const waiting = r.events.reduce((a, e) => a + e.medien.length, 0);
  $("#upl-summary").textContent = `${n(r.events.length, "Event", "Events")} · ${n(waiting, "Medium wartet", "Medien warten")}`
    + (r.automatisch ? " · lädt automatisch hoch" : "");
  const parts = [];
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
      b.fehler.length ? h("div", { class: "banner warn" }, `${b.fehler.length} nicht hochgeladen: ` + b.fehler.map((f) => `${f.dateiname}: ${f.fehler}`).join(" · ")) : null,
      linkBox(b))));
  }
  const open = r.events.filter((e) => e.medien.length);
  if (open.length > 1) {
    parts.push(h("div", { class: "row-gap" }, h("button", { type: "button", class: "btn primary", disabled: !r.eingerichtet,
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
          + (ev.schon_oben ? ` · ${ev.schon_oben} schon hochgeladen` : "") + (marked ? " · markiertes Album, bleibt erhalten" : "")))),
      ev.medien.length ? strip : null,
      ev.medien.length > 30 ? h("p", { class: "muted small" }, `… und ${ev.medien.length - 30} weitere`) : null,
      h("div", { class: "row-gap" },
        ev.medien.length ? h("button", { type: "button", class: "btn small primary", disabled: !r.eingerichtet,
          onclick: (e) => uploadNow(ev, e.currentTarget) }, `Hochladen (${ev.medien.length})`) : null,
        ev.galerie ? h("a", { href: ev.galerie, target: "_blank", rel: "noopener", class: "small" }, "Galerie ↗") : null,
        ev.galerie ? h("button", { type: "button", class: "btn small", onclick: () => copyText(ev.galerie, "Galerie-Link") }, "Galerie-Link kopieren") : null)));
  }
  if (!r.events.length) parts.push(h("p", { class: "empty" }, `Noch keine Alben zum Hochladen gefunden.`));
  if (r.durchgaenge.length) {
    parts.push(h("h2", { class: "stage-head" }, "Bisher hochgeladen"),
      ...r.durchgaenge.map((b) => h("details", { class: "card upl-batch" + (b.geloescht ? " gone" : "") },
        h("summary", {}, `${b.event || b.titel} · ${fmtDateTime(b.zeit)} · ${n(b.dateien.length, "Datei", "Dateien")}` + (b.geloescht ? " · vom Server gelöscht" : "")),
        b.geloescht ? null : linkBox(b),
        b.geloescht ? null : h("div", { class: "row-gap" }, h("button", { type: "button", class: "btn small danger", onclick: (e) => deleteUpload(b, e.currentTarget) }, "Diese Dateien vom Server löschen")))));
  }
  box.replaceChildren(...parts.filter(Boolean));
}

async function uploadNow(ev, btn) {
  const r = S.upl.data;
  const events = ev ? [ev] : r.events.filter((e) => e.medien.length);
  const count = events.reduce((a, e) => a + e.medien.length, 0);
  const ok = await confirmDialog({ title: ev ? `„${ev.event}“ hochladen?` : "Alle Events hochladen?", okLabel: "Hochladen",
    body: [h("p", {}, `${n(count, "Medium wird", "Medien werden")} auf deinen FTP-Server geladen (Fotos ${r.format === "jpg" ? "als JPG" : "im Original"}, Videos im Original)`
      + (ev ? ` – in den Ordner „${ev.ordner}“.` : ` – je Event in einen eigenen Ordner.`)),
    h("p", { class: "muted" }, "Wer einen Link hat, kann die Bilder sehen. Löschen geht später hier unter „Bisher hochgeladen“.")] });
  if (!ok) return;
  busy(btn, true);
  btn.textContent = "Lädt hoch …";
  try {
    const res = await api("api/upload", { method: "POST", body: ev ? { ordner: [ev.ordner] } : {} });
    S.upl.last = res.durchgaenge;
    toast(`${n(res.durchgaenge.reduce((a, b) => a + b.dateien.length, 0), "Datei", "Dateien")} hochgeladen`);
    await loadUploads();
    window.scrollTo(0, 0);
  } catch (e) { toast(e.message, true); busy(btn, false); }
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
