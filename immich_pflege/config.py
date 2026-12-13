"""Einstellungen: in der Oberfläche gepflegt (DATA_DIR/einstellungen.json), optional per .env.

Rangfolge je Wert: Umgebungsvariable (.env) > gespeicherte Einstellung > Standardwert.
Per Umgebungsvariable gesetzte Werte sind in der Oberfläche gesperrt.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

log = logging.getLogger(__name__)

KEY_PREFIX = "IMMICH_KEY_"
DEFAULT_URL = ""  # wird in der Oberfläche eingetragen, z. B. http://192.168.1.20:2283
DEFAULT_REPO = "stabmaster1985/immich-pflege"
REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
USER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
SETTINGS_FILE = "einstellungen.json"


class ConfigError(Exception):
    """Fehlerhafte oder unvollständige Konfiguration."""


def _bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None or str(value).strip() == "":
        return default
    v = str(value).strip().lower()
    if v in ("1", "true", "ja", "yes", "on"):
        return True
    if v in ("0", "false", "nein", "no", "off"):
        return False
    raise ConfigError(f"Ungültiger Wahrheitswert: {value!r} (erlaubt: true/false, ja/nein, 1/0)")


def normalize_url(value: str) -> str:
    url = (value or "").strip().rstrip("/")
    url = re.sub(r"/api$", "", url)
    if not re.match(r"^https?://[^\s/]+", url):
        raise ConfigError(f"Immich-Adresse muss mit http:// oder https:// beginnen (ist: {value!r})")
    return url


def parse_hours(value: Any) -> float:
    try:
        hours = float(str(value).replace(",", "."))
    except ValueError as exc:
        raise ConfigError("Zeitfenster muss eine Zahl sein (z. B. 2 oder 1,5)") from exc
    if not 0 < hours <= 48:
        raise ConfigError("Zeitfenster muss zwischen 0 und 48 Stunden liegen")
    return hours


def parse_repo(value: Any) -> str:
    repo = str(value or "").strip().removeprefix("https://github.com/").removesuffix(".git").strip("/")
    if not REPO_RE.match(repo):
        raise ConfigError(f"GitHub-Repository bitte als besitzer/name angeben (ist: {value!r})")
    return repo


def parse_webhook_url(value: Any) -> str:
    url = str(value or "").strip()
    if not re.match(r"^https?://\S+$", url):
        raise ConfigError(f"Webhook-Adresse muss mit http:// oder https:// beginnen (ist: {value!r})")
    return url


def int_range(label: str, lo: int, hi: int, zero_ok: bool = False):
    """Parser für ganze Zahlen von ``lo`` bis ``hi`` (mit ``zero_ok`` auch 0 = aus)."""
    def parse(value: Any) -> int:
        try:
            n = int(str(value).strip())
        except ValueError as exc:
            raise ConfigError(f"{label}: bitte eine ganze Zahl angeben (ist: {value!r})") from exc
        if (zero_ok and n == 0) or lo <= n <= hi:
            return n
        raise ConfigError(f"{label}: erlaubt sind {'0 (aus) oder ' if zero_ok else ''}{lo}–{hi} (ist: {n})")
    return parse


parse_health_upload_days = int_range("Warnen, wenn keine Uploads seit (Tage)", 1, 30, zero_ok=True)
parse_health_disk_percent = int_range("Warnen ab Belegung (%)", 50, 99)
parse_health_backup_days = int_range("Warnen, wenn letzte Sicherung älter als (Tage)", 1, 30, zero_ok=True)
parse_expiry_days = int_range("Galerien löschen nach (Tage)", 1, 3650, zero_ok=True)


def parse_access_notify(value: Any) -> str:
    v = str(value or "").strip().lower()
    if v not in ("aus", "erster", "alle"):
        raise ConfigError(f"Benachrichtigung bei Zugriffen: aus, erster oder alle (ist: {value!r})")
    return v


def check_user_name(name: str) -> str:
    name = (name or "").strip().lower()
    if not USER_RE.match(name):
        raise ConfigError(f"Benutzername {name!r} ungültig – erlaubt: a–z, 0–9, - und _ (max. 32 Zeichen)")
    return name


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1)
    return hmac.compare_digest(digest.hex(), digest_hex)


@dataclass
class Settings:
    immich_url: str = DEFAULT_URL
    users: dict[str, str] = field(default_factory=dict)  # Benutzername -> API-Key
    review_album: str = "Duplikat-Prüfung"
    link_url: str = ""  # Immich-Adresse für Links im Browser (leer = immich_url)
    location_max_hours: float = 2.0
    location_include_external: bool = False
    location_skip_screenshots: bool = True
    dup_image_hash: bool = True
    dup_edit_keep: str = "bearbeitung"  # bearbeitung | original
    album_min_km: int = 50  # Reise = so weit weg von zu Hause
    album_min_media: int = 20  # Reisen mit weniger Medien werden nicht vorgeschlagen
    album_home: list[dict[str, Any]] = field(default_factory=list)  # [{name, breite, laenge}], leer = automatisch
    web_user: str | None = None
    web_password: str | None = None  # nur aus .env (Klartext)
    web_password_hash: str | None = None  # aus der Oberfläche
    auto_scan: str = "aus"  # aus | taeglich | intervall
    auto_scan_time: str = "03:00"
    auto_scan_hours: int = 6
    auto_stage_locations: bool = False  # nach dem automatischen Einlesen sichere Orte vormerken
    auto_stage_more: list[str] = field(default_factory=list)  # außerdem: identisch, messenger, bearbeitung, serien
    auto_stage_action: str = "album"  # Duplikate dabei: album (Prüf-Album) | papierkorb
    report_channel: str = "aus"  # Wochenbericht: aus | ntfy | telegram
    memories: bool = False  # täglich „An diesem Tag“ über denselben Kanal
    memories_time: str = "08:00"
    report_day: int = 0  # 0 = Montag
    report_time: str = "08:00"
    report_ntfy_url: str = ""  # z. B. https://ntfy.sh/mein-thema
    report_ntfy_token: str = ""
    report_telegram_token: str = ""
    report_telegram_chat: str = ""
    timezone: str = "Europe/Berlin"
    update_check: bool = True
    update_repo: str = DEFAULT_REPO
    update_github_token: str = ""  # nur nötig, solange das Repository privat ist
    update_webhook_url: str = ""  # n8n-Workflow n8n/immich-pflege-update.json
    update_webhook_header: str = "X-Update-Key"
    update_webhook_secret: str = ""
    mqtt_enabled: bool = False  # Kennzahlen per MQTT an Home Assistant (Discovery)
    mqtt_host: str = ""
    mqtt_port: int = 1883
    mqtt_user: str = ""
    mqtt_password: str = ""
    mqtt_base_topic: str = "immich_pflege"
    mqtt_discovery_prefix: str = "homeassistant"
    mqtt_publish_interval: int = 900  # Sekunden
    ftp_host: str = ""  # Hochladen per FTP (siehe ftpupload.py)
    ftp_port: int = 21
    ftp_user: str = ""
    ftp_password: str = ""
    ftp_tls: bool = False  # FTPS (explizit, „FTP über TLS“)
    ftp_dir: str = "/"
    ftp_public_url: str = ""  # wo der Zielordner im Browser erreichbar ist, z. B. https://example.de/fotos
    upload_album: str = "📤"  # Präfix: jedes Album „📤 …“ ist ein Event mit eigenem Ordner
    upload_format: str = "jpg"  # jpg (große Vorschau, zeigt jeder Browser) | original
    upload_auto: bool = False  # alle paar Minuten selbst nachsehen
    upload_remove: bool = True  # Hochgeladenes wieder aus dem Album nehmen
    upload_notify: bool = False  # Galerie-Link per ntfy/Telegram schicken
    upload_counter: bool = True  # Zugriffe auf die Galerien zählen (braucht PHP auf dem Webserver)
    upload_access_notify: str = "erster"  # Nachricht bei Zugriffen: aus | erster (erster Besuch/Download) | alle
    upload_expiry_days: int = 0  # neue Galerien nach so vielen Tagen löschen (0 = nie)
    upload_gallery_password: str = ""  # Passwort für neue Galerien (leer = ohne)
    health_upload_days: int = 3  # warnen, wenn bei jemandem so lange nichts hochgeladen wurde (0 = aus)
    health_disk_percent: int = 90  # warnen, wenn die Immich-Platte so voll ist
    health_backup_days: int = 2  # warnen, wenn die letzte Datenbank-Sicherung älter ist (0 = aus)
    health_notify: bool = True  # Probleme per ntfy/Telegram melden (Kanal wie beim Wochenbericht)
    public_url: str = ""  # Adresse dieses Tools, z. B. http://192.168.0.114:2222 (für Home Assistant)
    data_dir: Path = Path("/data")
    rules_file: Path | None = None
    timeout: float = 60.0
    locked: set[str] = field(default_factory=set)  # per .env festgelegte Felder

    def __post_init__(self) -> None:
        if self.rules_file is None:
            self.rules_file = self.data_dir / "regeln.yaml"

    @property
    def api_url(self) -> str:
        return self.immich_url.rstrip("/") + "/api"

    @property
    def cache_file(self) -> Path:
        return self.data_dir / "bibliothek.json"

    @property
    def log_file(self) -> Path:
        return self.data_dir / "pflege.log"

    @property
    def settings_file(self) -> Path:
        return self.data_dir / SETTINGS_FILE

    @property
    def browser_url(self) -> str:
        """Adresse für Links zu Immich im Browser."""
        return self.link_url or self.immich_url

    @property
    def configured(self) -> bool:
        return bool(self.immich_url and self.users)

    @property
    def auth_enabled(self) -> bool:
        return bool(self.web_user and (self.web_password or self.web_password_hash))

    def check_login(self, user: str, password: str) -> bool:
        if not self.auth_enabled:
            return True
        user_ok = hmac.compare_digest(user.encode(), (self.web_user or "").encode())
        if self.web_password:
            pw_ok = hmac.compare_digest(password.encode(), self.web_password.encode())
        else:
            pw_ok = verify_password(password, self.web_password_hash or "")
        return user_ok and pw_ok

    # ----------------------------------------------------------- Laden
    @classmethod
    def load(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        data_dir = Path(env.get("DATA_DIR") or "/data")
        stored = read_stored(data_dir / SETTINGS_FILE)
        locked: set[str] = set()

        def pick(env_key: str, stored_key: str, default: Any, parse=lambda v: v) -> Any:
            raw = env.get(env_key)
            if raw is not None and str(raw).strip() != "":
                locked.add(stored_key)
                return parse(raw)  # Fehler in .env sind echte Fehler
            if stored_key in stored and stored[stored_key] not in (None, ""):
                try:
                    return parse(stored[stored_key])
                except ConfigError as exc:
                    log.warning("Gespeicherte Einstellung %s ungültig (%s) – nutze Standard", stored_key, exc)
            return default

        env_users = {k[len(KEY_PREFIX):].strip().lower(): v.strip()
                     for k, v in env.items()
                     if k.upper().startswith(KEY_PREFIX) and v and v.strip() and k[len(KEY_PREFIX):].strip()}
        if env_users:
            locked.add("users")
            users = env_users
        else:
            users = {str(k).lower(): str(v) for k, v in (stored.get("users") or {}).items() if v}

        web_user = pick("WEB_USER", "web_user", None, lambda v: str(v).strip() or None)
        web_password = (env.get("WEB_PASSWORD") or "").strip() or None
        if web_password:
            locked.add("web_password")
        if "web_user" in locked and not web_password:
            raise ConfigError("WEB_USER ist in .env gesetzt, WEB_PASSWORD fehlt")

        rules = env.get("RULES_FILE")
        update = dict(
            auto_scan=pick("AUTO_SCAN", "auto_scan", "aus", parse_auto_scan),
            auto_scan_time=pick("AUTO_SCAN_TIME", "auto_scan_time", "03:00", parse_time),
            auto_scan_hours=pick("AUTO_SCAN_HOURS", "auto_scan_hours", 6, parse_scan_hours),
            auto_stage_locations=pick("AUTO_STAGE_LOCATIONS", "auto_stage_locations", False,
                                      lambda v: _bool(v, False)),
            auto_stage_more=pick("AUTO_STAGE", "auto_stage_more", [], parse_auto_stage),
            auto_stage_action=pick("AUTO_STAGE_ACTION", "auto_stage_action", "album", parse_dup_action),
            report_channel=pick("REPORT_CHANNEL", "report_channel", "aus", parse_report_channel),
            report_day=pick("REPORT_DAY", "report_day", 0, parse_weekday),
            memories=pick("MEMORIES", "memories", False, lambda v: _bool(v, False)),
            memories_time=pick("MEMORIES_TIME", "memories_time", "08:00", parse_time),
            report_time=pick("REPORT_TIME", "report_time", "08:00", parse_time),
            report_ntfy_url=pick("REPORT_NTFY_URL", "report_ntfy_url", "", parse_webhook_url),
            report_ntfy_token=pick("REPORT_NTFY_TOKEN", "report_ntfy_token", "", lambda v: str(v).strip()),
            report_telegram_token=pick("REPORT_TELEGRAM_TOKEN", "report_telegram_token", "", lambda v: str(v).strip()),
            report_telegram_chat=pick("REPORT_TELEGRAM_CHAT", "report_telegram_chat", "", lambda v: str(v).strip()),
            timezone=pick("TZ", "timezone", "Europe/Berlin", parse_timezone),
            update_check=pick("UPDATE_CHECK", "update_check", True, lambda v: _bool(v, True)),
            update_repo=pick("UPDATE_REPO", "update_repo", DEFAULT_REPO, parse_repo),
            update_github_token=pick("UPDATE_GITHUB_TOKEN", "update_github_token", "", lambda v: str(v).strip()),
            update_webhook_url=pick("UPDATE_WEBHOOK_URL", "update_webhook_url", "", parse_webhook_url),
            update_webhook_header=pick("UPDATE_WEBHOOK_HEADER", "update_webhook_header", "X-Update-Key",
                                       lambda v: str(v).strip()),
            update_webhook_secret=pick("UPDATE_WEBHOOK_SECRET", "update_webhook_secret", "",
                                       lambda v: str(v).strip()),
            mqtt_enabled=pick("MQTT_ENABLED", "mqtt_enabled", False, lambda v: _bool(v, False)),
            mqtt_host=pick("MQTT_HOST", "mqtt_host", "", parse_host),
            mqtt_port=pick("MQTT_PORT", "mqtt_port", 1883, parse_port),
            mqtt_user=pick("MQTT_USER", "mqtt_user", "", lambda v: str(v).strip()),
            mqtt_password=pick("MQTT_PASSWORD", "mqtt_password", "", lambda v: str(v)),
            mqtt_base_topic=pick("MQTT_BASE_TOPIC", "mqtt_base_topic", "immich_pflege", parse_topic),
            mqtt_discovery_prefix=pick("MQTT_DISCOVERY_PREFIX", "mqtt_discovery_prefix", "homeassistant", parse_topic),
            mqtt_publish_interval=pick("MQTT_PUBLISH_INTERVAL", "mqtt_publish_interval", 900, parse_publish_interval),
            public_url=pick("PUBLIC_URL", "public_url", "", lambda v: normalize_url(v) if str(v).strip() else ""),
            ftp_host=pick("FTP_HOST", "ftp_host", "", parse_host),
            ftp_port=pick("FTP_PORT", "ftp_port", 21, parse_port),
            ftp_user=pick("FTP_USER", "ftp_user", "", lambda v: str(v).strip()),
            ftp_password=pick("FTP_PASSWORD", "ftp_password", "", lambda v: str(v)),
            ftp_tls=pick("FTP_TLS", "ftp_tls", False, lambda v: _bool(v, False)),
            ftp_dir=pick("FTP_DIR", "ftp_dir", "/", parse_remote_dir),
            ftp_public_url=pick("FTP_PUBLIC_URL", "ftp_public_url", "", parse_public_url),
            upload_album=pick("UPLOAD_ALBUM", "upload_album", "📤", lambda v: _non_empty(v, "Anfang der Album-Namen zum Hochladen")),
            upload_format=pick("UPLOAD_FORMAT", "upload_format", "jpg", parse_upload_format),
            upload_auto=pick("UPLOAD_AUTO", "upload_auto", False, lambda v: _bool(v, False)),
            upload_remove=pick("UPLOAD_REMOVE", "upload_remove", True, lambda v: _bool(v, True)),
            upload_notify=pick("UPLOAD_NOTIFY", "upload_notify", False, lambda v: _bool(v, False)),
            upload_counter=pick("UPLOAD_COUNTER", "upload_counter", True, lambda v: _bool(v, True)),
            upload_access_notify=pick("UPLOAD_ACCESS_NOTIFY", "upload_access_notify", "erster", parse_access_notify),
            upload_expiry_days=pick("UPLOAD_EXPIRY_DAYS", "upload_expiry_days", 0, parse_expiry_days),
            upload_gallery_password=pick("UPLOAD_GALLERY_PASSWORD", "upload_gallery_password", "", lambda v: str(v).strip()),
            health_upload_days=pick("HEALTH_UPLOAD_DAYS", "health_upload_days", 3, parse_health_upload_days),
            health_disk_percent=pick("HEALTH_DISK_PERCENT", "health_disk_percent", 90, parse_health_disk_percent),
            health_backup_days=pick("HEALTH_BACKUP_DAYS", "health_backup_days", 2, parse_health_backup_days),
            health_notify=pick("HEALTH_NOTIFY", "health_notify", True, lambda v: _bool(v, True)),
        )
        if "update_webhook_header" not in locked and stored.get("update_webhook_header") == "":
            update["update_webhook_header"] = ""  # bewusst leer = Webhook ohne Authentifizierung
        return cls(
            **update,
            immich_url=pick("IMMICH_URL", "immich_url", DEFAULT_URL, normalize_url),
            users=dict(sorted(users.items())),
            link_url=pick("IMMICH_LINK_URL", "link_url", "", lambda v: normalize_url(v) if str(v).strip() else ""),
            review_album=pick("REVIEW_ALBUM", "review_album", "Duplikat-Prüfung", lambda v: str(v).strip()),
            location_max_hours=pick("LOCATION_MAX_HOURS", "location_max_hours", 2.0, parse_hours),
            dup_edit_keep=pick("DUP_EDIT_KEEP", "dup_edit_keep", "bearbeitung", parse_edit_keep),
            album_min_km=pick("ALBUM_MIN_KM", "album_min_km", 50, parse_min_km),
            album_min_media=pick("ALBUM_MIN_MEDIA", "album_min_media", 20, parse_min_media),
            album_home=_stored_homes(stored),
            dup_image_hash=pick("DUP_IMAGE_HASH", "dup_image_hash", True, lambda v: _bool(v, True)),
            location_skip_screenshots=pick("LOCATION_SKIP_SCREENSHOTS", "location_skip_screenshots", True,
                                           lambda v: _bool(v, True)),
            location_include_external=pick("LOCATION_INCLUDE_EXTERNAL", "location_include_external",
                                           False, lambda v: _bool(v, False)),
            web_user=web_user,
            web_password=web_password,
            web_password_hash=None if web_password else stored.get("web_password_hash"),
            data_dir=data_dir,
            rules_file=Path(rules) if rules else data_dir / "regeln.yaml",
            timeout=float(env.get("IMMICH_TIMEOUT") or 60),
            locked=locked,
        )

    # ------------------------------------------------- für die Oberfläche
    def public(self) -> dict[str, Any]:
        """Einstellungen ohne Geheimnisse (Keys nur maskiert)."""
        return {
            "immich_url": self.immich_url,
            "benutzer": [{"name": n, "key_gesetzt": bool(k), "key_ende": k[-4:] if len(k) > 8 else ""}
                         for n, k in self.users.items()],
            "review_album": self.review_album,
            "link_url": self.link_url,
            "location_max_hours": self.location_max_hours,
            "location_include_external": self.location_include_external,
            "location_skip_screenshots": self.location_skip_screenshots,
            "dup_image_hash": self.dup_image_hash,
            "dup_edit_keep": self.dup_edit_keep,
            "album_min_km": self.album_min_km,
            "album_min_media": self.album_min_media,
            "album_home": self.album_home,
            "web_user": self.web_user or "",
            "login_aktiv": self.auth_enabled,
            "gesperrt": sorted(self.locked),
            "eingerichtet": self.configured,
            "datenordner": str(self.data_dir),
            "auto_scan": self.auto_scan,
            "auto_scan_time": self.auto_scan_time,
            "auto_scan_hours": self.auto_scan_hours,
            "auto_stage_locations": self.auto_stage_locations,
            "auto_stage_more": self.auto_stage_more,
            "auto_stage_action": self.auto_stage_action,
            "report_channel": self.report_channel,
            "report_day": self.report_day,
            "memories": self.memories,
            "memories_time": self.memories_time,
            "report_time": self.report_time,
            "report_ntfy_url": self.report_ntfy_url,
            "report_ntfy_token_gesetzt": bool(self.report_ntfy_token),
            "report_telegram_token_gesetzt": bool(self.report_telegram_token),
            "report_telegram_chat": self.report_telegram_chat,
            "timezone": self.timezone,
            "update_check": self.update_check,
            "update_repo": self.update_repo,
            "update_github_token_gesetzt": bool(self.update_github_token),
            "update_webhook_url": self.update_webhook_url,
            "update_webhook_header": self.update_webhook_header,
            "update_webhook_secret_gesetzt": bool(self.update_webhook_secret),
            "mqtt_enabled": self.mqtt_enabled,
            "mqtt_host": self.mqtt_host,
            "mqtt_port": self.mqtt_port,
            "mqtt_user": self.mqtt_user,
            "mqtt_password_gesetzt": bool(self.mqtt_password),
            "mqtt_base_topic": self.mqtt_base_topic,
            "mqtt_discovery_prefix": self.mqtt_discovery_prefix,
            "mqtt_publish_interval": self.mqtt_publish_interval,
            "public_url": self.public_url,
            "ftp_host": self.ftp_host,
            "ftp_port": self.ftp_port,
            "ftp_user": self.ftp_user,
            "ftp_password_gesetzt": bool(self.ftp_password),
            "ftp_tls": self.ftp_tls,
            "ftp_dir": self.ftp_dir,
            "ftp_public_url": self.ftp_public_url,
            "upload_album": self.upload_album,
            "upload_format": self.upload_format,
            "upload_auto": self.upload_auto,
            "upload_remove": self.upload_remove,
            "upload_notify": self.upload_notify,
            "upload_counter": self.upload_counter,
            "upload_access_notify": self.upload_access_notify,
            "upload_expiry_days": self.upload_expiry_days,
            "upload_gallery_password_gesetzt": bool(self.upload_gallery_password),
            "health_upload_days": self.health_upload_days,
            "health_disk_percent": self.health_disk_percent,
            "health_backup_days": self.health_backup_days,
            "health_notify": self.health_notify,
        }


def read_stored(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as exc:
        log.warning("Einstellungsdatei %s unlesbar: %s", path, exc)
        return {}


def update_settings(current: Settings, changes: Mapping[str, Any]) -> dict[str, Any]:
    """Prüft Änderungen aus der Oberfläche und speichert sie. Gibt die neue Speicherung zurück.

    ``changes["benutzer"]``: Liste von {name, key?}. Fehlt ``key``, bleibt der bisherige Key
    (ggf. unter altem Namen ``alt``) erhalten; nicht aufgeführte Benutzer werden entfernt.
    ``changes["web_password"]``: neues Passwort; leer + leerer web_user schaltet den Login ab.
    """
    stored = read_stored(current.settings_file)
    errors: list[str] = []

    def blocked(key: str) -> bool:
        if key in current.locked:
            errors.append(f"'{key}' ist in der .env festgelegt und kann hier nicht geändert werden")
            return True
        return False

    def attempt(key: str, fn) -> None:
        if key in changes and not blocked(key):
            try:
                stored[key] = fn(changes[key])
            except ConfigError as exc:
                errors.append(str(exc))

    attempt("immich_url", normalize_url)
    attempt("review_album", lambda v: _non_empty(v, "Name des Prüf-Albums"))
    attempt("link_url", lambda v: normalize_url(v) if str(v or "").strip() else "")
    attempt("location_max_hours", parse_hours)
    attempt("location_include_external", lambda v: _bool(v, False))
    attempt("location_skip_screenshots", lambda v: _bool(v, True))
    attempt("dup_image_hash", lambda v: _bool(v, True))
    attempt("dup_edit_keep", parse_edit_keep)
    attempt("album_min_km", parse_min_km)
    attempt("album_min_media", parse_min_media)
    attempt("album_home", parse_homes)

    attempt("auto_scan", parse_auto_scan)
    attempt("auto_scan_time", parse_time)
    attempt("auto_scan_hours", parse_scan_hours)
    attempt("auto_stage_locations", lambda v: _bool(v, False))
    attempt("auto_stage_more", parse_auto_stage)
    attempt("auto_stage_action", parse_dup_action)
    attempt("report_channel", parse_report_channel)
    attempt("report_day", parse_weekday)
    attempt("memories", lambda v: _bool(v, False))
    attempt("memories_time", parse_time)
    attempt("report_time", parse_time)
    attempt("report_ntfy_url", lambda v: parse_webhook_url(v) if str(v or "").strip() else "")
    attempt("report_telegram_chat", lambda v: str(v or "").strip())
    attempt("timezone", parse_timezone)
    attempt("update_check", lambda v: _bool(v, True))
    attempt("update_repo", parse_repo)
    attempt("update_webhook_url", lambda v: parse_webhook_url(v) if str(v or "").strip() else "")
    attempt("update_webhook_header", lambda v: str(v or "").strip())
    attempt("mqtt_enabled", lambda v: _bool(v, False))
    attempt("mqtt_host", lambda v: parse_host(v) if str(v or "").strip() else "")
    attempt("mqtt_port", parse_port)
    attempt("mqtt_user", lambda v: str(v or "").strip())
    attempt("mqtt_base_topic", parse_topic)
    attempt("mqtt_discovery_prefix", parse_topic)
    attempt("mqtt_publish_interval", parse_publish_interval)
    attempt("public_url", lambda v: normalize_url(v) if str(v or "").strip() else "")
    attempt("ftp_host", lambda v: parse_host(v) if str(v or "").strip() else "")
    attempt("ftp_port", parse_port)
    attempt("ftp_user", lambda v: str(v or "").strip())
    attempt("ftp_tls", lambda v: _bool(v, False))
    attempt("ftp_dir", parse_remote_dir)
    attempt("ftp_public_url", parse_public_url)
    attempt("upload_album", lambda v: _non_empty(v, "Anfang der Album-Namen zum Hochladen"))
    attempt("upload_format", parse_upload_format)
    attempt("upload_auto", lambda v: _bool(v, False))
    attempt("upload_remove", lambda v: _bool(v, True))
    attempt("upload_notify", lambda v: _bool(v, False))
    attempt("upload_counter", lambda v: _bool(v, True))
    attempt("upload_access_notify", parse_access_notify)
    attempt("upload_expiry_days", parse_expiry_days)
    attempt("health_upload_days", parse_health_upload_days)
    attempt("health_disk_percent", parse_health_disk_percent)
    attempt("health_backup_days", parse_health_backup_days)
    attempt("health_notify", lambda v: _bool(v, True))
    if stored.get("update_webhook_header") == "" and "update_webhook_secret" not in current.locked:
        stored.pop("update_webhook_secret", None)  # ohne Header-Name kein Header-Wert
        changes = {k: v for k, v in changes.items() if k != "update_webhook_secret"}
    for secret in ("update_github_token", "update_webhook_secret", "report_ntfy_token", "report_telegram_token",
                   "mqtt_password", "ftp_password", "upload_gallery_password"):
        # leer = unverändert, null = löschen
        if secret in changes and not blocked(secret):
            if changes[secret] is None:
                stored.pop(secret, None)
            elif str(changes[secret]).strip():
                stored[secret] = str(changes[secret]).strip()

    if "benutzer" in changes and not blocked("users"):
        old = dict(stored.get("users") or current.users)
        new: dict[str, str] = {}
        for entry in changes["benutzer"] or []:
            try:
                name = check_user_name(entry.get("name", ""))
            except ConfigError as exc:
                errors.append(str(exc))
                continue
            if name in new:
                errors.append(f"Benutzer {name!r} ist doppelt")
                continue
            key = (entry.get("key") or "").strip()
            if not key:
                key = old.get((entry.get("alt") or name).lower(), "")
            if not key:
                errors.append(f"Für {name!r} fehlt der API-Key")
                continue
            new[name] = key
        stored["users"] = new

    if "web_user" in changes or "web_password" in changes:
        if not blocked("web_user") and not blocked("web_password"):
            user = (changes.get("web_user", stored.get("web_user")) or "").strip()
            pw = changes.get("web_password") or ""
            if not user:
                stored.pop("web_user", None)
                stored.pop("web_password_hash", None)
            else:
                if pw:
                    if len(pw) < 6:
                        errors.append("Passwort bitte mit mindestens 6 Zeichen")
                    else:
                        stored["web_password_hash"] = hash_password(pw)
                elif not stored.get("web_password_hash"):
                    errors.append("Für den Login bitte ein Passwort setzen")
                stored["web_user"] = user

    if errors:
        raise ConfigError("\n".join(errors))
    try:
        current.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = current.settings_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(stored, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(current.settings_file)
    except OSError as exc:
        raise ConfigError(f"Einstellungen nicht speicherbar in {current.data_dir}: {exc} "
                          f"(Rechte des data-Ordners prüfen: chown 1000:1000)") from exc
    return stored


def parse_edit_keep(value: Any) -> str:
    v = str(value or "").strip().lower()
    if v not in ("bearbeitung", "original"):
        raise ConfigError(f"Bei Bearbeitungen behalten: 'bearbeitung' oder 'original' (ist: {value!r})")
    return v


def _int_range(value: Any, low: int, high: int, label: str) -> int:
    try:
        n = int(float(str(value).replace(",", ".")))
    except ValueError as exc:
        raise ConfigError(f"{label} muss eine ganze Zahl sein") from exc
    if not low <= n <= high:
        raise ConfigError(f"{label} muss zwischen {low} und {high} liegen")
    return n


def parse_homes(value: Any) -> list[dict[str, Any]]:
    """Zuhause von Hand: Liste von {name, breite, laenge} (höchstens 5)."""
    if value in (None, ""):
        return []
    if not isinstance(value, list) or len(value) > 5:
        raise ConfigError("Zuhause: Liste mit höchstens 5 Orten erwartet")
    out = []
    for h in value:
        try:
            lat, lon = float(h["breite"]), float(h["laenge"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ConfigError("Zuhause: jeder Ort braucht breite und laenge") from exc
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ConfigError("Zuhause: Koordinaten außerhalb des gültigen Bereichs")
        out.append({"name": str(h.get("name") or f"{lat:.2f}, {lon:.2f}").strip(), "breite": lat, "laenge": lon})
    return out


def _stored_homes(stored: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        return parse_homes(stored.get("album_home"))
    except ConfigError as exc:
        log.warning("Gespeichertes Zuhause ungültig (%s) – automatisch erkennen", exc)
        return []


def parse_min_km(value: Any) -> int:
    return _int_range(value, 5, 2000, "Entfernung für Reisen (km)")


def parse_min_media(value: Any) -> int:
    return _int_range(value, 3, 1000, "Mindestzahl Medien für Albumvorschläge")


def parse_host(value: Any) -> str:
    """Rechnername oder IP eines Servers (MQTT, FTP) – ohne Schema und Port."""
    v = str(value or "").strip()
    v = re.sub(r"^(mqtts?|tcp|ftps?|sftp)://", "", v).rstrip("/")
    if not re.match(r"^[A-Za-z0-9.\-]+$", v):
        raise ConfigError(f"Server: Rechnername oder IP, z. B. 192.168.0.102 (ist: {value!r})")
    return v


def parse_remote_dir(value: Any) -> str:
    v = "/" + str(value or "").strip().strip("/")
    if ".." in v.split("/"):
        raise ConfigError("FTP-Ordner ohne „..“")
    return v


def parse_public_url(value: Any) -> str:
    v = str(value or "").strip().rstrip("/")
    if v and not re.match(r"^https?://[^\s/]+", v):
        raise ConfigError(f"Web-Adresse des FTP-Ordners muss mit http:// oder https:// beginnen (ist: {value!r})")
    return v


def parse_upload_format(value: Any) -> str:
    v = str(value or "").strip().lower()
    if v not in ("jpg", "original"):
        raise ConfigError("Format zum Hochladen: jpg oder original")
    return v


def parse_port(value: Any) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"Port muss eine Zahl sein (ist: {value!r})") from exc
    if not 1 <= port <= 65535:
        raise ConfigError(f"Port 1–65535 (ist: {port})")
    return port


def parse_topic(value: Any) -> str:
    v = str(value or "").strip().strip("/")
    if not v or any(c in v for c in "#+ ") or "//" in v:
        raise ConfigError(f"MQTT-Topic ohne Leerzeichen, # und + (ist: {value!r})")
    return v


def parse_publish_interval(value: Any) -> int:
    try:
        secs = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"MQTT-Intervall in Sekunden (ist: {value!r})") from exc
    if not 60 <= secs <= 86400:
        raise ConfigError(f"MQTT-Intervall 60–86400 Sekunden (ist: {secs})")
    return secs


AUTO_STAGE_KINDS = ("identisch", "messenger", "bearbeitung", "serien")


def parse_auto_stage(value: Any) -> list[str]:
    """Was nach dem Einlesen außer sicheren Orten automatisch vorgemerkt wird (Liste oder „a,b“)."""
    items = value if isinstance(value, (list, tuple)) else str(value or "").split(",")
    out = [str(v).strip().lower() for v in items if str(v).strip()]
    bad = [v for v in out if v not in AUTO_STAGE_KINDS]
    if bad:
        raise ConfigError(f"Automatisch vormerken: {', '.join(AUTO_STAGE_KINDS)} (unbekannt: {', '.join(bad)})")
    return [k for k in AUTO_STAGE_KINDS if k in out]


def parse_dup_action(value: Any) -> str:
    v = str(value or "").strip().lower()
    if v not in ("album", "papierkorb"):
        raise ConfigError(f"Duplikate automatisch: 'album' oder 'papierkorb' (ist: {value!r})")
    return v


def parse_report_channel(value: Any) -> str:
    v = str(value or "").strip().lower()
    if v in ("", "0", "false", "nein", "off"):
        return "aus"
    if v not in ("aus", "ntfy", "telegram"):
        raise ConfigError(f"Wochenbericht: 'aus', 'ntfy' oder 'telegram' (ist: {value!r})")
    return v


def parse_weekday(value: Any) -> int:
    names = ["mo", "di", "mi", "do", "fr", "sa", "so"]
    v = str(value).strip().lower()[:2]
    if v in names:
        return names.index(v)
    try:
        n = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"Wochentag: 0–6 oder Mo–So (ist: {value!r})") from exc
    if not 0 <= n <= 6:
        raise ConfigError("Wochentag: 0 (Montag) bis 6 (Sonntag)")
    return n


def parse_auto_scan(value: Any) -> str:
    v = str(value or "").strip().lower().replace("ä", "ae")
    if v in ("", "0", "false", "nein", "off"):
        return "aus"
    if v not in ("aus", "taeglich", "intervall"):
        raise ConfigError(f"Automatisch einlesen: 'aus', 'taeglich' oder 'intervall' (ist: {value!r})")
    return v


def parse_time(value: Any) -> str:
    m = re.match(r"^\s*(\d{1,2})[:.](\d{2})\s*$", str(value or ""))
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ConfigError(f"Uhrzeit bitte als HH:MM angeben, z. B. 03:00 (ist: {value!r})")
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def parse_scan_hours(value: Any) -> int:
    try:
        hours = int(float(str(value).replace(",", ".")))
    except ValueError as exc:
        raise ConfigError("Intervall muss eine ganze Zahl von Stunden sein") from exc
    if not 1 <= hours <= 168:
        raise ConfigError("Intervall muss zwischen 1 und 168 Stunden liegen")
    return hours


def parse_timezone(value: Any) -> str:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    tz = str(value or "").strip()
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ConfigError(f"Unbekannte Zeitzone {value!r} – z. B. Europe/Berlin") from exc
    return tz


def _non_empty(value: Any, label: str) -> str:
    v = str(value or "").strip()
    if not v:
        raise ConfigError(f"{label} darf nicht leer sein")
    return v
