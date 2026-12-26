"""Snapshot → selecție deterministă → descărcare secvențială → manifest.

Rulează cu biblioteca standard Python. Decodarea, PostgreSQL și Garage sunt
verificate separat de publish.py, cu pachetele deja prezente în laborator.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "date/muse"
CORPUS = "cma-20261021-v1"
API = "https://openaccess-api.clevelandart.org/api/artworks/"
PROFILE = "cma-web-original-v1"
SEED = "muse-m01-20261021-v1"
QUOTAS = {"Painting": 750, "Drawing": 300, "Print": 300, "Photograph": 150}
FIELDS = ("id,accession_number,share_license_status,title,creation_date,"
          "creation_date_earliest,creation_date_latest,creators,culture,technique,"
          "department,collection,type,copyright,url,images,creditline,image_credit,updated_at")


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".part")
    temporary.write_bytes(encoded(value))
    temporary.replace(path)


def read(path):
    return json.loads(Path(path).read_text())


def event(kind, **values):
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / "import_events.jsonl").open("a") as f:
        f.write(json.dumps({"at": utc(), "kind": kind, **values}, ensure_ascii=False) + "\n")


class Fetcher:
    """O singură cerere activă, minimum o secundă între începuturile cererilor."""

    def __init__(self):
        self.last_start = 0.0

    def get(self, url, max_bytes):
        for attempt in range(1, 4):
            time.sleep(max(0, 1.0 - (time.monotonic() - self.last_start)))
            self.last_start = time.monotonic()
            try:
                request = Request(url, headers={"User-Agent": "MUSE-BDM-educational/0.1"})
                with urlopen(request, timeout=45) as response:
                    final = urlparse(response.url)
                    if final.scheme != "https" or final.hostname != urlparse(url).hostname:
                        raise ValueError("Unexpected redirect host")
                    content = response.read(max_bytes + 1)
                    if len(content) > max_bytes:
                        raise ValueError("Response exceeds size limit")
                    return content, response.headers.get("Content-Type", ""), time.monotonic() - self.last_start
            except Exception as exc:
                event("request_error", url=url, attempt=attempt,
                      error_type=type(exc).__name__, message=str(exc))
                if attempt == 3:
                    raise
                # 429/5xx/timeouts: backoff; never bypass an access restriction.
                if getattr(exc, "code", None) in (401, 403, 404):
                    raise
                time.sleep(2 ** attempt)


def normalise(record):
    if record.get("share_license_status") != "CC0":
        raise ValueError("IMAGE_RIGHTS_NOT_CC0")
    identity = record.get("id")
    if type(identity) is not int or identity <= 0:
        raise ValueError("INVALID_SOURCE_ID")
    web = (record.get("images") or {}).get("web") or {}
    url = web.get("url", "")
    parsed = urlparse(url)
    accession = record.get("accession_number")
    if (parsed.scheme != "https" or parsed.hostname != "openaccess-cdn.clevelandart.org"
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or not isinstance(accession, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", accession)
            or ".." in accession or parsed.path != f"/{accession}/{accession}_web.jpg"):
        raise ValueError("INVALID_SOURCE_MEDIA_ID_OR_URL")
    source_url = record.get("url", "")
    source = urlparse(source_url)
    if (source.scheme != "https" or source.hostname not in ("clevelandart.org", "www.clevelandart.org")
            or source.path.rstrip("/") != f"/art/{accession}"):
        raise ValueError("INVALID_ARTWORK_URL")
    start, end = record.get("creation_date_earliest"), record.get("creation_date_latest")
    issues = []
    if start is not None and type(start) is not int or end is not None and type(end) is not int:
        issues.append("invalid_date_type")
        start = end = None
    if start is not None and end is not None and start > end:
        issues.append("reversed_date_interval")
        start = end = None
    display = record.get("creation_date") or None
    creators = [{k: c.get(k) for k in ("id", "description", "role", "qualifier", "extent")}
                for c in record.get("creators") or []]
    # Publishers/printers are contributors, not automatically artists. Source
    # qualifiers such as "after" must remain visible in the displayed attribution.
    def credit(c):
        return " ".join(str(v) for v in (c["qualifier"], c["description"]) if v)
    artists = [credit(c) for c in creators if c["description"] and c["role"] == "artist"]
    creator_display = "; ".join(f"{c['role'] or 'role unspecified'}: {credit(c)}"
                                for c in creators if c["description"]) or None
    artist_key = str(creators[0]["id"]) if creators and creators[0]["id"] else None
    missing = [k for k, v in {"title": record.get("title"), "artist": artists,
               "date_display": display, "date_start": start, "date_end": end,
               "technique": record.get("technique"), "credit_line": record.get("creditline")}.items()
               if v is None or v == "" or v == []]
    return {
        "artwork_id": f"cma:{identity}", "source": "cma", "external_id": identity,
        "accession_number": accession, "title": record.get("title") or None,
        "artist_display": "; ".join(artists) or None, "creator_display": creator_display,
        "creators": creators,
        "primary_creator_id": artist_key, "date_display": display,
        "date_start": start, "date_end": end,
        "date_precision": "missing" if start is None or end is None else
                          "interval" if start != end else "source_single_year",
        "date_note": "Display is the source wording; numeric bounds are source search bounds, not an inferred exact date.",
        "type": record.get("type"), "technique": record.get("technique"),
        "culture": record.get("culture") or [], "department": record.get("department"),
        "collection": record.get("collection"), "source_url": source_url,
        "source_api_url": API + str(identity), "source_updated_at": record.get("updated_at"),
        "license": "CC0", "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "rights_policy_url": "https://www.clevelandart.org/open-access",
        "credit_line": record.get("creditline"), "image_credit": record.get("image_credit"),
        "copyright_notice": record.get("copyright"), "missing_fields": missing, "metadata_issues": issues,
        "media": {"source_url": url, "profile": PROFILE, "source_declared": web},
    }


def period(record):
    year = record["date_start"]
    if year is None:
        return "unknown"
    if year < 1500:
        return "before-1500"
    if year < 1700:
        return "1500-1699"
    if year < 1800:
        return "1700-1799"
    if year < 1900:
        return "1800-1899"
    return "1900-and-later"


def select(records, quotas=QUOTAS, creator_cap=30):
    """Period round-robin within type; proportional type interleave.

    Selection is fixed before encoders/relevance labels. No colour/retrieval
    winners are used; palette/subject coverage is inspected, not labelled here.
    """
    groups = defaultdict(lambda: defaultdict(list))
    for record in records:
        groups[record["type"]][period(record)].append(record)
    queues = {}
    for typ, strata in groups.items():
        queues[typ] = {}
        for key, items in strata.items():
            queues[typ][key] = deque(sorted(items, key=lambda r: sha(f"{SEED}:{r['artwork_id']}".encode())))
    counts, artists, seen_urls = Counter(), Counter(), set()
    chosen = []
    active_period = Counter()
    while sum(counts.values()) < sum(quotas.values()):
        available_types = [t for t in quotas if counts[t] < quotas[t]]
        typ = min(available_types, key=lambda t: (counts[t] / quotas[t], t))
        keys = sorted(k for k, q in queues.get(typ, {}).items() if q)
        accepted = False
        while keys:
            key = keys[active_period[typ] % len(keys)]
            active_period[typ] += 1
            record = queues[typ][key].popleft()
            artist = record["primary_creator_id"]
            url = record["media"]["source_url"]
            if (not artist or artists[artist] < creator_cap) and url not in seen_urls:
                chosen.append(record)
                counts[typ] += 1
                if artist:
                    artists[artist] += 1
                seen_urls.add(url)
                accepted = True
                break
            keys = sorted(k for k, q in queues[typ].items() if q)
        if not accepted:
            raise ValueError(f"Insufficient eligible candidates for {typ}: {counts[typ]}/{quotas[typ]}")
    return chosen


def snapshot():
    target = DATA / "selection.json"
    if target.exists():
        print("Frozen selection already exists; use it without requerying the API.")
        return
    fetcher, candidates, rejected, pages = Fetcher(), {}, [], []
    # All Painting, Drawing and Photograph records; deterministic spread over
    # three Print pages. This is a curated sample, not a census/random sample.
    offsets = {"Painting": [0, 1000, 2000, 3000], "Drawing": [0, 1000],
               "Print": [0, 4000, 8000], "Photograph": [0]}
    for typ, skips in offsets.items():
        for skip in skips:
            params = {"limit": 1000, "skip": skip, "has_image": 1, "cc0": 1,
                      "type": typ, "fields": FIELDS}
            url = API + "?" + urlencode(params)
            path = DATA / "snapshots" / f"{typ.lower()}-{skip:05d}.json"
            if path.exists():
                page = read(path)
                if page["request_url"] != url or sha(encoded(page["response"])) != page["response_canonical_sha256"]:
                    raise ValueError("Snapshot mismatch")
            else:
                raw, content_type, elapsed = fetcher.get(url, 40 * 1024 * 1024)
                response = json.loads(raw)
                page = {"request_url": url, "fetched_at": utc(), "response_sha256": sha(raw),
                        "content_type": content_type, "elapsed_s": elapsed,
                        "response_canonical_sha256": sha(encoded(response)), "response": response}
                save(path, page)
            response = page["response"]
            if not response["data"]:
                raise ValueError(f"Unexpected empty source page: {typ}:{skip}; inspect API parameters")
            pages.append({"path": str(path.relative_to(ROOT)), "sha256": sha(path.read_bytes()),
                          "url": url, "source_total": response["info"]["total"],
                          "returned": len(response["data"]), "fetched_at": page["fetched_at"]})
            for raw_record in response["data"]:
                try:
                    record = normalise(raw_record)
                    if record["type"] != typ:
                        raise ValueError("TYPE_FILTER_MISMATCH")
                    record["metadata_snapshot"] = str(path.relative_to(ROOT))
                    record["metadata_fetched_at"] = page["fetched_at"]
                    candidates[record["artwork_id"]] = record
                except ValueError as exc:
                    rejected.append({"id": raw_record.get("id"), "reason": str(exc)})
            print(typ, skip, "candidates", len(candidates), flush=True)
    chosen = select(list(candidates.values()))
    save(target, {"corpus_id": CORPUS, "frozen_at": utc(), "seed": SEED,
                  "source": "cma", "media_profile": PROFILE, "quotas": QUOTAS,
                  "selection_rule": "Source CC0+web image; fixed page offsets; SHA256(seed:id) ordering within source date periods, period round-robin; proportional type interleave; max 30 per known primary creator; unique image URL. No model scores or relevance labels used.",
                  "candidate_count": len(candidates), "rejected": rejected,
                  "pages": pages, "records": chosen})
    print("Frozen", len(chosen), "selection_sha256", sha(target.read_bytes()), flush=True)


def cached_receipt(record):
    receipt = DATA / "receipts" / f"{record['external_id']}.json"
    if not receipt.exists():
        return None
    item = read(receipt)
    path = (ROOT / item["local_path"]).resolve()
    if not path.is_relative_to((DATA / "media/cma").resolve()):
        raise ValueError("CACHE_PATH_OUTSIDE_CORPUS")
    if (item["artwork_id"] != record["artwork_id"] or item["source_url"] != record["media"]["source_url"]
            or item["profile"] != PROFILE or not path.is_file() or sha(path.read_bytes()) != item["sha256"]):
        raise ValueError(f"CACHE_INTEGRITY_ERROR:{record['artwork_id']}; preserve evidence and repair explicitly")
    return item


def download(limit, pilot_gate=None):
    selection = read(DATA / "selection.json")
    if not 1 <= limit <= len(selection["records"]):
        raise ValueError("Invalid download limit")
    if limit > 100:
        if not pilot_gate:
            raise ValueError("PILOT_GATE_REQUIRED: pass --pilot-gate after verifying 100 artworks")
        gate_path = Path(pilot_gate)
        gate = read(gate_path)
        pilot = read(gate_path.parent / gate["pilot_report"])
        if (gate.get("status") != "PASSED" or gate.get("pilot_count") != 100
                or gate.get("selection_sha256") != sha((DATA / "selection.json").read_bytes())
                or gate.get("pilot_manifest_sha256") != sha((DATA / "pilot_manifest.json").read_bytes())
                or pilot.get("status") != "PASSED" or pilot.get("checked_count") != 100):
            raise ValueError("PILOT_GATE_INVALID")
    fetcher, downloaded, cached, durations = Fetcher(), 0, 0, []
    started = utc()
    for index, record in enumerate(selection["records"][:limit], 1):
        if cached_receipt(record):
            cached += 1
            continue
        raw, content_type, elapsed = fetcher.get(record["media"]["source_url"], 20 * 1024 * 1024)
        if content_type.split(";")[0] != "image/jpeg" or not raw.startswith(b"\xff\xd8"):
            raise ValueError("INVALID_JPEG_RESPONSE")
        digest = sha(raw)
        local = DATA / "media/cma" / (digest + ".jpg")
        local.parent.mkdir(parents=True, exist_ok=True)
        if local.exists() and sha(local.read_bytes()) != digest:
            raise ValueError("CONTENT_ADDRESS_COLLISION")
        part = local.with_suffix(".part")
        part.write_bytes(raw)
        part.replace(local)
        receipt = {"artwork_id": record["artwork_id"], "source_url": record["media"]["source_url"],
                   "profile": PROFILE, "sha256": digest, "bytes": len(raw),
                   "content_type": content_type, "local_path": str(local.relative_to(ROOT)),
                   "fetched_at": utc(), "download_s": elapsed}
        save(DATA / "receipts" / f"{record['external_id']}.json", receipt)
        event("downloaded", artwork_id=record["artwork_id"], sha256=digest, bytes=len(raw), elapsed_s=elapsed)
        downloaded += 1
        durations.append(elapsed)
        if index % 10 == 0:
            print(f"download {index}/{limit}, new={downloaded}, cached={cached}", flush=True)
    report = {"started_at": started, "finished_at": utc(), "limit": limit,
              "downloaded": downloaded, "cached": cached, "request_seconds": durations}
    save(DATA / f"download-{limit}-{started.replace(':', '')}.json", report)
    print(json.dumps({k: v for k, v in report.items() if k != "request_seconds"}), flush=True)


def assemble(count, output):
    selection_path = DATA / "selection.json"
    selection = read(selection_path)
    if not 1 <= count <= len(selection["records"]):
        raise ValueError("Invalid manifest size")
    records = []
    for record in selection["records"][:count]:
        receipt = cached_receipt(record)
        if receipt is None:
            raise ValueError(f"MISSING_MEDIA:{record['artwork_id']}")
        if "inspection" not in receipt:
            raise ValueError(f"MEDIA_NOT_DECODED:{record['artwork_id']}; run publish inspect first")
        records.append({**record, "media": {**record["media"], **receipt,
                       "s3_key": f"muse/collection/cma/{receipt['sha256']}.jpg"}})
    result = {"schema_version": 1, "corpus_id": selection["corpus_id"],
              "stage": "pilot" if count < len(selection["records"]) else "final",
              "created_at": utc(), "source": "cma", "count": count,
              "media_profile": PROFILE, "selection_path": str(selection_path.relative_to(ROOT)),
              "selection_sha256": sha(selection_path.read_bytes()), "records": records}
    output = Path(output)
    if output.exists():
        previous = read(output)
        if previous["records"] != records or previous["selection_sha256"] != result["selection_sha256"]:
            raise ValueError("FROZEN_MANIFEST_CONFLICT; use a new corpus version")
        print("Manifest already identical:", output)
        return
    save(output, result)
    print("Manifest", output, "count", count, "sha256", sha(output.read_bytes()), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("snapshot")
    down = sub.add_parser("download")
    down.add_argument("--limit", type=int, required=True)
    down.add_argument("--pilot-gate", help="Required above 100; measured pilot_gate.json")
    manifest = sub.add_parser("manifest")
    manifest.add_argument("--count", type=int, required=True)
    manifest.add_argument("--output", required=True)
    args = parser.parse_args()
    if args.command == "snapshot":
        snapshot()
    elif args.command == "download":
        download(args.limit, args.pilot_gate)
    else:
        assemble(args.count, args.output)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        event("command_interrupted", module="import_cma", note="Completed receipts retained for resume")
        raise
    except Exception as exc:
        event("command_failed", module="import_cma", error_type=type(exc).__name__,
              message=str(exc) if isinstance(exc, ValueError) else None)
        raise
