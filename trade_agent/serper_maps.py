"""Serper.dev Google Maps search client using Python standard library."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any


class SerperMapsError(RuntimeError):
    """Raised when Serper.dev Maps API returns an error."""


def build_dedup_key(item: dict[str, Any]) -> str:
    """Construct a stable deduplication key for a Google Maps business result."""
    cid = str(item.get("cid") or "").strip()
    if cid:
        return f"cid:{cid}"
    place_id = str(item.get("placeId") or item.get("place_id") or "").strip()
    if place_id:
        return f"pid:{place_id}"
    title = str(item.get("title") or item.get("name") or "").strip().lower()
    address = str(item.get("address") or "").strip().lower()
    return f"name:{title}|{address}"


def normalize_serper_place(
    item: dict[str, Any],
    *,
    search_query: str = "",
    country: str = "",
    search_run_id: int | None = None,
) -> dict[str, Any]:
    """Normalize a Serper /maps place object into the leads table schema."""
    types_val = item.get("types")
    category = str(item.get("type") or item.get("category") or "").strip()
    if not category and isinstance(types_val, list) and types_val:
        category = ", ".join(str(t) for t in types_val[:3])

    reviews = item.get("ratingCount")
    if reviews is None:
        reviews = item.get("reviews")

    return {
        "dedup_key": build_dedup_key(item),
        "place_id": str(item.get("placeId") or "").strip(),
        "cid": str(item.get("cid") or "").strip(),
        "name": str(item.get("title") or item.get("name") or "Unknown").strip(),
        "category": category,
        "address": str(item.get("address") or "").strip(),
        "country": country,
        "phone": str(item.get("phoneNumber") or item.get("phone") or "").strip(),
        "website": str(item.get("website") or "").strip(),
        "rating": item.get("rating"),
        "reviews_count": reviews,
        "search_query": search_query,
        "search_run_id": search_run_id,
        "raw_maps": item,
    }


class SerperMapsClient:
    """Thin client for Serper.dev Google Maps search endpoint."""

    def __init__(
        self,
        api_key: str,
        endpoint: str = "https://google.serper.dev/maps",
        timeout: int = 30,
    ) -> None:
        self.api_key = api_key
        self.endpoint = endpoint
        self.timeout = timeout

    def search_page(
        self,
        query: str,
        *,
        location: str = "",
        gl: str = "",
        hl: str = "en",
        page: int = 1,
    ) -> dict[str, Any]:
        """Execute one page search against Serper /maps."""
        if not self.api_key:
            raise SerperMapsError("SERPER_API_KEY is not configured in .env or environment.")

        full_query = f"{query} {location}".strip() if location else query.strip()
        payload: dict[str, Any] = {
            "q": full_query,
            "hl": hl or "en",
            "page": max(1, int(page)),
        }
        if gl:
            payload["gl"] = gl.lower()

        req = urllib.request.Request(
            self.endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "X-API-KEY": self.api_key,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            raise SerperMapsError(f"Serper HTTP {exc.code}: {body[:300]}") from exc
        except urllib.error.URLError as exc:
            raise SerperMapsError(f"Serper network error: {exc.reason}") from exc

    def search_maps(
        self,
        query: str,
        *,
        location: str = "",
        gl: str = "",
        hl: str = "en",
        pages: int = 1,
        search_run_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Search up to N pages and return normalized lead dicts."""
        seen_keys: set[str] = set()
        results: list[dict[str, Any]] = []
        country_label = location or gl.upper()

        for page_num in range(1, max(1, pages) + 1):
            data = self.search_page(query, location=location, gl=gl, hl=hl, page=page_num)
            places = data.get("places") or []
            if not places:
                break
            page_new = 0
            for item in places:
                lead = normalize_serper_place(
                    item,
                    search_query=query,
                    country=country_label,
                    search_run_id=search_run_id,
                )
                if lead["dedup_key"] not in seen_keys:
                    seen_keys.add(lead["dedup_key"])
                    results.append(lead)
                    page_new += 1
            if page_new == 0:
                break
        return results
