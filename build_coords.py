"""One-time: geocode the infrastructure points that disruptions affect, and
cache lat/lon to point_coords.csv. Re-runnable (skips points already resolved).

Geocoding uses OpenStreetMap Nominatim (free, no key). Points that don't resolve
(e.g. virtual hubs) fall back to their country centroid. Run once:
    streamlit-env\\Scripts\\python.exe dashboard\\build_coords.py
"""
from __future__ import annotations

import csv
import os
import time

import truststore

truststore.inject_into_ssl()  # corporate TLS-intercepting proxy
import requests  # noqa: E402

import neo4j_client as nc  # noqa: E402
import geo  # noqa: E402

OUT = os.path.join(os.path.dirname(__file__), "point_coords.csv")
HEADERS = {"User-Agent": "georesilience-dashboard/1.0"}
FIELDS = ["pointKey", "label", "country", "lat", "lon", "method"]


def load_existing() -> dict[str, dict]:
    cache: dict[str, dict] = {}
    if os.path.exists(OUT):
        with open(OUT, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                cache[row["pointKey"]] = row
    return cache


def geocode(name: str, country_hint: str | None) -> tuple[float, float] | None:
    params = {"q": name, "format": "json", "limit": 1}
    if country_hint:
        params["countrycodes"] = country_hint
    r = requests.get(
        "https://nominatim.openstreetmap.org/search",
        params=params, headers=HEADERS, timeout=20,
    )
    r.raise_for_status()
    data = r.json()
    if data:
        lat, lon = float(data[0]["lat"]), float(data[0]["lon"])
        if geo.in_europe(lat, lon):  # reject a stray hit outside Europe
            return lat, lon
    return None


def cached_ok(row: dict) -> bool:
    """A cached row is good if it has coordinates that fall inside Europe."""
    try:
        return geo.in_europe(float(row["lat"]), float(row["lon"]))
    except (TypeError, ValueError):
        return False


def main() -> None:
    client = nc.Neo4jClient()
    rows = client.run(
        """MATCH (p:InfrastructurePoint)
        WHERE EXISTS { (:Disruption)-[:AFFECTS]->(p) }
           OR EXISTS { (:SupplyCorridor)-[:INCLUDES_POINT]->(p) }
        WITH DISTINCT p
        RETURN p.sourcePointKey AS pointKey, p.pointLabel AS label,
               p.countryId AS country, p.tsoCountryIds AS tsoCountries"""
    )
    results = load_existing()
    processed = 0
    for i, r in enumerate(rows, 1):
        key = r["pointKey"]
        if key in results and cached_ok(results[key]):
            continue
        label = r["label"] or key
        country = geo.norm_country(r.get("country"))
        tso = r.get("tsoCountries") or []
        hint_country = country or (geo.norm_country(tso[0]) if tso else None)
        hint = hint_country.lower() if hint_country else None

        lat = lon = None
        method = ""
        cleaned = geo.clean_label(label)
        if cleaned:
            try:
                g = geocode(cleaned, hint)
                if g:
                    lat, lon, method = g[0], g[1], "geocoded"
            except Exception as exc:  # network/proxy hiccup — fall back below
                print(f"  geocode error for {cleaned!r}: {exc}")
            time.sleep(1.1)  # Nominatim politeness: <=1 req/sec
        if lat is None:
            cen = geo.centroid(hint_country)
            if cen:
                lat, lon, method = cen[0], cen[1], "centroid"

        results[key] = {
            "pointKey": key, "label": label, "country": hint_country or "",
            "lat": lat if lat is not None else "",
            "lon": lon if lon is not None else "", "method": method,
        }
        processed += 1
        print(f"[{i}/{len(rows)}] {label[:38]:38} -> {method or 'NONE':9} {lat},{lon}")

    with open(OUT, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        for v in results.values():
            writer.writerow(v)

    got = sum(1 for v in results.values() if v.get("lat") not in ("", None))
    print(f"\nDone: {len(results)} points, {got} with coordinates, "
          f"{processed} newly processed.\nWritten to {OUT}")


if __name__ == "__main__":
    main()
