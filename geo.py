"""Geo helpers: approximate country centroids, country-code normalisation, and
label cleaning for geocoding gas points. Used by build_coords.py and app.py."""
from __future__ import annotations

import re

# Approximate centroids (lat, lon) in decimal degrees. RU is placed near Moscow
# (not Siberia) so supply arcs to Europe read sensibly.
COUNTRY_CENTROIDS: dict[str, tuple[float, float]] = {
    "AL": (41.15, 20.17), "AT": (47.59, 14.14), "AZ": (40.14, 47.58),
    "BA": (43.92, 17.68), "BE": (50.64, 4.67), "BG": (42.73, 25.49),
    "BY": (53.71, 27.95), "CH": (46.82, 8.23), "CZ": (49.82, 15.47),
    "DE": (51.11, 10.38), "DK": (56.00, 9.50), "DZ": (28.03, 1.66),
    "EE": (58.59, 25.01), "ES": (40.24, -3.65), "FI": (62.20, 25.75),
    "FR": (46.60, 2.21), "GB": (54.00, -2.50), "GR": (39.50, 22.30),
    "HR": (45.10, 15.80), "HU": (47.16, 19.50), "IE": (53.20, -7.70),
    "IT": (42.50, 12.50), "LT": (55.17, 23.88), "LU": (49.77, 6.10),
    "LV": (56.88, 24.60), "LY": (26.34, 17.23), "MD": (47.20, 28.47),
    "MK": (41.61, 21.75), "MT": (35.94, 14.38), "NL": (52.13, 5.29),
    "NO": (61.00, 9.00), "PL": (51.95, 19.15), "PT": (39.55, -8.00),
    "QA": (25.35, 51.18), "RO": (45.80, 24.97), "RS": (44.02, 20.90),
    "RU": (55.75, 37.62), "SE": (60.50, 15.50), "SI": (46.05, 14.80),
    "SK": (48.67, 19.70), "TR": (39.50, 33.50), "UA": (48.80, 31.17),
    "US": (37.09, -95.71),
}

# ENTSOG native codes to ISO alpha-2 used for centroids/flags.
CODE_FIX = {"UK": "GB", "EL": "GR"}


def norm_country(code: str | None) -> str | None:
    if not code:
        return None
    code = code.strip().upper()
    return CODE_FIX.get(code, code)


def centroid(code: str | None) -> tuple[float, float] | None:
    c = norm_country(code)
    return COUNTRY_CENTROIDS.get(c) if c else None


# Rough bounding box of Europe (incl. European Russia / Turkey) for sanity checks.
EUROPE_BBOX = (34.0, 72.0, -25.0, 45.0)  # lat_min, lat_max, lon_min, lon_max


def in_europe(lat: float | None, lon: float | None) -> bool:
    if lat is None or lon is None:
        return False
    la0, la1, lo0, lo1 = EUROPE_BBOX
    return la0 <= lat <= la1 and lo0 <= lon <= lo1


# Prefixes/words that carry no location and hurt geocoding.
_VIRTUAL = re.compile(r"\b(VIP|VTP|VIRTUALYS|NCG|GASPOOL|THE|TTF|ZTP|ZEE|PEG|PSV)\b", re.I)
_PARENS = re.compile(r"\([^)]*\)")
_FACILITY = re.compile(
    r"\b(LNG[- ]?Terminal|LNG[- ]?Zone|Terminal|Storage|Speicher|Interconnector|"
    r"UGS|FSRU|FGS|RC|RG|RUP|MÜP|MUP|Zone|GCP|Aggregate|NAP)\b",
    re.I,
)


def clean_label(label: str) -> str:
    """Turn an ENTSOG point label into a geocodable place name (best effort)."""
    s = label.split("/")[0]            # 'A / B' cross-border -> first side
    s = _PARENS.sub("", s)             # drop '(DE)', '(OGE)', ...
    s = _VIRTUAL.sub("", s)            # drop virtual-hub tokens
    s = _FACILITY.sub("", s)           # drop 'LNG-Terminal', 'Storage', ...
    s = re.sub(r"[,\-]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def is_virtual(label: str) -> bool:
    return bool(_VIRTUAL.search(label)) and not clean_label(label)
