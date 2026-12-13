"""FastAPI-Anwendung: JSON-API (auch für n8n), Vorschaubild-Proxy und Oberfläche.

Start: uvicorn immich_pflege.web.app:create_app --factory --host 0.0.0.0 --port 2222
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from contextlib import asynccontextmanager
import re
import threading
import time
from pathlib import Path
from urllib.parse import quote
from typing import Any, Literal, Mapping, Optional

import httpx
from fastapi import Body, FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import __version__
from ..client import ImmichClient
from ..config import ConfigError, Settings, normalize_url, update_settings
from ..logsetup import setup_logging
from ..report import ReportError, Reporter, build_text
from ..rules import RuleError, example_rules, read_rules_raw, save_rules
from ..access import AccessWatch
from ..health import Health
from ..mqtt import MqttBridge, health_state
from ..service import ActionError, ImmichError, NotConfigured, Pflege, check_server
from ..scheduler import AutoScan
from ..updater import BUSY, Updater
from ..version import Version
from .auth import COOKIE, RENEW_BELOW_S, Sessions, basic_credentials

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
HELP = Path(__file__).parent.parent / "hilfe"
HELP_TOPICS = ("duplikate", "ohne-ort", "aufraeumen", "alben", "tags", "personen", "vorgemerkt", "einstellungen")
UPLOAD_EVERY_S = 300  # automatisch hochladen: so oft ins Album schauen
SLOW_REQUEST_S = 2.0  # langsamere API-Aufrufe landen im Log
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
OPEN_PATHS = {"/healthz", "/login", "/api/login", "/api/logout", "/favicon.ico", "/sw.js"}
OPEN_PREFIXES = ("/static/",)


class ScanRequest(BaseModel):
    wait: bool = True
    full: bool = False  # vollständig statt nur Änderungen


class GroupSelection(BaseModel):
    id: str
    keep: Optional[str] = None
    alle: bool = False  # keins behalten – alle weg (Schutzregeln gelten weiter)


class DuplicatesApply(BaseModel):
    action: Literal["album", "papierkorb"]
    groups: Optional[list[GroupSelection]] = None
    all: bool = False
    art: Optional[Literal["identisch", "sehr_wahrscheinlich", "format", "bearbeitung", "raw_paar", "messenger", "serie", "aehnlich"]] = None
    monat: Optional[str] = None
    benutzeruebergreifend: bool = False
    confirm: Optional[str] = None
    dry_run: bool = False


class Place(BaseModel):
    breite: float = Field(ge=-90, le=90)
    laenge: float = Field(ge=-180, le=180)
    name: Optional[str] = None


class StageDuplicates(BaseModel):
    action: Literal["album", "papierkorb"]
    groups: Optional[list[GroupSelection]] = None
    all: bool = False
    art: Optional[Literal["identisch", "sehr_wahrscheinlich", "format", "bearbeitung", "raw_paar", "messenger", "serie", "aehnlich"]] = None
    monat: Optional[str] = None
    benutzeruebergreifend: bool = False


class StageDuplicateStacks(BaseModel):
    groups: Optional[list[GroupSelection]] = None  # keep = liegt oben
    all: bool = False  # alle Serienbild-Gruppen


class PeopleMergeItem(BaseModel):
    benutzer: str
    behalten: str
    ids: list[str] = Field(min_length=1)


class PeopleMerge(BaseModel):
    eintraege: list[PeopleMergeItem] = Field(min_length=1)


class UploadRequest(BaseModel):
    ordner: Optional[list[str]] = None  # nur diese Events (Ordnernamen); ohne = alle
    warten: bool = False  # true: erst antworten, wenn alles oben ist (n8n); sonst im Hintergrund


class GalleryProtection(BaseModel):
    ablauf: Optional[str] = None  # JJJJ-MM-TT, "" = läuft nicht ab
    ablauf_tage: Optional[int] = None  # ab heute; 0 = läuft nicht ab (hat Vorrang vor ablauf)
    passwort: Optional[str] = Field(None, max_length=200)  # neues Passwort; None = unverändert
    passwort_entfernen: bool = False


class IdList(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=5000)


class AutoStage(BaseModel):
    arten: list[Literal["orte", "identisch", "messenger", "bearbeitung", "serien"]]
    aktion: Literal["album", "papierkorb"] = "album"


class StagedApply(BaseModel):
    ids: Optional[list[str]] = None
    confirm: Optional[str] = None


class DuplicatesIgnore(BaseModel):
    groups: list[str]
    undo: bool = False


# Herkunft eines Mediums ohne Ort (siehe location.HERKUNFT)
Herkunft = Literal["kamera", "dokument", "messenger", "ohne_kamera", "screenshot"]


class NoLocationApply(BaseModel):
    ids: list[str] = Field(default_factory=list)
    series: list[str] = Field(default_factory=list)
    min_confidence: Optional[Literal["niedrig", "mittel", "hoch"]] = None
    place: Optional[Place] = None
    ort: Optional[str] = None
    monat: Optional[str] = None
    herkunft: Optional[Herkunft] = None  # nur Medien dieser Herkunft
    benutzer: Optional[str] = None  # nur Medien dieses Benutzers
    sicherheit: Optional[Literal["niedrig", "mittel", "hoch"]] = None  # nur genau diese Sicherheit
    label: Optional[str] = None  # nur beim Vormerken: Titel in der Liste
    max_hours: Optional[float] = Field(default=None, gt=0, le=48)


class TagsApply(BaseModel):
    rules: Optional[list[str]] = None


class AlbumCareStage(BaseModel):
    id: str
    aktion: Literal["zusammenfuehren", "loeschen", "titelbild"]
    ziel: Optional[str] = None
    loeschen: bool = True  # beim Zusammenführen die übrigen Alben löschen
    titelbild: Optional[str] = None  # eigene Wahl statt des Vorschlags


class StackStage(BaseModel):
    album: str
    ids: Optional[list[str]] = None  # ohne = alle Vorschläge
    ganz: bool = False
    oben: Optional[dict[str, str]] = None
    aus_album: bool = False


class CleanupStage(BaseModel):
    action: Literal["album", "papierkorb", "stapel"]
    ids: Optional[list[str]] = None
    kategorie: Optional[str] = None
    keep: Optional[dict[str, str]] = None
    ohne: Optional[dict[str, list[str]]] = None  # nur „stapel“: diese Bilder je Eintrag nicht in den Stapel …
    weg: Literal["album", "papierkorb"] = "album"  # … sondern dorthin


class CleanupKeep(BaseModel):
    ids: list[str]
    undo: bool = False


class TimeSelection(BaseModel):
    id: str
    minuten: Optional[int] = Field(None, ge=-60 * 24 * 365 * 100, le=60 * 24 * 365 * 100)
    ziel: Optional[str] = None
    ohne: Optional[list[str]] = None  # Medien des Eintrags, die bleiben, wie sie sind


class TimeStage(BaseModel):
    eintraege: list[TimeSelection]


class TrashRestore(BaseModel):
    ids: Optional[list[str]] = None  # ohne = alle


class SuggestionStage(BaseModel):
    ids: list[str]


class SmartHide(BaseModel):
    tag: str
    ids: list[str]
    undo: bool = False


class SuggestionSelection(BaseModel):
    ohne: list[str] = Field(default_factory=list)  # abgewählte Medien
    aktion: Literal["tag", "archiv"] = "tag"


class SmartStage(BaseModel):
    tag: str = Field(max_length=200)
    ids: list[str]
    begriff: Optional[str] = None


class ArchiveStage(BaseModel):
    vorschlag: Optional[str] = None  # Vorschlag aus den Daten (Screenshots, WhatsApp …)
    ids: Optional[list[str]] = None  # oder einzelne Medien (z. B. aus der KI-Suche)
    label: Optional[str] = Field(None, max_length=200)


class SuggestionHide(BaseModel):
    ids: list[str]
    undo: bool = False


class TripSelection(BaseModel):
    id: str
    album: Optional[str] = None  # weglassen = Vorschlag, null = neues Album, sonst Album-ID
    name: Optional[str] = Field(None, max_length=200)
    ohne: Optional[list[str]] = None  # einzeln abgewählte Medien


class AlbumsApply(BaseModel):
    trips: list[TripSelection]


class FolderSelection(BaseModel):
    id: str
    name: Optional[str] = Field(None, max_length=200)
    album: Optional[str] = None  # weglassen = Vorschlag, null = neues Album
    sync: bool = False  # neue Dateien nach jedem Einlesen automatisch hinzufügen
    ohne: Optional[list[str]] = None  # abgewählte Medien (bleiben auch beim Abgleich draußen)


class FoldersStage(BaseModel):
    ordner: list[FolderSelection]


class AlbumsIgnore(BaseModel):
    trips: list[str]
    undo: bool = False


class UpdaterApply(BaseModel):
    bereit: str


class LoginRequest(BaseModel):
    benutzer: str
    passwort: str
    angemeldet_bleiben: bool = True


class RulesSave(BaseModel):
    regeln: Optional[list[dict[str, Any]]] = None
    yaml: Optional[str] = None


ASSET_RE = re.compile(r'((?:/|)static/(app(?:-[a-z]+)?\.(?:css|js)))"')


def asset_version(name: str) -> str:
    """Kurzer Inhalts-Hash – ändert sich mit jeder neuen Fassung der Datei."""
    try:
        return hashlib.sha1((STATIC / name).read_bytes()).hexdigest()[:10]
    except OSError:
        return __version__


def page(name: str) -> Response:
    """HTML-Seite mit ``?v=<Hash>`` an Stylesheet und Skript: nach einem Update holt der Browser sicher die
    neuen Dateien, statt eine alte app.css aus dem Zwischenspeicher mit der neuen Seite zu mischen."""
    html = (STATIC / name).read_text(encoding="utf-8")
    html = ASSET_RE.sub(lambda m: f'{m.group(1)}?v={asset_version(m.group(2))}"', html)
    return Response(html, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


def create_app(env: Mapping[str, str] | None = None, http: httpx.Client | None = None,
               ext_http: httpx.Client | None = None, version: Version | None = None,
               auto_scan_enabled: bool = True) -> FastAPI:
    """Parameter nur für Tests: ``env`` (Umgebung), ``http`` (Immich), ``ext_http`` (GitHub/n8n),
    ``version`` (Versionsquelle)."""
    first = Settings.load(env)
    setup_logging(first.log_file)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if auto_scan_enabled:
            app.state.auto_scan.start()
        app.state.service.warm_up_background()  # Zwischenspeicher laden und Tabs vorab berechnen
        app.state.mqtt.start()  # nur wenn eingeschaltet; ein fehlender Broker blockiert nichts
        yield
        await app.state.mqtt.stop()
        app.state.auto_scan.stop()

    app = FastAPI(title="immich-pflege", version=__version__, docs_url="/api/docs",
                  redoc_url=None, openapi_url="/api/openapi.json", lifespan=lifespan)
    # Album-Inhalte nach dem Einlesen im Hintergrund lesen (Tests: PFLEGE_ALBEN_HINTERGRUND=0)
    background_albums = (os.environ if env is None else env).get("PFLEGE_ALBEN_HINTERGRUND", "1") != "0"
    app.state.service = Pflege(first, http=http)
    app.state.service.background_albums = background_albums
    app.state.auto_scan = AutoScan(lambda: app.state.service)
    app.state.reporter = Reporter(lambda: app.state.service, http=ext_http)
    app.state.auto_scan.jobs += [app.state.reporter.tick, app.state.reporter.memories_tick]
    app.state.version = version or Version("", http=ext_http)
    sessions = Sessions(first.data_dir)

    def version_info() -> tuple[str, bool]:
        commit = (app.state.version.current() or {}).get("commit") or ""
        return (f"{__version__}+{commit[:7]}" if commit else __version__), app.state.version.update_available

    def start_scan_background(full: bool = False) -> bool:
        """Einlesen im Hintergrund starten (Oberfläche, Home-Assistant-Knopf). False: läuft schon/nicht eingerichtet."""
        service = svc()
        if not service.settings.configured or service.scanning:
            return False

        def run():
            try:
                service.scan(full=full)
            except ImmichError as exc:
                log.error("Einlesen fehlgeschlagen: %s", exc)

        app.state.scan_thread = threading.Thread(target=run, daemon=True)
        app.state.scan_thread.start()
        return True

    app.state.mqtt = MqttBridge(lambda: app.state.service, version_info, start_scan_background,
                                get_extra=lambda: health_state(app.state.health.result(), app.state.access.summary()))
    app.state.service.listeners.append(app.state.mqtt.trigger)

    def post_message(title: str, text: str, link: Optional[str] = None) -> None:
        app.state.reporter._post(title, text, click=link, link=link)

    def health_changed(changes: dict[str, Any]) -> None:
        for p in changes["neu"]:
            app.state.mqtt.publish_event("problem", id=p["id"], titel=p["titel"], text=p["text"])
        for p in changes["behoben"]:
            app.state.mqtt.publish_event("wieder_ok", id=p["id"], titel=p["titel"], text=p["text"])
        app.state.mqtt.trigger()

    def access_event(event_type: str, **data: Any) -> None:
        app.state.mqtt.publish_event(event_type, **data)
        app.state.mqtt.trigger()

    app.state.health = Health(lambda: app.state.service, notify=post_message, on_change=health_changed)
    app.state.access = AccessWatch(lambda: app.state.service, notify=post_message, on_event=access_event)
    app.state.auto_scan.jobs += [app.state.health.tick, app.state.access.tick]

    def configure_version(settings: Settings) -> None:
        v = app.state.version
        v.repo, v.token = settings.update_repo, settings.update_github_token
        v.enabled = settings.update_check and bool(settings.update_repo)

    configure_version(first)
    if not first.configured:
        log.info("Noch nicht eingerichtet – bitte in der Oberfläche unter Einstellungen konfigurieren")

    def svc() -> Pflege:
        return app.state.service

    def reload_settings() -> Settings:
        old = svc()
        new = Settings.load(env)
        fresh = Pflege(new, http=http)
        fresh.background_albums = background_albums
        fresh.listeners = old.listeners  # z. B. MQTT bekommt weiter Bescheid
        if old._lib and new.immich_url == old.settings.immich_url and new.users == old.settings.users:
            fresh._lib = old._lib  # Bibliothek weiterverwenden, wenn sich Immich-Zugang nicht ändert
        app.state.service = fresh
        configure_version(new)
        mqtt_keys = ("mqtt_enabled", "mqtt_host", "mqtt_port", "mqtt_user", "mqtt_password", "mqtt_base_topic",
                     "mqtt_discovery_prefix", "public_url")
        if any(getattr(old.settings, k) != getattr(new, k) for k in mqtt_keys):
            app.state.mqtt.restart()  # neu verbinden bzw. ein-/ausschalten
        else:
            app.state.mqtt.trigger()
        return new

    def set_session_cookie(response: Response, request: Request, settings: Settings, remember: bool) -> None:
        value, max_age = sessions.issue(settings, remember)
        response.set_cookie(COOKIE, value, max_age=max_age, httponly=True, samesite="lax",
                            secure=request.url.scheme == "https", path="/")

    def client_id(request: Request) -> str:
        return request.client.host if request.client else "?"

    @app.middleware("http")
    async def log_slow(request: Request, call_next):
        started = time.monotonic()
        response = await call_next(request)
        took = time.monotonic() - started
        if took > SLOW_REQUEST_S and request.url.path.startswith("/api/"):
            log.info("Langsam: %s %s – %.1f s", request.method, request.url.path, took)
        return response

    @app.middleware("http")
    async def require_login(request: Request, call_next):
        settings = svc().settings
        path = request.url.path
        if not settings.auth_enabled or path in OPEN_PATHS or path.startswith(OPEN_PREFIXES):
            return await call_next(request)
        session = sessions.check(request.cookies.get(COOKIE), settings)
        if session:
            response = await call_next(request)
            if session.get("r") and session["exp"] - time.time() < RENEW_BELOW_S:
                set_session_cookie(response, request, settings, True)  # gleitend verlängern
            return response
        # Basic Auth für n8n, curl & Co.
        creds = basic_credentials(request.headers.get("authorization"))
        if creds:
            client = client_id(request)
            if sessions.locked(client):
                return JSONResponse({"fehler": "Zu viele Fehlversuche – bitte kurz warten"}, 429)
            if settings.check_login(*creds):
                sessions.succeeded(client)
                return await call_next(request)
            sessions.failed(client)
        # Oberfläche: zur Anmeldeseite; API: 401 (Basic-Challenge nur für fremde Clients,
        # damit der Browser kein eigenes Anmeldefenster öffnet)
        if request.method == "GET" and "text/html" in request.headers.get("accept", "") \
                and not path.startswith("/api/"):
            target = path + (f"?{request.url.query}" if request.url.query else "")
            return RedirectResponse(f"/login?next={quote(target)}", status_code=303)
        headers = {} if request.headers.get("x-requested-with") == "pflege" else \
            {"WWW-Authenticate": 'Basic realm="immich-pflege", charset="UTF-8"'}
        return JSONResponse({"fehler": "Anmeldung erforderlich", "anmeldung": True}, 401, headers=headers)

    @app.exception_handler(ImmichError)
    async def immich_error(_: Request, exc: ImmichError):
        log.error("Immich-Fehler: %s", exc)
        return JSONResponse({"fehler": str(exc)}, status_code=502)

    @app.exception_handler(RuleError)
    async def rule_error(_: Request, exc: RuleError):
        return JSONResponse({"fehler": "Regeln fehlerhaft", "details": exc.errors}, status_code=422)

    @app.exception_handler(NotConfigured)
    async def not_configured(_: Request, exc: NotConfigured):
        return JSONResponse({"fehler": str(exc), "einrichtung": True}, status_code=409)

    @app.exception_handler(ActionError)
    async def action_error(_: Request, exc: ActionError):
        return JSONResponse({"fehler": str(exc)}, status_code=400)

    @app.exception_handler(ConfigError)
    async def config_error(_: Request, exc: ConfigError):
        return JSONResponse({"fehler": "Einstellungen ungültig", "details": str(exc).split("\n")},
                            status_code=422)

    # ------------------------------------------------------------ Basis
    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return {"ok": True, "version": __version__}

    @app.get("/api/status")
    def status(server: bool = True):
        return {**svc().status(check_server=server), "auto_einlesen": app.state.auto_scan.info()}

    @app.post("/api/scan")
    def scan(body: Optional[ScanRequest] = None):
        body = body or ScanRequest()
        service = svc()
        if not body.wait:
            if not service.settings.configured:
                raise NotConfigured()
            if not start_scan_background(body.full):
                return JSONResponse({"gestartet": False, "grund": "Einlesen läuft bereits"}, 409)
            return JSONResponse({"gestartet": True}, 202)
        lib = service.scan(full=body.full)
        return {"stand": lib.scanned_at, "dauer_s": lib.duration_s, "nur_aenderungen": lib.incremental,
                **lib.counts(), "warnungen": lib.warnings}

    # ------------------------------------------------------------ Anmeldung
    @app.get("/login", include_in_schema=False)
    def login_page(request: Request):
        settings = svc().settings
        if not settings.auth_enabled or sessions.check(request.cookies.get(COOKIE), settings):
            return RedirectResponse("/", status_code=303)
        return page("login.html")

    @app.post("/api/login")
    async def login(body: LoginRequest, request: Request):
        settings = svc().settings
        if not settings.auth_enabled:
            return {"ok": True}
        client = client_id(request)
        wait = sessions.locked(client)
        if wait:
            return JSONResponse({"fehler": f"Zu viele Fehlversuche – bitte {wait // 60 + 1} Minuten warten"}, 429)
        if not settings.check_login(body.benutzer.strip(), body.passwort):
            sessions.failed(client)
            await asyncio.sleep(1)  # Raten bremsen
            log.warning("Fehlgeschlagene Anmeldung von %s", client)
            return JSONResponse({"fehler": "Benutzername oder Passwort falsch"}, 401)
        sessions.succeeded(client)
        response = JSONResponse({"ok": True})
        set_session_cookie(response, request, settings, body.angemeldet_bleiben)
        log.info("Anmeldung von %s", client)
        return response

    @app.post("/api/logout")
    def logout():
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, path="/")
        return response

    # ------------------------------------------------------- Einstellungen
    @app.get("/api/settings")
    def get_settings():
        return svc().settings.public()

    @app.put("/api/settings")
    def put_settings(request: Request, body: dict[str, Any] = Body(...)):
        before = svc().settings
        update_settings(before, body)
        new = reload_settings()
        log.info("Einstellungen gespeichert")
        login_changed = (new.auth_enabled, new.web_user) != (before.auth_enabled, before.web_user) or \
            bool(body.get("web_password"))
        response = JSONResponse({**new.public(), "login_geaendert": login_changed and new.auth_enabled})
        if login_changed and new.auth_enabled:
            # Wer den Login gerade selbst gesetzt hat, bleibt angemeldet
            set_session_cookie(response, request, new, True)
        return response

    @app.post("/api/selftest")
    def self_test():
        return {**svc().self_test(), "mqtt": app.state.mqtt.info()}

    @app.post("/api/settings/test")
    def test_settings(body: dict[str, Any] = Body(default_factory=dict)):
        current = svc().settings
        url = normalize_url(body["immich_url"]) if body.get("immich_url") else current.immich_url
        if not url:
            raise ActionError("Bitte zuerst die Adresse von Immich eintragen")
        users: dict[str, str] = {}
        if body.get("benutzer") is not None:
            for entry in body["benutzer"]:
                name = (entry.get("name") or "").strip().lower()
                key = (entry.get("key") or "").strip() or current.users.get(
                    (entry.get("alt") or name).lower(), "")
                if name and key:
                    users[name] = key
        else:
            users = dict(current.users)
        if not users:
            raise ActionError("Mindestens einen Benutzer mit API-Key eintragen")
        clients = {n: ImmichClient(url + "/api", k, n, http=http, timeout=15) for n, k in users.items()}
        svc()._key_warnings = None  # Rechte beim nächsten Blick auf die Startseite neu abfragen
        return {"immich_url": url, **check_server(clients)}

    # ------------------------------------------------- Update-Dienst (Host)
    def updater() -> Updater:
        return Updater(svc().settings.data_dir)

    @app.get("/api/updater")
    def updater_status():
        return updater().status()

    @app.post("/api/updater/prepare")
    def updater_prepare():
        u = updater()
        st = u.status()
        if not st["verfuegbar"]:
            raise ActionError("Update-Dienst auf dem Server ist nicht eingerichtet (updater/install.sh)")
        if st.get("phase") in BUSY:
            raise ActionError("Der Update-Dienst arbeitet gerade – bitte kurz warten")
        u.request("vorbereiten")
        return {**u.status(), "auftrag": "vorbereiten"}

    @app.post("/api/updater/apply")
    def updater_apply(body: UpdaterApply):
        u = updater()
        st = u.status()
        if not st["verfuegbar"]:
            raise ActionError("Update-Dienst auf dem Server ist nicht eingerichtet (updater/install.sh)")
        if st.get("phase") != "bereit" or not st.get("bereit"):
            raise ActionError("Es ist keine Version vorbereitet")
        if body.bereit != st["bereit"]:
            # „letzter Blick“: nur die Version starten, die angezeigt wurde
            raise ActionError("Inzwischen wurde eine andere Version vorbereitet – bitte neu laden und prüfen")
        u.request("umschalten")
        return {**u.status(), "auftrag": "umschalten"}

    # ---------------------------------------------------------- Version/Update
    @app.get("/api/version")
    def api_version():
        v = app.state.version
        if v.stale:  # höchstens stündlich, im Hintergrund – die Antwort wartet nicht auf GitHub
            threading.Thread(target=v.refresh, daemon=True).start()
        settings = svc().settings
        host = Updater(settings.data_dir).status()
        return {**v.get(), "update_available": v.update_available or host.get("phase") == "bereit",
                "update_moeglich": bool(settings.update_webhook_url), "dienst": host}

    @app.post("/api/version/check")
    def api_version_check():
        app.state.version.refresh(force=True)
        return api_version()

    @app.post("/api/version/update")
    def api_version_update():
        settings = svc().settings
        if not settings.update_webhook_url:
            raise ActionError("Kein Update-Webhook eingetragen (Einstellungen → Updates)")
        info = app.state.version.get()
        headers = {}
        if settings.update_webhook_header and settings.update_webhook_secret:
            headers[settings.update_webhook_header] = settings.update_webhook_secret
        payload = {"typ": "update", "von": info["current"].get("commit"),
                   "auf": (info.get("latest") or {}).get("commit")}
        try:
            if ext_http is not None:
                response = ext_http.post(settings.update_webhook_url, json=payload, headers=headers, timeout=20)
            else:
                response = httpx.post(settings.update_webhook_url, json=payload, headers=headers, timeout=20)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            log.error("Update-Webhook fehlgeschlagen: %s", exc)
            return JSONResponse({"ok": False, "fehler": f"n8n-Webhook nicht erreichbar oder abgelehnt: {exc}"}, 502)
        log.info("Update über n8n angestoßen (von %s)", payload["von"])
        return {"ok": True, "status": response.status_code, "von": payload["von"]}

    # --------------------------------------------------------------- Regeln
    def rules_view() -> dict[str, Any]:
        service = svc()
        text, items, errors = read_rules_raw(service.settings.rules_file)
        return {"datei": str(service.settings.rules_file), "yaml": text, "regeln": items,
                "fehler": errors, "benutzer": list(service.clients)}

    @app.get("/api/rules")
    def get_rules():
        return rules_view()

    @app.put("/api/rules")
    def put_rules(body: RulesSave):
        service = svc()
        if body.yaml is None and body.regeln is None:
            raise ActionError("regeln oder yaml angeben")
        save_rules(service.settings.rules_file, items=body.regeln, text=body.yaml,
                   known_users=list(service.clients) or None)
        return rules_view()

    @app.get("/api/rules/example")
    def rules_example():
        return {"regeln": example_rules()}

    # -------------------------------------------------------- Duplikate
    @app.get("/api/duplicates")
    def duplicates(offset: int = Query(0, ge=0), limit: int = Query(50, ge=0, le=5000),
                   include_done: bool = True,
                   art: Optional[Literal["identisch", "sehr_wahrscheinlich", "format", "bearbeitung", "raw_paar", "messenger", "serie", "aehnlich"]] = None,
                   monat: Optional[str] = None, benutzeruebergreifend: bool = False,
                   ignoriert: bool = False, sortierung: Literal["datum", "speicher"] = "datum"):
        return svc().duplicates_view(offset, limit, include_done, art, monat, benutzeruebergreifend, ignoriert, sortierung)

    @app.get("/api/fingerprints")
    def fingerprints():
        return svc().hash_status()

    @app.post("/api/fingerprints/start")
    def fingerprints_start():
        service = svc()
        if not service.settings.dup_image_hash:
            raise ActionError("Bild-Fingerabdruck ist in den Einstellungen abgeschaltet")
        started = service.start_hashing()
        return {"gestartet": started, **service.hash_status()}

    @app.post("/api/duplicates/ignore")
    def duplicates_ignore(body: DuplicatesIgnore):
        return svc().ignore_duplicates(body.groups, body.undo)

    @app.post("/api/duplicates/apply")
    def duplicates_apply(body: DuplicatesApply):
        groups = [g.model_dump() for g in body.groups] if body.groups else None
        return svc().apply_duplicates(body.action, groups, body.all, body.confirm, body.dry_run,
                                      body.art, body.monat, body.benutzeruebergreifend)

    # --------------------------------------------------------- Ohne Ort
    @app.get("/api/no-location")
    def no_location(max_hours: Optional[float] = Query(None, gt=0, le=48),
                    offset: int = Query(0, ge=0), limit: int = Query(20, ge=0, le=5000),
                    only_suggestions: bool = False,
                    min_confidence: Optional[Literal["niedrig", "mittel", "hoch"]] = None,
                    ort: Optional[str] = None, monat: Optional[str] = None, overview: bool = False,
                    herkunft: Optional[Herkunft] = None, benutzer: Optional[str] = None,
                    sortierung: Literal["datum", "menge"] = "datum",
                    sicherheit: Optional[Literal["niedrig", "mittel", "hoch"]] = None):
        return svc().no_location_view(max_hours, offset, limit, only_suggestions, min_confidence,
                                      ort, monat, overview, herkunft, benutzer, sortierung, sicherheit)

    @app.get("/api/no-location/origin-media")
    def no_location_origin_media(herkunft: Herkunft,
                                 max_hours: Optional[float] = Query(None, gt=0, le=48),
                                 ort: Optional[str] = None, monat: Optional[str] = None,
                                 benutzer: Optional[str] = None):
        return svc().origin_media(herkunft, max_hours, ort, monat, benutzer)

    @app.get("/api/no-location/hidden")
    def no_location_hidden(max_hours: Optional[float] = Query(None, gt=0, le=48)):
        return svc().hidden_location_media(max_hours)

    @app.post("/api/no-location/no-place")
    def no_location_no_place(body: SuggestionHide):
        return svc().set_no_place(body.ids, body.undo)

    @app.post("/api/no-location/apply")
    def no_location_apply(body: NoLocationApply):
        return svc().apply_no_location(body.ids, body.max_hours, body.min_confidence, body.series,
                                       body.place.model_dump() if body.place else None, body.ort, body.monat)

    @app.get("/api/places")
    def places(q: str = Query("", max_length=100)):
        return svc().search_places(q)

    @app.get("/api/places/reverse")
    def place_name(breite: float, laenge: float):
        return svc().place_name(breite, laenge)

    # ------------------------------------------------------------- Tags
    @app.get("/api/tags")
    def tags(rules: Optional[list[str]] = Query(None)):
        return svc().tags_preview(rules)

    @app.post("/api/tags/apply")
    def tags_apply(body: Optional[TagsApply] = None):
        return svc().tags_apply(body.rules if body else None)

    # ------------------------------------------------------------- Vormerken
    # ------------------------------------------------------------ Aufräumen
    @app.get("/api/cleanup")
    def cleanup(art: Optional[Literal["speicher", "videos", "serien", "qualitaet", "ausrichtung", "verwaist"]] = None, kategorie: Optional[str] = None,
                ignoriert: bool = False, offset: int = Query(0, ge=0), limit: int = Query(30, ge=0, le=5000),
                sortierung: Literal["standard", "speicher", "menge"] = "standard"):
        return svc().cleanup_view(art, kategorie, ignoriert, offset, limit, sortierung)

    @app.post("/api/staged/cleanup")
    def stage_cleanup(body: CleanupStage):
        if body.action == "stapel":
            return svc().stage_burst_stacks(body.ids or [], body.keep, body.ohne, body.weg)
        return svc().stage_cleanup(body.action, body.ids, body.kategorie, body.keep)

    @app.get("/api/timefix")
    def timefix(art: Optional[Literal["zeitversatz", "dateiname", "zukunft", "standard"]] = None,
                ignoriert: bool = False, offset: int = Query(0, ge=0), limit: int = Query(30, ge=0, le=5000)):
        return svc().timefix_view(art, ignoriert, offset, limit)

    @app.get("/api/timefix/{fix_id}/media")
    def timefix_media(fix_id: str):
        return svc().timefix_media(fix_id)

    @app.post("/api/staged/timefix")
    def stage_timefix(body: TimeStage):
        return svc().stage_timefix([e.model_dump(exclude_none=True) for e in body.eintraege])

    @app.get("/api/suggestions")
    def suggestions(ausgeblendet: bool = False):
        return svc().suggestions_view(ausgeblendet)

    @app.get("/api/suggestions/smart")
    def suggestions_smart(begriff: Optional[str] = None, suche: Optional[str] = None, tag: Optional[str] = None,
                          anzahl: Optional[int] = Query(None, ge=1, le=5000)):
        return svc().smart_view(begriff, suche, tag, anzahl)

    @app.post("/api/suggestions/smart/hide")
    def suggestions_smart_hide(body: SmartHide):
        return svc().smart_hide(body.tag, body.ids, body.undo)

    @app.get("/api/suggestions/smart/hidden")
    def suggestions_smart_hidden(tag: str):
        return svc().smart_hidden_media(tag)

    @app.post("/api/staged/suggestions")
    def stage_suggestions(body: SuggestionStage):
        return svc().stage_suggestions(body.ids)

    @app.get("/api/suggestions/{sugg_id}/media")
    def suggestion_media(sugg_id: str, aktion: Literal["tag", "archiv"] = "tag"):
        return svc().suggestion_media(sugg_id, aktion)

    @app.post("/api/staged/suggestions/{sugg_id}/auswahl")
    def stage_suggestion_selection(sugg_id: str, body: SuggestionSelection):
        return svc().stage_suggestion_selection(sugg_id, body.ohne, body.aktion)

    @app.get("/api/tags/rules/{name}/media")
    def rule_media(name: str):
        return svc().rule_media(name)

    @app.post("/api/staged/tags/{name}/auswahl")
    def stage_rule_selection(name: str, body: SuggestionSelection):
        return svc().stage_rule_selection(name, body.ohne)

    @app.post("/api/staged/smart")
    def stage_smart(body: SmartStage):
        return svc().stage_smart(body.tag, body.ids, body.begriff)

    @app.post("/api/staged/archive")
    def stage_archive(body: ArchiveStage):
        if body.vorschlag:
            return svc().stage_archive_suggestion(body.vorschlag)
        return svc().stage_archive(body.ids or [], body.label)

    @app.post("/api/suggestions/hide")
    def suggestions_hide(body: SuggestionHide):
        return svc().hide_suggestions(body.ids, body.undo)

    @app.get("/api/album-care")
    def album_care(ausgeblendet: bool = False):
        return svc().album_care_view(ausgeblendet)

    @app.post("/api/staged/album-care")
    def stage_album_care(body: AlbumCareStage):
        return svc().stage_album_care(body.id, body.aktion, body.ziel, body.loeschen, body.titelbild)

    @app.get("/api/stacks")
    def stacks(album: Optional[str] = None, ganz: bool = False):
        return svc().stack_view(album, ganz)

    @app.post("/api/staged/stacks")
    def stage_stacks(body: StackStage):
        return svc().stage_stacks(body.album, body.ids, body.ganz, body.oben, body.aus_album)

    @app.post("/api/cleanup/keep")
    def cleanup_keep(body: CleanupKeep):
        return svc().keep_cleanup(body.ids, body.undo)

    # ---------------------------------------------------------------- Alben
    @app.get("/api/album-suggestions")
    def album_suggestions(status: Optional[Literal["neu", "ergaenzen", "vorhanden"]] = None,
                          ignoriert: bool = False, jahr: Optional[str] = None,
                          offset: int = Query(0, ge=0), limit: int = Query(20, ge=0, le=5000)):
        return svc().albums_view(status, ignoriert, jahr, offset, limit)

    @app.get("/api/album-suggestions/{trip_id}/media")
    def album_suggestion_media(trip_id: str, album: Optional[str] = None):
        return svc().trip_media(trip_id, album)

    @app.get("/api/folder-albums")
    def folder_albums(status: Optional[Literal["neu", "ergaenzen", "abgeglichen", "vorhanden"]] = None,
                      ausgeblendet: bool = False):
        return svc().folders_view(status, ausgeblendet)

    @app.get("/api/folder-albums/{folder_id}/media")
    def folder_media(folder_id: str, album: Optional[str] = None):
        return svc().folder_media(folder_id, album or None)

    @app.post("/api/staged/folder-albums")
    def stage_folder_albums(body: FoldersStage):
        return svc().stage_folders([f.model_dump(exclude_unset=True) for f in body.ordner])

    @app.get("/api/albums/{album_id}/media")
    def album_media(album_id: str, reise: Optional[str] = None):
        return svc().album_media(album_id, reise)

    @app.get("/api/album-check")
    def album_check(asset: str, album: str):
        return svc().album_check(asset, album)

    @app.post("/api/album-suggestions/apply")
    def album_suggestions_apply(body: AlbumsApply):
        return svc().apply_albums([t.model_dump(exclude_unset=True) for t in body.trips])

    @app.post("/api/album-suggestions/ignore")
    def album_suggestions_ignore(body: AlbumsIgnore):
        return svc().ignore_albums(body.trips, body.undo)

    @app.post("/api/staged/albums")
    def stage_albums(body: AlbumsApply):
        return svc().stage_albums([t.model_dump(exclude_unset=True) for t in body.trips])

    # ------------------------------------------------- Übersicht, Papierkorb
    # ------------------------------------------------- Hochladen per FTP
    def notify_upload(batches: list[dict[str, Any]]) -> None:
        """Galerie-Links per ntfy/Telegram (wenn eingeschaltet) – ein Fehler dabei stört das Hochladen nicht."""
        if not batches or not svc().settings.upload_notify or svc().settings.report_channel == "aus":
            return
        for b in batches:
            n = len(b["dateien"])
            text = f"{b['event']}: {n} {'Datei' if n == 1 else 'Dateien'} hochgeladen." + (f"\n{b['galerie']}" if b["galerie"] else "")
            try:
                app.state.reporter._post("📤 Hochgeladen", text, click=b["galerie"], link=b["galerie"])
            except Exception as exc:  # noqa: BLE001
                log.warning("Hochlade-Nachricht nicht gesendet: %s", exc)

    def upload_tick() -> None:
        """Automatisch: alle paar Minuten ins Hochlade-Album schauen."""
        service = svc()
        if not (service.settings.upload_auto and service.settings.ftp_host and service.clients):
            return
        now = time.monotonic()
        if now - app.state.upload_checked < UPLOAD_EVERY_S:
            return
        app.state.upload_checked = now
        try:
            notify_upload(service.upload_now(source="automatisch"))
        except (ActionError, ImmichError) as exc:
            log.warning("Automatisch hochladen: %s", exc)

    def expire_tick() -> None:
        """Stündlich: abgelaufene Galerien vom Server löschen."""
        service = svc()
        now = time.monotonic()
        if not service.settings.ftp_host or now - app.state.expire_checked < 3600:
            return
        app.state.expire_checked = now
        try:
            gone = service.expire_galleries()
        except (ActionError, ImmichError) as exc:
            log.warning("Abgelaufene Galerien: %s", exc)
            return
        if gone and service.settings.report_channel != "aus":
            try:
                post_message("⏳ Galerie abgelaufen", "Vom Server gelöscht: " + ", ".join(gone))
            except Exception as exc:  # noqa: BLE001
                log.warning("Ablauf-Nachricht nicht gesendet: %s", exc)

    app.state.upload_checked = 0.0
    app.state.expire_checked = float("-inf")
    app.state.auto_scan.jobs += [upload_tick, expire_tick]

    @app.get("/api/upload")
    def upload_view():
        return svc().upload_view()

    @app.post("/api/upload")
    def upload_now(body: Optional[UploadRequest] = None):
        body = body or UploadRequest()
        if not body.warten:
            return {"fortschritt": svc().upload_start(body.ordner, on_done=notify_upload)}
        batches = svc().upload_now(body.ordner)
        if not batches:
            raise ActionError(f"Nichts hochzuladen – keine Medien in Alben, die mit „{svc().settings.upload_album}“ beginnen")
        notify_upload(batches)
        return {"durchgaenge": batches}

    @app.get("/api/upload/status")
    def upload_status():
        return svc().upload_progress()

    @app.post("/api/upload/abbrechen")
    def upload_cancel():
        return svc().upload_cancel()

    @app.delete("/api/upload/{batch_id}")
    def upload_delete(batch_id: str):
        return svc().delete_upload(batch_id)

    @app.get("/api/upload/zugriffe")
    def upload_counts(frisch: bool = False):
        return svc().upload_counts(fresh=frisch)

    @app.post("/api/upload/{batch_id}/galerie")
    def upload_refresh(batch_id: str):
        return svc().refresh_gallery(batch_id)

    @app.post("/api/upload/{batch_id}/schutz")
    def upload_protection(batch_id: str, body: GalleryProtection):
        """Ablauf und Passwort einer Galerie ändern (gilt für den ganzen Ordner) – die Galerie wird neu geschrieben."""
        return svc().set_gallery_protection(batch_id, ablauf=body.ablauf, ablauf_tage=body.ablauf_tage,
                                            passwort=body.passwort, passwort_entfernen=body.passwort_entfernen)

    @app.get("/api/qr")
    def qr_code(text: str = Query(..., min_length=1, max_length=1000), format: Literal["svg", "png"] = "svg"):
        """QR-Code (z. B. zum Galerie-Link) – als SVG zum Anzeigen oder PNG zum Speichern."""
        try:
            import segno
        except ImportError:
            return JSONResponse({"fehler": "Python-Paket segno fehlt (Image neu bauen)"}, status_code=501)
        import io
        buf = io.BytesIO()
        code = segno.make(text, error="m", micro=False)
        if format == "png":
            code.save(buf, kind="png", scale=10, border=4)
        else:
            code.save(buf, kind="svg", scale=8, border=4, xmldecl=False, svgns=True, dark="#000", light="#fff")
        return Response(buf.getvalue(), media_type="image/png" if format == "png" else "image/svg+xml",
                        headers={"Cache-Control": "private, max-age=86400"})

    @app.post("/api/upload/test")
    def upload_test(body: dict[str, Any] = Body(default_factory=dict)):
        allowed = {"ftp_host", "ftp_port", "ftp_user", "ftp_password", "ftp_tls", "ftp_dir", "ftp_public_url"}
        return svc().test_upload({k: v for k, v in body.items() if k in allowed and v not in (None, "")})

    @app.get("/api/people")
    def people():
        return svc().people_view()

    @app.post("/api/staged/people-merge")
    def stage_people_merge(body: PeopleMerge):
        return svc().stage_people_merge([i.model_dump() for i in body.eintraege])

    @app.get("/person-thumb/{user}/{person_id}", include_in_schema=False)
    def person_thumb(user: str, person_id: str):
        if not UUID_RE.match(person_id):
            return Response("Ungültige ID", status_code=400)
        try:
            data, ctype = svc().person_thumbnail(user, person_id)
        except (ImmichError, ActionError) as exc:
            return Response(str(exc), status_code=404, headers={"Cache-Control": "no-store"})
        return Response(data, media_type=ctype, headers={"Cache-Control": "private, max-age=86400"})

    @app.post("/api/orientation/refresh")
    def orientation_refresh(body: IdList):
        """Immich die Dateien neu einlesen und Vorschauen neu erzeugen lassen (ändert nichts an den Fotos)."""
        return svc().refresh_assets(body.ids)

    @app.get("/api/stats")
    def stats(jahr: Optional[str] = Query(None, pattern=r"^\d{4}$")):
        return svc().stats(jahr)

    @app.get("/api/stats/media")
    def stats_media(monat: str = Query(..., pattern=r"^\d{4}-\d{2}$"), benutzer: Optional[str] = None):
        return svc().stats_media(monat, benutzer)

    @app.get("/api/gesundheit")
    def health(frisch: bool = False):
        """Gesundheits-Wächter: Immich erreichbar, Uploads je Person, Speicher, Aufgaben, Datenbank-Sicherung."""
        r = app.state.health.view(fresh=frisch)
        if r is None:
            raise NotConfigured()
        return {**r, "fehler": app.state.health.last_error}

    @app.post("/api/gesundheit/quittieren")
    def health_ack():
        """Aktuelle Aufgaben-Fehler und Plattengröße als normal übernehmen."""
        if not svc().clients:
            raise NotConfigured()
        return app.state.health.acknowledge()

    @app.get("/api/mqtt")
    def mqtt_info():
        return app.state.mqtt.info()

    @app.post("/api/mqtt/publish")
    def mqtt_publish():
        """Zustand sofort (statt erst nach dem Intervall) an Home Assistant schicken."""
        app.state.mqtt.trigger()
        return app.state.mqtt.info()

    @app.get("/api/nav-counts")
    def nav_counts():
        return svc().nav_counts()

    @app.get("/api/dashboard")
    def dashboard():
        return {**svc().dashboard(), "bericht": app.state.reporter.info(), "key_warnungen": svc().key_warnings()}

    @app.get("/api/trash")
    def trash():
        return svc().trash_view()

    @app.post("/api/trash/restore")
    def trash_restore(body: Optional[TrashRestore] = None):
        return svc().trash_restore((body or TrashRestore()).ids)

    @app.get("/api/report")
    def report():
        return {**app.state.reporter.info(), "text": build_text(svc().dashboard())}

    @app.post("/api/memories/test")
    def memories_test():
        try:
            return {"gesendet": True, "text": app.state.reporter.send_memories(test=True)}
        except ReportError as exc:
            return JSONResponse({"fehler": f"An diesem Tag: {exc}"}, 502)

    @app.post("/api/report/test")
    def report_test():
        try:
            return {"gesendet": True, "text": app.state.reporter.send(test=True)}
        except ReportError as exc:
            return JSONResponse({"fehler": f"Wochenbericht: {exc}"}, 502)

    # -------------------------------------------------------------- Verlauf
    @app.get("/api/history")
    def history(limit: int = Query(50, ge=1, le=500)):
        return svc().history_view(limit)

    @app.post("/api/history/{entry_id}/undo")
    def history_undo(entry_id: str):
        return svc().undo(entry_id)

    @app.get("/api/staged")
    def staged():
        return svc().staged_view()

    @app.post("/api/staged/duplicates")
    def stage_duplicates(body: StageDuplicates):
        groups = [g.model_dump() for g in body.groups] if body.groups else None
        return svc().stage_duplicates(body.action, groups, body.all, body.art, body.monat,
                                      body.benutzeruebergreifend)

    @app.get("/api/auto-stage")
    def auto_stage_preview(aktion: Literal["album", "papierkorb"] = "album"):
        return svc().auto_stage_preview(aktion)

    @app.post("/api/auto-stage")
    def auto_stage(body: AutoStage):
        return svc().auto_stage(body.arten, body.aktion)

    @app.post("/api/staged/duplicate-stacks")
    def stage_duplicate_stacks(body: StageDuplicateStacks):
        groups = [g.model_dump() for g in body.groups] if body.groups else None
        return svc().stage_duplicate_stacks(groups, body.all)

    @app.get("/api/no-location/media")
    def no_location_media(min_confidence: Literal["hoch", "mittel", "niedrig"] = "hoch",
                          max_hours: Optional[float] = Query(None, gt=0, le=48),
                          benutzer: Optional[str] = None, herkunft: Optional[Herkunft] = None):
        return svc().location_media(min_confidence, max_hours, benutzer, herkunft)

    @app.post("/api/staged/no-location")
    def stage_no_location(body: NoLocationApply):
        return svc().stage_no_location(
            label=body.label, ids=body.ids, max_hours=body.max_hours, min_confidence=body.min_confidence,
            series=body.series, place=body.place.model_dump() if body.place else None,
            ort=body.ort, monat=body.monat, herkunft=body.herkunft, benutzer=body.benutzer,
            sicherheit=body.sicherheit)

    @app.post("/api/staged/tags")
    def stage_tags(body: TagsApply):
        return svc().stage_tags(body.rules or [])

    @app.get("/api/staged/{entry_id}/media")
    def staged_media(entry_id: str):
        return svc().staged_media(entry_id)

    @app.post("/api/staged/{entry_id}/ohne")
    def staged_without(entry_id: str, body: SuggestionSelection):
        return svc().staged_without(entry_id, body.ohne)

    @app.delete("/api/staged/{entry_id}")
    def unstage(entry_id: str):
        return svc().unstage([entry_id])

    @app.post("/api/staged/apply")
    def apply_staged(body: Optional[StagedApply] = None):
        body = body or StagedApply()
        return svc().apply_staged(body.ids, body.confirm)

    # ---------------------------------------------------------------- Hilfe
    @app.get("/api/help/{topic}")
    def help_text(topic: str):
        if topic not in HELP_TOPICS:
            return JSONResponse({"fehler": f"Unbekanntes Hilfethema – vorhanden: {', '.join(HELP_TOPICS)}"}, 404)
        return Response((HELP / f"{topic}.md").read_text(encoding="utf-8"), media_type="text/markdown; charset=utf-8")

    # ------------------------------------------------------ Vorschaubild
    @app.get("/thumb/{asset_id}", include_in_schema=False)
    def thumb(asset_id: str, size: Literal["thumbnail", "preview"] = "thumbnail"):
        if not UUID_RE.match(asset_id):
            return Response("Ungültige ID", status_code=400)
        try:
            data, ctype = svc().thumbnail(asset_id, size)
        except ImmichError as exc:
            status = exc.status if exc.status in (400, 404) else 403 if exc.status in (401, 403) else 502
            return Response(str(exc), status_code=status, headers={"Cache-Control": "no-store"})
        return Response(data, media_type=ctype,
                        headers={"Cache-Control": "private, max-age=86400"})

    # -------------------------------------------------------- Oberfläche
    @app.get("/", include_in_schema=False)
    def index():
        return page("index.html")

    @app.get("/sw.js", include_in_schema=False)
    def service_worker():
        # liegt im Wurzelverzeichnis, damit er die ganze Oberfläche abdeckt (für „Als App installieren“)
        return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
