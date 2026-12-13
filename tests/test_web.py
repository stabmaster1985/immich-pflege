import re
import base64

import pytest
from fastapi.testclient import TestClient

from immich_pflege.web.app import create_app


@pytest.fixture
def web(env, http):
    with TestClient(create_app(env, http=http)) as c:
        yield c


def test_healthz_and_ui(web):
    assert web.get("/healthz").json()["ok"] is True
    r = web.get("/")
    assert r.status_code == 200 and "Immich-Pflege" in r.text
    html = web.get("/").text
    scripts = re.findall(r'src="static/(app-[a-z]+\.js)\?v=[0-9a-f]{10}"', html)
    assert scripts[0] == "app-core.js" and scripts[-1] == "app-shell.js" and len(scripts) == 12  # mit Versions-Hash
    assert all(web.get(f"/static/{f}").status_code == 200 for f in scripts)
    # keine externen Ressourcen
    for f in ("/", *(f"/static/{s}" for s in scripts), "/static/app.css", "/sw.js", "/static/manifest.webmanifest"):
        text = web.get(f).text
        assert not re.search(r'(src|href)\s*=\s*["\']https?://', text), f
        assert "url(http" not in text and "@import" not in text


def test_status_and_scan(web):
    st = web.get("/api/status").json()
    assert st["server"]["version"] == "3.2.4" and st["bibliothek"] is None
    r = web.post("/api/scan")
    assert r.status_code == 200 and r.json()["gesamt"] == 12
    st = web.get("/api/status?server=false").json()
    assert st["bibliothek"]["gesamt"] == 12 and "server" not in st


def test_scan_in_background(web):
    r = web.post("/api/scan", json={"wait": False})
    assert r.status_code == 202
    web.app.state.scan_thread.join(10)
    assert web.get("/api/status?server=false").json()["bibliothek"]["gesamt"] == 12


def test_duplicates_paging_and_apply(web, state):
    r = web.get("/api/duplicates?limit=2").json()
    assert r["gesamt"] == 3 and len(r["gruppen"]) == 2
    rest = web.get("/api/duplicates?offset=2&limit=2").json()
    assert len(rest["gruppen"]) == 1
    groups = r["gruppen"] + rest["gruppen"]
    sel = [{"id": g["id"]} for g in groups]

    preview = web.post("/api/duplicates/apply", json={"action": "papierkorb", "groups": sel, "dry_run": True}).json()
    assert preview["vorschau"] and preview["papierkorb"] == 2

    r = web.post("/api/duplicates/apply", json={"action": "papierkorb", "groups": sel})
    assert r.status_code == 400 and "PAPIERKORB" in r.json()["fehler"]
    r = web.post("/api/duplicates/apply", json={"action": "papierkorb", "groups": sel, "confirm": "ja"})
    assert r.status_code == 400
    assert not any(c[0] == "DELETE" for c in state.calls)

    r = web.post("/api/duplicates/apply", json={"action": "papierkorb", "groups": sel, "confirm": "PAPIERKORB"})
    assert r.status_code == 200 and r.json()["ergebnis"]["papierkorb"] == 2


def test_duplicates_apply_validation(web):
    assert web.post("/api/duplicates/apply", json={"action": "album"}).status_code == 400
    assert web.post("/api/duplicates/apply", json={"action": "loeschen", "all": True}).status_code == 422
    r = web.post("/api/duplicates/apply", json={"action": "album", "groups": [{"id": "gibtsnicht"}]})
    assert r.status_code == 400 and "nicht gefunden" in r.json()["fehler"]
    g = web.get("/api/duplicates").json()["gruppen"][0]
    r = web.post("/api/duplicates/apply", json={"action": "album", "groups": [{"id": g["id"], "keep": "fremd"}]})
    assert r.status_code == 400


def test_album_all(web, state):
    r = web.post("/api/duplicates/apply", json={"action": "album", "all": True}).json()
    assert r["ergebnis"]["album"] == 3
    assert web.get("/api/duplicates").json()["offen"] == 0
    assert web.get("/api/duplicates?include_done=false").json()["gesamt"] == 0


def test_duplicate_filters_and_kinds(web):
    r = web.get("/api/duplicates").json()
    assert {k: v["anzahl"] for k, v in r["arten"].items()} == {"identisch": 1, "sehr_wahrscheinlich": 1, "format": 0, "bearbeitung": 0,
                                                                "raw_paar": 0, "messenger": 0, "serie": 0, "aehnlich": 1}
    assert r["monate"] == [{"key": "2024-07", "name": "Juli 2024", "anzahl": 3}]
    assert web.get("/api/duplicates?art=identisch").json()["gesamt"] == 1
    assert web.get("/api/duplicates?benutzeruebergreifend=true").json()["gesamt"] == 1
    assert web.get("/api/duplicates?monat=2023-01").json()["gesamt"] == 0
    # Alle identischen auf einmal ins Prüf-Album
    plan = web.post("/api/duplicates/apply", json={"action": "album", "all": True, "art": "identisch",
                                                    "dry_run": True}).json()
    assert plan["gruppen"] == 1 and plan["album"] == 1


def test_raw_pairs_are_optional(web, state):
    state.add_asset("frank", "DSC0001.ARW", "2024-08-01T10:00:00.000Z", make="SONY", model="ILCE-7M4")
    state.add_asset("frank", "DSC0001.JPG", "2024-08-01T10:00:00.000Z", make="SONY", model="ILCE-7M4")
    web.post("/api/scan")
    r = web.get("/api/duplicates").json()
    assert r["gesamt"] == 4 and r["offen"] == 3  # RAW + JPG wird gezeigt, zählt aber nicht als offen
    assert r["arten"]["raw_paar"]["anzahl"] == 1
    plan = web.post("/api/duplicates/apply", json={"action": "album", "all": True, "dry_run": True}).json()
    assert plan["gruppen"] == 3  # „Alle“ ohne Art lässt RAW + JPG aus
    plan = web.post("/api/duplicates/apply", json={"action": "album", "all": True, "art": "raw_paar",
                                                    "dry_run": True}).json()
    assert plan["gruppen"] == 1
    assert web.get("/api/duplicates?art=raw_paar").json()["offen"] == 1


def test_not_a_duplicate(web, state):
    r = web.get("/api/duplicates?art=aehnlich").json()
    gid = r["gruppen"][0]["id"]
    res = web.post("/api/duplicates/ignore", json={"groups": [gid]}).json()
    assert res["in_immich_entfernt"] == 2
    # in Immich (Mock) ist die duplicateId weg
    assert not any(a["duplicateId"] for a in state.assets.values())
    r = web.get("/api/duplicates").json()
    assert r["gesamt"] == 2 and r["ignoriert"] == 0  # Immich-Gruppe existiert nicht mehr
    # Prüfsummen-Gruppe ausblenden und wieder aufnehmen
    gid = r["gruppen"][0]["id"]
    web.post("/api/duplicates/ignore", json={"groups": [gid]})
    r = web.get("/api/duplicates").json()
    assert r["gesamt"] == 1 and r["ignoriert"] == 1
    assert web.get("/api/duplicates?ignoriert=true").json()["gruppen"][0]["id"] == gid
    web.post("/api/duplicates/ignore", json={"groups": [gid], "undo": True})
    assert web.get("/api/duplicates").json()["gesamt"] == 2
    assert web.post("/api/duplicates/ignore", json={"groups": ["x"]}).status_code == 400


def test_no_location(web):
    r = web.get("/api/no-location").json()
    assert r["medien"] == 7 and r["screenshots_ausgeblendet"] == 1 and r["mit_vorschlag"] == 3
    assert r["nach_sicherheit"] == {"hoch": 2, "mittel": 1, "niedrig": 0}
    assert r["serien_gesamt"] == 5
    assert web.get("/api/no-location?max_hours=4").json()["mit_vorschlag"] == 4
    only_sure = web.get("/api/no-location?min_confidence=hoch").json()
    assert only_sure["serien_gesamt"] == 2

    serie = next(s for s in r["serien"] if s["anzahl"] == 2 and s["vorschlag"])
    res = web.post("/api/no-location/apply", json={"series": [serie["id"]]}).json()
    assert res["aktualisiert"] == 2
    assert web.get("/api/no-location").json()["medien"] == 5
    assert web.post("/api/no-location/apply", json={}).status_code == 400
    assert web.post("/api/no-location/apply", json={"series": ["gibtsnicht"]}).status_code == 400

    res = web.post("/api/no-location/apply", json={"min_confidence": "hoch"}).json()
    assert res["aktualisiert"] == 1  # IMG_0200 2.JPG


def test_no_location_manual_place_and_search(web, state):
    r = web.get("/api/no-location").json()
    camera = next(s for s in r["serien"] if s["anzahl"] == 2 and not s["vorschlag"])  # DSC09812
    body = {"series": [camera["id"]], "place": {"breite": 43.4642, "laenge": 11.0413, "name": "San Gimignano"}}
    res = web.post("/api/no-location/apply", json=body).json()
    assert res["aktualisiert"] == 1 and res["uebersprungen"] == []  # externe Kopie wird nicht ausgewählt
    places = web.get("/api/places?q=san gim").json()
    assert places[0] == {"name": "San Gimignano", "region": "Siena, Toskana", "breite": 43.4677, "laenge": 11.0432}
    assert web.get("/api/places?q=s").json() == []
    bad = {"ids": ["x"], "place": {"breite": 99, "laenge": 0}}
    assert web.post("/api/no-location/apply", json=bad).status_code == 422


def test_no_location_by_place(web):
    over = web.get("/api/no-location?overview=true").json()
    assert "serien" not in over
    names = [(o["name"], o["anzahl"]) for o in over["orte"]]
    assert names[0] == ("San Gimignano, Italien", 2) and names[-1] == ("Ohne Vorschlag", 4)
    assert [m["name"] for m in over["monate"]] == ["Juli 2024"]

    key = over["orte"][0]["key"]
    r = web.get("/api/no-location", params={"ort": key}).json()
    assert r["serien_gesamt"] == 1 and r["medien_gefiltert"] == 2
    assert r["filter"] == {"ort": key, "monat": None, "herkunft": None, "benutzer": None, "sortierung": "datum", "sicherheit": None}
    assert web.get("/api/no-location", params={"ort": "~ohne"}).json()["medien_gefiltert"] == 4
    assert web.get("/api/no-location", params={"monat": "2024-06"}).json()["serien_gesamt"] == 0

    res = web.post("/api/no-location/apply", json={"ort": key}).json()
    assert res["aktualisiert"] == 2
    assert all(o["key"] != key for o in web.get("/api/no-location?overview=true").json()["orte"])
    assert web.post("/api/no-location/apply", json={"ort": "gibtsnicht"}).status_code == 400


def test_manual_place_for_whole_group(web):
    body = {"ort": "~ohne", "monat": "2024-07", "place": {"breite": 43.3188, "laenge": 11.3308, "name": "Siena"}}
    res = web.post("/api/no-location/apply", json=body).json()
    assert res["aktualisiert"] == 2  # DSC09812 (Upload) + DSC10002; externe bleiben gesperrt
    over = web.get("/api/no-location?overview=true").json()
    # Die externe DSC09812-Kopie hat nun über ihre verortete Upload-Kopie einen Vorschlag
    assert next(o for o in over["orte"] if o["key"] == "~ohne")["anzahl"] == 1  # nur DSC20000


def test_settings_screenshots_toggle(web):
    web.put("/api/settings", json={"location_skip_screenshots": False})
    assert web.get("/api/no-location").json()["medien"] == 8


def test_tags_endpoints(web, settings):
    assert web.get("/api/tags").json()["regeln"] == []  # noch keine Regeldatei
    settings.rules_file.parent.mkdir(parents=True, exist_ok=True)
    settings.rules_file.write_text("regeln:\n  - name: Sony\n    tag: Kamera/Sony\n    hersteller: SONY\n"
                                   "  - name: Shots\n    tag: Screens\n    dateiname: '^Screenshot'\n")
    prev = web.get("/api/tags").json()
    assert [p["neu"] for p in prev["regeln"]] == [6, 1]
    only = web.get("/api/tags?rules=Shots").json()
    assert [p["name"] for p in only["regeln"]] == ["Shots"]
    res = web.post("/api/tags/apply", json={"rules": ["Sony"]}).json()
    assert res["getaggt"] == 6
    assert web.post("/api/tags/apply", json={"rules": ["Gibts nicht"]}).status_code == 400


def test_thumbnail_proxy(web, state):
    aid = next(iter(state.assets))
    r = web.get(f"/thumb/{aid}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/")
    assert "key-" not in r.text
    assert web.get("/thumb/../../etc").status_code in (400, 404)
    assert web.get("/thumb/nicht-uuid").status_code == 400


def test_immich_down_gives_502(env):
    import httpx

    def boom(request):
        raise httpx.ConnectError("weg")
    with TestClient(create_app(env, http=httpx.Client(transport=httpx.MockTransport(boom)))) as c:
        r = c.get("/api/duplicates")
        assert r.status_code == 502 and "nicht erreichbar" in r.json()["fehler"]
        st = c.get("/api/status").json()
        assert st["server"]["erreichbar"] is False


def test_basic_auth(env, http):
    env = {**env, "WEB_USER": "frank", "WEB_PASSWORD": "geheim"}
    with TestClient(create_app(env, http=http)) as c:
        assert c.get("/healthz").status_code == 200
        r = c.get("/api/status")
        assert r.status_code == 401 and "Basic" in r.headers["www-authenticate"]
        assert c.get("/", auth=("frank", "falsch")).status_code == 401
        assert c.get("/api/status?server=false", auth=("frank", "geheim")).status_code == 200
        bad = base64.b64encode(b"\xff\xfe").decode()
        assert c.get("/", headers={"Authorization": "Basic " + bad}).status_code == 401


def test_nav_counts(web):
    web.post("/api/scan")
    r = web.get("/api/nav-counts")
    assert r.status_code == 200
    c = r.json()
    assert set(c) == {"dup", "serien", "speicher", "qualitaet", "verwaist", "ort", "zeit", "tags",
                      "reisen", "ordner", "albenpflege", "stage", "videos", "ausrichtung", "personen"}
    assert c["dup"] >= 1 and c["stage"] == 0


def test_review_endpoints_rules_and_location(web, settings):
    settings.rules_file.parent.mkdir(parents=True, exist_ok=True)
    settings.rules_file.write_text("regeln:\n  - name: Sony\n    tags: [Kamera/Sony, Marke/Sony]\n    hersteller: SONY\n")
    media = web.get("/api/tags/rules/Sony/media").json()
    assert media["tags"] == ["Kamera/Sony", "Marke/Sony"] and len(media["medien"]) == 6
    off = [m["id"] for m in media["medien"][:2]]
    assert web.post("/api/staged/tags/Sony/auswahl", json={"ohne": off}).json()["vorgemerkt"] == 8  # 4 je Tag
    staged = web.get("/api/staged").json()["eintraege"]
    assert len(staged) == 2 and all("4 von 6" in e["titel"] for e in staged)
    assert web.get("/api/tags").json()["regeln"][0]["vorgemerkt"]
    assert web.get("/api/tags/rules/Gibts/media").status_code == 400
    # Ohne Ort: alle sicheren mit dem neuen Ort
    loc = web.get("/api/no-location/media", params={"min_confidence": "hoch"}).json()
    assert len(loc["medien"]) == 2 and all(m["ort_neu"] for m in loc["medien"])
    res = web.post("/api/staged/no-location", json={"ids": [loc["medien"][0]["id"]], "label": "Test"}).json()
    assert res["vorgemerkt"] == 1


def test_ui_stays_responsive_while_scanning(web, monkeypatch):
    """Ein langes Einlesen läuft im Hintergrund; Status (mit Fortschritt) und Listen antworten derweil sofort."""
    import threading
    import time
    from immich_pflege import service as service_mod

    web.post("/api/scan")  # erster Stand
    real = service_mod.scan_library
    gate = threading.Event()

    def slow(*args, **kwargs):
        kwargs["progress"]("Medien von frank: 1.000")
        gate.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(service_mod, "scan_library", slow)
    assert web.post("/api/scan", json={"wait": False, "full": True}).status_code == 202
    time.sleep(0.2)
    t0 = time.monotonic()
    st = web.get("/api/status?server=false").json()
    assert st["einlesen_laeuft"] and st["fortschritt"] == "Medien von frank: 1.000"
    assert web.get("/api/duplicates").status_code == 200  # bisheriger Stand, kein Warten
    assert web.post("/api/scan", json={"wait": False}).status_code == 409  # nicht doppelt
    assert time.monotonic() - t0 < 3
    gate.set()
    web.app.state.scan_thread.join(10)
    st = web.get("/api/status?server=false").json()
    assert not st["einlesen_laeuft"] and st["fortschritt"] == "" and st["bibliothek"]["gesamt"] == 12


def test_assets_are_versioned(web):
    """Nach einem Update darf der Browser keine alte app.css/app.js mit der neuen Seite mischen."""
    import re as _re
    html = web.get("/").text
    css = _re.search(r'static/app\.css\?v=(\w+)"', html)
    js = _re.search(r'static/app-core\.js\?v=(\w+)"', html)
    assert css and js and css.group(1) != js.group(1)
    assert web.get(f"/static/app.css?v={css.group(1)}").status_code == 200
    assert web.get("/").headers["cache-control"] == "no-cache"


def test_sort_by_benefit_and_progress(web):
    r = web.get("/api/duplicates", params={"sortierung": "speicher"}).json()
    saved = [sum(m["groesse"] or 0 for m in g["medien"] if m["id"] != g["vorschlag"]) for g in r["gruppen"]]
    assert saved == sorted(saved, reverse=True) and r["fortschritt"] == {"heute": 0, "woche": 0}
    assert web.get("/api/duplicates", params={"sortierung": "quatsch"}).status_code == 422
    ser = web.get("/api/no-location", params={"sortierung": "menge", "limit": 0}).json()["serien"]
    assert ser and [s["anzahl"] for s in ser] == sorted((s["anzahl"] for s in ser), reverse=True)
    items = web.get("/api/cleanup", params={"sortierung": "speicher"}).json()["eintraege"]
    assert [i["groesse"] for i in items] == sorted((i["groesse"] for i in items), reverse=True)
    # Übertragen zählt im Fortschritt
    gid = next(g["id"] for g in r["gruppen"] if g["art"] == "identisch")
    web.post("/api/staged/duplicates", json={"action": "album", "groups": [{"id": gid}]})
    web.post("/api/staged/apply", json={})
    assert web.get("/api/duplicates").json()["fortschritt"]["heute"] >= 1


def test_thumbnail_falls_back_to_other_size(web):
    """Fehlt in Immich die kleine Vorschau, kommt die große (und umgekehrt)."""
    from immich_pflege.client import ImmichError
    svc = web.app.state.service
    asset_id = next(iter(svc.library().assets))
    calls = []

    def fake(self, aid, size="thumbnail"):
        calls.append((self.user, size))
        if size == "thumbnail":
            raise ImmichError("fehlt", 404)
        return b"JPEG", "image/jpeg"

    from unittest.mock import patch
    with patch("immich_pflege.client.ImmichClient.thumbnail", fake):
        r = web.get(f"/thumb/{asset_id}")
        assert r.status_code == 200 and r.content == b"JPEG"
        assert calls[-1][1] == "preview"
    with patch("immich_pflege.client.ImmichClient.thumbnail", lambda self, aid, size="thumbnail": (_ for _ in ()).throw(ImmichError("nein", 403))):
        r = web.get(f"/thumb/{asset_id}")
        assert r.status_code == 403 and r.headers["cache-control"] == "no-store"


def test_missing_thumbnail_regenerated_and_original_shown(web, state):
    """Immich hat keine Vorschaudatei: Original als Ersatz, Vorschau in Immich neu anstoßen."""
    aid = next(i for i, a in state.assets.items() if a["type"] == "IMAGE" and a["originalFileName"].lower().endswith(".jpg"))
    state.assets[aid]["_no_thumb"] = True
    web.get("/api/duplicates")  # Bibliothek einlesen (Besitzer bekannt)
    r = web.get(f"/thumb/{aid}")
    assert r.status_code == 200 and r.content == b"ORIGINAL"
    jobs = [c for c in state.calls if c[1] == "/api/assets/jobs"]
    assert len(jobs) == 1 and jobs[0][3] == {"assetIds": [aid], "name": "regenerate-thumbnail"}
    assert web.get(f"/thumb/{aid}").content != b"ORIGINAL"  # danach wieder die echte Vorschau


def test_thumbnail_retries_when_rejected_temporarily(web):
    """Bei vielen Anfragen weist ein Proxy/Immich einzelne ab (403/429): kurz warten, noch einmal."""
    from unittest.mock import patch

    from immich_pflege.client import ImmichError
    svc = web.app.state.service
    web.get("/api/duplicates")
    asset_id = next(iter(svc.library().assets))
    tries = []

    def flaky(self, aid, size="thumbnail"):
        tries.append(size)
        if len(tries) == 1:
            raise ImmichError("Forbidden", 403)
        return b"OK", "image/jpeg"

    with patch("immich_pflege.service.THUMB_RETRY_S", (0, 0)), patch("immich_pflege.client.ImmichClient.thumbnail", flaky):
        r = web.get(f"/thumb/{asset_id}")
    assert r.status_code == 200 and tries == ["thumbnail", "thumbnail"]


def test_key_permissions_reported(web, state):
    """Fehlt dem API-Key ein Recht (z. B. asset.view), sagt „Verbindung testen“ welches und wofür."""
    state.key_permissions["frank"] = ["asset.read", "asset.update"]
    r = web.post("/api/settings/test", json={}).json()
    frank, julia = r["schluessel"]["frank"], r["schluessel"]["julia"]
    assert julia["rechte_alle"] is True and julia["rechte_fehlend"] == []
    missing = {p["recht"] for p in frank["rechte_fehlend"]}
    assert frank["rechte_alle"] is False and "asset.view" in missing and "asset.read" not in missing
    web.get("/api/duplicates")
    aid = next(i for i, a in state.assets.items() if state.user_by_id(a["ownerId"])["name"].lower() == "frank")
    with __import__("unittest.mock").mock.patch("immich_pflege.service.THUMB_RETRY_S", (0, 0)):
        resp = web.get(f"/thumb/{aid}")
    assert resp.status_code == 403 and "asset.view" in resp.text


def test_no_location_filter_exact_confidence(web):
    """„nur wahrscheinliche“ / „nur unsichere“: genau diese Stufe, auch beim Vormerken."""
    full = web.get("/api/no-location", params={"limit": 0}).json()
    levels = {m["vorschlag"]["sicherheit"] for s in full["serien"] for m in s["medien"] if m["vorschlag"] and m["aenderbar"]}
    for lvl in levels:
        r = web.get("/api/no-location", params={"sicherheit": lvl, "limit": 0}).json()
        shown = [m for s in r["serien"] for m in s["medien"]]
        assert shown and all(m["vorschlag"]["sicherheit"] == lvl for m in shown)
        assert r["filter"]["sicherheit"] == lvl
    assert web.get("/api/no-location", params={"sicherheit": "quatsch"}).status_code == 422
    lvl = "mittel" if "mittel" in levels else sorted(levels)[0]
    over = web.get("/api/no-location", params={"overview": True, "sicherheit": lvl}).json()
    res = web.post("/api/staged/no-location", json={"ort": over["orte"][0]["key"], "sicherheit": lvl}).json()
    st = web.get("/api/staged").json()["eintraege"][0]
    assert res["vorgemerkt"] >= 1 and all(ch["confidence"] == lvl for ch in st["daten"]["aenderungen"])


def test_stats_years_months_and_tops(web):
    r = web.get("/api/stats").json()
    assert r["benutzer"] == ["frank", "julia"] and r["jahr"] is None and r["monate"] == []
    total = sum(y["medien"] for y in r["jahre"]) + r["gesamt"]["ohne_datum"]
    assert total == r["gesamt"]["medien"] == web.get("/api/dashboard").json()["gesamt"]["medien"]
    assert all(sum(y["je_benutzer"].values()) == y["medien"] for y in r["jahre"])
    assert len(r["wochentage"]) == 7 and len(r["stunden"]) == 24 and r["kameras"] and r["formate"]
    year = r["jahre"][-1]["jahr"]
    ry = web.get("/api/stats", params={"jahr": year}).json()
    assert [m["monat"] for m in ry["monate"]] == [f"{year}-{m:02d}" for m in range(1, 13)]
    assert sum(m["medien"] for m in ry["monate"]) == ry["gesamt"]["medien"] == r["jahre"][-1]["medien"]
    month = next(m for m in ry["monate"] if m["medien"])
    media = web.get("/api/stats/media", params={"monat": month["monat"]}).json()["medien"]
    assert len(media) == month["medien"] and all(m["aufnahme"].startswith(month["monat"]) for m in media)
    assert web.get("/api/stats", params={"jahr": "1900"}).status_code == 400
    assert web.get("/api/stats", params={"jahr": "abc"}).status_code == 422


def test_stats_people_heatmap_and_storage(web, state):
    ids = [i for i, a in state.assets.items() if state.user_by_id(a["ownerId"])["name"].lower() == "frank"]
    state.add_person("frank", "Julia", ids[:5])
    state.add_person("julia", "Julia", [i for i, a in state.assets.items()
                                        if state.user_by_id(a["ownerId"])["name"].lower() == "julia"][:3])
    state.add_person("frank", "", ids[5:9])  # unbenannt zählt nicht
    r = web.get("/api/stats").json()
    julia = next(p for p in r["personen"] if p["name"] == "Julia")
    assert julia["anzahl"] == 8 and julia["je_benutzer"] == {"frank": 5, "julia": 3}
    assert all(p["name"] for p in r["personen"])
    assert len(r["heatmap"]) == 7 and all(len(row) == 24 for row in r["heatmap"])
    assert sum(map(sum, r["heatmap"])) == sum(r["wochentage"])
    sp = r["speicher"]
    assert sp["frei"] == 3_000_000_000_000 and sp["gesamt"] and len(sp["monate"]) == 12
    assert all(y["groesse"] == sum(y["groesse_je_benutzer"].values()) for y in r["jahre"])


def test_qr_code(web):
    r = web.get("/api/qr", params={"text": "https://example.org/fotos/Fest/index.html"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml") and "<svg" in r.text
    png = web.get("/api/qr", params={"text": "https://example.org/x", "format": "png"})
    assert png.status_code == 200 and png.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert web.get("/api/qr", params={"text": ""}).status_code in (400, 422)
