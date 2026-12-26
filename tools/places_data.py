"""Builds the places data a guest's location Lookup suggests from (gnfj.personas.places), from
GeoNames (https://www.geonames.org/, CC BY 4.0): every place of 5,000 people or more (cities5000,
neighborhoods included), the countries' and their regions' (states, provinces) names, and
every US ZIP code's centre (postal codes, US).

    uv run python tools/places_data.py

Downloads them and writes, in src/gnfj/personas/data/, each with a first line saying where it
came from:
cities.tsv.gz (name, ASCII name, country, region code, latitude, longitude, population),
countries.tsv.gz (code, name), regions.tsv.gz (country, region code, name), us-zips.tsv.gz
(ZIP, state, latitude, longitude) and us-counties.tsv.gz (county, state: from the ZIP codes').
Commit what it writes.
"""

import gzip
import io
import sys
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path

DUMP = "https://download.geonames.org/export/dump"
CITIES = f"{DUMP}/cities5000.zip"
COUNTRIES = f"{DUMP}/countryInfo.txt"
REGIONS = f"{DUMP}/admin1CodesASCII.txt"
ZIPS = "https://download.geonames.org/export/zip/US.zip"
OUT = Path(__file__).resolve().parents[1] / "src" / "gnfj" / "personas" / "data"


def fetch(url: str, member: str | None = None) -> list[list[str]]:
    print(f"downloading {url}", file=sys.stderr)
    with urllib.request.urlopen(url, timeout=120) as resp:  # noqa: S310 (fixed https URLs)
        data = resp.read()
    if member:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            data = z.read(member)
    return [line.split("\t") for line in data.decode("utf-8").splitlines()
            if line and not line.startswith("#")]


def write(name: str, source: str, rows: list[tuple]) -> None:
    path = OUT / name
    when = datetime.now(UTC).date().isoformat()
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=9) as f:
        f.write(f"# {source}, {when}; GeoNames (geonames.org), CC BY 4.0\n")
        for row in rows:
            f.write("\t".join(str(v) for v in row) + "\n")
    print(f"wrote {path} ({len(rows):,} rows, {path.stat().st_size:,} bytes)", file=sys.stderr)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    # geonameid, name, asciiname, alternatenames, latitude, longitude, feature class and
    # code, country, cc2, admin1 (the region), admin2-4, population, ...
    cities = [(r[1], r[2], r[8], r[10], round(float(r[4]), 4), round(float(r[5]), 4),
               int(r[14])) for r in fetch(CITIES, "cities5000.txt")]
    write("cities.tsv.gz", CITIES, sorted(cities, key=lambda c: (c[2], c[3], c[0])))
    # ISO, ISO3, ISO numeric, FIPS, name, ...
    write("countries.tsv.gz", COUNTRIES, sorted((r[0], r[4]) for r in fetch(COUNTRIES)))
    # "IT.04", name, ASCII name, geonameid
    write("regions.tsv.gz", REGIONS, sorted((*r[0].split(".", 1), r[1]) for r in fetch(REGIONS)))
    # country, postal code, place, state, state code, county, county code, ..., lat, lon
    rows = fetch(ZIPS, "US.txt")
    zips = sorted({(r[1], r[4], round(float(r[9]), 3), round(float(r[10]), 3))
                   for r in rows if r[9] and r[10]})
    write("us-zips.tsv.gz", ZIPS, zips)
    write("us-counties.tsv.gz", ZIPS, sorted({(r[5], r[4]) for r in rows if r[5] and r[4]}))


if __name__ == "__main__":
    main()
