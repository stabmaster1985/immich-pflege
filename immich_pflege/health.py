"""Gesundheits-Wächter: prüft regelmäßig, ob mit Immich etwas nicht stimmt – bevor man es selbst merkt.

Geprüft wird (alle 10 Minuten im Hintergrund, auf Knopfdruck sofort):

- **Erreichbar:** antwortet Immich überhaupt?
- **Uploads je Person:** wann kam zuletzt etwas Neues an (ohne externe Bibliotheken)? Kommt seit
  ``health_upload_days`` Tagen nichts, scheitern Uploads vom Handy womöglich still (z. B. fehlende
  Schreibrechte auf der Platte).
- **Speicher:** wie voll ist die Platte, auf der Immich speichert – und ist sie plötzlich viel kleiner als
  sonst (dann ist die Upload-Platte vermutlich nicht eingebunden und Immich sieht die Systemplatte)?
- **Aufgaben:** sind seit der letzten Quittierung Immich-Aufgaben fehlgeschlagen (Vorschaubilder, Videos …)?
  Braucht einen Admin-Key mit dem Recht ``queue.read`` (bzw. ``job.read``).
- **Datenbank-Sicherung:** wie alt ist die neueste? Braucht einen Admin-Key mit dem Recht ``maintenance``.

Ein Problem wird erst gemeldet (ntfy/Telegram, MQTT-Ereignis), wenn es zweimal hintereinander auftritt –
ein kurzer Neustart von Immich löst also keine Nachricht aus. Ist es behoben, kommt „wieder in Ordnung“.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .client import ImmichError
from .models import parse_dt

log = logging.getLogger(__name__)

CHECK_EVERY = timedelta(minutes=10)
CONFIRM = 2  # so oft hintereinander, bevor gemeldet wird
SHRUNK = 0.5  # Platte kleiner als die Hälfte von sonst -> vermutlich nicht eingebunden
FULL = 97  # ab so viel Prozent ist es ein Fehler statt einer Warnung
WINDOWS = (2, 7, 31)  # Tage, in denen nach dem letzten Upload gesucht wird
ORDER = {"fehler": 3, "warnung": 2, "ok": 1, "unbekannt": 0}

QUEUES = {
    "thumbnailGeneration": "Vorschaubilder", "metadataExtraction": "Metadaten", "videoConversion": "Videos umwandeln",
    "faceDetection": "Gesichter finden", "facialRecognition": "Gesichter erkennen", "smartSearch": "KI-Suche",
    "duplicateDetection": "Duplikate", "backgroundTask": "Hintergrund", "storageTemplateMigration": "Speichervorlage",
    "migration": "Migration", "search": "Suche", "sidecar": "Sidecar-Dateien", "library": "Externe Bibliotheken",
    "notifications": "Benachrichtigungen", "backupDatabase": "Datenbank-Sicherung", "ocr": "Texterkennung",
    "workflow": "Abläufe", "integrityCheck": "Integritätsprüfung", "editor": "Bearbeiten",
}

_STAMP = re.compile(r"(\d{8}T\d{6})")
_MILLIS = re.compile(r"immich-db-backup-(\d{13})")


def age_text(delta: timedelta) -> str:
    s = max(0, int(delta.total_seconds()))
    if s < 3600:
        return f"vor {max(1, s // 60)} Min."
    if s < 2 * 86400:
        return f"vor {s // 3600} Std."
    return f"vor {s // 86400} Tagen"


def backup_time(name: str, tz: str) -> datetime | None:
    """Zeitpunkt aus dem Dateinamen: ``immich-db-backup-20261211T020000-v3.4.2-pg16.sql.gz`` (Ortszeit
    des Servers) oder älter ``immich-db-backup-1733889600000.sql.gz`` (Millisekunden)."""
    m = _STAMP.search(name or "")
    if m:
        try:
            zone = ZoneInfo(tz)
        except (KeyError, ValueError):
            zone = timezone.utc
        try:
            return datetime.strptime(m.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=zone)
        except ValueError:
            return None
    m = _MILLIS.search(name or "")
    if m:
        return datetime.fromtimestamp(int(m.group(1)) / 1000, timezone.utc)
    return None


def _point(pid: str, titel: str, stufe: str, text: str, **extra: Any) -> dict[str, Any]:
    return {"id": pid, "titel": titel, "stufe": stufe, "text": text, **extra}


def _denied(exc: ImmichError) -> bool:
    return exc.status in (401, 403)


class Health:
    def __init__(self, get_service: Callable[[], Any], now: Callable[[], datetime] | None = None,
                 notify: Callable[[str, str], None] | None = None,
                 on_change: Callable[[dict[str, Any]], None] | None = None):
        self._get_service = get_service
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._notify = notify  # (Titel, Text) – wirft bei Fehlern
        self._on_change = on_change  # nach jeder Prüfung (MQTT), mit {"neu": […], "behoben": […]}
        self._lock = threading.Lock()
        self._result: dict[str, Any] | None = None
        self._checked: datetime | None = None
        self.last_error: str | None = None

    # ------------------------------------------------------------ Zustand
    def _path(self) -> Path:
        return self._get_service().settings.data_dir / "gesundheit.json"

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self._path().read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _store(self, state: dict[str, Any]) -> None:
        try:
            self._path().write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as exc:
            log.warning("Gesundheits-Zustand nicht gespeichert: %s", exc)

    def result(self) -> dict[str, Any] | None:
        return self._result

    def _local(self, dt: datetime | None) -> str | None:
        if dt is None:
            return None
        try:
            return dt.astimezone(ZoneInfo(self._get_service().settings.timezone)).isoformat(timespec="seconds")
        except (KeyError, ValueError):
            return dt.isoformat(timespec="seconds")

    # ------------------------------------------------------------- Prüfen
    def check(self) -> dict[str, Any]:
        with self._lock:
            state = self._load()
            result = self._run(state)
            changes = self._track(state, result)
            self._store(state)
            self._result, self._checked = result, self._now()
        self._report(changes, result)
        return result

    def view(self, fresh: bool = False) -> dict[str, Any] | None:
        svc = self._get_service()
        if not svc.clients:
            return None
        if fresh or self._result is None or self._checked is None or self._now() - self._checked >= CHECK_EVERY:
            return self.check()
        return self._result

    def tick(self) -> None:
        """Für den Hintergrund-Takt: alle CHECK_EVERY prüfen."""
        svc = self._get_service()
        if not svc.clients:
            return
        if self._checked is not None and self._now() - self._checked < CHECK_EVERY:
            return
        try:
            self.check()
        except Exception as exc:  # noqa: BLE001 – der Wächter darf nichts anderes stören
            self.last_error = str(exc)
            self._checked = self._now()
            log.warning("Gesundheits-Prüfung fehlgeschlagen: %s", exc)

    def acknowledge(self) -> dict[str, Any]:
        """„Passt so“: aktuelle Fehlerzähler und Plattengröße als neuen Normalzustand übernehmen."""
        with self._lock:
            state = self._load()
            for key in ("fehler_basis", "fehler_seit", "platte_groesse"):
                state.pop(key, None)
            state["quittiert"] = self._now().isoformat(timespec="seconds")
            self._store(state)
        return self.check()

    def _run(self, state: dict[str, Any]) -> dict[str, Any]:
        svc = self._get_service()
        s = svc.settings
        now = self._now()
        clients = list(svc.clients.items())
        points: list[dict[str, Any]] = []
        out: dict[str, Any] = {"zeit": self._local(now), "uploads": {}, "letzter_upload": None,
                               "speicher_prozent": None, "letzte_sicherung": None}
        try:
            version = clients[0][1].server_version()
            v = f"v{version.get('major')}.{version.get('minor')}.{version.get('patch')}" if version else ""
            points.append(_point("erreichbar", "Immich erreichbar", "ok", f"Antwortet ({v})" if v else "Antwortet"))
        except ImmichError as exc:
            points.append(_point("erreichbar", "Immich erreichbar", "fehler", f"Immich antwortet nicht: {exc}"))
            return self._finish(out, points)

        # Uploads je Person
        latest: datetime | None = None
        for user, client in clients:
            last = None
            try:
                for days in WINDOWS:
                    items = [i for i in client.recent_uploads((now - timedelta(days=days)).isoformat())
                             if not i.get("libraryId")]  # externe Bibliothek zählt nicht als Upload
                    stamps = [d for d in (parse_dt(i.get("createdAt")) for i in items) if d]
                    if stamps:
                        last = max(stamps)
                        break
            except ImmichError as exc:
                points.append(_point(f"upload:{user}", f"Uploads von {user}", "unbekannt", f"Nicht prüfbar: {exc}"))
                continue
            out["uploads"][user] = self._local(last)
            if last and (latest is None or last > latest):
                latest = last
            limit = s.health_upload_days
            if last is None:
                text = f"Seit über {WINDOWS[-1]} Tagen nichts Neues"
            else:
                text = f"Zuletzt {age_text(now - last)}"
            late = limit and (last is None or now - last > timedelta(days=limit))
            if late:
                text += f" – sonst bitte prüfen, ob die Handy-App noch hochlädt (Grenze: {limit} Tage)"
            points.append(_point(f"upload:{user}", f"Uploads von {user}", "warnung" if late else "ok", text,
                                 zeit=self._local(last)))
        out["letzter_upload"] = self._local(latest)

        # Speicher
        try:
            st = clients[0][1].server_storage()
            pct = float(st.get("diskUsagePercentage") or 0)
            size = int(st.get("diskSizeRaw") or 0)
            out["speicher_prozent"] = round(pct, 1)
            text = f"{st.get('diskUse')} von {st.get('diskSize')} belegt ({pct:.0f} %), {st.get('diskAvailable')} frei"
            known = int(state.get("platte_groesse") or 0)
            if known and size and size < known * SHRUNK:
                points.append(_point("speicher", "Speicher", "fehler",
                                     f"Platte viel kleiner als sonst ({st.get('diskSize')}) – ist die Upload-Platte "
                                     f"eingebunden? Sonst schreibt Immich auf die Systemplatte. {text}"))
            else:
                if size:
                    state["platte_groesse"] = size
                level = "fehler" if pct >= FULL else "warnung" if pct >= s.health_disk_percent else "ok"
                points.append(_point("speicher", "Speicher", level, text +
                                     (f" – Grenze {s.health_disk_percent} %" if level != "ok" else "")))
        except ImmichError as exc:
            points.append(_point("speicher", "Speicher", "unbekannt", f"Nicht prüfbar: {exc}"))

        # Aufgaben (Admin)
        queues, denied = None, None
        for _user, client in clients:
            try:
                queues = client.queues()
                break
            except ImmichError as exc:
                if not _denied(exc):
                    denied = f"Nicht prüfbar: {exc}"
                    break
        if queues is None:
            points.append(_point("aufgaben", "Immich-Aufgaben", "unbekannt", denied or
                                 "Nur mit einem Admin-API-Key mit dem Recht „queue.read“ (bzw. „job.read“) prüfbar"))
        else:
            failed = {k: int((v or {}).get("failed") or 0) for k, v in queues.items()}
            base = state.get("fehler_basis")
            if not isinstance(base, dict):
                base, state["fehler_seit"] = dict(failed), now.isoformat(timespec="seconds")
            for k, n in failed.items():
                if n < int(base.get(k, 0)):
                    base[k] = n  # Warteschlange wurde geleert
            state["fehler_basis"] = base
            new = {k: n - int(base.get(k, 0)) for k, n in failed.items() if n > int(base.get(k, 0))}
            since = parse_dt(state.get("fehler_seit"))
            since_text = f"seit {since.astimezone(ZoneInfo(s.timezone)).strftime('%d.%m. %H:%M')}" if since else ""
            waiting = sum(int((v or {}).get("waiting") or 0) + int((v or {}).get("active") or 0) for v in queues.values())
            busy = f" · gerade {waiting} in Arbeit" if waiting else ""
            if new:
                parts = ", ".join(f"{QUEUES.get(k, k)} {n}" for k, n in sorted(new.items(), key=lambda x: -x[1]))
                points.append(_point("aufgaben", "Immich-Aufgaben", "warnung",
                                     f"Fehlgeschlagen {since_text}: {parts}{busy}", neu=new))
            else:
                points.append(_point("aufgaben", "Immich-Aufgaben", "ok", f"Keine neuen Fehler {since_text}{busy}".strip()))

        # Datenbank-Sicherung (Admin)
        if s.health_backup_days:
            backups, denied = None, None
            for _user, client in clients:
                try:
                    backups = client.database_backups()
                    break
                except ImmichError as exc:
                    if not _denied(exc):
                        denied = f"Nicht prüfbar: {exc}"
                        break
            if backups is None:
                points.append(_point("sicherung", "Datenbank-Sicherung", "unbekannt", denied or
                                     "Nur mit einem Admin-API-Key mit dem Recht „maintenance“ prüfbar"))
            else:
                dated = [(t, b) for b in backups if (t := backup_time(b.get("filename") or "", b.get("timezone") or s.timezone))]
                if not dated:
                    points.append(_point("sicherung", "Datenbank-Sicherung", "warnung",
                                         "Keine Sicherung gefunden – in Immich unter Verwaltung → Einstellungen → "
                                         "Sicherung einschalten"))
                else:
                    when, newest = max(dated, key=lambda x: x[0])
                    out["letzte_sicherung"] = self._local(when)
                    old = now - when > timedelta(days=s.health_backup_days)
                    size = int(newest.get("filesize") or 0)
                    text = (f"Neueste {age_text(now - when)} ({len(dated)} vorhanden"
                            + (f", {size / 1024 / 1024:.0f} MB" if size else "") + ")")
                    if old:
                        text += f" – älter als {s.health_backup_days} Tage"
                    points.append(_point("sicherung", "Datenbank-Sicherung", "warnung" if old else "ok", text,
                                         zeit=self._local(when)))
        return self._finish(out, points)

    @staticmethod
    def _finish(out: dict[str, Any], points: list[dict[str, Any]]) -> dict[str, Any]:
        worst = max((ORDER[p["stufe"]] for p in points), default=1)
        out["status"] = "fehler" if worst == 3 else "warnung" if worst == 2 else "ok"
        out["probleme"] = sum(1 for p in points if p["stufe"] in ("warnung", "fehler"))
        out["punkte"] = points
        out["meldungen"] = [f"{p['titel']}: {p['text']}" for p in points if p["stufe"] in ("warnung", "fehler")]
        return out

    # ------------------------------------------------------------ Melden
    def _track(self, state: dict[str, Any], result: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        """Welche Probleme sind jetzt bestätigt neu, welche gemeldeten behoben?"""
        bad = {p["id"]: p for p in result["punkte"] if p["stufe"] in ("warnung", "fehler")}
        seen = {k: int(v) for k, v in (state.get("offen") or {}).items() if k in bad}
        for pid in bad:
            seen[pid] = seen.get(pid, 0) + 1
        state["offen"] = seen
        reported = set(state.get("gemeldet") or [])
        new = [p for pid, p in bad.items() if seen[pid] >= CONFIRM and pid not in reported]
        points = {p["id"]: p for p in result["punkte"]}
        # behoben nur, was jetzt nachweislich ok ist (nicht: gerade nicht prüfbar, weil Immich weg ist)
        fixed = [points[pid] for pid in sorted(reported) if pid in points and points[pid]["stufe"] == "ok"]
        fixed_ids = [p["id"] for p in fixed]
        state["gemeldet"] = sorted((reported - set(fixed_ids)) | {p["id"] for p in new})
        return {"neu": new, "behoben": fixed}

    def _report(self, changes: dict[str, list[dict[str, Any]]], result: dict[str, Any]) -> None:
        if self._on_change:
            try:
                self._on_change({**changes, "status": result["status"]})
            except Exception as exc:  # noqa: BLE001
                log.debug("Gesundheit: Weitergabe fehlgeschlagen: %s", exc)
        if not (changes["neu"] or changes["behoben"]):
            return
        s = self._get_service().settings
        for p in changes["neu"]:
            log.warning("Gesundheit: %s – %s", p["titel"], p["text"])
        if not (self._notify and s.health_notify and s.report_channel != "aus"):
            return
        lines = [f"⚠️ {p['titel']}: {p['text']}" for p in changes["neu"]]
        lines += [f"✅ {p['titel']}: wieder in Ordnung" for p in changes["behoben"]]
        title = "Immich: Problem" if changes["neu"] else "Immich: wieder in Ordnung"
        try:
            self._notify(title, "\n".join(lines))
            self.last_error = None
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"Nachricht nicht gesendet: {exc}"
            log.warning("Gesundheit: %s", self.last_error)
