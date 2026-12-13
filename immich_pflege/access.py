"""Benachrichtigung bei Zugriffen auf die Galerien: erster Besuch, erste Downloads (oder jeder neue Besucher).

Die Zahlen schreibt ``zaehler.php`` auf dem Webserver; das Tool holt sie alle 15 Minuten per FTP, vergleicht
mit dem letzten Stand (``DATA_DIR/zugriffe-gemeldet.json``) und meldet Neues per ntfy/Telegram (Kanal wie
beim Wochenbericht) und als MQTT-Ereignis. Beim allerersten Lauf wird nur der Stand gemerkt – alte Besuche
lösen keine Nachrichten aus.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

EVERY_S = 15 * 60


def _downloads(c: dict[str, Any]) -> int:
    return sum(int((f or {}).get("laden") or 0) for f in (c.get("dateien") or {}).values())


class AccessWatch:
    def __init__(self, get_service: Callable[[], Any], notify: Callable[[str, str, str | None], None] | None = None,
                 on_event: Callable[..., Any] | None = None, clock: Callable[[], float] = time.monotonic):
        self._get_service = get_service
        self._notify = notify  # (Titel, Text, Link) – wirft bei Fehlern
        self._on_event = on_event  # (event_type, **daten) – MQTT
        self._clock = clock
        self._last: float | None = None
        self._lock = threading.Lock()
        self._summary: dict[str, Any] | None = None
        self.last_error: str | None = None

    def _path(self) -> Path:
        return self._get_service().settings.data_dir / "zugriffe-gemeldet.json"

    def summary(self) -> dict[str, Any] | None:
        """Summen für Home Assistant (Stand der letzten Prüfung)."""
        return self._summary

    def tick(self) -> None:
        s = self._get_service().settings
        if not (s.upload_counter and s.ftp_host and self._get_service().clients):
            return
        now = self._clock()
        if self._last is not None and now - self._last < EVERY_S:
            return
        self._last = now
        try:
            self.check()
        except Exception as exc:  # noqa: BLE001 – FTP weg o. ä.: beim nächsten Mal wieder
            self.last_error = str(exc)
            log.warning("Zugriffe nicht geprüft: %s", exc)

    def check(self) -> list[dict[str, Any]]:
        """Zugriffe holen, mit dem gemerkten Stand vergleichen, Neues melden. Gibt die Meldungen zurück."""
        with self._lock:
            svc = self._get_service()
            s = svc.settings
            data = svc.upload_counts(fresh=True)
            counts: dict[str, dict[str, Any]] = data.get("ordner") or {}
            batches = [b for b in svc.upload_store().batches if not b.get("geloescht") and b.get("dateien")]
            names: dict[str, str] = {}
            links: dict[str, str | None] = {}
            for b in batches:  # neueste zuerst
                names.setdefault(b["ordner"], b.get("event") or b.get("titel") or b["ordner"].rsplit("/", 1)[-1])
                links.setdefault(b["ordner"], svc._links(b).get("galerie"))
            try:
                state = json.loads(self._path().read_text(encoding="utf-8"))
                first_run = False
            except (OSError, ValueError):
                state, first_run = {}, True
            if not isinstance(state, dict):
                state, first_run = {}, True
            mode = s.upload_access_notify
            found: list[dict[str, Any]] = []
            for folder, c in counts.items():
                visitors, downloads = int(c.get("besucher") or 0), _downloads(c)
                prev = state.get(folder) or {"besucher": 0, "laden": 0}
                pv, pd = int(prev.get("besucher") or 0), int(prev.get("laden") or 0)
                name = names.get(folder, folder.rsplit("/", 1)[-1])
                base = {"galerie": name, "link": links.get(folder), "besucher": visitors, "downloads": downloads}
                if not first_run and mode != "aus":
                    if pv == 0 and visitors > 0:
                        found.append({**base, "typ": "galerie_erster_besuch",
                                      "text": f"👀 „{name}“ wurde zum ersten Mal angesehen"
                                              + (f" ({visitors} Besucher)" if visitors > 1 else "")})
                    elif mode == "alle" and visitors > pv:
                        found.append({**base, "typ": "galerie_besucher",
                                      "text": f"👀 „{name}“: {visitors - pv} neue Besucher (insgesamt {visitors})"})
                    if pd == 0 and downloads > 0:
                        found.append({**base, "typ": "galerie_download",
                                      "text": f"⬇ „{name}“: erste Datei heruntergeladen"
                                              + (f" (insgesamt {downloads})" if downloads > 1 else "")})
                    elif mode == "alle" and downloads > pd:
                        found.append({**base, "typ": "galerie_download",
                                      "text": f"⬇ „{name}“: {downloads - pd} neue Downloads (insgesamt {downloads})"})
                state[folder] = {"besucher": max(visitors, pv), "laden": max(downloads, pd)}
            try:
                self._path().write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError as exc:
                log.warning("Zugriffs-Stand nicht gespeichert: %s", exc)
            self._summary = {
                "besucher": sum(int(c.get("besucher") or 0) for c in counts.values()),
                "laden": sum(_downloads(c) for c in counts.values()),
                "galerien": {names.get(f, f.rsplit("/", 1)[-1]): int(c.get("besucher") or 0) for f, c in counts.items()},
            }
        self._send(found)
        return found

    def _send(self, found: list[dict[str, Any]]) -> None:
        if not found:
            return
        s = self._get_service().settings
        for m in found:
            log.info("Zugriff: %s", m["text"])
            if self._on_event:
                try:
                    self._on_event(m["typ"], galerie=m["galerie"], link=m["link"], besucher=m["besucher"],
                                   downloads=m["downloads"], text=m["text"])
                except Exception as exc:  # noqa: BLE001
                    log.debug("Zugriff: MQTT-Ereignis nicht gesendet: %s", exc)
        if not (self._notify and s.report_channel != "aus"):
            return
        by_gallery: dict[str, list[dict[str, Any]]] = {}
        for m in found:
            by_gallery.setdefault(m["galerie"], []).append(m)
        for items in by_gallery.values():
            try:
                self._notify("📸 Galerie-Zugriff", "\n".join(m["text"] for m in items), items[0]["link"])
                self.last_error = None
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"Nachricht nicht gesendet: {exc}"
                log.warning("Zugriff: %s", self.last_error)
