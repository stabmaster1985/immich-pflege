from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from immich_pflege.client import ImmichError
from immich_pflege.health import Health, age_text, backup_time
from immich_pflege.mqtt import build_state, discovery, health_state
from immich_pflege.web.app import create_app


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


NOW = datetime.now(timezone.utc)


@pytest.fixture
def web(env, http):
    ext = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))  # ntfy, GitHub
    with TestClient(create_app({**env, "REPORT_CHANNEL": "ntfy", "REPORT_NTFY_URL": "https://ntfy.example/x"},
                               http=http, ext_http=ext)) as c:
        yield c


def points(r):
    return {p["id"]: p for p in r["punkte"]}


def make(web, sent=None, events=None, now=None):
    return Health(lambda: web.app.state.service, now=now,
                  notify=(lambda t, x: sent.append((t, x))) if sent is not None else None,
                  on_change=(lambda ch: events.append(ch)) if events is not None else None)


def test_helpers():
    assert age_text(timedelta(minutes=3)) == "vor 3 Min." and age_text(timedelta(hours=5)) == "vor 5 Std."
    assert age_text(timedelta(days=4)) == "vor 4 Tagen"
    t = backup_time("immich-db-backup-20261211T020000-v3.4.2-pg16.4.sql.gz", "Europe/Berlin")
    assert t == datetime(2026, 12, 11, 1, 0, tzinfo=timezone.utc)
    assert backup_time("immich-db-backup-1733889600000.sql.gz", "UTC") == datetime(2024, 12, 11, 4, 0, tzinfo=timezone.utc)
    assert backup_time("sonstwas.sql.gz", "UTC") is None


def test_overview_uploads_storage_and_admin_checks(web, state):
    state.add_asset("frank", "neu.jpg", None, utc=iso(NOW - timedelta(hours=3)))
    state.add_asset("julia", "extern.jpg", None, utc=iso(NOW - timedelta(hours=1)), library=True)  # zählt nicht
    r = web.get("/api/gesundheit").json()
    p = points(r)
    assert p["erreichbar"]["stufe"] == "ok" and "v3.2.4" in p["erreichbar"]["text"]
    assert p["upload:frank"]["stufe"] == "ok" and p["upload:frank"]["text"] == "Zuletzt vor 3 Std."
    assert p["upload:julia"]["stufe"] == "warnung" and "Seit über 31 Tagen" in p["upload:julia"]["text"]
    assert p["speicher"]["stufe"] == "ok" and "25 %" in p["speicher"]["text"]
    assert p["aufgaben"]["stufe"] == "unbekannt" and "queue.read" in p["aufgaben"]["text"]
    assert p["sicherung"]["stufe"] == "unbekannt" and "maintenance" in p["sicherung"]["text"]
    assert r["status"] == "warnung" and r["probleme"] == 1 and r["uploads"]["julia"] is None
    assert r["meldungen"] == [f"Uploads von julia: {p['upload:julia']['text']}"]


def test_upload_limit_off_and_configurable(web, state):
    state.add_asset("frank", "alt.jpg", None, utc=iso(NOW - timedelta(days=5)))
    p = points(web.get("/api/gesundheit").json())
    assert p["upload:frank"]["stufe"] == "warnung" and "vor 5 Tagen" in p["upload:frank"]["text"]
    web.put("/api/settings", json={"health_upload_days": 0})
    p = points(web.get("/api/gesundheit?frisch=1").json())
    assert p["upload:frank"]["stufe"] == "ok" and p["upload:julia"]["stufe"] == "ok"


def test_storage_full_and_disk_not_mounted(web, state):
    h = make(web)
    assert points(h.check())["speicher"]["stufe"] == "ok"
    state.storage = {"diskSizeRaw": 4_000_000_000_000, "diskUseRaw": 3_700_000_000_000, "diskAvailableRaw": 3 * 10**11,
                     "diskUsagePercentage": 92.5, "diskSize": "3.6 TiB", "diskUse": "3.4 TiB", "diskAvailable": "279 GiB"}
    p = points(h.check())
    assert p["speicher"]["stufe"] == "warnung" and "Grenze 90 %" in p["speicher"]["text"]
    # Platte nicht eingebunden: Immich sieht die kleine Systemplatte
    state.storage = {"diskSizeRaw": 20 * 10**9, "diskUseRaw": 18 * 10**9, "diskAvailableRaw": 2 * 10**9,
                     "diskUsagePercentage": 90.0, "diskSize": "18.6 GiB", "diskUse": "16.8 GiB", "diskAvailable": "1.9 GiB"}
    p = points(h.check())
    assert p["speicher"]["stufe"] == "fehler" and "eingebunden" in p["speicher"]["text"]
    assert points(h.check())["speicher"]["stufe"] == "fehler"  # bleibt, bis die Platte wieder da ist
    # bewusst getauscht: quittieren -> neue Größe ist normal (aber voll)
    assert points(h.acknowledge())["speicher"]["stufe"] == "warnung"


def test_failed_jobs_count_from_baseline(web, state):
    state.queue_stats = {"thumbnailGeneration": {"failed": 5}, "videoConversion": {"failed": 0, "waiting": 7}}
    h = make(web)
    p = points(h.check())
    assert p["aufgaben"]["stufe"] == "ok" and "gerade 7 in Arbeit" in p["aufgaben"]["text"]  # alte Fehler zählen nicht
    state.queue_stats["thumbnailGeneration"]["failed"] = 8
    state.queue_stats["videoConversion"]["failed"] = 1
    p = points(h.check())
    assert p["aufgaben"]["stufe"] == "warnung" and "Vorschaubilder 3, Videos umwandeln 1" in p["aufgaben"]["text"]
    assert points(h.acknowledge())["aufgaben"]["stufe"] == "ok"
    state.queue_stats["thumbnailGeneration"]["failed"] = 0  # Warteschlange geleert
    assert points(h.check())["aufgaben"]["stufe"] == "ok"
    state.queue_stats["thumbnailGeneration"]["failed"] = 2
    assert "Vorschaubilder 2" in points(h.check())["aufgaben"]["text"]


def test_database_backups(web, state):
    stamp = lambda dt: dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S")  # noqa: E731
    state.backups = []
    h = make(web)
    assert points(h.check())["sicherung"]["stufe"] == "warnung"
    state.backups = [{"filename": f"immich-db-backup-{stamp(NOW - timedelta(days=d))}-v3.4.2-pg16.sql.gz",
                      "filesize": 50 * 1024 * 1024, "timezone": "UTC"} for d in (5, 1, 3)]
    r = h.check()
    p = points(r)
    assert p["sicherung"]["stufe"] == "ok" and "vor 1 Tagen" not in p["sicherung"]["text"]
    assert "(3 vorhanden, 50 MB)" in p["sicherung"]["text"] and r["letzte_sicherung"]
    state.backups = state.backups[:1]  # nur die 5 Tage alte
    assert points(h.check())["sicherung"]["stufe"] == "warnung"
    web.put("/api/settings", json={"health_backup_days": 0})
    assert "sicherung" not in points(h.check())


def test_unreachable_reports_only_that(web, monkeypatch):
    h = make(web)

    def down():
        raise ImmichError("Immich nicht erreichbar (http://immich-server:2283/api): Connection refused")
    for c in web.app.state.service.clients.values():
        monkeypatch.setattr(c, "server_version", down)
    r = h.check()
    assert [p["id"] for p in r["punkte"]] == ["erreichbar"] and r["status"] == "fehler"


def test_notify_after_two_checks_and_when_fixed(web, state):
    sent, events = [], []
    h = make(web, sent, events)
    state.add_asset("julia", "j.jpg", None, utc=iso(NOW - timedelta(hours=1)))
    h.check()  # frank: nichts -> erst einmal gesehen
    assert sent == [] and events[-1]["neu"] == []
    h.check()
    assert len(sent) == 1 and sent[0][0] == "Immich: Problem" and "Uploads von frank" in sent[0][1]
    assert [p["id"] for p in events[-1]["neu"]] == ["upload:frank"]
    h.check()
    assert len(sent) == 1  # nicht noch einmal
    state.add_asset("frank", "f.jpg", None, utc=iso(NOW - timedelta(minutes=5)))
    h.check()
    assert sent[-1] == ("Immich: wieder in Ordnung", "✅ Uploads von frank: wieder in Ordnung")
    assert [p["id"] for p in events[-1]["behoben"]] == ["upload:frank"]
    # Zustand überlebt einen Neustart
    h2 = make(web, sent, events)
    h2.check()
    h2.check()
    assert len(sent) == 2


def test_notify_respects_setting(web, state):
    sent = []
    web.put("/api/settings", json={"health_notify": False})
    h = make(web, sent)
    h.check()
    h.check()
    assert sent == []


def test_tick_interval(web):
    t = [NOW]
    h = make(web, now=lambda: t[0])
    h.tick()
    first = h.result()
    h.tick()
    assert h.result() is first
    t[0] += timedelta(minutes=11)
    h.tick()
    assert h.result() is not first


def test_mqtt_state_and_discovery(web, state):
    state.add_asset("frank", "neu.jpg", None, utc=iso(NOW - timedelta(hours=3)))
    web.get("/api/gesundheit")
    svc = web.app.state.service
    extra = health_state(web.app.state.health.result(), {"besucher": 4, "laden": 2, "galerien": {"Fest": 4}})
    st = build_state(svc, "1", False, extra)
    assert st["immich_zustand"] == "warnung" and st["immich_problem"] is True
    assert st["speicher_belegt_prozent"] == 25.0 and st["uploads"]["frank"] and st["letzter_upload"]
    assert st["galerie_besucher"] == 4 and st["galerien"] == {"Fest": 4}
    empty = health_state(None, None)
    assert empty["immich_problem"] is False and empty["galerie_besucher"] is None
    items = dict(discovery(svc.settings, "1"))
    ev = items["homeassistant/event/immich_pflege/ereignis/config"]
    assert ev["state_topic"] == "immich_pflege/ereignis" and "problem" in ev["event_types"]
    prob = items["homeassistant/binary_sensor/immich_pflege/immich_problem/config"]
    assert prob["device_class"] == "problem" and "gesundheit_meldungen" in prob["json_attributes_template"]


def test_quittieren_endpoint(web, state):
    state.queue_stats = {"ocr": {"failed": 1}}
    web.get("/api/gesundheit")
    state.queue_stats["ocr"]["failed"] = 4
    assert points(web.get("/api/gesundheit?frisch=1").json())["aufgaben"]["stufe"] == "warnung"
    assert points(web.post("/api/gesundheit/quittieren").json())["aufgaben"]["stufe"] == "ok"
