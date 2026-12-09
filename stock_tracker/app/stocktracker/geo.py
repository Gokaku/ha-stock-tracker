"""Postleitzahlen-Koordinaten (GeoNames, CC BY 4.0) und Entfernungen."""
from __future__ import annotations

import gzip
import math
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).parent / "data" / "plz_de.tsv.gz"


@lru_cache(maxsize=1)
def plz_coords() -> dict[str, tuple[float, float]]:
    out: dict[str, tuple[float, float]] = {}
    with gzip.open(DATA, "rt", encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("#"):
                continue
            plz, lat, lon = line.rstrip("\n").split("\t")
            out[plz] = (float(lat), float(lon))
    return out


def km_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Luftlinie (Haversine) in km."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def plz_distance(plz_a: str | None, plz_b: str | None) -> float | None:
    coords = plz_coords()
    if not plz_a or not plz_b or plz_a not in coords or plz_b not in coords:
        return None
    return km_between(coords[plz_a], coords[plz_b])
