"""Hochladen per FTP: Medien aus den „📤 …“-Alben (je Album ein Event-Ordner) auf den eigenen Server, mit Links.

Mixin der Klasse :class:`immich_pflege.service.Pflege` – nutzt deren Zustand (self.library(), self.clients …)."""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable

from .client import ImmichError
from .models import parse_duration
from .ftpupload import (FtpTarget, UploadError, UploadStore, delete_batch, download, folder_name, make_password,
                        read_counts, refresh_folder, repair_folder, test_target, upload_batch)
from .svc_base import ActionError, NotConfigured

log = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")

UPLOAD_MARKER = "#hochladen"  # in der Album-Beschreibung: dieses Album hochladen (Inhalt bleibt im Album)
_upload_lock = threading.Lock()  # nie zwei Durchgänge gleichzeitig (Knopf + automatisch)
# Stand des laufenden (oder letzten) Durchgangs – modulweit, weil der Dienst bei neuen Einstellungen neu entsteht
_progress: dict[str, Any] = {"laeuft": False}
_stores: dict[Any, UploadStore] = {}
_stores_lock = threading.Lock()
_counts_cache: dict[str, Any] = {}
_options_lock = threading.Lock()


def _key(folder: str) -> str:
    return "/" + (folder or "").strip("/")


def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", name or "").strip().lower()


class UploadMixin:
    # ----------------------------------------------------------- Hochladen
    def upload_store(self) -> UploadStore:
        # eine Instanz je Datei: der laufende Durchgang speichert nach jeder Datei, Löschen gleichzeitig darf
        # dabei nicht verloren gehen
        path = self.settings.data_dir / "hochgeladen.json"
        with _stores_lock:
            if path not in _stores:
                _stores[path] = UploadStore(path)
            return _stores[path]

    def ftp_target(self, overrides: dict[str, Any] | None = None) -> FtpTarget:
        s, o = self.settings, overrides or {}
        host = o.get("ftp_host") or s.ftp_host
        if not host:
            raise ActionError("Noch kein FTP-Server eingetragen (⚙ Einstellungen → Hochladen per FTP)")
        return FtpTarget(host=host, port=int(o.get("ftp_port") or s.ftp_port), user=o.get("ftp_user", s.ftp_user),
                         password=o.get("ftp_password") or s.ftp_password, tls=bool(o.get("ftp_tls", s.ftp_tls)),
                         directory=o.get("ftp_dir") or s.ftp_dir, public_url=o.get("ftp_public_url", s.ftp_public_url),
                         counter_salt=self._counter_salt() if s.upload_counter else "",
                         folder_options=self.gallery_options())

    # ------------------------------------------------- Ablauf und Passwort je Galerie
    def gallery_options(self) -> dict[str, dict[str, Any]]:
        """Je Galerie-Ordner Ablaufdatum und Passwort-Prüfwert (DATA_DIR/galerie-optionen.json). Galerien ohne
        Eintrag bleiben, wie sie sind."""
        try:
            data = json.loads((self.settings.data_dir / "galerie-optionen.json").read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_gallery_options(self, opts: dict[str, dict[str, Any]]) -> None:
        path = self.settings.data_dir / "galerie-optionen.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(opts, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)

    def _today(self) -> date:
        return self._local_now().date()

    def _local_now(self) -> datetime:
        from zoneinfo import ZoneInfo
        try:
            return datetime.now(ZoneInfo(self.settings.timezone))
        except (KeyError, ValueError):
            return datetime.now().astimezone()

    def _new_gallery_options(self, target: FtpTarget, folder: str) -> None:
        """Erster Durchgang in einen Ordner: Ablauf und Passwort aus den Einstellungen (falls gesetzt)."""
        s = self.settings
        if not (s.upload_expiry_days or s.upload_gallery_password):
            return
        with _options_lock:
            opts = self.gallery_options()
            if _key(folder) in opts:
                return
            o: dict[str, Any] = {"seit": _now()}
            if s.upload_expiry_days:
                o["ablauf"] = (self._today() + timedelta(days=s.upload_expiry_days)).isoformat()
            if s.upload_gallery_password:
                o["passwort"] = make_password(s.upload_gallery_password)
            opts[_key(folder)] = o
            self._save_gallery_options(opts)
        target.folder_options[_key(folder)] = o

    def _protection(self, folder: str, opts: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
        o = (opts if opts is not None else self.gallery_options()).get(_key(folder)) or {}
        return {"ablauf": o.get("ablauf"), "passwort": bool(o.get("passwort"))}

    def set_gallery_protection(self, batch_id: str, ablauf: str | None = None, ablauf_tage: int | None = None,
                               passwort: str | None = None, passwort_entfernen: bool = False) -> dict[str, Any]:
        """Ablauf bzw. Passwort einer Galerie ändern und die Galerie neu schreiben. ``ablauf_tage=0`` bzw.
        ``ablauf=""``: läuft nicht ab. ``passwort=None``: Passwort bleibt, wie es ist."""
        batch = self.upload_store().get(batch_id)
        if batch is None or batch.get("geloescht"):
            raise ActionError("Durchgang nicht gefunden oder schon gelöscht")
        with _options_lock:
            opts = self.gallery_options()
            o = dict(opts.get(_key(batch["ordner"])) or {"seit": _now()})
            if ablauf_tage is not None:
                if not 0 <= ablauf_tage <= 3650:
                    raise ActionError("Ablauf: 0 (nie) bis 3650 Tage")
                o["ablauf"] = (self._today() + timedelta(days=ablauf_tage)).isoformat() if ablauf_tage else None
            elif ablauf is not None:
                if ablauf and not re.match(r"^\d{4}-\d{2}-\d{2}$", ablauf):
                    raise ActionError("Ablauf bitte als Datum JJJJ-MM-TT")
                if ablauf and ablauf < self._today().isoformat():
                    raise ActionError("Das Ablaufdatum liegt in der Vergangenheit")
                o["ablauf"] = ablauf or None
            if passwort_entfernen:
                o.pop("passwort", None)
            elif passwort is not None:
                if len(passwort.strip()) < 4:
                    raise ActionError("Das Passwort braucht mindestens 4 Zeichen")
                o["passwort"] = make_password(passwort.strip())
            if not o.get("ablauf"):
                o.pop("ablauf", None)
            opts[_key(batch["ordner"])] = o  # bleibt auch leer stehen: beim Schreiben werden Reste entfernt
            self._save_gallery_options(opts)
        out = self.refresh_gallery(batch_id)
        return {**out, "schutz": self._protection(batch["ordner"])}

    def expire_galleries(self) -> list[str]:
        """Abgelaufene Galerien samt Dateien vom Server löschen (stündlich). Gibt die Namen zurück."""
        today = self._today().isoformat()
        due = [f for f, o in self.gallery_options().items() if o.get("ablauf") and o["ablauf"] < today]
        if not due or not self.settings.ftp_host:
            return []
        if not _upload_lock.acquire(blocking=False):
            return []  # wird gerade hochgeladen – beim nächsten Mal
        gone = []
        try:
            store = self.upload_store()
            target = self.ftp_target()
            for folder in due:
                batches = [b for b in store.batches if _key(b["ordner"]) == folder and not b.get("geloescht")]
                name = next((b.get("event") or b.get("titel") for b in batches), folder.rsplit("/", 1)[-1])
                n = 0
                try:
                    for i, b in enumerate(batches):
                        rest = [f for x in batches[i + 1:] for f in x["dateien"]]
                        n += delete_batch(target, b, rest)
                        store.mark_deleted(b["id"])
                except UploadError as exc:
                    log.warning("Abgelaufene Galerie %s nicht gelöscht: %s", folder, exc)
                    continue
                with _options_lock:
                    opts = self.gallery_options()
                    opts.pop(folder, None)
                    self._save_gallery_options(opts)
                if batches:
                    self._record("upload", f"⏳ Galerie „{name}“ abgelaufen: {n} Dateien vom Server gelöscht", n,
                                 {"rueck": [], "ordner": folder}, "automatisch")
                log.info("Galerie %s abgelaufen: %d Dateien gelöscht", folder, n)
                gone.append(name)
        finally:
            _upload_lock.release()
        return gone

    def _counter_salt(self) -> str:
        """Zufallswert dieser Installation – macht die Besucher-Kürzel im Zähler unumkehrbar."""
        path = self.settings.data_dir / "zaehler-salz.txt"
        try:
            salt = path.read_text(encoding="utf-8").strip()
        except OSError:
            salt = ""
        if not salt:
            salt = secrets.token_hex(16)
            try:
                path.write_text(salt, encoding="utf-8")
            except OSError as exc:
                log.warning("Zähler-Salz nicht gespeichert: %s", exc)
        return salt

    def upload_counts(self, fresh: bool = False) -> dict[str, Any]:
        """Zugriffe auf die Galerien: je Ordner Besucher, Seitenaufrufe und je Datei angesehen/abgespielt/geladen."""
        if not self.settings.upload_counter:
            return {"aktiv": False, "ordner": {}}
        now = time.monotonic()
        key = str(self.settings.data_dir)
        if not fresh and _counts_cache.get("key") == key and now - _counts_cache.get("t", 0) < 60:
            return _counts_cache["daten"]
        folders = list(dict.fromkeys(b["ordner"] for b in self.upload_store().batches if not b.get("geloescht") and b.get("dateien")))
        try:
            counts = read_counts(self.ftp_target(), folders) if folders else {}
        except UploadError as exc:
            raise ActionError(str(exc)) from exc
        data = {"aktiv": True, "ordner": counts, "stand": _now()}
        _counts_cache.update(key=key, t=now, daten=data)
        return data

    def _event_of(self, album: dict[str, Any]) -> tuple[str, bool] | None:
        """(Event-Name, reines Hochlade-Album?) – oder None, wenn das Album nicht hochgeladen werden soll.
        Reines Hochlade-Album: Name beginnt mit dem Präfix („📤 Geburtstag Oma“ → „Geburtstag Oma“).
        Markiertes Album: „#hochladen“ in der Beschreibung – Name bleibt, Inhalt bleibt im Album."""
        name = (album.get("albumName") or "").strip()
        if _norm(name).startswith(_norm(self.settings.upload_album)):
            return name[len(self.settings.upload_album.strip()):].strip(" -–:_") or "Hochladen", True
        if UPLOAD_MARKER in (album.get("description") or "").lower():
            return name or "Hochladen", False
        return None

    def _upload_events(self) -> list[dict[str, Any]]:
        """Je Event (Ordner) die Alben beider Benutzer und die Medien darin (egal wem sie gehören)."""
        lib = self.cached_library()
        events: dict[str, dict[str, Any]] = {}
        seen_albums: set[str] = set()
        uploaded = self._uploaded_by_folder()
        for user, client in self.clients.items():
            for al in client.albums():
                found = self._event_of(al)
                if found is None or al["id"] in seen_albums:
                    continue
                event, upload_only = found
                seen_albums.add(al["id"])
                sub = folder_name(event)
                ev = events.setdefault(sub, {"event": event, "ordner": sub, "alben": [], "medien": {}, "schon_oben": 0})
                album = {"id": al["id"], "benutzer": user, "name": al.get("albumName"), "nur_hochladen": upload_only, "_oben": []}
                ev["alben"].append(album)
                done = uploaded.get(sub, set())
                for aid in sorted(client.album_timeline_ids(al["id"])):
                    if aid in done:  # schon in diesem Ordner auf dem Server
                        album["_oben"].append(aid)
                        if aid not in ev["medien"]:
                            ev["schon_oben"] += 1
                        continue
                    if aid in ev["medien"]:
                        continue
                    a = lib.assets.get(aid) if lib else None
                    info = self._asset_info(aid) if a is None else {
                        "id": aid, "dateiname": a.file_name, "typ": "video" if a.type == "VIDEO" else "foto",
                        "benutzer": a.owner, "aufnahme": a.local_dt.isoformat(sep=" ") if a.local_dt else None,
                        "groesse": a.file_size, "dauer_s": round(a.duration_ms / 1000) if a.duration_ms else None}
                    if info and info["typ"] == "video" and not info.get("dauer_s"):
                        info["dauer_s"] = self._video_seconds(aid)  # Zwischenspeicher älter als das Feld
                    if info:  # None: nach dem letzten Einlesen dazugekommen und nicht abrufbar
                        ev["medien"][aid] = info
        out = []
        for ev in sorted(events.values(), key=lambda e: e["event"].lower()):
            ev["medien"] = sorted(ev["medien"].values(), key=lambda m: m.get("aufnahme") or "")
            out.append(ev)
        return out

    def _asset_info(self, asset_id: str) -> dict[str, Any] | None:
        for user, client in self.clients.items():
            try:
                raw = client.request("GET", f"/assets/{asset_id}")
            except ImmichError:
                continue
            owner = next((u for u, info in (self.cached_library().users if self.cached_library() else {}).items()
                          if info.get("id") == raw.get("ownerId")), user)
            return {"id": asset_id, "dateiname": raw.get("originalFileName") or asset_id,
                    "typ": "video" if raw.get("type") == "VIDEO" else "foto", "benutzer": owner,
                    "aufnahme": (raw.get("localDateTime") or "")[:16].replace("T", " ") or None,
                    "groesse": (raw.get("exifInfo") or {}).get("fileSizeInByte"),
                    "dauer_s": round(d / 1000) if (d := parse_duration(raw.get("duration"))) else None}
        return None

    def _video_seconds(self, asset_id: str) -> int | None:
        """Videolänge direkt bei Immich – wenn der Zwischenspeicher sie nicht kennt (dort fehlt sie bei Videos,
        die eingelesen wurden, bevor das Tool die Länge gespeichert hat)."""
        for client in self.clients.values():
            try:
                ms = parse_duration(client.request("GET", f"/assets/{asset_id}").get("duration"))
            except ImmichError:
                continue
            return round(ms / 1000) if ms else None
        return None

    def _uploaded_by_folder(self) -> dict[str, set[str]]:
        """Je Event-Ordner die Medien, die dort schon liegen (nicht gelöschte Durchgänge)."""
        out: dict[str, set[str]] = {}
        for b in self.upload_store().batches:
            if not b.get("geloescht"):
                out.setdefault(b["ordner"].rstrip("/").rsplit("/", 1)[-1], set()).update(f["asset"] for f in b["dateien"])
        return out

    def upload_view(self) -> dict[str, Any]:
        if not self.clients:
            raise NotConfigured()
        s = self.settings
        store = self.upload_store()
        events = self._upload_events()
        opts = self.gallery_options()
        for ev in events:
            ev["schutz"] = self._protection((s.ftp_dir.rstrip("/") or "") + "/" + ev["ordner"], opts)
            for al in ev["alben"]:
                al.pop("_oben", None)
            ev["galerie"] = next((self._links(b)["galerie"] for b in store.batches
                                  if b["ordner"].rstrip("/").endswith("/" + ev["ordner"]) and not b.get("geloescht")
                                  and b.get("dateien")), None)
        return {"praefix": s.upload_album, "markierung": UPLOAD_MARKER, "events": events, "eingerichtet": bool(s.ftp_host), "format": s.upload_format,
                "automatisch": s.upload_auto, "links_moeglich": bool(s.ftp_public_url),
                "durchgaenge": [self._links(b) for b in store.batches[:20]],
                "fortschritt": self.upload_progress()}

    def _links(self, batch: dict[str, Any]) -> dict[str, Any]:
        """Links immer aus der aktuellen „Web-Adresse dieses Ordners“ – sie lässt sich nachträglich ändern
        (die Galerie selbst verweist relativ, nur links.txt enthält feste Adressen: „Galerie auffrischen“)."""
        if batch.get("geloescht"):
            return batch
        batch = {**batch, "schutz": self._protection(batch["ordner"])}
        if not self.settings.ftp_public_url:
            return batch
        base = "/" + (self.settings.ftp_dir or "/").strip("/")
        folder = "/" + batch["ordner"].strip("/")
        if not folder.startswith(base.rstrip("/") + "/"):  # liegt in einem früheren Zielordner – Adresse unbekannt
            return batch
        target = FtpTarget(host="", public_url=self.settings.ftp_public_url)
        sub = folder[len(base.rstrip("/")) + 1:]
        out = dict(batch)
        out["dateien"] = [{**f, "url": target.url(sub, f["name"])} for f in batch["dateien"]]
        if batch.get("dateien"):
            out["galerie"] = target.url(sub, "index.html")
        return out

    def upload_progress(self) -> dict[str, Any]:
        """Stand des laufenden bzw. letzten Durchgangs (ohne Immich zu fragen – zum häufigen Abfragen) –
        mit Dauer, Tempo und geschätzter Restzeit. Die Schätzung gewichtet nach Dateigröße im Original,
        damit ein großes Video nicht wie ein kleines Foto zählt."""
        p = {k: v for k, v in _progress.items() if not k.startswith("_")}
        if "_t0" not in _progress:
            return p
        dauer = (_progress.get("_t1") or time.monotonic()) - _progress["_t0"]
        p["dauer_s"] = round(dauer)
        p["tempo"] = round(_progress["uebertragen"] / dauer) if dauer > 0 else 0  # Bytes je Sekunde
        p["rest_s"] = None
        if _progress.get("laeuft") and dauer >= 3:
            frac = (_progress["gesendet"] / _progress["groesse"]) if _progress.get("groesse") else 0
            total, done = _progress["orig_gesamt"], _progress["orig_fertig"] + frac * _progress["_aktuell"]
            if not total:  # keine Größen bekannt -> nach Anzahl
                total, done = _progress["medien_gesamt"], _progress["fertig"] + frac
            if done > 0:
                p["rest_s"] = max(0, round(dauer * (total - done) / done))
        return p

    def upload_cancel(self) -> dict[str, Any]:
        if not _progress.get("laeuft"):
            raise ActionError("Es wird gerade nichts hochgeladen")
        _progress["abbrechen"] = True
        return self.upload_progress()

    def _finish_interrupted(self) -> None:
        """Was ein abgebrochener Durchgang (Absturz, Neustart, Update, Verbindung weg) liegen ließ, in Ordnung
        bringen: halb übertragene Datei löschen, Galerie neu schreiben, schon Hochgeladenes aus „📤 …“-Alben
        nehmen. Was hochgeladen ist, weiß das Tool, weil jede Datei sofort gespeichert wird."""
        store = self.upload_store()
        broken = [b for b in store.batches if not b.get("geloescht")
                  and (b.get("unvollstaendig") or b.get("galerie_fehlt") or b.get("laufend"))]
        if broken:
            target = self.ftp_target()
            for folder in dict.fromkeys(b["ordner"] for b in broken):
                mine = [b for b in broken if b["ordner"] == folder]
                files = [f for b in reversed(store.batches) if b["ordner"] == folder and not b.get("geloescht")
                         for f in b["dateien"]]
                partial = [b["laufend"] for b in mine if b.get("laufend")]
                try:
                    repair_folder(target, folder, mine[0].get("event") or mine[0].get("titel") or "", files, partial)
                except UploadError as exc:
                    log.warning("Abgebrochenen Durchgang in %s nicht aufgeräumt: %s", folder, exc)
                    continue
                for b in mine:
                    for k in ("unvollstaendig", "galerie_fehlt", "laufend"):
                        b.pop(k, None)
                    b.setdefault("abgebrochen", "Unterbrochen (z. B. Neustart) – der Rest wurde danach hochgeladen")
                    if b["dateien"] and not b.get("galerie"):
                        b["galerie"] = target.url(folder.rstrip("/").rsplit("/", 1)[-1], "index.html")
                    store.save(b)
                log.info("Abgebrochenen Durchgang in %s aufgeräumt (%d Dateien, %d Reste gelöscht)", folder, len(files), len(partial))
        if self.settings.upload_remove:
            for ev in self._upload_events():
                for al in ev["alben"]:
                    if al["nur_hochladen"] and al["_oben"]:
                        try:
                            self.clients[al["benutzer"]].remove_from_album(al["id"], al["_oben"])
                        except ImmichError as exc:
                            log.warning("Hochgeladene nicht aus „%s“ genommen: %s", al["name"], exc)

    def upload_now(self, ordner: list[str] | None = None, source: str = "oberflaeche") -> list[dict[str, Any]]:
        """Alle Events mit Medien hochladen (bzw. nur die Ordner ``ordner``) – je Event in seinen Ordner.
        Wartet, bis alles oben ist (automatisch, Kommandozeile, n8n mit ``warten``)."""
        if not _upload_lock.acquire(blocking=False):
            raise ActionError("Es wird gerade schon hochgeladen")
        try:
            self._finish_interrupted()
            events = self._events_to_upload(ordner)
            return self._upload_events_locked(events, source) if events else []
        finally:
            _upload_lock.release()

    def upload_start(self, ordner: list[str] | None = None, source: str = "oberflaeche",
                     on_done: Callable[[list[dict[str, Any]]], None] | None = None) -> dict[str, Any]:
        """Im Hintergrund hochladen – die Seite darf zu sein. Stand über ``upload_progress``."""
        if not _upload_lock.acquire(blocking=False):
            raise ActionError("Es wird gerade schon hochgeladen")
        try:
            self._finish_interrupted()
            events = self._events_to_upload(ordner)
            if not events:
                raise ActionError(f"Nichts hochzuladen – keine Medien in Alben, die mit „{self.settings.upload_album}“ beginnen")
            self.ftp_target()  # nicht eingerichtet -> Fehler gleich hier, nicht erst im Hintergrund
            self._progress_begin(events, source)
        except BaseException:
            _upload_lock.release()
            raise

        def run() -> None:
            try:
                batches = self._upload_events_locked(events, source)
                if on_done:
                    on_done(batches)
            except Exception as exc:  # noqa: BLE001 – landet in der Anzeige
                log.warning("Hochladen im Hintergrund: %s", exc)
                _progress.update(laeuft=False, fehler=str(exc), ende=_now(), _t1=time.monotonic())
            finally:
                _upload_lock.release()

        threading.Thread(target=run, name="hochladen", daemon=True).start()
        return self.upload_progress()

    def _events_to_upload(self, ordner: list[str] | None) -> list[dict[str, Any]]:
        return [e for e in self._upload_events() if e["medien"] and (ordner is None or e["ordner"] in ordner)]

    def _progress_begin(self, events: list[dict[str, Any]], source: str) -> None:
        _progress.clear()
        _progress.update(laeuft=True, quelle=source, start=_now(), ende=None, fehler=None, abbrechen=False,
                         abgebrochen=False, events_gesamt=len(events), event_nr=0, event=None,
                         medien_gesamt=sum(len(e["medien"]) for e in events), fertig=0, fehlgeschlagen=0,
                         datei=None, schritt=None, gesendet=0, groesse=0, bytes_gesamt=0, durchgaenge=[],
                         orig_gesamt=sum(m.get("groesse") or 0 for e in events for m in e["medien"]), orig_fertig=0,
                         uebertragen=0, _t0=time.monotonic(), _t1=None, _aktuell=0, _zuletzt=0)

    def _upload_events_locked(self, events: list[dict[str, Any]], source: str) -> list[dict[str, Any]]:
        if not _progress.get("laeuft"):
            self._progress_begin(events, source)
        try:
            target = self.ftp_target()
            fmt = self.settings.upload_format
            store = self.upload_store()

            def fetch(it: dict[str, Any], path):
                client = self.clients.get(it["benutzer"]) or next(iter(self.clients.values()))
                return download(client, it["id"], fmt, it["typ"] == "video", path)

            def thumb(it: dict[str, Any]):
                client = self.clients.get(it["benutzer"]) or next(iter(self.clients.values()))
                return client.thumbnail(it["id"], "thumbnail")

            batches = []
            for i, ev in enumerate(events, 1):
                if _progress.get("abbrechen"):
                    break
                base_done = _progress["fertig"]
                base_bytes = _progress["bytes_gesamt"]
                _progress.update(event_nr=i, event=ev["event"], event_medien=len(ev["medien"]),
                                 galerie=next((b["galerie"] for b in store.batches if b["ordner"].rstrip("/").endswith("/" + ev["ordner"])
                                               and not b.get("geloescht") and b.get("galerie")), None))
                base_orig = _progress["orig_fertig"]
                sizes = [m.get("groesse") or 0 for m in ev["medien"]]

                def progress(nr: int | None = None, fehler: int | None = None, gesendet: int | None = None,
                             sizes=sizes, base_done=base_done, base_orig=base_orig, **kw: Any) -> None:
                    if nr is not None:
                        _progress.update(fertig=base_done + nr - 1, orig_fertig=base_orig + sum(sizes[:nr - 1]),
                                         _aktuell=sizes[nr - 1], _zuletzt=0)
                    if gesendet is not None:
                        _progress["uebertragen"] += max(0, gesendet - _progress["_zuletzt"])
                        _progress.update(gesendet=gesendet, _zuletzt=gesendet)
                    if fehler is not None:
                        _progress["fehlgeschlagen"] += 1
                    _progress.update(kw)

                folder = (target.directory.rstrip("/") or "") + "/" + ev["ordner"]
                previous = [f for b in reversed(store.batches) if b["ordner"] == folder and not b.get("geloescht")
                            for f in b["dateien"]]
                if not previous:  # neue Galerie: Ablauf/Passwort aus den Einstellungen; vorhandene bleiben, wie sie sind
                    self._new_gallery_options(target, folder)
                batch: dict[str, Any] = {}
                try:
                    upload_batch(target, ev["medien"], fetch, ev["event"], ev["ordner"], previous,
                                 progress=progress, cancelled=lambda: bool(_progress.get("abbrechen")),
                                 batch=batch, saved=store.save, thumb=thumb)
                except UploadError as exc:
                    store.discard_empty(batch)
                    raise ActionError(str(exc)) from exc
                _progress.update(fertig=base_done + len(batch["dateien"]) + len(batch["fehler"]),
                                 orig_fertig=base_orig + sum(sizes), _aktuell=0, gesendet=0, groesse=0,
                                 bytes_gesamt=base_bytes + sum(f["groesse"] for f in batch["dateien"]))
                done = [f["asset"] for f in batch["dateien"]]
                if self.settings.upload_remove and done:
                    for al in [a for a in ev["alben"] if a["nur_hochladen"]]:  # markierte Alben bleiben, wie sie sind
                        try:
                            self.clients[al["benutzer"]].remove_from_album(al["id"], done)
                        except ImmichError as exc:
                            log.warning("Hochgeladene nicht aus „%s“ genommen: %s", al["name"], exc)
                if not batch["dateien"]:
                    store.discard_empty(batch)
                else:
                    self._record("upload", f"📤 {ev['event']}: {len(done)} hochgeladen → {batch['galerie'] or batch['ordner']}",
                                 len(done), {"rueck": [], "galerie": batch["galerie"], "ordner": batch["ordner"]}, source)
                log.info("Hochgeladen „%s“: %d Medien nach %s (%d Fehler)", ev["event"], len(done), batch["ordner"],
                         len(batch["fehler"]))
                batches.append(batch)
                _progress["durchgaenge"] = batches
            _progress.update(laeuft=False, ende=_now(), datei=None, schritt=None, _t1=time.monotonic(),
                             abgebrochen=bool(_progress.get("abbrechen")))
            return batches
        except Exception as exc:
            _progress.update(laeuft=False, fehler=str(exc), ende=_now(), datei=None, schritt=None, _t1=time.monotonic())
            raise

    def delete_upload(self, batch_id: str) -> dict[str, Any]:
        store = self.upload_store()
        batch = store.get(batch_id)
        if batch is None:
            raise ActionError("Durchgang nicht gefunden")
        if batch.get("geloescht"):
            raise ActionError("Schon vom Server gelöscht")
        remaining = [f for b in reversed(store.batches) if b["ordner"] == batch["ordner"] and b["id"] != batch_id
                     and not b.get("geloescht") for f in b["dateien"]]
        try:
            n = delete_batch(self.ftp_target(), batch, remaining)
        except UploadError as exc:
            raise ActionError(str(exc)) from exc
        store.mark_deleted(batch_id)
        if not remaining:
            with _options_lock:
                opts = self.gallery_options()
                if opts.pop(_key(batch["ordner"]), None) is not None:
                    self._save_gallery_options(opts)
        return {"geloescht": n}

    def refresh_gallery(self, batch_id: str) -> dict[str, Any]:
        """Galerie des Ordners neu schreiben: fehlende Vorschaubilder und Videolängen nachtragen (für Galerien
        aus älteren Versionen)."""
        store = self.upload_store()
        batch = store.get(batch_id)
        if batch is None or batch.get("geloescht"):
            raise ActionError("Durchgang nicht gefunden oder schon gelöscht")
        if not _upload_lock.acquire(blocking=False):
            raise ActionError("Es wird gerade hochgeladen – bitte danach")
        try:
            folder = batch["ordner"]
            mine = [b for b in reversed(store.batches) if b["ordner"] == folder and not b.get("geloescht")]
            files = [f for b in mine for f in b["dateien"]]
            lib = self.cached_library()
            owner: dict[str, str] = {}
            for f in files:
                a = lib.assets.get(f["asset"]) if lib else None
                if a is not None:
                    owner[f["asset"]] = a.owner
                if not f.get("bild") and not f.get("dauer_s"):
                    f["dauer_s"] = round(a.duration_ms / 1000) if a is not None and a.duration_ms else self._video_seconds(f["asset"])
                    if not f["dauer_s"]:
                        f.pop("dauer_s")

            def thumb(it: dict[str, Any]):
                client = self.clients.get(owner.get(it["id"], "")) or next(iter(self.clients.values()))
                return client.thumbnail(it["id"], "thumbnail")

            try:
                added = refresh_folder(self.ftp_target(), folder, batch.get("event") or batch.get("titel") or "", files, thumb)
            except UploadError as exc:
                raise ActionError(str(exc)) from exc
            for b in mine:
                current = self._links(b)
                b["galerie"] = current.get("galerie") if b["dateien"] else b.get("galerie")
                for f, cf in zip(b["dateien"], current["dateien"]):
                    f["url"] = cf.get("url")
                b.pop("galerie_fehlt", None)
                store.save(b)
            return {"dateien": len(files), "vorschauen_nachgeladen": added, "galerie": batch.get("galerie")}
        finally:
            _upload_lock.release()

    def test_upload(self, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            return test_target(self.ftp_target(overrides))
        except UploadError as exc:
            raise ActionError(str(exc)) from exc
