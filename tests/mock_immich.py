"""Mock eines Immich-v3.2.4-Servers für Tests und lokale Vorführungen.

Bildet nur die Endpunkte nach, die immich-pflege verwendet. Antwortformate folgen der
OpenAPI-Spezifikation v3.2.4 (Vorlage: fixtures/asset_response.json).

Lokal starten (mit Demo-Daten):
    uvicorn tests.mock_immich:demo_app --port 2283
"""

from __future__ import annotations

import base64
import copy
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import count
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

TEMPLATE = json.loads((Path(__file__).parent / "fixtures" / "asset_response.json").read_text())
_ids = count(1)


def now_iso() -> str:
    """Wie Immichs updatedAt; mit Mikrosekunden, damit Änderungen kurz nacheinander unterscheidbar sind."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def new_id() -> str:
    return str(uuid.UUID(int=next(_ids) * 7919 + (1 << 100), version=4))


@dataclass
class MockState:
    users: dict[str, dict[str, Any]] = field(default_factory=dict)  # key -> user
    assets: dict[str, dict[str, Any]] = field(default_factory=dict)
    albums: dict[str, dict[str, Any]] = field(default_factory=dict)
    tags: dict[str, dict[str, Any]] = field(default_factory=dict)
    stacks: dict[str, dict[str, Any]] = field(default_factory=dict)  # id -> {ownerId, assetIds (erstes = oben)}
    people: dict[str, dict[str, Any]] = field(default_factory=dict)
    paging: str = "cursor"  # "cursor" (v3.2) oder "page" (älter)
    version: tuple[int, int, int] = (3, 2, 4)
    calls: list[tuple[str, str, str, Any]] = field(default_factory=list)
    key_permissions: dict[str, list[str]] = field(default_factory=dict)  # Benutzername -> Rechte (fehlt = all)
    storage: dict[str, Any] | None = None  # Antwort von /server/storage (None = 3,6 TiB, 25 %)
    queue_stats: dict[str, dict[str, int]] | None = None  # /queues je Name; None = 403 (kein Admin)
    backups: list[dict[str, Any]] | None = None  # /admin/database-backups; None = 403

    # ------------------------------------------------------------ Aufbau
    def add_user(self, name: str, key: str) -> str:
        uid = new_id()
        self.users[key] = {"id": uid, "name": name.capitalize(), "email": f"{name}@example.org"}
        return uid

    def user_id(self, name: str) -> str:
        for u in self.users.values():
            if u["name"].lower() == name.lower():
                return u["id"]
        raise KeyError(name)

    def add_asset(self, owner: str, file_name: str, local: str | None, *, utc: str | None = None,
                  checksum: str | None = None, library: bool = False, lat: float | None = None,
                  lon: float | None = None, city: str | None = None, country: str | None = None,
                  region: str | None = None, favorite: bool = False, width: int = 4032, height: int = 3024,
                  make: str | None = "Apple", model: str | None = "iPhone 15 Pro",
                  path: str | None = None, type: str = "IMAGE", visibility: str = "timeline",
                  trashed: bool = False, duplicate_id: str | None = None, size: int = 2_000_000,
                  asset_id: str | None = None, image: str | None = None,
                  duration: int | None = None, motiv: str = "", offline: bool = False) -> str:
        a = copy.deepcopy(TEMPLATE)
        aid = asset_id or new_id()
        uid = self.user_id(owner)
        a.update({
            "id": aid,
            "ownerId": uid,
            "libraryId": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa" if library else None,
            "type": type,
            "originalFileName": file_name,
            "originalPath": path or (f"/mnt/fotos/{file_name}" if library
                                     else f"/usr/src/app/upload/upload/{uid}/{file_name}"),
            "localDateTime": local,
            "fileCreatedAt": utc or local,
            "isFavorite": favorite,
            "isTrashed": trashed,
            "visibility": visibility,
            "width": width,
            "height": height,
            "checksum": checksum or base64.b64encode(uuid.uuid4().bytes[:15]).decode(),
            "duplicateId": duplicate_id,
            "duration": duration,
            "isOffline": offline,
            "createdAt": utc or local or now_iso(),
            "updatedAt": now_iso(),
        })
        if trashed:
            a["_trashedAt"] = a["updatedAt"]
        a["exifInfo"].update({
            "latitude": lat, "longitude": lon, "city": city, "country": country,
            "state": None if lat is None else (region or a["exifInfo"]["state"]),
            "make": make, "model": model, "exifImageWidth": width, "exifImageHeight": height,
            "fileSizeInByte": size, "dateTimeOriginal": utc or local,
        })
        a["_albums"] = set()
        a["_tags"] = set()
        a["_people"] = set()
        a["_image"] = image or aid
        a["_motiv"] = motiv  # Wörter für die nachgebildete KI-Suche, z. B. "dog beach"  # gleiche Bild-Kennung = gleiches Motiv im Vorschaubild
        self.assets[aid] = a
        return aid

    def add_album(self, owner: str, name: str, asset_ids: list[str] = (),
                  shared: dict[str, str] | None = None, description: str = "") -> str:
        """``shared``: {benutzer: rolle} – Album mit anderen Benutzern teilen."""
        alid = new_id()
        self.albums[alid] = {"id": alid, "albumName": name, "ownerId": self.user_id(owner), "description": description,
                             "members": {self.user_id(u): r for u, r in (shared or {}).items()}}
        for aid in asset_ids:
            self.assets[aid]["_albums"].add(alid)
        return alid

    def add_person(self, owner: str, name: str, asset_ids: list[str] = ()) -> str:
        pid = new_id()
        self.people[pid] = {"id": pid, "name": name, "ownerId": self.user_id(owner)}
        for aid in asset_ids:
            self.assets[aid]["_people"].add(pid)
        return pid

    def upsert_tag(self, owner_id: str, value: str) -> dict[str, Any]:
        parent = None
        tag = None
        parts = [p for p in value.split("/") if p]
        for i in range(len(parts)):
            full = "/".join(parts[: i + 1])
            tag = next((t for t in self.tags.values()
                        if t["ownerId"] == owner_id and t["value"] == full), None)
            if tag is None:
                tid = new_id()
                tag = {"id": tid, "name": parts[i], "value": full, "ownerId": owner_id,
                       "parentId": parent, "createdAt": "2024-01-01T00:00:00.000Z",
                       "updatedAt": "2024-01-01T00:00:00.000Z"}
                self.tags[tid] = tag
            parent = tag["id"]
        return tag

    def asset_ids_in_album(self, album_id: str) -> set[str]:
        return {aid for aid, a in self.assets.items() if album_id in a["_albums"]}

    def user_by_id(self, uid: str) -> dict[str, Any]:
        return next(u for u in self.users.values() if u["id"] == uid)

    def album_role(self, album: dict[str, Any], uid: str) -> str | None:
        if album["ownerId"] == uid:
            return "owner"
        return album.get("members", {}).get(uid)

    def album_dto(self, al: dict[str, Any]) -> dict[str, Any]:
        members = self.asset_ids_in_album(al["id"])
        dates = sorted(self.assets[a]["localDateTime"] for a in members if self.assets[a]["localDateTime"])
        users = [{"user": self.user_by_id(al["ownerId"]), "role": "owner"}]
        users += [{"user": self.user_by_id(uid), "role": r} for uid, r in al.get("members", {}).items()]
        return {"id": al["id"], "albumName": al["albumName"], "assetCount": len(members),
                "shared": bool(al.get("members")), "albumUsers": users, "hasSharedLink": False,
                "description": al.get("description", ""),
                "albumThumbnailAssetId": al.get("thumb") if al.get("thumb") in members else min(members, default=None), "isActivityEnabled": True,
                "startDate": dates[0] if dates else None, "endDate": dates[-1] if dates else None,
                "createdAt": "2024-01-01T00:00:00.000Z", "updatedAt": "2024-01-01T00:00:00.000Z"}


def render_thumbnail(key: str, width: int = 4032) -> bytes:
    """Zufälliges, aber pro Bild-Kennung festes Motiv als WebP. Kleine Breite = andere
    Kompression/Größe, aber dasselbe Motiv (wie eine WhatsApp-Kopie)."""
    import io
    import random

    from PIL import Image, ImageDraw

    from PIL import ImageFilter

    rnd = random.Random(key.split("#")[0])  # Serienbilder teilen das Motiv
    if key.startswith("dunkel"):  # versehentliches Foto in der Hosentasche
        img = Image.new("RGB", (250, 188), (6, 5, 7))
        out = io.BytesIO()
        img.save(out, "WEBP", quality=85)
        return out.getvalue()
    img = Image.new("RGB", (250, 188), tuple(rnd.randrange(256) for _ in range(3)))
    draw = ImageDraw.Draw(img)
    for _ in range(12):
        x, y = rnd.randrange(250), rnd.randrange(188)
        draw.rectangle([x, y, x + rnd.randrange(20, 120), y + rnd.randrange(20, 90)],
                       fill=tuple(rnd.randrange(256) for _ in range(3)))
    if width < 2000:  # „verkleinerte Kopie“: einmal runter- und wieder hochskalieren
        img = img.resize((125, 94)).resize((250, 188))
    if key.startswith("unscharf"):
        img = img.filter(ImageFilter.GaussianBlur(14))
    elif "#" in key:  # Serienbild: gleiches Motiv, minimal verwackelt
        img = img.filter(ImageFilter.GaussianBlur(int(key.split("#")[1])))
    out = io.BytesIO()
    img.save(out, "WEBP", quality=60 if width < 2000 else 85)
    return out.getvalue()


def public(asset: dict[str, Any], with_exif: bool = True) -> dict[str, Any]:
    out = {k: v for k, v in asset.items() if not k.startswith("_")}
    if not with_exif:
        out.pop("exifInfo", None)
    return out


def create_app(state: MockState) -> FastAPI:
    app = FastAPI(title="Mock-Immich")
    app.state.mock = state

    def auth(request: Request) -> dict[str, Any]:
        key = request.headers.get("x-api-key")
        user = state.users.get(key or "")
        if not user:
            raise HTTPException(401, "Invalid API key")
        return user

    async def record(request: Request, user: dict[str, Any]) -> Any:
        body = None
        raw = await request.body()
        if raw:
            body = json.loads(raw)
        state.calls.append((request.method, request.url.path, user["name"].lower(), body))
        return body

    def visible(user: dict[str, Any], with_deleted: bool = False):
        for a in state.assets.values():
            if a["ownerId"] != user["id"]:
                continue
            if a["isTrashed"] and not with_deleted:
                continue
            if a["visibility"] == "locked":
                continue
            yield a

    @app.get("/api/server/version")
    async def server_version(request: Request):
        auth(request)
        major, minor, patch = state.version
        return {"major": major, "minor": minor, "patch": patch, "prerelease": None}

    @app.get("/api/users/me")
    async def me(request: Request):
        return auth(request)

    def perms(user: dict[str, Any]) -> list[str]:
        return state.key_permissions.get(user["name"].lower(), ["all"])

    @app.get("/api/api-keys/me")
    async def my_api_key(request: Request):
        user = auth(request)
        return {"id": "k-" + user["id"], "name": "pflege", "permissions": perms(user)}

    @app.post("/api/search/metadata")
    async def search(request: Request):
        user = auth(request)
        body = await record(request, user) or {}
        size = int(body.get("size", 250))
        if size > 1000:
            return JSONResponse({"message": ["size must not be greater than 1000"]}, 400)
        items = list(visible(user, body.get("withDeleted", False)))
        if body.get("createdAfter"):
            items = [a for a in items if (a["createdAt"] or "") > body["createdAfter"]]
        if body.get("updatedAfter"):
            items = [a for a in items if a["updatedAt"] > body["updatedAfter"]]
        if body.get("trashedAfter"):
            items = [a for a in items if a["isTrashed"] and a.get("_trashedAt", "") > body["trashedAfter"]]
        if body.get("isNotInAlbum"):
            items = [a for a in items if not a["_albums"]]
        if body.get("albumIds"):
            items = [a for a in items if set(body["albumIds"]) <= a["_albums"]]
        if body.get("personIds"):
            items = [a for a in items if set(body["personIds"]) <= a["_people"]]
        if body.get("tagIds"):
            items = [a for a in items if set(body["tagIds"]) <= a["_tags"]]
        items.sort(key=lambda a: (a["fileCreatedAt"] or "", a["id"]), reverse=True)

        if state.paging == "cursor":
            offset = int(base64.b64decode(body["cursor"]).decode()) if body.get("cursor") else 0
        else:
            offset = (int(body.get("page", 1)) - 1) * size
        page_items = items[offset: offset + size]
        more = offset + size < len(items)
        next_cursor = base64.b64encode(str(offset + size).encode()).decode() if more else None
        next_page = str(offset // size + 2) if more else None
        return {
            "albums": {"total": 0, "count": 0, "items": [], "facets": []},
            "assets": {
                "total": len(items),
                "count": len(page_items),
                "items": [public(a, bool(body.get("withExif"))) for a in page_items],
                "facets": [],
                "nextCursor": next_cursor if state.paging == "cursor" else None,
                "nextPage": next_page if state.paging == "page" else None,
            },
        }

    @app.post("/api/search/smart")
    async def smart_search(request: Request):
        """Wie CLIP: alles nach Ähnlichkeit sortiert – Treffer mit passendem Motiv zuerst, Rest danach."""
        user = auth(request)
        body = await record(request, user) or {}
        words = set(re.findall(r"\w+", body.get("query", "").lower()))
        items = sorted(visible(user), key=lambda a: (-len(words & set(a["_motiv"].split())), a["localDateTime"] or ""))
        size, page = int(body.get("size", 100)), int(body.get("page", 1))
        chunk = items[(page - 1) * size: page * size]
        return {"assets": {"total": len(chunk), "count": len(chunk), "items": [public(a) for a in chunk],
                           "nextPage": str(page + 1) if page * size < len(items) else None, "facets": []},
                "albums": {"total": 0, "count": 0, "items": [], "facets": []}}

    @app.get("/api/map/reverse-geocode")
    async def reverse_geocode(request: Request, lat: float, lon: float):
        auth(request)
        return [{"city": "Siena", "state": "Toskana", "country": "Italien"}] if 42 < lat < 45 else []

    @app.get("/api/search/places")
    async def search_places(request: Request, name: str = ""):
        auth(request)
        places = [
            {"name": "San Gimignano", "admin2name": "Siena", "admin1name": "Toskana",
             "latitude": 43.4677, "longitude": 11.0432},
            {"name": "Siena", "admin2name": "Siena", "admin1name": "Toskana",
             "latitude": 43.3188, "longitude": 11.3308},
            {"name": "Florenz", "admin2name": "Florenz", "admin1name": "Toskana",
             "latitude": 43.7696, "longitude": 11.2558},
        ]
        return [p for p in places if name.lower() in p["name"].lower()]

    def person_count(pid: str) -> int:
        return sum(1 for a in state.assets.values() if pid in a["_people"] and not a["isTrashed"])

    @app.get("/api/assets/{asset_id}")
    async def asset_info(asset_id: str, request: Request):
        user = auth(request)
        a = state.assets.get(asset_id)
        if a is None or a["ownerId"] != user["id"]:
            raise HTTPException(400, "Not found or no asset.read access")
        return public(a)

    @app.get("/api/people")
    async def people(request: Request, withHidden: bool = False):
        user = auth(request)
        own = [p for p in state.people.values() if p["ownerId"] == user["id"] and (withHidden or not p.get("isHidden"))]
        own.sort(key=lambda p: -person_count(p["id"]))  # wie Immich: meiste Gesichter zuerst
        return {"people": [{"isHidden": False, **p} for p in own], "total": len(own), "hidden": 0}

    @app.get("/api/people/{pid}/statistics")
    async def person_statistics(pid: str, request: Request):
        user = auth(request)
        p = state.people.get(pid)
        if not p or p["ownerId"] != user["id"]:
            raise HTTPException(400, "Not found or no person.read access")
        return {"assets": person_count(pid)}

    @app.get("/api/people/{pid}/thumbnail")
    async def person_thumbnail(pid: str, request: Request):
        user = auth(request)
        p = state.people.get(pid)
        if not p or p["ownerId"] != user["id"]:
            raise HTTPException(400, "Not found or no person.read access")
        return Response(b"<svg xmlns='http://www.w3.org/2000/svg' width='10' height='10'/>", media_type="image/svg+xml")

    @app.post("/api/people/{pid}/merge")
    async def merge_people(pid: str, request: Request):
        user = auth(request)
        body = await record(request, user)
        out = []
        for other in body["ids"]:
            p = state.people.get(other)
            if not p or p["ownerId"] != user["id"] or other == pid:
                out.append({"id": other, "success": False, "error": "not_found"})
                continue
            for a in state.assets.values():
                if other in a["_people"]:
                    a["_people"].discard(other)
                    a["_people"].add(pid)
            del state.people[other]
            out.append({"id": other, "success": True})
        return out

    @app.get("/api/server/storage")
    async def server_storage(request: Request):
        auth(request)
        if state.storage is not None:
            return state.storage
        size, used = 4_000_000_000_000, 1_000_000_000_000
        return {"diskSizeRaw": size, "diskUseRaw": used, "diskAvailableRaw": size - used,
                "diskUsagePercentage": 25.0, "diskSize": "3.6 TiB", "diskUse": "931 GiB", "diskAvailable": "2.7 TiB"}

    @app.get("/api/queues")
    async def queues(request: Request):
        auth(request)
        if state.queue_stats is None:
            return JSONResponse({"message": "Forbidden"}, 403)
        return [{"name": k, "isPaused": False, "statistics": {"active": 0, "completed": 0, "delayed": 0, "failed": 0,
                                                             "paused": 0, "waiting": 0, **v}}
                for k, v in state.queue_stats.items()]

    @app.get("/api/jobs")
    async def jobs_legacy(request: Request):
        auth(request)
        return JSONResponse({"message": "Forbidden"}, 403)

    @app.get("/api/admin/database-backups")
    async def database_backups(request: Request):
        auth(request)
        if state.backups is None:
            return JSONResponse({"message": "Forbidden"}, 403)
        return {"backups": state.backups}

    @app.get("/api/search/person")
    async def search_person(request: Request, name: str = ""):
        user = auth(request)
        return [p for p in state.people.values()
                if p["ownerId"] == user["id"] and name.lower() in p["name"].lower()]

    @app.get("/api/duplicates")
    async def duplicates(request: Request):
        user = auth(request)
        groups: dict[str, list[dict[str, Any]]] = {}
        for a in visible(user):
            if a["duplicateId"]:
                groups.setdefault(a["duplicateId"], []).append(a)
        out = []
        for did, assets in groups.items():
            if len(assets) < 2:
                continue
            best = max(assets, key=lambda a: a["exifInfo"]["fileSizeInByte"] or 0)
            out.append({"duplicateId": did, "assets": [public(a) for a in assets],
                        "suggestedKeepAssetIds": [best["id"]]})
        return out

    @app.get("/api/albums")
    async def albums(request: Request, isOwned: bool | None = None, assetId: str | None = None):
        user = auth(request)
        out = []
        for al in state.albums.values():
            role = state.album_role(al, user["id"])
            if role is None or (isOwned is True and role != "owner") or (isOwned is False and role == "owner"):
                continue
            if assetId and al["id"] not in state.assets.get(assetId, {}).get("_albums", set()):
                continue
            out.append(state.album_dto(al))
        return out

    def album_for(request: Request, album_id: str) -> dict[str, Any]:
        user = auth(request)
        album = state.albums.get(album_id)
        if not album or state.album_role(album, user["id"]) is None:
            raise HTTPException(400, "Not found or no album.read access")
        state.calls.append(("GET", "/api/timeline", user["name"].lower(), album_id))
        return album

    def album_assets(album_id: str) -> list[dict[str, Any]]:
        return [state.assets[i] for i in sorted(state.asset_ids_in_album(album_id)) if not state.assets[i]["isTrashed"]]

    @app.get("/api/timeline/buckets")
    async def timeline_buckets(request: Request, albumId: str):
        """Wie Immich: alle Medien im Album, egal wem sie gehören, je Monat gezählt."""
        album_for(request, albumId)
        counts: dict[str, int] = {}
        for a in album_assets(albumId):
            key = (a["localDateTime"] or "1970-01-01")[:7] + "-01"
            counts[key] = counts.get(key, 0) + 1
        return [{"timeBucket": k, "count": v} for k, v in sorted(counts.items(), reverse=True)]

    @app.get("/api/timeline/bucket")
    async def timeline_bucket(request: Request, albumId: str, timeBucket: str):
        album_for(request, albumId)
        items = [a for a in album_assets(albumId) if (a["localDateTime"] or "1970-01-01")[:7] == timeBucket[:7]]
        return {"id": [a["id"] for a in items], "ownerId": [a["ownerId"] for a in items],
                "isImage": [a["type"] == "IMAGE" for a in items], "visibility": [a["visibility"] for a in items]}

    @app.post("/api/albums", status_code=201)
    async def create_album(request: Request):
        user = auth(request)
        body = await record(request, user)
        alid = new_id()
        state.albums[alid] = {"id": alid, "albumName": body["albumName"], "ownerId": user["id"],
                              "members": {u["userId"]: u["role"] for u in body.get("albumUsers") or []}}
        return state.album_dto(state.albums[alid])

    @app.put("/api/albums/{album_id}/users")
    async def share_album(album_id: str, request: Request):
        user = auth(request)
        body = await record(request, user)
        album = state.albums.get(album_id)
        if not album or album["ownerId"] != user["id"]:
            raise HTTPException(400, "Not found or no album.share access")
        for u in body["albumUsers"]:
            if u["userId"] in album["members"] or u["userId"] == album["ownerId"]:
                raise HTTPException(400, "User already added")
            album["members"][u["userId"]] = u["role"]
        return state.album_dto(album)

    @app.put("/api/albums/{album_id}/assets")
    async def add_album_assets(album_id: str, request: Request):
        user = auth(request)
        body = await record(request, user)
        if len(body["ids"]) > 500:
            return JSONResponse({"message": "Mock: mehr als 500 IDs"}, 400)
        album = state.albums.get(album_id)
        if not album or state.album_role(album, user["id"]) not in ("owner", "editor"):
            raise HTTPException(400, "Not found or no album.addAsset access")
        out = []
        for aid in body["ids"]:
            a = state.assets.get(aid)
            if a is None or a["ownerId"] != user["id"]:
                out.append({"id": aid, "success": False, "error": "no_permission"})
            elif album_id in a["_albums"]:
                out.append({"id": aid, "success": False, "error": "duplicate"})
            else:
                a["_albums"].add(album_id)
                out.append({"id": aid, "success": True})
        return out

    @app.delete("/api/assets", status_code=204)
    async def delete_assets(request: Request):
        user = auth(request)
        body = await record(request, user)
        if len(body["ids"]) > 500:
            return JSONResponse({"message": "Mock: mehr als 500 IDs"}, 400)
        for aid in body["ids"]:
            a = state.assets.get(aid)
            if a is None or a["ownerId"] != user["id"]:
                raise HTTPException(400, "Not found or no asset.delete access")
            if body.get("force"):
                del state.assets[aid]
            else:
                a["isTrashed"] = True
                a["_trashedAt"] = a["updatedAt"] = now_iso()
        return Response(status_code=204)

    @app.put("/api/assets", status_code=204)
    async def update_assets_v3(request: Request):
        if state.version[0] >= 4:  # in Immich v4 entfernt
            return JSONResponse({"message": "Cannot PUT /api/assets"}, 404)
        return await update_assets(request)

    @app.patch("/api/assets", status_code=204)
    async def update_assets_v4(request: Request):
        if state.version[0] < 4:  # erst ab Immich v4
            return JSONResponse({"message": "Cannot PATCH /api/assets"}, 404)
        return await update_assets(request)

    async def update_assets(request: Request):
        user = auth(request)
        body = await record(request, user)
        if len(body["ids"]) > 500:
            return JSONResponse({"message": "Mock: mehr als 500 IDs"}, 400)
        for aid in body["ids"]:
            a = state.assets.get(aid)
            if a is None or a["ownerId"] != user["id"]:
                raise HTTPException(400, "Not found or no asset.update access")
            a["updatedAt"] = now_iso()
            if "latitude" in body:
                a["exifInfo"]["latitude"] = body["latitude"]
                a["exifInfo"]["longitude"] = body["longitude"]
            if "duplicateId" in body:
                a["duplicateId"] = body["duplicateId"]
            if body.get("visibility"):
                a["visibility"] = body["visibility"]
            if body.get("dateTimeRelative"):
                for key in ("localDateTime", "fileCreatedAt"):
                    if a[key]:
                        t = datetime.fromisoformat(a[key].replace("Z", "+00:00"))
                        a[key] = (t + timedelta(minutes=body["dateTimeRelative"])).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        return Response(status_code=204)

    @app.post("/api/trash/restore/assets")
    async def restore(request: Request):
        user = auth(request)
        body = await record(request, user)
        n = 0
        for aid in body["ids"]:
            a = state.assets.get(aid)
            if a and a["ownerId"] == user["id"] and a["isTrashed"]:
                a["isTrashed"] = False
                a["updatedAt"] = now_iso()
                n += 1
        return {"count": n}

    @app.get("/api/server/config")
    async def server_config(request: Request):
        auth(request)
        return {"trashDays": 30, "isInitialized": True}

    @app.delete("/api/albums/{album_id}/assets")
    async def remove_album_assets(album_id: str, request: Request):
        user = auth(request)
        body = await record(request, user)
        album = state.albums.get(album_id)
        if not album or state.album_role(album, user["id"]) not in ("owner", "editor"):
            raise HTTPException(400, "Not found or no album.removeAsset access")
        out = []
        for aid in body["ids"]:
            a = state.assets.get(aid)
            ok = a is not None and album_id in a["_albums"] and (
                album["ownerId"] == user["id"] or a["ownerId"] == user["id"])
            if ok:
                a["_albums"].discard(album_id)
            out.append({"id": aid, "success": ok})
        return out

    @app.patch("/api/albums/{album_id}")
    async def update_album(album_id: str, request: Request):
        user = auth(request)
        body = await record(request, user)
        album = state.albums.get(album_id)
        if not album or album["ownerId"] != user["id"]:
            raise HTTPException(400, "Not found or no album.update access")
        if "albumThumbnailAssetId" in body:
            if body["albumThumbnailAssetId"] not in state.asset_ids_in_album(album_id):
                raise HTTPException(400, "Asset is not in album")
            album["thumb"] = body["albumThumbnailAssetId"]
        return state.album_dto(album)

    @app.delete("/api/albums/{album_id}", status_code=204)
    async def delete_album(album_id: str, request: Request):
        user = auth(request)
        await record(request, user)
        album = state.albums.get(album_id)
        if not album or album["ownerId"] != user["id"]:
            raise HTTPException(400, "Not found or no album.delete access")
        del state.albums[album_id]
        for a in state.assets.values():
            a["_albums"].discard(album_id)
        return Response(status_code=204)

    @app.delete("/api/albums/{album_id}/user/{user_id}", status_code=204)
    async def unshare_album(album_id: str, user_id: str, request: Request):
        user = auth(request)
        await record(request, user)
        album = state.albums.get(album_id)
        if not album or album["ownerId"] != user["id"]:
            raise HTTPException(400, "Not found or no album.share access")
        album["members"].pop(user_id, None)
        return Response(status_code=204)

    @app.get("/api/assets/{asset_id}/ocr")
    async def asset_ocr(asset_id: str, request: Request):
        """Texterkennung: im Test pro Asset hinterlegte Textfelder (``_ocr``)."""
        user = auth(request)
        state.calls.append(("GET", f"/api/assets/{asset_id}/ocr", user["name"].lower(), None))
        a = state.assets.get(asset_id)
        if a is None:
            raise HTTPException(400, "Not found or no asset.read access")
        return [{"id": f"ocr{i}", "assetId": asset_id, "boxScore": 0.9, "textScore": 0.9, **box}
                for i, box in enumerate(a.get("_ocr", []))]

    @app.get("/api/assets/{asset_id}/thumbnail")
    async def thumbnail(asset_id: str, request: Request, size: str = "preview"):
        user = auth(request)
        a = state.assets.get(asset_id)
        if a is None or a["ownerId"] != user["id"]:
            raise HTTPException(400, "Not found or no asset.view access")
        if "all" not in perms(user) and "asset.view" not in perms(user):
            raise HTTPException(403, "Missing required permission: asset.view")
        if a.get("_no_thumb"):
            raise HTTPException(404, "Asset media not found")
        if a["type"] == "IMAGE":
            return Response(render_thumbnail(a["_image"], a["width"]), media_type="image/webp")
        label = a["originalFileName"][:14]
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="250" height="250">'
               f'<rect width="250" height="250" fill="#888"/><text x="125" y="130" font-size="20" '
               f'text-anchor="middle" fill="#fff" font-family="sans-serif">{label}</text></svg>')
        return Response(svg, media_type="image/svg+xml")

    @app.get("/api/assets/{asset_id}/original")
    async def original(asset_id: str, request: Request):
        user = auth(request)
        a = state.assets.get(asset_id)
        if a is None or a["ownerId"] != user["id"]:
            raise HTTPException(400, "Not found or no asset.download access")
        return Response(b"ORIGINAL", media_type="image/jpeg")

    @app.post("/api/assets/jobs")
    async def asset_jobs(request: Request):
        user = auth(request)
        body = await record(request, user)
        for aid in body["assetIds"]:
            if body["name"] == "regenerate-thumbnail" and aid in state.assets:
                state.assets[aid].pop("_no_thumb", None)
        return Response(status_code=204)

    @app.get("/api/tags")
    async def tags(request: Request):
        user = auth(request)
        return [t for t in state.tags.values() if t["ownerId"] == user["id"]]

    @app.put("/api/tags")
    async def upsert_tags(request: Request):
        user = auth(request)
        body = await record(request, user)
        return [state.upsert_tag(user["id"], name) for name in body["tags"]]

    @app.get("/api/stacks")
    async def list_stacks(request: Request):
        user = auth(request)
        return [{"id": sid, "primaryAssetId": st["assetIds"][0],
                 "assets": [public(state.assets[a]) for a in st["assetIds"] if a in state.assets]}
                for sid, st in state.stacks.items() if st["ownerId"] == user["id"]]

    @app.post("/api/stacks", status_code=201)
    async def create_stack(request: Request):
        user = auth(request)
        body = await record(request, user)
        ids = body["assetIds"]
        if len(ids) < 2:
            raise HTTPException(400, "assetIds must contain at least 2 elements")
        for aid in ids:
            a = state.assets.get(aid)
            if a is None or a["ownerId"] != user["id"]:
                raise HTTPException(400, "Not found or no asset.update access")
        merged = [sid for sid, st in state.stacks.items() if st["assetIds"][0] in ids]
        members = list(ids)
        for sid in merged:  # wie Immich: Hauptbild eines Stapels -> Stapel wird eingegliedert
            members += [a for a in state.stacks.pop(sid)["assetIds"] if a not in members]
        sid = new_id()
        state.stacks[sid] = {"ownerId": user["id"], "assetIds": members}
        return {"id": sid, "primaryAssetId": members[0], "assets": [public(state.assets[a]) for a in members]}

    @app.delete("/api/stacks/{stack_id}", status_code=204)
    async def delete_stack(stack_id: str, request: Request):
        user = auth(request)
        await record(request, user)
        st = state.stacks.get(stack_id)
        if not st or st["ownerId"] != user["id"]:
            raise HTTPException(400, "Not found or no stack.delete access")
        del state.stacks[stack_id]
        return Response(status_code=204)

    @app.delete("/api/tags/{tag_id}/assets")
    async def untag(tag_id: str, request: Request):
        user = auth(request)
        body = await record(request, user)
        out = []
        for aid in body["ids"]:
            a = state.assets.get(aid)
            ok = a is not None and a["ownerId"] == user["id"] and tag_id in a["_tags"]
            if ok:
                a["_tags"].discard(tag_id)
            out.append({"id": aid, "success": ok})
        return out

    @app.put("/api/tags/assets")
    async def tag_assets(request: Request):
        user = auth(request)
        body = await record(request, user)
        if len(body["assetIds"]) > 500:
            return JSONResponse({"message": "Mock: mehr als 500 IDs"}, 400)
        n = 0
        for aid in body["assetIds"]:
            a = state.assets.get(aid)
            if a is None or a["ownerId"] != user["id"]:
                continue
            for tid in body["tagIds"]:
                if tid not in a["_tags"]:
                    a["_tags"].add(tid)
                    n += 1
        return {"count": n}

    return app


# --------------------------------------------------------------------- Demo
def demo_state() -> MockState:
    """Beispiel-Bibliothek: Italien-Urlaub von Frank und Julia plus externe Kamera-Bibliothek."""
    s = MockState()
    s.add_user("frank", "key-frank")
    s.add_user("julia", "key-julia")

    # Gleiches Foto bei beiden Benutzern (per AirDrop geteilt) -> identische Prüfsumme
    shared = s.add_asset("frank", "IMG_0101.HEIC", "2024-07-14T11:12:33.000Z",
                         utc="2024-07-14T09:12:33.000Z", checksum="SAME-0101",
                         lat=43.7696, lon=11.2558, city="Florenz", country="Italien")
    s.add_asset("julia", "IMG_0101.HEIC", "2024-07-14T11:12:33.000Z",
                utc="2024-07-14T09:12:33.000Z", checksum="SAME-0101",
                lat=43.7696, lon=11.2558, city="Florenz", country="Italien", favorite=True)
    # Upload und externe Bibliothek: gleicher Dateiname, gleiche Aufnahmezeit
    s.add_asset("frank", "DSC09812.JPG", "2024-07-15T16:40:00.000Z",
                utc="2024-07-15T14:40:00.000Z", make="SONY", model="ILCE-7M4",
                width=7008, height=4672, size=14_000_000)
    s.add_asset("frank", "DSC09812.JPG", "2024-07-15T16:40:00.000Z",
                utc="2024-07-15T14:40:00.000Z", library=True, make="SONY", model="ILCE-7M4",
                width=7008, height=4672, size=14_000_000, path="/mnt/fotos/2024/Italien/DSC09812.JPG")
    # Von Immich erkannte, ähnliche Bilder (verschiedene Prüfsummen)
    s.add_asset("julia", "IMG_0200.HEIC", "2024-07-16T10:00:00.000Z",
                utc="2024-07-16T08:00:00.000Z", duplicate_id="d0000000-0000-4000-8000-000000000001",
                lat=43.3188, lon=11.3308, city="Siena", country="Italien", size=3_000_000)
    s.add_asset("julia", "IMG_0200 2.JPG", "2024-07-16T10:00:30.000Z",
                utc="2024-07-16T08:00:30.000Z", duplicate_id="d0000000-0000-4000-8000-000000000001",
                width=1920, height=1440, size=800_000)

    # Fotos ohne Ort, zeitlich nahe an Fotos mit GPS
    s.add_asset("julia", "IMG_0300.HEIC", "2024-07-16T12:30:00.000Z",
                utc="2024-07-16T10:30:00.000Z", lat=43.4642, lon=11.0413,
                city="San Gimignano", country="Italien")
    # 5 min, 40 min und 3 h 35 min nach dem GPS-Foto (das letzte liegt außerhalb von ±2 h)
    for i, (local, utc) in enumerate((("12:35", "10:35"), ("13:10", "11:10"), ("16:05", "14:05"))):
        s.add_asset("frank", f"DSC1000{i}.JPG", f"2024-07-16T{local}:00.000Z",
                    utc=f"2024-07-16T{utc}:00.000Z", make="SONY", model="ILCE-7M4")
    s.add_asset("frank", "DSC20000.JPG", "2024-07-17T09:00:00.000Z",
                utc="2024-07-17T07:00:00.000Z", library=True, make="SONY", model="ILCE-7M4",
                path="/mnt/fotos/2024/Italien/DSC20000.JPG")
    s.add_asset("julia", "Screenshot 2024-07-20.png", "2024-07-20T20:00:00.000Z",
                make=None, model=None, width=1179, height=2556)
    # Live-Photo-Video (versteckt) und Papierkorb werden ignoriert
    s.add_asset("frank", "IMG_0101.MOV", "2024-07-14T11:12:33.000Z", type="VIDEO",
                visibility="hidden", checksum="LIVE-0101")
    s.add_asset("frank", "alt.jpg", "2020-01-01T00:00:00.000Z", trashed=True)

    s.add_album("frank", "Italien 2024", [shared])
    s.add_person("julia", "Frank", [])
    return s


# ------------------------------------------------- Demo: Reisen und Alben
HAMBURG = (53.55, 9.99)
FLORENZ = (43.77, 11.25)
SIENA = (43.32, 11.33)
KOPENHAGEN = (55.68, 12.57)
WIEN = (48.21, 16.37)


def shots(s, owner, start, n, step_h, place=None, city=None, country=None, region=None, prefix="IMG", **kw):
    ids = []
    t = datetime.fromisoformat(start)
    for i in range(n):
        local = (t + timedelta(hours=step_h * i)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        geo = dict(lat=place[0], lon=place[1], city=city, country=country, region=region) if place else {}
        ids.append(s.add_asset(owner, f"{prefix}_{len(s.assets):05d}.JPG", local, **geo, **kw))
    return ids


def album_state() -> MockState:
    """Zuhause Hamburg, Reisen in die Toskana, nach Kopenhagen und Wien, ein Tagesausflug."""
    s = MockState()
    s.add_user("frank", "key-frank")
    s.add_user("julia", "key-julia")
    for user in ("frank", "julia"):  # Zuhause: Hamburg, ein Foto pro Tag über ein halbes Jahr
        shots(s, user, "2024-01-01T18:00:00", 120, 36, HAMBURG, "Hamburg", "Deutschland", "Hamburg")
    # Toskana, beide unterwegs, dazu Franks Kamera ohne GPS
    toskana = shots(s, "frank", "2024-07-14T10:00:00", 8, 6, FLORENZ, "Florenz", "Italien", "Toskana")
    toskana += shots(s, "frank", "2024-07-16T10:00:00", 7, 6, SIENA, "Siena", "Italien", "Toskana")
    julia_t = shots(s, "julia", "2024-07-14T11:00:00", 5, 6, FLORENZ, "Florenz", "Italien", "Toskana")
    julia_t += shots(s, "julia", "2024-07-16T11:00:00", 5, 6, SIENA, "Siena", "Italien", "Toskana")
    sony = shots(s, "frank", "2024-07-15T12:00:00", 6, 4, prefix="DSC", make="SONY", model="ILCE-7M4", library=True)
    s.add_album("julia", "Toskana 2024", julia_t[:5])  # nur ein Teil, nicht mit Frank geteilt
    # Kopenhagen: nur Frank (Julia bleibt zu Hause und fotografiert dort weiter)
    shots(s, "frank", "2024-09-05T09:00:00", 25, 2, KOPENHAGEN, "Kopenhagen", "Dänemark", "Hovedstaden")
    shots(s, "julia", "2024-09-05T12:00:00", 3, 12, HAMBURG, "Hamburg", "Deutschland", "Hamburg")
    # Wien: komplett in Franks Album, das mit Julia geteilt ist
    wien = shots(s, "julia", "2024-05-10T09:00:00", 22, 2, WIEN, "Wien", "Österreich", "Wien")
    s.add_album("frank", "Wien", wien, shared={"julia": "editor"})
    # Tagesausflug mit wenigen Fotos: kein Vorschlag
    shots(s, "frank", "2024-08-10T10:00:00", 5, 1, (53.87, 10.69), "Lübeck", "Deutschland", "Schleswig-Holstein")
    s.toskana = toskana + julia_t + sony
    return s



demo_app = create_app(demo_state())
album_demo_app = create_app(album_state())


def full_state() -> MockState:
    """Alles für den Browsertest: Reisen, Speicherfresser, Serie, dunkle Fotos, Kamera mit falscher Uhr."""
    s = album_state()
    mb = 1024 * 1024
    video = s.add_asset("frank", "IMG_9001.MOV", "2024-06-01T10:00:00.000Z", type="VIDEO", size=1200 * mb, duration=900_000)
    s.add_asset("julia", "RPReplay_Final1717.MP4", "2024-06-02T10:00:00.000Z", type="VIDEO", size=90 * mb,
                make=None, model=None)
    s.add_asset("julia", "IMG_9100.HEIC", "2024-06-03T10:00:00.000Z")
    s.add_asset("julia", "IMG_9100.MOV", "2024-06-03T10:00:01.000Z", type="VIDEO", size=4 * mb, duration=2800)
    for i, b in enumerate((3, 0, 2, 4)):
        s.add_asset("frank", f"IMG_92{i:02d}.HEIC", f"2024-06-04T10:00:0{i}.000Z", image=f"serie#{b}")
    s.add_asset("julia", "IMG_9300.HEIC", "2024-06-05T23:10:00.000Z", image="dunkel1")
    s.add_asset("julia", "IMG_9301.HEIC", "2024-06-05T12:00:00.000Z", image="unscharf1")
    t = datetime(2024, 3, 1, 10, 0)
    for day in range(16):  # Sony-Uhr geht 1 h vor
        for k in range(2):
            real = t + timedelta(days=day, hours=3 * k)
            s.add_asset("julia", f"IMG_8{day:02d}{k}.HEIC", real.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                        lat=51.64, lon=7.25, city="Oer-Erkenschwick", country="Deutschland", region="Nordrhein-Westfalen")
            s.add_asset("frank", f"DSC8{day:02d}{k}.JPG", (real + timedelta(minutes=62)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                        make="SONY", model="ILCE-7M4", library=True)
    s.add_asset("julia", "IMG-20230815-WA0007.jpg", "2024-01-03T18:00:00.000Z", make=None, model=None)
    s.add_asset("frank", "alt.jpg", "2020-01-01T00:00:00.000Z", trashed=True, size=3 * mb)
    stapel = [s.add_asset("frank", "DSC7001.ARW", "2024-08-20T10:00:00.000Z", make="SONY", model="ILCE-7M4", size=25 * mb),
              s.add_asset("frank", "DSC7001.JPG", "2024-08-20T10:00:00.000Z", make="SONY", model="ILCE-7M4")]
    stapel += [s.add_asset("frank", f"IMG_71{i}.HEIC", f"2024-08-21T10:00:0{i}.000Z", image=f"welle#{b}")
               for i, b in enumerate((2, 0, 3))]
    stapel += [s.add_asset("frank", "IMG_7200.HEIC", "2024-08-22T10:00:00.000Z")]
    s.add_album("frank", "Zum Stapeln", stapel)
    for i, u in enumerate(["frank", "julia", "frank", "julia", "frank", "julia"]):
        s.add_asset(u, f"IMG_H{i}.HEIC", f"2024-09-1{i}T10:00:00.000Z", motiv="dog", image=f"hund{i}")
    s.add_album("frank", "Toskana 2024", s.toskana[:4])  # Julia hat auch eins -> doppelt
    s.add_album("julia", "Neues Album")
    juni = s.add_album("frank", "Juni", [video] + stapel[2:])
    s.albums[juni]["thumb"] = video  # Titelbild ist ein Video -> besseres vorschlagen
    return s


full_demo_app = create_app(full_state())
