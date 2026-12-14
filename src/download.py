"""Download the raw data and keep a record of where each file comes from.

Every file used in the report is listed in SOURCES below with its official address.
`fetch_all()` downloads the files that are missing in data/raw, never touches a file that is
already there, and writes data/SOURCES.csv with, for each file, its URL, size, SHA-256 checksum
and the date this version of the file was first recorded. The checksum lets anyone check that they work on the same file.

The FOPH health insurance dashboard (kvd.bag.admin.ch) has no direct download links: its
exports are downloaded by hand from the dashboard page and dropped into data/raw. For these
files the script only checks that they are present and records their checksum.

Usage (from the project root):  python src/download.py
"""
from __future__ import annotations

import base64
import csv
import datetime as dt
import hashlib
import sys
import urllib.parse
import urllib.request
from pathlib import Path

OPENDATA = "https://opendata.bagnet.ch/?r=/download&path="


def opendata_url(path: str) -> str:
    """The FOPH open-data server takes the file path encoded in base64 in the query string."""
    return OPENDATA + urllib.parse.quote(base64.b64encode(path.encode("utf-8")).decode("ascii"))


DASHBOARD = "https://kvd.bag.admin.ch"

# files not needed by the report (none since the 2011-2018 archives are used in Q2)
OPTIONAL: set[str] = set()

# C4: files whose content can change at the same address. Prämien_CHEU.xlsx holds the tariffs of the coming year and
# will hold the 2028 tariffs from September 2027; the report uses the 2027 version with this checksum.
EXPECTED_SHA256 = {
    "Prämien_CHEU.xlsx": "4e04e54584af4c91cbab5c568594271353632c65240953c1aeba33551fa372f0",
}

# file name in data/raw -> (provider, download URL or None if manual, page where the file is described)
SOURCES: dict[str, tuple[str, str | None, str]] = {
    **{f"Archiv_Praemien_{y}.zip": ("FOPH premiums", opendata_url(f"/Praemien/Archiv_Praemien_{y}.zip"),
                                    "https://opendata.swiss/en/dataset/health-insurance-premiums")
       for y in range(2011, 2027)},
    # current-year file: it holds the 2027 tariffs until the 2028 tariffs are published (September 2027)
    "Prämien_CHEU.xlsx": ("FOPH premiums", opendata_url("/Praemien/Prämien_CHEU.xlsx"),
                          "https://opendata.swiss/en/dataset/health-insurance-premiums"),
    **{f"KVSTAT_{y}.zip": ("FOPH KVSTAT", opendata_url(p),
                           "https://opendata.swiss/de/dataset/statistik-der-obligatorischen-krankenversicherung-okp")
       for y, p in {2019: "/KVstat/XLSX/STAT KV 2019 XLSX v201217.zip",
                    2020: "/KVstat/XLSX/STAT KV 2020 XLSX V220510.zip",
                    2021: "/KVstat/XLSX/STAT KV 2021 XLSX_V230222.zip",
                    2022: "/KVstat/XLSX/STATKV 2022 XLSX V20231207.zip",
                    2023: "/KVstat/XLSX/STATKV2023 XLSX v20250424.zip",
                    2024: "/KVstat/XLSX/KVSTAT2024 XLSX v20260120.zip"}.items()},
    **{f"{name}.zip": ("FOPH dashboard", None, DASHBOARD)
       for name in ["insured-insurer", "premium-reserves", "insured-insurance_model",
                    "cost_monitoring-gross_benefit-yearly", "premium-expenses_per_person", "insurer-changes"]},
    "ch_cantons.geojson": ("swisstopo swissBOUNDARIES3D (simplified)",
                           "https://raw.githubusercontent.com/severinlandolt/map-switzerland/main/"
                           "02%20GeoJSON/CH_Kantonsgrenzen_050_geo.json",
                           "https://www.swisstopo.admin.ch/en/landscape-model-swissboundaries3d"),
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download(url: str, target: Path) -> None:
    """Stream the file to a temporary name, then rename it, so a cut download never looks complete."""
    tmp = target.with_suffix(target.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (student project)"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
            while block := r.read(1 << 20):
                f.write(block)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    tmp.rename(target)


def fetch_all(raw_dir: Path, manifest: Path) -> list[dict]:
    raw_dir.mkdir(parents=True, exist_ok=True)
    previous = {}
    if manifest.exists():
        with open(manifest, encoding="utf-8") as f:
            previous = {row["file"]: row for row in csv.DictReader(f)}
    today = dt.date.today().isoformat()
    rows = []
    for name, (provider, url, page) in SOURCES.items():
        target = raw_dir / name
        status = "present"
        if not target.exists():
            if url is None:
                status = "MISSING: download by hand from the page"
            else:
                try:
                    download(url, target)
                    status = "downloaded"
                except Exception as e:          # server down, no network: report and go on
                    status = f"FAILED: {type(e).__name__} {getattr(e, 'code', '')}".rstrip()
        if status.startswith(("FAILED", "MISSING")) and name in OPTIONAL:
            status += " (optional)"
        row = {"file": name, "provider": provider, "url": url or "manual download", "page": page, "status": status,
               "recorded": "", "size_bytes": "", "sha256": ""}
        if target.exists():
            old = previous.get(name, {})
            digest = sha256(target)
            row.update(size_bytes=target.stat().st_size, sha256=digest,
                       recorded=today if status == "downloaded" or old.get("sha256") != digest else old.get("recorded", today))
            if name in EXPECTED_SHA256 and digest != EXPECTED_SHA256[name]:
                row["status"] = "CHECKSUM MISMATCH: not the version used in the report"
        rows.append(row)
    with open(manifest, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return rows


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    result = fetch_all(root / "data" / "raw", root / "data" / "SOURCES.csv")
    problems = [r for r in result if (not r["sha256"] or r["status"].startswith("CHECKSUM")) and r["file"] not in OPTIONAL]
    for r in result:
        print(f"{r['status']:<45} {r['file']}")
    n_ok = sum(1 for r in result if r["sha256"])
    print(f"\n{n_ok}/{len(result)} files available, {len(problems)} required file(s) missing or changed; "
          "manifest written to data/SOURCES.csv")
    sys.exit(1 if problems else 0)
