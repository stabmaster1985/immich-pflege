"""Schlanker Immich-API-Client (ein Client pro Benutzer bzw. API-Key)."""

from __future__ import annotations

import logging
from typing import Any, Iterable, Iterator

import httpx

log = logging.getLogger(__name__)

PAGE_SIZE = 1000  # Maximum laut OpenAPI (MetadataSearchDto.size)
CHUNK = 500  # Blockgröße für Bulk-Aufrufe


class ImmichError(Exception):
    """Fehler bei der Kommunikation mit Immich."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def chunked(items: Iterable[str], size: int = CHUNK) -> Iterator[list[str]]:
    batch: list[str] = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def _error_text(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        msg = data.get("message") if isinstance(data, dict) else None
        if isinstance(msg, list):
            msg = "; ".join(map(str, msg))
        return str(msg or data)
    except ValueError:
        return resp.text[:300]


class ImmichClient:
    def __init__(self, api_url: str, api_key: str, user: str, http: httpx.Client | None = None,
                 timeout: float = 60.0):
        self.api_url = api_url.rstrip("/")
        self.user = user
        self._key = api_key
        self._http = http or httpx.Client(timeout=timeout)
        self._bulk_method: str | None = None  # PATCH (ab Immich v4) oder PUT (v3)

    # ------------------------------------------------------------------ Basis
    def request(self, method: str, path: str, *, json: Any = None, params: dict | None = None,
                expect_json: bool = True) -> Any:
        url = f"{self.api_url}{path}"
        try:
            resp = self._http.request(method, url, json=json, params=params,
                                      headers={"x-api-key": self._key, "Accept": "application/json"})
        except httpx.HTTPError as exc:
            raise ImmichError(f"Immich nicht erreichbar ({self.api_url}): {exc}") from exc
        if resp.status_code == 401:
            raise ImmichError(f"API-Key von '{self.user}' wird abgelehnt (401)", 401)
        if resp.status_code == 403:
            raise ImmichError(
                f"API-Key von '{self.user}' hat keine Berechtigung für {method} {path} (403): "
                f"{_error_text(resp)}", 403)
        if resp.status_code >= 400:
            raise ImmichError(f"{method} {path} fehlgeschlagen ({resp.status_code}): {_error_text(resp)}",
                              resp.status_code)
        if not expect_json or resp.status_code == 204 or not resp.content:
            return None
        return resp.json()

    # ----------------------------------------------------------------- Server
    def server_version(self) -> dict:
        return self.request("GET", "/server/version")

    def me(self) -> dict:
        return self.request("GET", "/users/me")

    # ------------------------------------------------------------------ Suche
    def search_metadata(self, **filters: Any) -> Iterator[dict]:
        """Alle Treffer von POST /search/metadata, seitenweise.

        Unterstützt sowohl ``nextCursor`` (ab v3.2) als auch das ältere ``nextPage``.
        """
        body: dict[str, Any] = {"size": PAGE_SIZE, **filters}
        seen_tokens: set[str] = set()
        while True:
            data = self.request("POST", "/search/metadata", json=body)
            assets = (data or {}).get("assets") or {}
            yield from assets.get("items") or []
            cursor = assets.get("nextCursor")
            page = assets.get("nextPage")
            body = {k: v for k, v in body.items() if k not in ("cursor", "page")}
            if cursor:
                token = f"c:{cursor}"
                body["cursor"] = cursor
            elif page:
                token = f"p:{page}"
                try:
                    body["page"] = int(page)
                except (TypeError, ValueError) as exc:
                    raise ImmichError(f"Unerwartetes nextPage-Format: {page!r}") from exc
            else:
                return
            if token in seen_tokens:  # Schutz vor Endlosschleifen
                log.warning("Paging von %s wiederholt sich (%s) – breche ab", self.user, token)
                return
            seen_tokens.add(token)

    def search_ids(self, **filters: Any) -> set[str]:
        return {a["id"] for a in self.search_metadata(**filters)}

    def smart_search(self, query: str, size: int = 100, page: int = 1) -> list[dict]:
        """KI-Suche (CLIP) – Treffer nach Passgenauigkeit sortiert, ohne feste Grenze."""
        return self.smart_search_page(query, size, page)[0]

    def smart_search_page(self, query: str, size: int = 100, page: int = 1) -> tuple[list[dict], bool]:
        """Eine Seite der KI-Suche und ob es weitere gibt."""
        data = self.request("POST", "/search/smart", json={"query": query, "size": size, "page": page})
        assets = (data or {}).get("assets") or {}
        return assets.get("items") or [], bool(assets.get("nextPage"))

    def ocr(self, asset_id: str) -> list[dict]:
        """Texterkennung eines Bilds: Textfelder mit Text und Ecken (0–1); leer, wenn nichts erkannt."""
        return self.request("GET", f"/assets/{asset_id}/ocr") or []

    def search_places(self, name: str) -> list[dict]:
        return self.request("GET", "/search/places", params={"name": name}) or []

    def reverse_geocode(self, lat: float, lon: float) -> list[dict]:
        return self.request("GET", "/map/reverse-geocode", params={"lat": lat, "lon": lon}) or []

    def people(self, with_hidden: bool = False) -> list[dict]:
        """Personen (Gesichtserkennung), von Immich nach Anzahl Gesichter sortiert."""
        data = self.request("GET", "/people", params={"withHidden": str(with_hidden).lower()}) or {}
        return data.get("people", []) if isinstance(data, dict) else data

    def person_statistics(self, person_id: str) -> int:
        return int((self.request("GET", f"/people/{person_id}/statistics") or {}).get("assets") or 0)

    def person_thumbnail(self, person_id: str) -> tuple[bytes, str]:
        try:
            resp = self._http.get(f"{self.api_url}/people/{person_id}/thumbnail", headers={"x-api-key": self._key})
        except httpx.HTTPError as exc:
            raise ImmichError(f"Immich nicht erreichbar: {exc}") from exc
        if resp.status_code >= 400:
            raise ImmichError(f"Personenbild {person_id}: HTTP {resp.status_code} {_error_text(resp)}", resp.status_code)
        return resp.content, resp.headers.get("content-type", "image/jpeg")

    def merge_people(self, keep_id: str, ids: list[str]) -> list[dict]:
        """Personen ``ids`` in ``keep_id`` zusammenführen – in Immich nicht rückgängig zu machen."""
        return self.request("POST", f"/people/{keep_id}/merge", json={"ids": ids}) or []

    def server_storage(self) -> dict:
        return self.request("GET", "/server/storage") or {}

    def recent_uploads(self, since_iso: str, size: int = 250) -> list[dict]:
        """Eine Seite der eigenen Medien, die seit ``since_iso`` bei Immich angekommen sind (createdAfter)."""
        data = self.request("POST", "/search/metadata", json={"createdAfter": since_iso, "size": size})
        return ((data or {}).get("assets") or {}).get("items") or []

    def queues(self) -> dict[str, dict]:
        """Zähler je Warteschlange (aktiv, wartend, fehlgeschlagen …) – braucht einen Admin-Key.
        v3: GET /queues (Recht queue.read), älter bzw. ohne dieses Recht: GET /jobs (job.read)."""
        try:
            return {q["name"]: q.get("statistics") or {} for q in self.request("GET", "/queues") or [] if q.get("name")}
        except ImmichError as exc:
            if exc.status not in (403, 404):
                raise
        data = self.request("GET", "/jobs") or {}
        return {k: (v or {}).get("jobCounts") or {} for k, v in data.items() if isinstance(v, dict)}

    def database_backups(self) -> list[dict]:
        """Datenbank-Sicherungen von Immich (Dateiname, Größe) – braucht einen Admin-Key."""
        return (self.request("GET", "/admin/database-backups") or {}).get("backups") or []

    def search_person(self, name: str) -> list[dict]:
        return self.request("GET", "/search/person", params={"name": name}) or []

    # -------------------------------------------------------------- Duplikate
    def duplicates(self) -> list[dict]:
        return self.request("GET", "/duplicates") or []

    # ---------------------------------------------------------------- Stapel
    def stacks(self) -> list[dict]:
        return self.request("GET", "/stacks") or []

    def create_stack(self, ids: list[str]) -> dict:
        """Erstes Medium liegt oben (Hauptbild)."""
        return self.request("POST", "/stacks", json={"assetIds": ids}) or {}

    def delete_stack(self, stack_id: str) -> None:
        self.request("DELETE", f"/stacks/{stack_id}")

    # ----------------------------------------------------------------- Alben
    def albums(self, owned_only: bool = False, asset_id: str | None = None) -> list[dict]:
        params: dict[str, Any] = {}
        if owned_only:
            params["isOwned"] = "true"
        if asset_id:
            params["assetId"] = asset_id
        return self.request("GET", "/albums", params=params or None) or []

    def create_album(self, name: str, users: list[dict] | None = None) -> dict:
        """``users``: [{"userId": …, "role": "editor"}] – Album gleich mit anderen teilen."""
        body: dict[str, Any] = {"albumName": name}
        if users:
            body["albumUsers"] = users
        return self.request("POST", "/albums", json=body)

    def share_album(self, album_id: str, users: list[dict]) -> dict:
        return self.request("PUT", f"/albums/{album_id}/users", json={"albumUsers": users})

    def album_asset_ids(self, album_id: str) -> set[str]:
        """Nur die eigenen Medien im Album (die Suche liefert jedem Benutzer nur seine)."""
        return self.search_ids(albumIds=[album_id])

    def album_timeline_ids(self, album_id: str) -> set[str]:
        """Alle Medien im Album, egal wem sie gehören – wie die Albumansicht in Immich (Zeitleiste je Monat)."""
        ids: set[str] = set()
        for bucket in self.request("GET", "/timeline/buckets", params={"albumId": album_id}) or []:
            data = self.request("GET", "/timeline/bucket", params={"albumId": album_id, "timeBucket": bucket["timeBucket"]}) or {}
            ids.update(data.get("id") or [])
        return ids

    def add_to_album(self, album_id: str, ids: Iterable[str]) -> list[dict]:
        results: list[dict] = []
        for batch in chunked(ids):
            results.extend(self.request("PUT", f"/albums/{album_id}/assets", json={"ids": batch}) or [])
        return results

    def remove_from_album(self, album_id: str, ids: Iterable[str]) -> int:
        n = 0
        for batch in chunked(ids):
            res = self.request("DELETE", f"/albums/{album_id}/assets", json={"ids": batch}) or []
            n += sum(1 for r in res if r.get("success"))
        return n

    def update_album(self, album_id: str, **fields: Any) -> dict:
        """z. B. ``albumThumbnailAssetId`` (nur der Besitzer)."""
        return self.request("PATCH", f"/albums/{album_id}", json=fields)

    def delete_album(self, album_id: str) -> None:
        self.request("DELETE", f"/albums/{album_id}")

    def unshare_album(self, album_id: str, user_id: str) -> None:
        self.request("DELETE", f"/albums/{album_id}/user/{user_id}")

    # ---------------------------------------------------------------- Assets
    def restore_trash(self, ids: Iterable[str]) -> int:
        n = 0
        for batch in chunked(ids):
            res = self.request("POST", "/trash/restore/assets", json={"ids": batch}) or {}
            n += res.get("count", len(batch))
        return n

    def trashed(self) -> Iterator[dict]:
        """Medien im Papierkorb (veraltete, in v3.2 noch unterstützte Suchfelder)."""
        for raw in self.search_metadata(withDeleted=True, trashedAfter="1970-01-01T00:00:00.000Z", withExif=True):
            if raw.get("isTrashed"):
                yield raw

    def server_config(self) -> dict:
        return self.request("GET", "/server/config") or {}

    def update_assets(self, body: dict) -> None:
        """Mehrere Medien ändern: ab Immich v4 PATCH /assets, davor PUT /assets.

        Die passende Methode wird beim ersten Aufruf ermittelt und gemerkt."""
        if self._bulk_method:
            self.request(self._bulk_method, "/assets", json=body)
            return
        try:
            self.request("PATCH", "/assets", json=body)
            self._bulk_method = "PATCH"
        except ImmichError as exc:
            if exc.status not in (404, 405):
                raise
            self.request("PUT", "/assets", json=body)
            self._bulk_method = "PUT"

    def shift_time(self, ids: Iterable[str], minutes: int) -> int:
        """Aufnahmezeit um ``minutes`` verschieben (dateTimeRelative)."""
        n = 0
        for batch in chunked(ids):
            self.update_assets({"ids": batch, "dateTimeRelative": minutes})
            n += len(batch)
        return n

    def set_visibility(self, ids: Iterable[str], visibility: str) -> int:
        """archive = aus der Zeitleiste nehmen (bleibt in Suche und Alben), timeline = zurück."""
        n = 0
        for batch in chunked(ids):
            self.update_assets({"ids": batch, "visibility": visibility})
            n += len(batch)
        return n

    def trash(self, ids: Iterable[str]) -> int:
        n = 0
        for batch in chunked(ids):
            self.request("DELETE", "/assets", json={"ids": batch, "force": False})
            n += len(batch)
        return n

    def set_location(self, ids: Iterable[str], latitude: float, longitude: float) -> int:
        n = 0
        for batch in chunked(ids):
            self.update_assets({"ids": batch, "latitude": latitude,
                                                  "longitude": longitude})
            n += len(batch)
        return n

    def clear_duplicate(self, ids: Iterable[str]) -> int:
        """Entfernt Medien aus Immichs Duplikat-Gruppen (duplicateId = null)."""
        n = 0
        for batch in chunked(ids):
            self.update_assets({"ids": batch, "duplicateId": None})
            n += len(batch)
        return n

    def thumbnail(self, asset_id: str, size: str = "thumbnail") -> tuple[bytes, str]:
        url = f"{self.api_url}/assets/{asset_id}/thumbnail"
        try:
            resp = self._http.get(url, params={"size": size}, headers={"x-api-key": self._key})
        except httpx.HTTPError as exc:
            raise ImmichError(f"Immich nicht erreichbar: {exc}") from exc
        if resp.status_code >= 400:
            raise ImmichError(f"Vorschaubild {asset_id}: HTTP {resp.status_code} {_error_text(resp)}", resp.status_code)
        return resp.content, resp.headers.get("content-type", "image/jpeg")

    def original(self, asset_id: str) -> tuple[bytes, str]:
        """Originaldatei (nur als Ersatz, wenn Immich keine Vorschau hat)."""
        try:
            resp = self._http.get(f"{self.api_url}/assets/{asset_id}/original", headers={"x-api-key": self._key})
        except httpx.HTTPError as exc:
            raise ImmichError(f"Immich nicht erreichbar: {exc}") from exc
        if resp.status_code >= 400:
            raise ImmichError(f"Original {asset_id}: HTTP {resp.status_code} {_error_text(resp)}", resp.status_code)
        return resp.content, resp.headers.get("content-type", "application/octet-stream")

    def probe(self, path: str, params: dict | None = None) -> tuple[int, str]:
        """GET nur bis zu den Kopfzeilen (für den Selbsttest, lädt keine Bilder herunter): (Status, Fehlertext)."""
        try:
            with self._http.stream("GET", f"{self.api_url}{path}", params=params, headers={"x-api-key": self._key}) as resp:
                if resp.status_code < 400:
                    return resp.status_code, ""
                resp.read()
                return resp.status_code, _error_text(resp)
        except httpx.HTTPError as exc:
            raise ImmichError(f"Immich nicht erreichbar: {exc}") from exc

    def my_api_key(self) -> dict:
        """Der benutzte API-Key mit Name und Rechten (``permissions``, „all“ = alles)."""
        return self.request("GET", "/api-keys/me") or {}

    def download_original(self, asset_id: str, target) -> int:
        """Originaldatei gestreamt in ``target`` schreiben (auch große Videos, ohne alles im Speicher)."""
        n = 0
        try:
            with self._http.stream("GET", f"{self.api_url}/assets/{asset_id}/original", headers={"x-api-key": self._key}) as resp:
                if resp.status_code >= 400:
                    resp.read()
                    raise ImmichError(f"Original {asset_id}: HTTP {resp.status_code} {_error_text(resp)}", resp.status_code)
                with open(target, "wb") as fh:
                    for chunk in resp.iter_bytes():
                        fh.write(chunk)
                        n += len(chunk)
        except httpx.HTTPError as exc:
            raise ImmichError(f"Immich nicht erreichbar: {exc}") from exc
        return n

    def asset_job(self, ids: list[str], name: str) -> None:
        """Immich-Auftrag für einzelne Medien, z. B. ``regenerate-thumbnail``."""
        self.request("POST", "/assets/jobs", json={"assetIds": ids, "name": name})

    # ------------------------------------------------------------------ Tags
    def tags(self) -> list[dict]:
        return self.request("GET", "/tags") or []

    def upsert_tags(self, names: list[str]) -> list[dict]:
        return self.request("PUT", "/tags", json={"tags": names}) or []

    def untag_assets(self, tag_id: str, asset_ids: Iterable[str]) -> int:
        n = 0
        for batch in chunked(asset_ids):
            res = self.request("DELETE", f"/tags/{tag_id}/assets", json={"ids": batch}) or []
            n += sum(1 for r in res if r.get("success"))
        return n

    def tag_assets(self, tag_ids: list[str], asset_ids: Iterable[str]) -> int:
        n = 0
        for batch in chunked(asset_ids):
            res = self.request("PUT", "/tags/assets", json={"assetIds": batch, "tagIds": tag_ids})
            n += int((res or {}).get("count") or 0)
        return n
