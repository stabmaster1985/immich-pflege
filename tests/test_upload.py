"""Hochladen per FTP gegen einen echten FTP-Server (pyftpdlib) im Test."""

import threading
import time

import pytest
from fastapi.testclient import TestClient

from immich_pflege.web.app import create_app

pyftpdlib = pytest.importorskip("pyftpdlib")
from pyftpdlib.authorizers import DummyAuthorizer  # noqa: E402
from pyftpdlib.handlers import FTPHandler  # noqa: E402
from pyftpdlib.servers import FTPServer  # noqa: E402


@pytest.fixture
def ftp(tmp_path):
    root = tmp_path / "ftp"
    root.mkdir()
    auth = DummyAuthorizer()
    auth.add_user("pflege", "geheim", str(root), perm="elradfmw")
    handler = type("H", (FTPHandler,), {"authorizer": auth, "passive_ports": None})
    server = FTPServer(("127.0.0.1", 0), handler)
    port = server.socket.getsockname()[1]
    t = threading.Thread(target=server.serve_forever, kwargs={"timeout": 0.2}, daemon=True)
    t.start()
    yield root, port
    server.close_all()


@pytest.fixture
def web(env, http, ftp):
    root, port = ftp
    env = {**env, "FTP_HOST": "127.0.0.1", "FTP_PORT": str(port), "FTP_USER": "pflege", "FTP_PASSWORD": "geheim",
           "FTP_DIR": "/fotos", "FTP_PUBLIC_URL": "https://example.org/fotos"}
    with TestClient(create_app(env, http=http, auto_scan_enabled=False)) as c:
        c.get("/api/duplicates")  # einlesen
        yield c


def own(state, user):
    return [i for i, a in state.assets.items() if state.user_by_id(a["ownerId"])["name"].lower() == user
            and a["type"] == "IMAGE" and not a["isTrashed"]]


def test_upload_events_to_own_folders_with_links(web, state, ftp):
    root, _ = ftp
    fr, ju = own(state, "frank"), own(state, "julia")
    oma = state.add_album("frank", "📤 Geburtstag Oma", fr[:2] + ju[:1], shared={"julia": "editor"})
    fest = state.add_album("julia", "📤 Sommerfest 2026", ju[1:2])
    state.add_album("frank", "Urlaub", fr[2:3])  # ohne 📤: kein Event
    v = web.get("/api/upload").json()
    assert [e["event"] for e in v["events"]] == ["Geburtstag Oma", "Sommerfest 2026"]
    assert [e["ordner"] for e in v["events"]] == ["Geburtstag_Oma", "Sommerfest_2026"]
    r = web.post("/api/upload", json={"warten": True}).json()["durchgaenge"]
    assert [len(b["dateien"]) for b in r] == [3, 1] and not any(b["fehler"] for b in r)
    folder = root / "fotos" / "Geburtstag_Oma"
    names = sorted(p.name for p in folder.iterdir())
    assert "index.html" in names and "links.txt" in names and "vorschau" in names and ".zugriffe.php" in names and len(names) == 7
    assert len(list((folder / "vorschau").iterdir())) == 3  # kleine Vorschaubilder für die Kacheln
    assert 'src="vorschau/' in (folder / "index.html").read_text()
    b = r[0]
    assert b["galerie"] == "https://example.org/fotos/Geburtstag_Oma/index.html"
    assert all(f["url"].startswith("https://example.org/fotos/Geburtstag_Oma/") for f in b["dateien"])
    assert (folder / "links.txt").read_text().split() == [f["url"] for f in b["dateien"]]
    assert (root / "fotos" / "Sommerfest_2026" / "index.html").exists()
    assert state.asset_ids_in_album(oma) == set() and state.asset_ids_in_album(fest) == set()
    assert web.get("/api/history").json()["eintraege"][0]["titel"].startswith("📤 Sommerfest 2026: 1 hochgeladen")
    assert web.post("/api/upload", json={"warten": True}).status_code == 400  # nichts mehr da
    # später mehr ins selbe Album: selber Ordner, Galerie zeigt alle, Link bleibt gleich
    state.assets[fr[3]]["_albums"].add(oma)
    b2 = web.post("/api/upload", json={"ordner": ["Geburtstag_Oma"], "warten": True}).json()["durchgaenge"][0]
    assert b2["galerie"] == b["galerie"] and len(b2["dateien"]) == 1
    assert len((folder / "links.txt").read_text().split()) == 4
    # einen Durchgang löschen: Galerie bleibt für den Rest
    web.delete(f"/api/upload/{b2['id']}")
    assert len((folder / "links.txt").read_text().split()) == 3 and folder.exists()
    web.delete(f"/api/upload/{b['id']}")
    assert not folder.exists()


def test_upload_videos_and_original(web, state, ftp):
    root, _ = ftp
    web.put("/api/settings", json={"upload_format": "original", "upload_remove": False})
    vid = state.add_asset("frank", "VID_0001.MOV", "2026-07-01T10:00:00.000Z", type="VIDEO", duration="0:00:12.000")
    pic = own(state, "frank")[0]
    album = state.add_album("frank", "📤 Video-Test", [vid, pic])
    web.post("/api/scan", json={"wait": True})
    b = web.post("/api/upload", json={"warten": True}).json()["durchgaenge"][0]
    names = {f["name"]: f for f in b["dateien"]}
    assert "VID_0001.mov" in names and names["VID_0001.mov"]["bild"] is False
    folder = root / "fotos" / "Video-Test"
    assert (folder / "VID_0001.mov").read_bytes() == b"ORIGINAL"
    page = (folder / "index.html").read_text()
    assert '<span class="len">0:12</span>' in page and 'class="dl" href="VID_0001.mov" download' in page
    assert 'class="t vid" href="VID_0001.mov"' in page and '"poster": "vorschau/VID_0001.mov.' in page
    assert state.asset_ids_in_album(album) == {vid, pic}  # nicht herausgenommen
    t = web.post("/api/upload/test", json={}).json()
    assert t["ok"] and t["beispiel_link"].startswith("https://example.org/fotos/")
    bad = web.post("/api/upload/test", json={"ftp_password": "falsch"})
    assert bad.status_code == 400 and "FTP" in bad.json()["fehler"]
    assert "geheim" not in web.get("/api/settings").text


def test_safe_names():
    from immich_pflege.ftpupload import safe_name
    taken = set()
    assert safe_name("IMG 1234 (1).HEIC", taken) == "IMG_1234_1.heic"
    assert safe_name("IMG 1234 (1).heic", taken) == "IMG_1234_1-2.heic"
    assert safe_name("../../etc/passwd", taken) == "passwd"
    assert safe_name("..\\x\\Bild.JPG", taken) == "Bild.jpg"
    from immich_pflege.ftpupload import folder_name
    assert folder_name("Geburtstag Oma 2026") == "Geburtstag_Oma_2026" and folder_name("  ") == "Hochladen"
    assert folder_name("Köln/../x") == "Köln_.._x"


def test_marked_album_keeps_content_and_uploads_only_new(web, state, ftp):
    root, _ = ftp
    fr = own(state, "frank")
    album = state.add_album("frank", "Geburtstag Oma", fr[:2], description="Schöner Tag #Hochladen")
    state.add_album("frank", "Anderes", fr[2:3], description="kein Merkmal")
    v = web.get("/api/upload").json()
    assert [(e["event"], len(e["medien"])) for e in v["events"]] == [("Geburtstag Oma", 2)]
    b = web.post("/api/upload", json={"warten": True}).json()["durchgaenge"][0]
    assert b["galerie"] == "https://example.org/fotos/Geburtstag_Oma/index.html"
    assert state.asset_ids_in_album(album) == set(fr[:2])  # bleibt im Album
    ev = web.get("/api/upload").json()["events"][0]
    assert ev["medien"] == [] and ev["schon_oben"] == 2  # nichts doppelt
    state.assets[fr[3]]["_albums"].add(album)
    b2 = web.post("/api/upload", json={"warten": True}).json()["durchgaenge"][0]
    assert [f["asset"] for f in b2["dateien"]] == [fr[3]]
    assert len((root / "fotos" / "Geburtstag_Oma" / "links.txt").read_text().split()) == 3


def wait_done(web, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        p = web.get("/api/upload/status").json()
        if not p["laeuft"]:
            return p
        time.sleep(0.05)
    raise AssertionError("Hochladen wurde nicht fertig")


def test_upload_in_background_with_progress_and_cancel(web, state, ftp, monkeypatch):
    root, _ = ftp
    fr = own(state, "frank")
    state.add_album("frank", "📤 Hintergrund", fr[:3])
    r = web.post("/api/upload", json={}).json()["fortschritt"]  # antwortet sofort
    assert r["laeuft"] and r["medien_gesamt"] == 3 and r["events_gesamt"] == 1
    assert web.post("/api/upload", json={}).status_code == 400  # nicht doppelt
    p = wait_done(web)
    assert p["fertig"] == 3 and p["fehler"] is None and not p["abgebrochen"] and p["bytes_gesamt"] > 0
    assert p["durchgaenge"][0]["galerie"].endswith("/Hintergrund/index.html")
    assert web.get("/api/upload").json()["fortschritt"]["fertig"] == 3
    assert web.post("/api/upload/abbrechen").status_code == 400  # läuft nichts
    # Abbrechen: nach der laufenden Datei ist Schluss, das Hochgeladene bleibt samt Galerie
    import immich_pflege.svc_upload as su
    real = su.download
    gate = threading.Event()

    def slow(*a, **kw):
        gate.wait(5)
        return real(*a, **kw)

    monkeypatch.setattr(su, "download", slow)
    state.add_album("frank", "📤 Abbruch", fr[3:6])
    web.post("/api/upload", json={})
    for _ in range(100):  # warten, bis die erste Datei in Arbeit ist
        if web.get("/api/upload/status").json()["schritt"]:
            break
        time.sleep(0.02)
    assert web.post("/api/upload/abbrechen").json()["abbrechen"] is True
    gate.set()
    p = wait_done(web)
    assert p["abgebrochen"] and len(p["durchgaenge"][0]["dateien"]) == 1
    assert (root / "fotos" / "Abbruch" / "index.html").exists()
    ev = next(e for e in web.get("/api/upload").json()["events"] if e["event"] == "Abbruch")
    assert len(ev["medien"]) == 2  # Rest wartet weiter


class Crash(BaseException):
    """Wie ein Neustart mitten im Hochladen (kein Exception – wird nirgends abgefangen)."""


def test_crash_midway_knows_what_is_uploaded(web, state, ftp, monkeypatch):
    root, _ = ftp
    import immich_pflege.svc_upload as su
    fr = own(state, "frank")
    album = state.add_album("frank", "📤 Absturz", fr[:4])
    real, calls = su.download, []

    def crashing(*a, **kw):
        calls.append(1)
        if len(calls) == 3:
            raise Crash()
        return real(*a, **kw)

    monkeypatch.setattr(su, "download", crashing)
    service = web.app.state.service
    with pytest.raises(Crash):
        service.upload_now()
    su._progress.clear()
    su._progress["laeuft"] = False
    # gemerkt: 2 Dateien, Durchgang als unvollständig markiert; ein Rest einer halben Datei liegt auf dem Server
    store = service.upload_store()
    b = store.batches[0]
    assert len(b["dateien"]) == 2 and b["unvollstaendig"]
    folder = root / "fotos" / "Absturz"
    (folder / "HALB.jpg").write_bytes(b"x")
    b["laufend"] = "HALB.jpg"
    store.save(b)
    v = web.get("/api/upload").json()
    ev = next(e for e in v["events"] if e["event"] == "Absturz")
    assert len(ev["medien"]) == 2 and ev["schon_oben"] == 2  # nichts doppelt
    monkeypatch.setattr(su, "download", real)
    r = web.post("/api/upload", json={"warten": True}).json()["durchgaenge"]
    assert len(r[0]["dateien"]) == 2
    names = sorted(p.name for p in folder.iterdir())
    assert len(names) == 8 and "HALB.jpg" not in names  # 4 Bilder (eins heißt im Test doppelt -> -2), Galerie, vorschau/
    assert len((folder / "links.txt").read_text().split()) == 4  # Galerie zeigt alle
    assert state.asset_ids_in_album(album) == set()  # auch die vor dem Absturz hochgeladenen sind raus
    old = service.upload_store().get(b["id"])
    assert not old.get("unvollstaendig") and not old.get("laufend") and old["abgebrochen"]


def test_connection_drop_reconnects(web, state, ftp, monkeypatch):
    import ftplib
    root, _ = ftp
    fr = own(state, "frank")
    state.add_album("frank", "📤 Wackel", fr[:3])
    real, calls = ftplib.FTP.storbinary, []

    def flaky(self, cmd, *a, **kw):
        if "/vorschau/" not in cmd and not cmd.endswith((".html", ".txt")):
            calls.append(cmd)
        if len(calls) == 2 and "/vorschau/" not in cmd and calls.count(cmd) == 1 and cmd == calls[-1]:
            raise ConnectionResetError("Verbindung weg")
        return real(self, cmd, *a, **kw)

    monkeypatch.setattr(ftplib.FTP, "storbinary", flaky)
    b = web.post("/api/upload", json={"warten": True}).json()["durchgaenge"][0]
    assert len(b["dateien"]) == 3 and not b["fehler"] and b["galerie"]
    assert len(list((root / "fotos" / "Wackel").iterdir())) == 7


def test_server_gone_keeps_rest_for_later(web, state, ftp, monkeypatch):
    import ftplib
    from immich_pflege.ftpupload import FtpTarget, UploadError
    fr = own(state, "frank")
    album = state.add_album("frank", "📤 Weg", fr[:3])
    real_store, real_connect, calls = ftplib.FTP.storbinary, FtpTarget.connect, []

    def dying(self, cmd, *a, **kw):
        calls.append(cmd)
        if len(calls) >= 2:
            raise ConnectionResetError("Verbindung weg")
        return real_store(self, cmd, *a, **kw)

    def connect(self):
        if calls:
            raise UploadError("FTP: nicht erreichbar")
        return real_connect(self)

    monkeypatch.setattr(ftplib.FTP, "storbinary", dying)
    monkeypatch.setattr(FtpTarget, "connect", connect)
    b = web.post("/api/upload", json={"warten": True}).json()["durchgaenge"][0]
    assert len(b["dateien"]) == 1 and b["abgebrochen"] and b["galerie_fehlt"]
    assert len(state.asset_ids_in_album(album)) == 2  # der Rest wartet
    monkeypatch.setattr(ftplib.FTP, "storbinary", real_store)
    monkeypatch.setattr(FtpTarget, "connect", real_connect)
    calls.clear()
    b2 = web.post("/api/upload", json={"warten": True}).json()["durchgaenge"][0]
    assert len(b2["dateien"]) == 2 and b2["galerie"]
    root, _ = ftp
    assert len((root / "fotos" / "Weg" / "links.txt").read_text().split()) == 3
    assert state.asset_ids_in_album(album) == set()


def test_gallery_exists_while_uploading(web, state, ftp, monkeypatch):
    root, _ = ftp
    import immich_pflege.svc_upload as su
    fr = own(state, "frank")
    state.add_album("frank", "📤 Früh", fr[:3])
    real, calls, gate = su.download, [], threading.Event()

    def slow(*a, **kw):
        calls.append(1)
        if len(calls) == 3:
            gate.wait(5)
        return real(*a, **kw)

    monkeypatch.setattr(su, "download", slow)
    web.post("/api/upload", json={})
    for _ in range(200):
        p = web.get("/api/upload/status").json()
        if p.get("galerie") and len(calls) == 3:
            break
        time.sleep(0.02)
    assert p["laeuft"] and p["galerie"].endswith("/Fr%C3%BCh/index.html")  # Link schon während des Hochladens
    assert (root / "fotos" / "Früh" / "index.html").exists()
    gate.set()
    assert wait_done(web)["fertig"] == 3
    assert len((root / "fotos" / "Früh" / "links.txt").read_text().split()) == 3


def test_refresh_old_gallery(web, state, ftp):
    root, _ = ftp
    vid = state.add_asset("frank", "VID_0002.MOV", "2026-07-01T10:00:00.000Z", type="VIDEO", duration="0:01:05.000")
    pic = own(state, "frank")[0]
    state.add_album("frank", "📤 Alt", [vid, pic])
    web.post("/api/scan", json={"wait": True})
    b = web.post("/api/upload", json={"warten": True}).json()["durchgaenge"][0]
    # wie aus einer älteren Version: ohne Vorschaubilder und Länge
    service = web.app.state.service
    stored = service.upload_store().get(b["id"])
    for f in stored["dateien"]:
        f.pop("vorschau", None)
        f.pop("dauer_s", None)
    folder = root / "fotos" / "Alt"
    for p in (folder / "vorschau").iterdir():
        p.unlink()
    service.cached_library().assets[vid].duration_ms = None  # Zwischenspeicher aus älterer Version: ohne Länge
    r = web.post(f"/api/upload/{b['id']}/galerie").json()
    assert r["dateien"] == 2 and r["vorschauen_nachgeladen"] == 2
    assert len(list((folder / "vorschau").iterdir())) == 2
    page = (folder / "index.html").read_text()
    assert '<span class="len">1:05</span>' in page and 'src="vorschau/' in page
    assert all(f.get("vorschau") for f in service.upload_store().get(b["id"])["dateien"])


def test_video_length_without_cached_duration(web, state, ftp):
    root, _ = ftp
    vid = state.add_asset("frank", "VID_0003.MOV", "2026-07-01T10:00:00.000Z", type="VIDEO", duration="0:00:42.000")
    state.add_album("frank", "📤 Laenge", [vid])
    web.post("/api/scan", json={"wait": True})
    web.app.state.service.cached_library().assets[vid].duration_ms = None
    web.post("/api/upload", json={"warten": True})
    assert '<span class="len">0:42</span>' in (root / "fotos" / "Laenge" / "index.html").read_text()


def test_links_follow_changed_public_url(web, state, ftp):
    root, _ = ftp
    fr = own(state, "frank")
    state.add_album("frank", "📤 Umzug", fr[:2])
    b = web.post("/api/upload", json={"warten": True}).json()["durchgaenge"][0]
    assert b["galerie"] == "https://example.org/fotos/Umzug/index.html"
    # (im Test kommt die Adresse aus der Umgebung und ist in der Oberfläche gesperrt – daher direkt)
    object.__setattr__(web.app.state.service.settings, "ftp_public_url", "https://neu.example.org/bilder/fotos")
    v = web.get("/api/upload").json()
    nb = next(x for x in v["durchgaenge"] if x["id"] == b["id"])
    assert nb["galerie"] == "https://neu.example.org/bilder/fotos/Umzug/index.html"
    assert all(f["url"].startswith("https://neu.example.org/bilder/fotos/Umzug/") for f in nb["dateien"])
    # Galerie auffrischen schreibt auch links.txt mit den neuen Adressen
    web.post(f"/api/upload/{b['id']}/galerie")
    assert (root / "fotos" / "Umzug" / "links.txt").read_text().startswith("https://neu.example.org/bilder/fotos/Umzug/")


@pytest.fixture
def php_web(env, http, ftp):
    """Wie ``web``, aber die Galerien liefert ein echter PHP-Webserver aus (für den Zugriffszähler)."""
    import shutil
    import socket
    import subprocess
    if not shutil.which("php"):
        pytest.skip("php nicht installiert")
    root, port = ftp
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        web_port = s.getsockname()[1]
    proc = subprocess.Popen(["php", "-S", f"127.0.0.1:{web_port}", "-t", str(root)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.5)
    env = {**env, "FTP_HOST": "127.0.0.1", "FTP_PORT": str(port), "FTP_USER": "pflege", "FTP_PASSWORD": "geheim",
           "FTP_DIR": "/fotos", "FTP_PUBLIC_URL": f"http://127.0.0.1:{web_port}/fotos"}
    try:
        with TestClient(create_app(env, http=http, auto_scan_enabled=False)) as c:
            c.get("/api/duplicates")
            yield c, f"http://127.0.0.1:{web_port}/fotos"
    finally:
        proc.terminate()


def test_counter_with_real_php(php_web, state, ftp):
    import httpx
    web, base = php_web
    root, _ = ftp
    vid = state.add_asset("frank", "VID_0004.MOV", "2026-07-01T10:00:00.000Z", type="VIDEO", duration="0:00:20.000")
    pic = own(state, "frank")[0]
    state.add_album("frank", "📤 Zaehler", [vid, pic])
    web.post("/api/scan", json={"wait": True})
    b = web.post("/api/upload", json={"warten": True}).json()["durchgaenge"][0]
    names = {f["name"] for f in b["dateien"]}
    video = next(n for n in names if n.endswith(".mov"))
    photo = next(n for n in names if not n.endswith(".mov"))
    assert (root / "fotos" / "zaehler.php").exists() and "zaehler.php?o=" in (root / "fotos" / "Zaehler" / "index.html").read_text()
    t = web.post("/api/upload/test", json={}).json()
    assert t["zaehler"]["ok"] and t["zaehler"]["php"]

    def hit(**q):
        return httpx.get(f"{base}/zaehler.php", params=q, headers={"user-agent": q.pop("ua", "Test")}).status_code

    assert hit(o="Zaehler", t="seite") == 200
    assert hit(o="Zaehler", t="seite", ua="Anderes Handy") == 200
    assert hit(o="Zaehler", t="abspielen", f=video) == 200
    assert hit(o="Zaehler", t="laden", f=video) == 200
    assert hit(o="Zaehler", t="ansehen", f=photo) == 200
    # Unsinn wird abgewiesen: fremde Ordner, erfundene Dateien, Pfade nach draußen
    assert hit(o="../..", t="seite") == 400
    assert hit(o="Zaehler", t="laden", f="gibts-nicht.jpg") == 400
    assert hit(o="Zaehler", t="laden", f="../zaehler.php") == 400
    assert hit(o="Zaehler", t="hacken") == 400
    assert httpx.get(f"{base}/Zaehler/.zugriffe.php").text == ""  # Zahlen im Browser nicht lesbar
    c = web.get("/api/upload/zugriffe").json()
    z = c["ordner"]["/fotos/Zaehler"]
    assert z["seitenaufrufe"] == 2 and z["besucher"] == 2
    assert z["dateien"][video]["abspielen"] == 1 and z["dateien"][video]["laden"] == 1
    assert z["dateien"][photo]["ansehen"] == 1
    raw = (root / "fotos" / "Zaehler" / ".zugriffe.php").read_text()
    assert "127.0.0.1" not in raw  # keine IP-Adressen gespeichert
    # neue Galerie-Fassung (Auffrischen) setzt die Zahlen nicht zurück
    web.post(f"/api/upload/{b['id']}/galerie")
    import immich_pflege.svc_upload as su
    su._counts_cache.clear()
    assert web.get("/api/upload/zugriffe").json()["ordner"]["/fotos/Zaehler"]["seitenaufrufe"] == 2


def _counts(root, folder, visitors, downloads=0):
    import json
    d = {"seite": visitors, "besucher": {f"h{i}": "x" for i in range(visitors)},
         "dateien": {"a.jpg": {"laden": downloads}} if downloads else {}}
    (root / "fotos" / folder / ".zugriffe.php").write_text("<?php exit; ?>\n" + json.dumps(d))


def test_access_notifications(web, state, ftp):
    from immich_pflege.access import AccessWatch
    import immich_pflege.svc_upload as su
    root, _ = ftp
    web.put("/api/settings", json={"report_channel": "ntfy", "report_ntfy_url": "https://ntfy.example/x"})
    fr = own(state, "frank")
    state.add_album("frank", "📤 Fest", fr[:2])
    b = web.post("/api/upload", json={"warten": True}).json()["durchgaenge"][0]
    sent, events = [], []
    w = AccessWatch(lambda: web.app.state.service, notify=lambda t, x, link: sent.append((t, x, link)),
                    on_event=lambda typ, **d: events.append((typ, d)))
    _counts(root, "Fest", 2)
    assert w.check() == [] and sent == []  # erster Lauf: alte Besuche nur merken
    assert w.summary() == {"besucher": 2, "laden": 0, "galerien": {"Fest": 2}}
    _counts(root, "Fest", 3, 1)
    found = w.check()
    assert [m["typ"] for m in found] == ["galerie_download"]  # Besuche gab es schon, erster Download ist neu
    assert sent == [("📸 Galerie-Zugriff", "⬇ „Fest“: erste Datei heruntergeladen", b["galerie"])]
    assert events[0][0] == "galerie_download" and events[0][1]["galerie"] == "Fest" and events[0][1]["besucher"] == 3
    assert w.check() == []  # nichts Neues
    web.put("/api/settings", json={"upload_access_notify": "alle"})
    _counts(root, "Fest", 5, 3)
    assert [m["text"] for m in w.check()] == ["👀 „Fest“: 2 neue Besucher (insgesamt 5)",
                                               "⬇ „Fest“: 2 neue Downloads (insgesamt 3)"]
    assert len(sent) == 2  # eine Nachricht je Galerie
    # neue Galerie: erster Besuch
    web.put("/api/settings", json={"upload_access_notify": "erster"})
    state.add_album("frank", "📤 Neu", fr[2:3])
    web.post("/api/upload", json={"warten": True})
    su._counts_cache.clear()
    _counts(root, "Neu", 1)
    assert [m["text"] for m in w.check()] == ["👀 „Neu“ wurde zum ersten Mal angesehen"]
    web.put("/api/settings", json={"upload_access_notify": "aus"})
    _counts(root, "Neu", 4, 2)
    assert w.check() == [] and w.summary()["besucher"] == 9


def test_access_tick_needs_counter(web, state):
    from immich_pflege.access import AccessWatch
    calls = []
    w = AccessWatch(lambda: web.app.state.service, clock=lambda: 0.0)
    w.check = lambda: calls.append(1) or []  # type: ignore[method-assign]
    web.put("/api/settings", json={"upload_counter": False})
    w.tick()
    assert calls == []
    web.put("/api/settings", json={"upload_counter": True})
    w.tick()
    w.tick()  # innerhalb von 15 Minuten nicht noch einmal
    assert calls == [1]


def test_gallery_password_and_expiry_with_php(php_web, state, ftp):
    import httpx
    web, base = php_web
    root, _ = ftp
    fr = own(state, "frank")
    state.add_album("frank", "📤 Offen", fr[:1])
    old = web.post("/api/upload", json={"warten": True}).json()["durchgaenge"][0]
    # Standard für neue Galerien: 30 Tage, Passwort – die vorhandene bleibt, wie sie ist
    web.put("/api/settings", json={"upload_expiry_days": 30, "upload_gallery_password": "sommer26"})
    assert web.get("/api/settings").json()["upload_gallery_password_gesetzt"] is True
    assert "sommer26" not in web.get("/api/settings").text
    state.add_album("frank", "📤 Offen", fr[1:2])
    state.add_album("frank", "📤 Privat", fr[2:4])
    web.post("/api/upload", json={"warten": True})
    batches = web.get("/api/upload").json()["durchgaenge"]  # neueste zuerst, mit Links und Schutz
    offen, privat = (next(b for b in batches if b["event"] == e) for e in ("Offen", "Privat"))
    assert not (root / "fotos" / "Offen" / "index.php").exists() and (root / "fotos" / "Offen" / "links.txt").exists()
    assert offen["schutz"] == {"ablauf": None, "passwort": False} and old["galerie"] == offen["galerie"]
    p = root / "fotos" / "Privat"
    assert (p / "index.php").exists() and (p / ".htaccess").exists() and not (p / "links.txt").exists()
    assert privat["schutz"]["passwort"] is True and privat["schutz"]["ablauf"]
    assert "sommer26" not in (p / "index.php").read_text() and "sommer26" not in (root.parent / "data" / "galerie-optionen.json").read_text()
    names = [f["name"] for f in privat["dateien"]]
    # Galerie-Link (index.html) leitet zur Passwortabfrage, die nichts verrät
    assert "index.php" in httpx.get(privat["galerie"]).text
    r = httpx.get(f"{base}/Privat/index.php")
    assert r.status_code == 200 and 'type="password"' in r.text and not any(n in r.text for n in names)
    r = httpx.post(f"{base}/Privat/index.php", data={"pw": "falsch"})
    assert r.status_code == 403 and "stimmt nicht" in r.text
    with httpx.Client(base_url=base) as c:
        r = c.post("/Privat/index.php", data={"pw": "sommer26"})
        assert r.status_code == 303 and any(k.startswith("galerie_") for k in c.cookies)
        r = c.get("/Privat/index.php")
        assert r.status_code == 200 and all(n in r.text for n in names) and "verfügbar bis" in r.text
        assert "alle Links" not in r.text
    # Zähler funktioniert auch hinter dem Passwort
    assert httpx.get(f"{base}/zaehler.php", params={"o": "Privat", "t": "seite"}).status_code == 200
    # Passwort entfernen: wieder normale Galerie mit Linkliste
    r = web.post(f"/api/upload/{privat['id']}/schutz", json={"passwort_entfernen": True, "ablauf_tage": 0}).json()
    assert r["schutz"] == {"ablauf": None, "passwort": False}
    assert not (p / "index.php").exists() and not (p / ".htaccess").exists() and (p / "links.txt").exists()
    assert "verfügbar bis" not in (p / "index.html").read_text() and names[0] in (p / "index.html").read_text()
    # nachträglich für eine vorhandene Galerie: auf Wunsch
    r = web.post(f"/api/upload/{offen['id']}/schutz", json={"passwort": "neu-1234", "ablauf": "2099-01-31"})
    assert r.status_code == 200 and r.json()["schutz"] == {"ablauf": "2099-01-31", "passwort": True}
    assert "31.01.2099" in (root / "fotos" / "Offen" / "index.php").read_text()
    assert web.post(f"/api/upload/{offen['id']}/schutz", json={"passwort": "ab"}).status_code == 400
    assert web.post(f"/api/upload/{offen['id']}/schutz", json={"ablauf": "2001-01-01"}).status_code == 400
    # abgelaufen: Seite sagt es, das Tool löscht den Ordner
    import json as _json
    opts_file = root.parent / "data" / "galerie-optionen.json"
    opts = _json.loads(opts_file.read_text())
    opts["/fotos/Offen"]["ablauf"] = "2020-01-01"
    opts_file.write_text(_json.dumps(opts))
    web.post(f"/api/upload/{offen['id']}/galerie")
    assert httpx.get(f"{base}/Offen/index.php").status_code == 410
    svc = web.app.state.service
    assert svc.expire_galleries() == ["Offen"]
    assert not (root / "fotos" / "Offen").exists() and (root / "fotos" / "Privat").exists()
    assert "/fotos/Offen" not in _json.loads(opts_file.read_text())
    assert web.get("/api/history").json()["eintraege"][0]["titel"].startswith("⏳ Galerie „Offen“ abgelaufen")
    assert svc.expire_galleries() == []


def test_htaccess_rule():
    import re
    from immich_pflege.ftpupload import htaccess, make_password, protected_php
    pw = make_password("x")
    text = htaccess(pw).decode()
    cond = re.search(r"RewriteCond %\{HTTP_COOKIE\} !(.+)", text).group(1)
    rule = re.search(r"RewriteRule !(\S+)", text).group(1)
    ok = f"a=1; {pw['cookie']}={pw['token']}"
    assert re.search(cond, ok) and re.search(cond, f"{pw['cookie']}={pw['token']}")
    assert not re.search(cond, f"{pw['cookie']}=falsch") and not re.search(cond, "")
    assert all(re.match(rule, p) for p in ("", "index.php", "index.html"))  # erlaubt
    assert not any(re.match(rule, p) for p in ("a.jpg", "vorschau/a.jpg", "index.php.bak"))  # gesperrt
    php = protected_php(pw, None, "O'Brien \\ <b>", "<html>").decode()
    assert "$titel = 'O&#x27;Brien \\\\ &lt;b&gt;';" in php and php.endswith("?>\n<html>")
