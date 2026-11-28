"""Hochladen per FTP: Medien aus den „📤 …“-Alben (je Album ein Event-Ordner) auf den eigenen Server, mit Links.

Mixin der Klasse :class:`immich_pflege.service.Pflege` – nutzt deren Zustand (self.library(), self.clients …)."""

from __future__ import annotations

import logging
import re
import threading
from typing import Any

from .client import ImmichError
from .ftpupload import (FtpTarget, UploadError, UploadStore, delete_batch, download, folder_name, test_target,
                        upload_batch)
from .svc_base import ActionError, NotConfigured

log = logging.getLogger(__name__)

UPLOAD_MARKER = "#hochladen"  # in der Album-Beschreibung: dieses Album hochladen (Inhalt bleibt im Album)
_upload_lock = threading.Lock()  # nie zwei Durchgänge gleichzeitig (Knopf + automatisch)


def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", name or "").strip().lower()


class UploadMixin:
    # ----------------------------------------------------------- Hochladen
    def upload_store(self) -> UploadStore:
        return UploadStore(self.settings.data_dir / "hochgeladen.json")

    def ftp_target(self, overrides: dict[str, Any] | None = None) -> FtpTarget:
        s, o = self.settings, overrides or {}
        host = o.get("ftp_host") or s.ftp_host
        if not host:
            raise ActionError("Noch kein FTP-Server eingetragen (⚙ Einstellungen → Hochladen per FTP)")
        return FtpTarget(host=host, port=int(o.get("ftp_port") or s.ftp_port), user=o.get("ftp_user", s.ftp_user),
                         password=o.get("ftp_password") or s.ftp_password, tls=bool(o.get("ftp_tls", s.ftp_tls)),
                         directory=o.get("ftp_dir") or s.ftp_dir, public_url=o.get("ftp_public_url", s.ftp_public_url))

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
                ev["alben"].append({"id": al["id"], "benutzer": user, "name": al.get("albumName"), "nur_hochladen": upload_only})
                done = uploaded.get(sub, set())
                for aid in sorted(client.album_timeline_ids(al["id"])):
                    if aid in ev["medien"]:
                        continue
                    if aid in done:  # schon in diesem Ordner auf dem Server
                        ev["schon_oben"] += 1
                        continue
                    a = lib.assets.get(aid) if lib else None
                    info = self._asset_info(aid) if a is None else {
                        "id": aid, "dateiname": a.file_name, "typ": "video" if a.type == "VIDEO" else "foto",
                        "benutzer": a.owner, "aufnahme": a.local_dt.isoformat(sep=" ") if a.local_dt else None,
                        "groesse": a.file_size}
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
                    "groesse": (raw.get("exifInfo") or {}).get("fileSizeInByte")}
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
        for ev in events:
            ev["galerie"] = next((b["galerie"] for b in store.batches
                                  if b["ordner"].rstrip("/").endswith("/" + ev["ordner"]) and not b.get("geloescht")), None)
        return {"praefix": s.upload_album, "markierung": UPLOAD_MARKER, "events": events, "eingerichtet": bool(s.ftp_host), "format": s.upload_format,
                "automatisch": s.upload_auto, "links_moeglich": bool(s.ftp_public_url), "durchgaenge": store.batches[:20]}

    def upload_now(self, ordner: list[str] | None = None, source: str = "oberflaeche") -> list[dict[str, Any]]:
        """Alle Events mit Medien hochladen (bzw. nur die Ordner ``ordner``) – je Event in seinen Ordner."""
        if not _upload_lock.acquire(blocking=False):
            raise ActionError("Es wird gerade schon hochgeladen")
        try:
            events = [e for e in self._upload_events() if e["medien"] and (ordner is None or e["ordner"] in ordner)]
            if not events:
                return []
            target = self.ftp_target()
            fmt = self.settings.upload_format
            store = self.upload_store()

            def fetch(it: dict[str, Any], path):
                client = self.clients.get(it["benutzer"]) or next(iter(self.clients.values()))
                return download(client, it["id"], fmt, it["typ"] == "video", path)

            batches = []
            for ev in events:
                folder = (target.directory.rstrip("/") or "") + "/" + ev["ordner"]
                previous = [f for b in reversed(store.batches) if b["ordner"] == folder and not b.get("geloescht")
                            for f in b["dateien"]]
                try:
                    batch = upload_batch(target, ev["medien"], fetch, ev["event"], ev["ordner"], previous)
                except UploadError as exc:
                    raise ActionError(str(exc)) from exc
                done = [f["asset"] for f in batch["dateien"]]
                if self.settings.upload_remove and done:
                    for al in [a for a in ev["alben"] if a["nur_hochladen"]]:  # markierte Alben bleiben, wie sie sind
                        try:
                            self.clients[al["benutzer"]].remove_from_album(al["id"], done)
                        except ImmichError as exc:
                            log.warning("Hochgeladene nicht aus „%s“ genommen: %s", al["name"], exc)
                if batch["dateien"]:
                    store.add(batch)
                    self._record("upload", f"📤 {ev['event']}: {len(done)} hochgeladen → {batch['galerie'] or batch['ordner']}",
                                 len(done), {"rueck": [], "galerie": batch["galerie"], "ordner": batch["ordner"]}, source)
                log.info("Hochgeladen „%s“: %d Medien nach %s (%d Fehler)", ev["event"], len(done), batch["ordner"],
                         len(batch["fehler"]))
                batches.append(batch)
            return batches
        finally:
            _upload_lock.release()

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
        return {"geloescht": n}

    def test_upload(self, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            return test_target(self.ftp_target(overrides))
        except UploadError as exc:
            raise ActionError(str(exc)) from exc
