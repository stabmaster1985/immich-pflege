"""In Immich ausgewählte Medien auf den eigenen FTP-Server laden – mit Links zum Weiterschicken.

Auswahl: Medien in Alben legen, deren Name mit dem Präfix beginnt (Standard „📤“), z. B. „📤 Geburtstag Oma“.
Jedes Album ist ein Event mit eigenem Ordner ``<Zielordner>/Geburtstag_Oma`` samt Galerie ``index.html`` und
``links.txt``; spätere Fotos im selben Album kommen in denselben Ordner, die Galerie wächst mit. Über
``FTP_PUBLIC_URL`` (die Adresse, unter der der Zielordner im Browser erreichbar ist) werden daraus Links.
Danach kommen die Medien wieder aus dem Album. Durchgänge stehen in DATA_DIR/hochgeladen.json und lassen sich
vom Server wieder löschen.
"""

from __future__ import annotations

import ftplib
import html
import io
import json
import logging
import posixpath
import re
import tempfile
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from .client import ImmichClient, ImmichError

log = logging.getLogger(__name__)

KEEP_BATCHES = 50
EXT = {"image/jpeg": "jpg", "image/webp": "webp", "image/png": "png", "image/avif": "avif"}


class UploadError(RuntimeError):
    """FTP nicht erreichbar, Anmeldung abgelehnt, Ordner nicht anlegbar …"""


@dataclass
class FtpTarget:
    host: str
    port: int = 21
    user: str = ""
    password: str = ""
    tls: bool = False
    directory: str = "/"
    public_url: str = ""
    timeout: float = 30

    def connect(self) -> ftplib.FTP:
        try:
            ftp = ftplib.FTP_TLS(timeout=self.timeout) if self.tls else ftplib.FTP(timeout=self.timeout)
            ftp.connect(self.host, self.port)
            ftp.login(self.user or "anonymous", self.password or "")
            if self.tls:
                ftp.prot_p()  # auch die Daten verschlüsseln
            return ftp
        except (OSError, ftplib.Error) as exc:
            raise UploadError(f"FTP {self.host}:{self.port}: {exc}") from exc

    def url(self, *parts: str) -> str | None:
        if not self.public_url:
            return None
        return self.public_url.rstrip("/") + "/" + "/".join(quote(p) for p in parts)


def _makedirs(ftp: ftplib.FTP, path: str) -> None:
    """Ordner samt Elternordnern anlegen (vorhandene sind kein Fehler)."""
    current = ""
    for part in [p for p in path.split("/") if p]:
        current += "/" + part
        try:
            ftp.mkd(current)
        except ftplib.error_perm as exc:
            if not str(exc).startswith("550"):  # 550 = gibt es schon
                raise


def folder_name(event: str) -> str:
    """Ordnername aus dem Event-Namen: „Geburtstag Oma 2026“ → „Geburtstag_Oma_2026“."""
    v = re.sub(r"[^\w.-]+", "_", event.strip(), flags=re.UNICODE).strip("._")
    return v[:80] or "Hochladen"


def safe_name(name: str, taken: set[str]) -> str:
    """Dateiname ohne Sonderzeichen, eindeutig im Ordner (IMG_1.jpg, IMG_1-2.jpg …)."""
    name = posixpath.basename(name.replace("\\", "/"))  # nie Pfade, nur der Dateiname
    stem, dot, ext = name.rpartition(".")
    if not dot or not re.fullmatch(r"[A-Za-z0-9]{1,5}", ext):
        stem, ext = name, ""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._") or "datei"
    ext = re.sub(r"[^A-Za-z0-9]", "", ext).lower()
    candidate, n = f"{stem}.{ext}" if ext else stem, 1
    while candidate.lower() in taken:
        n += 1
        candidate = f"{stem}-{n}.{ext}" if ext else f"{stem}-{n}"
    taken.add(candidate.lower())
    return candidate


def gallery_html(title: str, files: list[dict[str, Any]]) -> str:
    """Einfache Galerie ohne externe Dateien: Bilder als Kacheln, Videos und Rest als Link."""
    tiles = []
    for f in files:
        name = html.escape(f["name"])
        href = quote(f["name"])
        ext = f["name"].rpartition(".")[2].lower()
        if f.get("bild") and ext in ("jpg", "jpeg", "png", "webp", "gif", "avif"):
            tiles.append(f'<a href="{href}"><img src="{href}" alt="{name}" loading="lazy"></a>')
        elif not f.get("bild") and ext in ("mp4", "mov", "m4v", "webm"):
            tiles.append(f'<figure><video src="{href}" controls preload="metadata" playsinline></video>'
                         f'<a class="dl" href="{href}" download>{name}</a></figure>')
        else:  # z. B. HEIC/RAW im Original: zeigt kaum ein Browser – als Download
            tiles.append(f'<a class="file" href="{href}" download>⬇ {name}</a>')
    return f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>body{{margin:0;padding:12px;font-family:system-ui,sans-serif;background:#f6f7f9;color:#1b1d22}}
h1{{font-size:1.1rem}}.g{{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:6px}}
.g a{{display:block;aspect-ratio:1;overflow:hidden;border-radius:8px;background:#ddd}}
.g img{{width:100%;height:100%;object-fit:cover}}.file{{display:flex!important;align-items:center;justify-content:center;
padding:8px;text-align:center;color:#1b1d22;text-decoration:none;word-break:break-all}}
figure{{margin:0;display:flex;flex-direction:column;gap:4px}}video{{width:100%;aspect-ratio:1;object-fit:cover;border-radius:8px;background:#000}}
.dl{{font-size:.75rem;color:inherit;word-break:break-all}}
@media (prefers-color-scheme: dark){{body{{background:#14161a;color:#e8eaee}}.file{{color:#e8eaee}}.g a{{background:#2a2e36}}}}</style>
</head><body><h1>{html.escape(title)}</h1><div class="g">{"".join(tiles)}</div></body></html>
"""


class UploadStore:
    """Bisherige Durchgänge (neueste zuerst) mit Dateien und Links."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self.batches: list[dict[str, Any]] = []
        try:
            if path.exists():
                self.batches = json.loads(path.read_text(encoding="utf-8")).get("durchgaenge", [])
        except (OSError, ValueError) as exc:
            log.warning("%s unlesbar: %s", path, exc)

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        # Nur gelöschte Durchgänge fallen nach KEEP_BATCHES weg – die anderen braucht es, damit nichts doppelt hochgeht
        keep = [b for i, b in enumerate(self.batches) if i < KEEP_BATCHES or not b.get("geloescht")]
        tmp.write_text(json.dumps({"durchgaenge": keep}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def add(self, batch: dict[str, Any]) -> None:
        with self._lock:
            self.batches.insert(0, batch)
            self._save()

    def save(self, batch: dict[str, Any]) -> None:
        """Durchgang (neu oder geändert) sofort sichern – nach jeder Datei. Leere Durchgänge kommen nicht hinein."""
        with self._lock:
            if not any(b is batch for b in self.batches):
                if not batch.get("dateien") and not batch.get("laufend"):
                    return
                self.batches.insert(0, batch)
            self._save()

    def discard_empty(self, batch: dict[str, Any]) -> None:
        with self._lock:
            if not batch.get("dateien") and any(b is batch for b in self.batches):
                self.batches = [b for b in self.batches if b is not batch]
                self._save()

    def get(self, batch_id: str) -> dict[str, Any] | None:
        return next((b for b in self.batches if b["id"] == batch_id), None)

    def mark_deleted(self, batch_id: str) -> None:
        with self._lock:
            for b in self.batches:
                if b["id"] == batch_id:
                    b["geloescht"] = datetime.now().astimezone().isoformat(timespec="seconds")
            self._save()


def download(client: ImmichClient, asset_id: str, fmt: str, video: bool, target: Path) -> tuple[Path, str | None]:
    """Medium in eine Datei laden. ``fmt`` „jpg“: Bilder als große JPG-Vorschau (zeigt jeder Browser; HEIC/RAW
    nicht), sonst Original. Gibt die Datei und – bei JPG – die passende Endung zurück."""
    if fmt == "jpg" and not video:
        for size in ("fullsize", "preview"):
            try:
                data, ctype = client.thumbnail(asset_id, size)
            except ImmichError:
                continue
            target.write_bytes(data)
            return target, EXT.get(ctype.split(";")[0].strip(), "jpg")
    client.download_original(asset_id, target)
    return target, None


def _write_index(ftp: ftplib.FTP, target: FtpTarget, folder: str, title: str, files: list[dict[str, Any]]) -> None:
    sub = posixpath.basename(folder)
    links = "\n".join(target.url(sub, f["name"]) or f["name"] for f in files) + "\n"
    ftp.storbinary(f"STOR {posixpath.join(folder, 'links.txt')}", io.BytesIO(links.encode()))
    ftp.storbinary(f"STOR {posixpath.join(folder, 'index.html')}", io.BytesIO(gallery_html(title, files).encode()))


def _connection_lost(exc: BaseException) -> bool:
    """Netz weg, Server hat aufgelegt, Zeitüberschreitung – dann lohnt ein neuer Anlauf. Eine Absage des Servers
    (5xx, z. B. keine Rechte) dagegen nicht."""
    return isinstance(exc, (OSError, EOFError, ftplib.error_temp, ftplib.error_reply)) and not isinstance(exc, ftplib.error_perm)


def upload_batch(target: FtpTarget, items: list[dict[str, Any]], fetch: Callable[[dict[str, Any], Path], tuple[Path, str | None]],
                 title: str, sub: str, previous: list[dict[str, Any]] | None = None,
                 now: datetime | None = None, progress: Callable[..., None] | None = None,
                 cancelled: Callable[[], bool] | None = None, batch: dict[str, Any] | None = None,
                 saved: Callable[[dict[str, Any]], None] | None = None, overwrite: set[str] | None = None) -> dict[str, Any]:
    """``items``: [{id, dateiname, typ}]; ``fetch`` lädt ein Medium in eine lokale Datei. Alles in den Ordner
    ``sub`` (je Event); ``previous``: dort schon hochgeladene Dateien – die Galerie zeigt alle. Ein Fehler bei
    einem Medium bricht nicht alles ab. ``progress(**felder)`` meldet den Stand je Datei und Block,
    ``cancelled()`` bricht nach der laufenden Datei ab (das bis dahin Hochgeladene bleibt samt Galerie).

    Damit nach einem Absturz oder Neustart nichts doppelt hochgeladen wird, steht jede Datei sofort nach dem
    Hochladen in ``batch`` und ``saved(batch)`` speichert ihn (``laufend`` nennt die Datei, die gerade übertragen
    wird – ein Rest davon darf beim nächsten Mal überschrieben werden: ``overwrite``). Reißt die Verbindung ab,
    gibt es einen neuen Anlauf; klappt der nicht, bleibt der Rest für das nächste Mal im Album."""
    report = progress or (lambda **_: None)
    save = saved or (lambda _b: None)
    now = now or datetime.now().astimezone()
    folder = posixpath.join(target.directory or "/", sub)
    batch = batch if batch is not None else {}
    batch.update({"id": batch.get("id") or uuid.uuid4().hex[:12], "zeit": now.isoformat(timespec="seconds"), "titel": title,
                  "event": title, "ordner": folder, "galerie": None, "dateien": [], "fehler": [], "unvollstaendig": True})
    files, errors, taken = batch["dateien"], batch["fehler"], {"index.html", "links.txt"}
    conn = [target.connect()]

    def reconnect() -> bool:
        try:
            conn[0].close()
        except (OSError, ftplib.Error):
            pass
        try:
            conn[0] = target.connect()
            return True
        except UploadError as exc:
            log.warning("Neu verbinden fehlgeschlagen: %s", exc)
            return False

    try:
        _makedirs(conn[0], folder)
        try:  # was schon im Ordner liegt, nicht überschreiben (außer Reste eines abgebrochenen Durchgangs)
            taken |= {posixpath.basename(n).lower() for n in conn[0].nlst(folder)}
        except ftplib.error_perm:
            pass
        taken -= {n.lower() for n in (overwrite or ())}
        with tempfile.TemporaryDirectory(prefix="pflege-upload-") as tmp:
            for nr, it in enumerate(items, 1):
                if cancelled and cancelled():
                    break
                report(datei=it.get("dateiname"), nr=nr, schritt="aus Immich holen", gesendet=0, groesse=0)
                try:
                    path, ext = fetch(it, Path(tmp) / uuid.uuid4().hex)
                except (ImmichError, OSError) as exc:
                    errors.append({"asset": it["id"], "dateiname": it.get("dateiname"), "fehler": str(exc)})
                    report(fehler=len(errors))
                    log.warning("Aus Immich holen %s fehlgeschlagen: %s", it.get("dateiname"), exc)
                    continue
                name = it["dateiname"] if not ext else it["dateiname"].rpartition(".")[0] + "." + ext
                name = safe_name(name or it["id"], taken)
                size = path.stat().st_size
                batch["laufend"] = name
                save(batch)
                gone = False
                for attempt in (1, 2):
                    sent = [0]

                    def block(data: bytes, sent=sent, size=size) -> None:
                        sent[0] += len(data)
                        report(schritt="hochladen", gesendet=sent[0], groesse=size)

                    report(datei=name, schritt="hochladen" if attempt == 1 else "neuer Anlauf", gesendet=0, groesse=size)
                    try:
                        with open(path, "rb") as fh:
                            conn[0].storbinary(f"STOR {posixpath.join(folder, name)}", fh, callback=block)
                    except (OSError, EOFError, ftplib.Error) as exc:
                        if attempt == 1 and _connection_lost(exc) and reconnect():
                            log.info("Verbindung weg bei %s (%s) – neuer Anlauf", name, exc)
                            continue
                        errors.append({"asset": it["id"], "dateiname": it.get("dateiname"), "fehler": str(exc)})
                        report(fehler=len(errors))
                        log.warning("Hochladen %s fehlgeschlagen: %s", name, exc)
                        gone = _connection_lost(exc)
                        break
                    files.append({"asset": it["id"], "name": name, "groesse": size, "bild": it.get("typ") != "video",
                                  "url": target.url(sub, name)})
                    break
                path.unlink(missing_ok=True)
                batch.pop("laufend", None)
                save(batch)
                if gone:  # Server nicht mehr erreichbar – der Rest wartet im Album aufs nächste Mal
                    batch["abgebrochen"] = "Verbindung zum FTP-Server verloren"
                    break
        if files:
            try:
                _write_index(conn[0], target, folder, title, (previous or []) + files)
            except (OSError, EOFError, ftplib.Error) as exc:
                if not (_connection_lost(exc) and reconnect()):
                    raise
                _write_index(conn[0], target, folder, title, (previous or []) + files)
            batch["galerie"] = target.url(sub, "index.html")
    except (OSError, EOFError, ftplib.Error) as exc:
        if files:  # Hochgeladenes nicht vergessen – die Galerie schreibt der nächste Durchgang
            batch["galerie_fehlt"] = True
            batch["abgebrochen"] = f"FTP: {exc}"
            batch.pop("unvollstaendig", None)
            save(batch)
            log.warning("Galerie für %s nicht geschrieben: %s", folder, exc)
            return batch
        raise UploadError(f"FTP: {exc}") from exc
    finally:
        try:
            conn[0].quit()
        except (OSError, EOFError, AttributeError, ftplib.Error):  # AttributeError: Verbindung schon zu
            conn[0].close()
    batch.pop("unvollstaendig", None)
    batch.pop("galerie_fehlt", None)
    save(batch)
    return batch


def repair_folder(target: FtpTarget, folder: str, title: str, files: list[dict[str, Any]], partial: list[str]) -> None:
    """Nach einem abgebrochenen Durchgang: halb übertragene Dateien löschen und die Galerie neu schreiben."""
    ftp = target.connect()
    try:
        for name in partial:
            try:
                ftp.delete(posixpath.join(folder, name))
            except ftplib.error_perm:
                pass  # gab es gar nicht
        if files:
            _write_index(ftp, target, folder, title, files)
    except (OSError, EOFError, ftplib.Error) as exc:
        raise UploadError(f"FTP: {exc}") from exc
    finally:
        try:
            ftp.quit()
        except (OSError, EOFError, ftplib.Error):
            ftp.close()


def delete_batch(target: FtpTarget, batch: dict[str, Any], remaining: list[dict[str, Any]] | None = None) -> int:
    """Dateien eines Durchgangs vom Server löschen. Liegen im Ordner noch andere Durchgänge (``remaining``),
    wird die Galerie für sie neu geschrieben, sonst samt Ordner gelöscht."""
    ftp = target.connect()
    n = 0
    try:
        for name in [f["name"] for f in batch["dateien"]] + ([] if remaining else ["index.html", "links.txt"]):
            try:
                ftp.delete(posixpath.join(batch["ordner"], name))
                n += 1
            except ftplib.error_perm:
                pass  # schon weg
        if remaining:
            _write_index(ftp, target, batch["ordner"], batch.get("event") or batch["titel"], remaining)
        else:
            try:
                ftp.rmd(batch["ordner"])
            except ftplib.error_perm:
                pass
    finally:
        try:
            ftp.quit()
        except (OSError, ftplib.Error):
            ftp.close()
    return n


def test_target(target: FtpTarget) -> dict[str, Any]:
    """Anmelden, Zielordner anlegen, Probedatei schreiben und löschen."""
    ftp = target.connect()
    try:
        _makedirs(ftp, target.directory or "/")
        probe = posixpath.join(target.directory or "/", f".pflege-test-{uuid.uuid4().hex[:6]}.txt")
        ftp.storbinary(f"STOR {probe}", io.BytesIO(b"immich-pflege"))
        ftp.delete(probe)
        welcome = ftp.getwelcome()
    except ftplib.Error as exc:
        raise UploadError(f"FTP: {exc}") from exc
    finally:
        try:
            ftp.quit()
        except (OSError, ftplib.Error):
            ftp.close()
    return {"ok": True, "server": welcome, "ordner": target.directory, "beispiel_link": target.url("Geburtstag_Oma", "index.html")}
