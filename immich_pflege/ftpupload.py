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
import hashlib
import html
import io
import json
import logging
import posixpath
import re
import secrets
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import httpx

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
    counter_salt: str = ""  # gesetzt: Zugriffe zählen (zaehler.php neben den Galerien)
    # je Galerie-Ordner (Pfad auf dem Server): {"ablauf": "JJJJ-MM-TT", "passwort": {salz, hash, token, cookie}}
    folder_options: dict[str, dict[str, Any]] = field(default_factory=dict)

    def options(self, folder: str) -> dict[str, Any]:
        return self.folder_options.get("/" + folder.strip("/")) or {}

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


PREVIEW_DIR = "vorschau"  # kleine Vorschaubilder je Datei (Kacheln, Standbild der Videos)
_VIEWABLE_IMG = ("jpg", "jpeg", "png", "webp", "gif", "avif")
_VIEWABLE_VID = ("mp4", "mov", "m4v", "webm")


def _size_text(b: int | None) -> str:
    if not b:
        return ""
    if b < 1048576:
        return f"{max(1, round(b / 1024))} KB"
    if b >= 1073741824:
        return f"{b / 1073741824:.1f} GB".replace(".", ",")
    return f"{b / 1048576:.1f} MB".replace(".", ",")


def _dur_text(sec: float | None) -> str:
    if not sec:
        return ""
    sec = int(round(sec))
    h, rest = divmod(sec, 3600)
    return f"{h}:{rest // 60:02d}:{rest % 60:02d}" if h else f"{rest // 60}:{rest % 60:02d}"


def _date_text(iso: str) -> str:
    try:
        return datetime.strptime(iso[:10], "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        return iso


PBKDF2_ROUNDS = 100_000  # wie in galerie_schutz.php
PROTECTED_PAGE = "index.php"
HTACCESS = ".htaccess"


def make_password(password: str) -> dict[str, str]:
    """Prüfwert für das Galerie-Passwort (das Passwort selbst wird nirgends gespeichert)."""
    salt = secrets.token_bytes(16)
    return {"salz": salt.hex(), "hash": hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ROUNDS).hex(),
            "token": secrets.token_hex(16), "cookie": "galerie_" + secrets.token_hex(4)}


def protected_php(pw: dict[str, str], expiry: str | None, title: str, page: str) -> bytes:
    """index.php: fragt nach dem Passwort und zeigt danach die Galerie."""
    src = (Path(__file__).parent / "galerie_schutz.php").read_text(encoding="utf-8")
    clean = lambda v: re.sub(r"[^A-Za-z0-9_-]", "", v or "")  # noqa: E731
    title_php = html.escape(title).replace("\\", "\\\\")
    for key, val in (("__ABLAUF__", clean(expiry)), ("__SALZ__", clean(pw["salz"])), ("__HASH__", clean(pw["hash"])),
                     ("__TOKEN__", clean(pw["token"])), ("__COOKIE__", clean(pw["cookie"])), ("__TITEL__", title_php)):
        src = src.replace(key, val)
    return (src + page).encode()


def redirect_html(title: str) -> str:
    """index.html einer geschützten Galerie: leitet zur Passwortabfrage (frühere Links bleiben gültig)."""
    t = html.escape(title)
    return (f'<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="robots" content="noindex">'
            f'<meta http-equiv="refresh" content="0; url={PROTECTED_PAGE}"><title>{t}</title></head>'
            f'<body><a href="{PROTECTED_PAGE}">{t} öffnen</a></body></html>')


def htaccess(pw: dict[str, str]) -> bytes:
    """Apache: Dateien der Galerie nur mit Freigabe-Cookie (andere Webserver ignorieren die Datei – dann
    schützt das Passwort nur die Seite, die Dateinamen kennt aber niemand ohne sie)."""
    cookie, token = re.sub(r"[^A-Za-z0-9_]", "", pw["cookie"]), re.sub(r"[^A-Za-z0-9]", "", pw["token"])
    return ("# immich-pflege: Galerie mit Passwort – Dateien nur nach Eingabe (Apache mit mod_rewrite)\n"
            "<IfModule mod_rewrite.c>\nRewriteEngine On\n"
            f"RewriteCond %{{HTTP_COOKIE}} !(^|;\\s*){cookie}={token}(;|$)\n"
            "RewriteRule !^(index\\.(php|html))?$ - [F]\n</IfModule>\n").encode()


def gallery_html(title: str, files: list[dict[str, Any]], counter_folder: str | None = None,
                 expiry: str | None = None, links: bool = True) -> str:
    """Galerie ohne externe Dateien: kleine Vorschaubilder als Kacheln, ein Klick öffnet den Bildbetrachter
    (Wischen, Pfeiltasten, Esc). Videos mit Standbild, ▶ und Länge. Unter jeder Kachel Größe und Download.
    Was kein Browser zeigt (HEIC/RAW), nur als Download. Ohne JavaScript führen die Kacheln zur Datei."""
    tiles, items = [], []
    for f in files:
        name = html.escape(f["name"])
        href = quote(f["name"])
        thumb = quote(f["vorschau"], safe="/") if f.get("vorschau") else None
        ext = f["name"].rpartition(".")[2].lower()
        size, dur = _size_text(f.get("groesse")), _dur_text(f.get("dauer_s"))
        info = " · ".join(x for x in (dur, size) if x)
        if f.get("bild") and ext in _VIEWABLE_IMG:
            items.append({"src": href, "typ": "bild", "name": f["name"], "info": info})
            tile = f'<a class="t" href="{href}" data-i="{len(items) - 1}"><img src="{thumb or href}" alt="{name}" loading="lazy"></a>'
        elif not f.get("bild") and ext in _VIEWABLE_VID:
            items.append({"src": href, "typ": "video", "name": f["name"], "poster": thumb, "info": info})
            inner = (f'<img src="{thumb}" alt="{name}" loading="lazy" onerror="this.remove()">' if thumb
                     else f'<video src="{href}#t=0.5" preload="metadata" muted playsinline></video>')
            badge = f'<span class="len">{dur}</span>' if dur else ""
            tile = f'<a class="t vid" href="{href}" data-i="{len(items) - 1}">{inner}<span class="play">▶</span>{badge}</a>'
        else:  # z. B. HEIC/RAW im Original: zeigt kaum ein Browser – als Download
            inner = f'<img src="{thumb}" alt="{name}" loading="lazy">' if thumb else f"<span>{name}</span>"
            tile = f'<a class="t file" href="{href}" download title="{name}">{inner}<span class="badge">⬇</span></a>'
        tiles.append(f'<figure>{tile}<figcaption><span title="{name}">{html.escape(info) or name}</span>'
                     f'<a class="dl" href="{href}" download="{name}" title="{name} herunterladen">⬇</a></figcaption></figure>')
    videos = sum(1 for f in files if not f.get("bild"))
    total = _size_text(sum(f.get("groesse") or 0 for f in files))
    head = " · ".join(x for x in (f'{len(files)} {"Datei" if len(files) == 1 else "Dateien"}',
                                  f'{videos} {"Video" if videos == 1 else "Videos"}' if videos else "", total) if x)
    if expiry:
        head += f" · verfügbar bis {_date_text(expiry)}"
    if links:
        head += ' · <a href="links.txt">alle Links</a>'
    data = json.dumps(items, ensure_ascii=False).replace("</", "<\\/")
    folder = json.dumps(counter_folder, ensure_ascii=False).replace("</", "<\\/")
    return f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>body{{margin:0;padding:12px;font-family:system-ui,sans-serif;background:#f6f7f9;color:#1b1d22}}
h1{{font-size:1.1rem}}.n{{font-size:.85rem;opacity:.7;margin:-6px 0 12px}}
.g{{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:10px 6px}}
.g figure{{margin:0;min-width:0}}.g a.t{{position:relative;display:block;aspect-ratio:1;overflow:hidden;border-radius:8px;background:#ddd}}
figcaption{{display:flex;align-items:center;gap:4px;font-size:.75rem;padding:3px 2px 0;opacity:.8}}
figcaption span{{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.dl{{color:inherit;text-decoration:none;font-size:1rem;padding:0 4px}}.n a{{color:inherit}}
.len{{position:absolute;right:6px;bottom:6px;color:#fff;background:rgba(0,0,0,.6);border-radius:4px;padding:1px 5px;font-size:.75rem}}
.g img,.g video{{width:100%;height:100%;object-fit:cover;display:block}}
.play,.badge{{position:absolute;display:flex;align-items:center;justify-content:center;color:#fff;background:rgba(0,0,0,.55);border-radius:50%}}
.play{{left:50%;top:50%;width:44px;height:44px;margin:-22px 0 0 -22px;font-size:18px;padding-left:3px;box-sizing:border-box}}
.badge{{right:6px;bottom:6px;width:28px;height:28px;font-size:14px}}
.file span:not(.badge){{display:flex;height:100%;align-items:center;justify-content:center;padding:8px;text-align:center;word-break:break-all;font-size:.8rem;color:#1b1d22}}
#lb{{position:fixed;inset:0;background:rgba(0,0,0,.94);display:none;flex-direction:column;z-index:9;color:#fff}}
#lb.on{{display:flex}}#lb .st{{flex:1;display:flex;align-items:center;justify-content:center;min-height:0;touch-action:pan-y}}
#lb img,#lb video{{max-width:100%;max-height:100%;object-fit:contain}}
#lb .bar{{display:flex;align-items:center;gap:12px;padding:10px 12px;font-size:.9rem}}#lb .bar span{{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
#lb button,#lb .bar a{{background:rgba(255,255,255,.15);color:#fff;border:0;border-radius:8px;padding:8px 12px;font-size:1rem;text-decoration:none;cursor:pointer}}
#lb .nav{{position:absolute;top:50%;transform:translateY(-50%);font-size:1.6rem;padding:14px 10px}}#lb .p{{left:6px}}#lb .x{{right:6px}}
@media (prefers-color-scheme: dark){{body{{background:#14161a;color:#e8eaee}}.g a.t{{background:#2a2e36}}.file span:not(.badge){{color:#e8eaee}}}}</style>
</head><body><h1>{html.escape(title)}</h1><p class="n">{head}</p>
<div class="g">{"".join(tiles)}</div>
<div id="lb" role="dialog" aria-modal="true"><div class="bar"><span id="lbn"></span><a id="lbd" download>⬇ Laden</a><button id="lbc" aria-label="Schließen">✕</button></div>
<div class="st" id="lbs"></div><button class="nav p" id="lbp" aria-label="Zurück">‹</button><button class="nav x" id="lbx" aria-label="Weiter">›</button></div>
<script>
const L={data},O={folder};let i=0;const seen=new Set();
function z(t,f){{if(!O)return;const k=t+"|"+(f||"");if(seen.has(k))return;seen.add(k);
const u="../{COUNTER_FILE}?o="+encodeURIComponent(O)+"&t="+t+(f?"&f="+encodeURIComponent(f):"");
try{{if(!(navigator.sendBeacon&&navigator.sendBeacon(u)))fetch(u,{{keepalive:true}});}}catch(e){{}}}}
z("seite");
document.addEventListener("click",e=>{{const a=e.target.closest("a[download]");if(a&&a.getAttribute("href"))z("laden",decodeURIComponent(a.getAttribute("href")));}});const $=(id)=>document.getElementById(id),lb=$("lb"),st=$("lbs");
function show(k){{i=(k+L.length)%L.length;const f=L[i];st.innerHTML="";let el;
if(f.typ==="video"){{el=document.createElement("video");el.controls=true;el.playsInline=true;el.autoplay=true;if(f.poster)el.poster=f.poster;
el.addEventListener("play",()=>z("abspielen",f.name));}}
else{{el=document.createElement("img");z("ansehen",f.name);}}el.src=f.src;el.alt=f.name;st.append(el);
$("lbn").textContent=(i+1)+" / "+L.length+" · "+f.name+(f.info?" · "+f.info:"");$("lbd").href=f.src;$("lbd").setAttribute("download",f.name);
lb.classList.add("on");if(L.length>1&&f.typ!=="video"){{const n=L[(i+1)%L.length];if(n.typ!=="video")new Image().src=n.src;}}}}
function close(){{lb.classList.remove("on");st.innerHTML="";}}
document.querySelectorAll(".g a.t[data-i]").forEach(a=>a.addEventListener("click",e=>{{e.preventDefault();show(+a.dataset.i);}}));
$("lbc").onclick=close;$("lbp").onclick=()=>show(i-1);$("lbx").onclick=()=>show(i+1);
document.addEventListener("keydown",e=>{{if(!lb.classList.contains("on"))return;if(e.key==="Escape")close();
else if(e.key==="ArrowLeft")show(i-1);else if(e.key==="ArrowRight")show(i+1);}});
let x0=null;st.addEventListener("touchstart",e=>{{x0=e.touches[0].clientX;}},{{passive:true}});
st.addEventListener("touchend",e=>{{if(x0===null)return;const d=e.changedTouches[0].clientX-x0;x0=null;if(Math.abs(d)>50)show(i+(d<0?1:-1));}});
</script></body></html>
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


COUNTER_FILE = "zaehler.php"  # im Zielordner, neben den Galerie-Ordnern
COUNTS_FILE = ".zugriffe.php"  # je Galerie-Ordner; beginnt mit <?php exit; ?> – im Browser nicht lesbar
_COUNTS_EMPTY = b"<?php exit; ?>\n{}"


def counter_php(salt: str) -> bytes:
    src = (Path(__file__).parent / "zaehler.php").read_text(encoding="utf-8")
    return src.replace("__SALZ__", re.sub(r"[^A-Za-z0-9]", "", salt)).encode()


def _ensure_counter(ftp: ftplib.FTP, target: FtpTarget, folder: str) -> None:
    """Zähl-Skript (einmal je Verbindung, so kommt auch eine neue Fassung an) und – falls noch nicht da – die
    Zähldatei des Ordners anlegen, beschreibbar für den Webserver."""
    if not getattr(ftp, "_pflege_zaehler", False):
        ftp.storbinary(f"STOR {posixpath.join(posixpath.dirname(folder.rstrip('/')) or '/', COUNTER_FILE)}",
                       io.BytesIO(counter_php(target.counter_salt)))
        ftp._pflege_zaehler = True  # type: ignore[attr-defined]
    path = posixpath.join(folder, COUNTS_FILE)
    try:
        ftp.voidcmd("TYPE I")
        ftp.size(path)
    except ftplib.Error:
        ftp.storbinary(f"STOR {path}", io.BytesIO(_COUNTS_EMPTY))
        try:
            ftp.sendcmd(f"SITE CHMOD 666 {path}")
        except ftplib.Error:
            pass  # nicht jeder Server kann das – meist gehören die Dateien ohnehin dem Webserver-Benutzer


def _write_index(ftp: ftplib.FTP, target: FtpTarget, folder: str, title: str, files: list[dict[str, Any]]) -> None:
    sub = posixpath.basename(folder)
    counting = bool(target.counter_salt)
    if counting:
        try:
            _ensure_counter(ftp, target, folder)
        except ftplib.error_perm as exc:
            log.warning("Zähler in %s nicht angelegt: %s", folder, exc)
    opts = target.options(folder)
    pw, expiry = opts.get("passwort"), opts.get("ablauf")
    page = gallery_html(title, files, sub if counting else None, expiry=expiry, links=not pw)

    def put(name: str, data: bytes) -> None:
        ftp.storbinary(f"STOR {posixpath.join(folder, name)}", io.BytesIO(data))

    def drop(*names: str) -> None:
        for name in names:
            try:
                ftp.delete(posixpath.join(folder, name))
            except ftplib.error_perm:
                pass  # gab es nicht

    if pw:  # Passwort: Galerie steckt in index.php, index.html leitet dorthin, keine Linkliste
        put(PROTECTED_PAGE, protected_php(pw, expiry, title, page))
        put(HTACCESS, htaccess(pw))
        put("index.html", redirect_html(title).encode())
        drop("links.txt")
        return
    links = "\n".join(target.url(sub, f["name"]) or f["name"] for f in files) + "\n"
    put("links.txt", links.encode())
    put("index.html", page.encode())
    if opts:  # Ordner mit Einstellungen: ein früheres Passwort ggf. wieder entfernen
        drop(PROTECTED_PAGE, HTACCESS)


def read_counts(target: FtpTarget, folders: list[str]) -> dict[str, dict[str, Any]]:
    """Zugriffe je Galerie-Ordner (per FTP aus .zugriffe.php). Besucher nur als Anzahl."""
    out: dict[str, dict[str, Any]] = {}
    ftp = target.connect()
    try:
        for folder in folders:
            buf = io.BytesIO()
            try:
                ftp.retrbinary(f"RETR {posixpath.join(folder, COUNTS_FILE)}", buf.write)
            except ftplib.error_perm:
                continue  # (noch) keine Zugriffe gezählt
            raw = buf.getvalue().decode("utf-8", "replace")
            try:
                d = json.loads(raw.split("\n", 1)[1] if "\n" in raw else raw) or {}
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            out[folder] = {"seitenaufrufe": int(d.get("seite") or 0), "besucher": len(d.get("besucher") or {}),
                           "zuletzt": d.get("zuletzt"), "dateien": d.get("dateien") or {}}
    except (OSError, EOFError, ftplib.Error) as exc:
        raise UploadError(f"FTP: {exc}") from exc
    finally:
        try:
            ftp.quit()
        except (OSError, EOFError, AttributeError, ftplib.Error):
            ftp.close()
    return out


def _connection_lost(exc: BaseException) -> bool:
    """Netz weg, Server hat aufgelegt, Zeitüberschreitung – dann lohnt ein neuer Anlauf. Eine Absage des Servers
    (5xx, z. B. keine Rechte) dagegen nicht."""
    return isinstance(exc, (OSError, EOFError, ftplib.error_temp, ftplib.error_reply)) and not isinstance(exc, ftplib.error_perm)


INDEX_EVERY = 10  # Galerie während des Hochladens alle 10 Dateien bzw. 10 Sekunden neu schreiben


def _upload_thumb(ftp: ftplib.FTP, thumb: Callable[[dict[str, Any]], tuple[bytes, str]], it: dict[str, Any],
                  folder: str, name: str, dir_exists: bool) -> str | None:
    """Kleines Vorschaubild nach ``vorschau/<name>.<webp|jpg>`` – fehlt es, zeigt die Galerie das große Bild."""
    try:
        data, ctype = thumb(it)
        ext = next((e for k, e in (("webp", "webp"), ("png", "png"), ("svg", "svg"), ("avif", "avif")) if k in ctype), "jpg")
        rel = f"{PREVIEW_DIR}/{name}.{ext}"
        if not dir_exists:
            _makedirs(ftp, posixpath.join(folder, PREVIEW_DIR))
        ftp.storbinary(f"STOR {posixpath.join(folder, rel)}", io.BytesIO(data))
        return rel
    except (ImmichError, OSError, EOFError, ftplib.Error) as exc:  # Verbindung weg: merkt die nächste Datei
        log.info("Vorschaubild für %s fehlt: %s", name, exc)
        return None


def upload_batch(target: FtpTarget, items: list[dict[str, Any]], fetch: Callable[[dict[str, Any], Path], tuple[Path, str | None]],
                 title: str, sub: str, previous: list[dict[str, Any]] | None = None,
                 now: datetime | None = None, progress: Callable[..., None] | None = None,
                 cancelled: Callable[[], bool] | None = None, batch: dict[str, Any] | None = None,
                 saved: Callable[[dict[str, Any]], None] | None = None, overwrite: set[str] | None = None,
                 thumb: Callable[[dict[str, Any]], tuple[bytes, str]] | None = None) -> dict[str, Any]:
    """``items``: [{id, dateiname, typ}]; ``fetch`` lädt ein Medium in eine lokale Datei. Alles in den Ordner
    ``sub`` (je Event); ``previous``: dort schon hochgeladene Dateien – die Galerie zeigt alle. Ein Fehler bei
    einem Medium bricht nicht alles ab. ``progress(**felder)`` meldet den Stand je Datei und Block,
    ``cancelled()`` bricht nach der laufenden Datei ab (das bis dahin Hochgeladene bleibt samt Galerie).

    Damit nach einem Absturz oder Neustart nichts doppelt hochgeladen wird, steht jede Datei sofort nach dem
    Hochladen in ``batch`` und ``saved(batch)`` speichert ihn (``laufend`` nennt die Datei, die gerade übertragen
    wird – ein Rest davon darf beim nächsten Mal überschrieben werden: ``overwrite``). Reißt die Verbindung ab,
    gibt es einen neuen Anlauf; klappt der nicht, bleibt der Rest für das nächste Mal im Album.

    ``thumb(item)`` liefert ein kleines Vorschaubild (Kachel, Standbild bei Videos) für ``vorschau/``. Die
    Galerie entsteht schon nach der ersten Datei und wächst mit (alle INDEX_EVERY Dateien bzw. Sekunden) –
    der Link lässt sich also schon während des Hochladens verschicken."""
    report = progress or (lambda **_: None)
    save = saved or (lambda _b: None)
    now = now or datetime.now().astimezone()
    folder = posixpath.join(target.directory or "/", sub)
    batch = batch if batch is not None else {}
    batch.update({"id": batch.get("id") or uuid.uuid4().hex[:12], "zeit": now.isoformat(timespec="seconds"), "titel": title,
                  "event": title, "ordner": folder, "galerie": None, "dateien": [], "fehler": [], "unvollstaendig": True})
    files, errors, taken = batch["dateien"], batch["fehler"], {"index.html", "links.txt", PROTECTED_PAGE, HTACCESS}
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
        made_preview_dir = False
        indexed = [-INDEX_EVERY, 0.0]  # [Dateien beim letzten Schreiben, Zeitpunkt] – erste Datei: gleich schreiben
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
                    entry = {"asset": it["id"], "name": name, "groesse": size, "bild": it.get("typ") != "video",
                             "url": target.url(sub, name)}
                    if it.get("dauer_s"):
                        entry["dauer_s"] = it["dauer_s"]
                    if thumb:
                        entry_thumb = _upload_thumb(conn[0], thumb, it, folder, name, made_preview_dir)
                        if entry_thumb:
                            entry["vorschau"] = entry_thumb
                            made_preview_dir = True
                    files.append(entry)
                    break
                path.unlink(missing_ok=True)
                batch.pop("laufend", None)
                save(batch)
                if files and not gone and (len(files) - indexed[0] >= INDEX_EVERY or time.monotonic() - indexed[1] >= INDEX_EVERY):
                    try:  # Galerie schon jetzt (bzw. wieder) schreiben – ein Fehler hier stört das Hochladen nicht
                        _write_index(conn[0], target, folder, title, (previous or []) + files)
                        indexed[:] = [len(files), time.monotonic()]
                        batch["galerie"] = target.url(sub, "index.html")
                        report(galerie=batch["galerie"])
                    except (OSError, EOFError, ftplib.Error) as exc:
                        log.info("Galerie zwischendurch nicht geschrieben: %s", exc)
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


def refresh_folder(target: FtpTarget, folder: str, title: str, files: list[dict[str, Any]],
                   thumb: Callable[[dict[str, Any]], tuple[bytes, str]] | None = None) -> int:
    """Galerie neu schreiben, vorher fehlende Vorschaubilder nachladen (``files`` werden dabei ergänzt).
    Gibt die Zahl der nachgeladenen Vorschaubilder zurück."""
    ftp = target.connect()
    added, dir_ok = 0, False
    try:
        for f in files:
            if thumb and not f.get("vorschau"):
                rel = _upload_thumb(ftp, thumb, {"id": f["asset"], **f}, folder, f["name"], dir_ok)
                if rel:
                    f["vorschau"], dir_ok, added = rel, True, added + 1
        _write_index(ftp, target, folder, title, files)
    except (OSError, EOFError, ftplib.Error) as exc:
        raise UploadError(f"FTP: {exc}") from exc
    finally:
        try:
            ftp.quit()
        except (OSError, EOFError, AttributeError, ftplib.Error):
            ftp.close()
    return added


def delete_batch(target: FtpTarget, batch: dict[str, Any], remaining: list[dict[str, Any]] | None = None) -> int:
    """Dateien eines Durchgangs vom Server löschen. Liegen im Ordner noch andere Durchgänge (``remaining``),
    wird die Galerie für sie neu geschrieben, sonst samt Ordner gelöscht."""
    ftp = target.connect()
    n = 0
    try:
        main = {f["name"] for f in batch["dateien"]}
        extra = [f["vorschau"] for f in batch["dateien"] if f.get("vorschau")] + ([] if remaining else ["index.html", "links.txt", COUNTS_FILE, PROTECTED_PAGE, HTACCESS])
        for name in [*main, *extra]:
            try:
                ftp.delete(posixpath.join(batch["ordner"], name))
                n += name in main
            except ftplib.error_perm:
                pass  # schon weg
        if remaining:
            _write_index(ftp, target, batch["ordner"], batch.get("event") or batch["titel"], remaining)
        else:
            for d in (posixpath.join(batch["ordner"], PREVIEW_DIR), batch["ordner"]):
                try:
                    ftp.rmd(d)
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
    out = {"ok": True, "server": welcome, "ordner": target.directory, "beispiel_link": target.url("Geburtstag_Oma", "index.html")}
    if target.counter_salt:
        out["zaehler"] = test_counter(target)
    return out


def test_counter(target: FtpTarget) -> dict[str, Any]:
    """Zähl-Skript ablegen und über die Web-Adresse aufrufen: läuft dort PHP, und darf es schreiben?"""
    if not target.public_url:
        return {"ok": False, "grund": "Ohne Web-Adresse lässt sich der Zähler nicht prüfen"}
    ftp = target.connect()
    try:
        ftp.storbinary(f"STOR {posixpath.join(target.directory or '/', COUNTER_FILE)}", io.BytesIO(counter_php(target.counter_salt)))
    except ftplib.Error as exc:
        return {"ok": False, "grund": f"Zähl-Skript nicht abgelegt: {exc}"}
    finally:
        try:
            ftp.quit()
        except (OSError, EOFError, AttributeError, ftplib.Error):
            ftp.close()
    url = target.public_url.rstrip("/") + f"/{COUNTER_FILE}?test=1"
    try:
        resp = httpx.get(url, timeout=10, follow_redirects=True)
        data = resp.json() if resp.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        data = None
    if not isinstance(data, dict) or not data.get("ok"):
        return {"ok": False, "grund": "Der Webserver führt kein PHP aus (oder die Web-Adresse stimmt nicht) – gezählt wird dann nicht"}
    if not data.get("schreiben"):
        return {"ok": False, "php": data.get("php"), "grund": "PHP läuft, darf aber im Ordner nicht schreiben – bitte Schreibrechte für den Webserver geben"}
    return {"ok": True, "php": data.get("php")}
