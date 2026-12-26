"""Decodare locală, upsert controlat și verificare integrală local/SQL/Garage.

Nu instalează pachete. Folosește Pillow, psycopg și boto3 deja prezente.
"""
from __future__ import annotations

import argparse
from collections import Counter
import io
import json
from pathlib import Path
import time

from PIL import Image, ImageOps, ImageStat

from muse.catalog import import_cma as imp


def inspect_bytes(raw):
    with Image.open(io.BytesIO(raw)) as image:
        image.verify()
    with Image.open(io.BytesIO(raw)) as image:
        image.load()
        if image.format != "JPEG" or image.width * image.height > 24_000_000:
            raise ValueError("INVALID_MEDIA_FORMAT_OR_SIZE")
        # Source panoramas/handscrolls can legitimately be 900 × 118 pixels.
        # Judge usable area, not a square-thumbnail constraint on the short side.
        if min(image.size) < 16 or image.width * image.height < 16_384:
            raise ValueError("MEDIA_TOO_SMALL")
        orientation = int(image.getexif().get(274, 1))
        rgb = ImageOps.exif_transpose(image).convert("RGB")
        reduced = rgb.copy()
        reduced.thumbnail((96, 96))
        hsv = reduced.convert("HSV")
        stat = ImageStat.Stat(hsv)
        saturation = stat.mean[1] / 255
        return {"width": image.width, "height": image.height, "decoded_mode": image.mode,
                "exif_orientation": orientation, "oriented_width": rgb.width,
                "oriented_height": rgb.height,
                "rgb_pixel_sha256": imp.sha(f"{rgb.width}x{rgb.height}:RGB:".encode() + rgb.tobytes()),
                "audit_mean_saturation": round(saturation, 6),
                "audit_mean_value": round(stat.mean[2] / 255, 6),
                "decode_policy": "Pillow decode, EXIF transpose, RGB; stored original JPEG unchanged"}


def inspect_receipts(count):
    selection = imp.read(imp.DATA / "selection.json")
    if not 1 <= count <= len(selection["records"]):
        raise ValueError("Invalid inspection count")
    for record in selection["records"][:count]:
        receipt = imp.cached_receipt(record)
        if receipt is None:
            raise ValueError("Missing downloaded receipt")
        inspection = inspect_bytes((imp.ROOT / receipt["local_path"]).read_bytes())
        if "inspection" in receipt and inspection != receipt["inspection"]:
            raise ValueError("DECODE_PROFILE_DRIFT; use a new profile")
        receipt["inspection"] = inspection
        imp.save(imp.DATA / "receipts" / f"{record['external_id']}.json", receipt)
    print(f"Decoded and verified {count} original JPEGs", flush=True)


def validated_manifest(path):
    manifest = imp.read(path)
    selection_path = imp.ROOT / manifest["selection_path"]
    if imp.sha(selection_path.read_bytes()) != manifest["selection_sha256"]:
        raise ValueError("SELECTION_HASH_MISMATCH")
    selection = imp.read(selection_path)
    if manifest["corpus_id"] != selection["corpus_id"] or len(manifest["records"]) != manifest["count"]:
        raise ValueError("MANIFEST_IDENTITY_MISMATCH")
    if not 1 <= manifest["count"] <= len(selection["records"]):
        raise ValueError("MANIFEST_COUNT_INVALID")
    if manifest["media_profile"] != selection["media_profile"]:
        raise ValueError("MANIFEST_PROFILE_MISMATCH")
    ids, snapshots = set(), {}
    page_hashes = {p["path"]: p["sha256"] for p in selection["pages"]}
    for i, record in enumerate(manifest["records"]):
        selected = selection["records"][i]
        if {k: v for k, v in record.items() if k != "media"} != {k: v for k, v in selected.items() if k != "media"}:
            raise ValueError("ARTWORK_METADATA_DRIFT")
        # Revalidate source rights and URL binding from the frozen source snapshot.
        snapshot_path = record["metadata_snapshot"]
        if snapshot_path not in snapshots:
            snapshot_file = imp.ROOT / snapshot_path
            if imp.sha(snapshot_file.read_bytes()) != page_hashes[snapshot_path]:
                raise ValueError("SOURCE_SNAPSHOT_FILE_MISMATCH")
            snapshot = imp.read(snapshot_file)
            canonical = imp.sha(imp.encoded(snapshot["response"]))
            if canonical != snapshot["response_canonical_sha256"]:
                raise ValueError("SOURCE_SNAPSHOT_HASH_MISMATCH")
            snapshots[snapshot_path] = {r["id"]: r for r in snapshot["response"]["data"]}
        source_record = snapshots[snapshot_path][record["external_id"]]
        normalised = imp.normalise(source_record)
        if any(record[k] != v for k, v in normalised.items() if k != "media"):
            raise ValueError("SOURCE_METADATA_MISMATCH")
        if record["artwork_id"] in ids:
            raise ValueError("DUPLICATE_ARTWORK_ID")
        ids.add(record["artwork_id"])
        media = record["media"]
        receipt = imp.cached_receipt(selected)
        if receipt is None or any(media.get(k) != v for k, v in receipt.items()):
            raise ValueError("RECEIPT_MISMATCH")
        if media["s3_key"] != f"muse/collection/cma/{media['sha256']}.jpg":
            raise ValueError("UNSAFE_S3_KEY")
        local = (imp.ROOT / media["local_path"]).resolve()
        if not local.is_relative_to((imp.DATA / "media/cma").resolve()):
            raise ValueError("UNSAFE_LOCAL_PATH")
        raw = local.read_bytes()
        if len(raw) != media["bytes"] or imp.sha(raw) != media["sha256"]:
            raise ValueError("MEDIA_HASH_MISMATCH")
        if inspect_bytes(raw) != media.get("inspection"):
            raise ValueError("MEDIA_INSPECTION_MISSING_OR_CHANGED")
    return manifest, selection


def connections():
    from comun import bdm
    return bdm.conectare(autocommit=False), bdm.client_s3(), bdm.S3_BUCKET


def put_immutable(s3, bucket, media, raw):
    """Never overwrite an existing object, even if its key looks correct."""
    from botocore.exceptions import ClientError
    try:
        response = s3.get_object(Bucket=bucket, Key=media["s3_key"])
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in ("404", "NoSuchKey", "NotFound"):
            raise
        s3.put_object(Bucket=bucket, Key=media["s3_key"], Body=raw,
                      ContentType="image/jpeg", Metadata={"sha256": media["sha256"], "source": "cma"})
        response = s3.get_object(Bucket=bucket, Key=media["s3_key"])
        uploaded = True
    else:
        uploaded = False
    with response["Body"] as stream:
        stored = stream.read()
    if len(stored) != media["bytes"] or imp.sha(stored) != media["sha256"]:
        raise ValueError("S3_CONTENT_CONFLICT; existing object was preserved")
    return uploaded


def same_or_insert(conn, table, keys, values):
    """Allow insertion and identical replays only; conflict stops the transaction."""
    from psycopg import sql
    from psycopg.types.json import Jsonb
    columns = list(values)
    bound = [Jsonb(v) if isinstance(v, (dict, list)) else v for v in values.values()]
    query = sql.SQL("INSERT INTO muse.{} ({}) VALUES ({}) ON CONFLICT DO NOTHING").format(
        sql.Identifier(table), sql.SQL(",").join(map(sql.Identifier, columns)),
        sql.SQL(",").join(sql.Placeholder() for _ in columns))
    inserted = conn.execute(query, bound).rowcount
    where = sql.SQL(" AND ").join(sql.SQL("{}=%s").format(sql.Identifier(k)) for k in keys)
    row = conn.execute(sql.SQL("SELECT {} FROM muse.{} WHERE {}").format(
        sql.SQL(",").join(map(sql.Identifier, columns)), sql.Identifier(table), where),
        [values[k] for k in keys]).fetchone()
    if row is None or any(a != b for a, b in zip(row, values.values())):
        raise ValueError(f"IMMUTABLE_UPSERT_CONFLICT:{table}; preserve snapshot and apply explicit versioning/migration")
    return inserted


def publish(path, report_path):
    started = time.monotonic()
    manifest, selection = validated_manifest(path)
    conn, s3, bucket = connections()
    counts = Counter()
    try:
        with conn:
            conn.execute("SELECT pg_advisory_xact_lock(74780121)")
            conn.execute((Path(__file__).parent / "schema.sql").read_text())
            same_or_insert(conn, "collection", ["corpus_id"], {
                "corpus_id": manifest["corpus_id"], "selection_sha256": manifest["selection_sha256"],
                "target_count": len(selection["records"]), "source": manifest["source"],
                "media_profile": manifest["media_profile"]})
            for position, record in enumerate(manifest["records"], 1):
                media = record["media"]
                raw = (imp.ROOT / media["local_path"]).read_bytes()
                counts["s3_uploaded" if put_immutable(s3, bucket, media, raw) else "s3_reused"] += 1
                metadata = {k: v for k, v in record.items() if k != "media"}
                counts["artwork_inserted"] += same_or_insert(conn, "artwork", ["artwork_id"], {
                    "artwork_id": record["artwork_id"], "source": record["source"],
                    "external_id": record["external_id"], "accession_number": record["accession_number"],
                    "title": record["title"], "artist_display": record["artist_display"],
                    "date_display": record["date_display"], "date_start": record["date_start"],
                    "date_end": record["date_end"], "artwork_type": record["type"],
                    "license": record["license"], "source_url": record["source_url"],
                    "metadata": metadata, "metadata_sha256": imp.sha(imp.encoded(metadata))})
                counts["media_inserted"] += same_or_insert(conn, "media_asset", ["artwork_id", "profile", "sha256"], {
                    "artwork_id": record["artwork_id"], "profile": media["profile"], "sha256": media["sha256"],
                    "bytes": media["bytes"], "width": media["inspection"]["width"], "height": media["inspection"]["height"],
                    "local_path": media["local_path"], "s3_bucket": bucket, "s3_key": media["s3_key"],
                    "source_url": media["source_url"], "provenance": media})
                counts["membership_inserted"] += same_or_insert(conn, "collection_item", ["corpus_id", "artwork_id"], {
                    "corpus_id": manifest["corpus_id"], "position": position,
                    "artwork_id": record["artwork_id"], "profile": media["profile"], "sha256": media["sha256"]})
                if position % 100 == 0:
                    print(f"publish {position}/{manifest['count']}", flush=True)
            same_or_insert(conn, "catalog_import", ["import_id"], {
                "import_id": f"{manifest['corpus_id']}:{manifest['stage']}",
                "corpus_id": manifest["corpus_id"], "manifest_sha256": imp.sha(Path(path).read_bytes()),
                "imported_count": manifest["count"]})
    except Exception as exc:
        imp.event("publish_failed", error_type=type(exc).__name__, message=str(exc),
                  note="SQL transaction rolled back; immutable S3 objects retained for resume")
        raise
    report = {"status": "PASSED", "at": imp.utc(), "corpus_id": manifest["corpus_id"],
              "manifest_sha256": imp.sha(Path(path).read_bytes()), "count": manifest["count"],
              "elapsed_s": round(time.monotonic() - started, 3), **counts}
    imp.save(report_path, report)
    print(json.dumps(report), flush=True)


def verify(path, report_path):
    started = time.monotonic()
    manifest, selection = validated_manifest(path)
    conn, s3, bucket = connections()
    count, total_bytes, rgb, hashes, missing, types, periods, artists = 0, 0, Counter(), Counter(), Counter(), Counter(), Counter(), Counter()
    with conn:
        conn.execute("SET TRANSACTION READ ONLY")
        collection = conn.execute("SELECT selection_sha256,target_count,source,media_profile FROM muse.collection WHERE corpus_id=%s", (manifest["corpus_id"],)).fetchone()
        if collection != (manifest["selection_sha256"], len(selection["records"]), manifest["source"], manifest["media_profile"]):
            raise ValueError("SQL_COLLECTION_MANIFEST_MISMATCH")
        imported = conn.execute("SELECT manifest_sha256,imported_count FROM muse.catalog_import WHERE import_id=%s", (f"{manifest['corpus_id']}:{manifest['stage']}",)).fetchone()
        if imported != (imp.sha(Path(path).read_bytes()), manifest["count"]):
            raise ValueError("SQL_IMPORT_MANIFEST_MISMATCH")
        for position, record in enumerate(manifest["records"], 1):
            media = record["media"]
            row = conn.execute("""SELECT i.position, a.metadata, a.metadata_sha256,
                m.provenance, m.s3_bucket, m.s3_key, m.width, m.height, m.bytes,
                a.source,a.external_id,a.accession_number,a.title,a.artist_display,
                a.date_display,a.date_start,a.date_end,a.artwork_type,a.license,a.source_url
                FROM muse.collection_item i JOIN muse.artwork a USING (artwork_id)
                JOIN muse.media_asset m USING (artwork_id,profile,sha256)
                WHERE i.corpus_id=%s AND i.artwork_id=%s""", (manifest["corpus_id"], record["artwork_id"])).fetchone()
            metadata = {k: v for k, v in record.items() if k != "media"}
            expected = (position, metadata, imp.sha(imp.encoded(metadata)), media, bucket, media["s3_key"],
                        media["inspection"]["width"], media["inspection"]["height"], media["bytes"],
                        record["source"],record["external_id"],record["accession_number"],record["title"],
                        record["artist_display"],record["date_display"],record["date_start"],record["date_end"],
                        record["type"],record["license"],record["source_url"])
            if row != expected:
                raise ValueError(f"SQL_MANIFEST_MISMATCH:{record['artwork_id']}")
            response = s3.get_object(Bucket=bucket, Key=media["s3_key"])
            with response["Body"] as stream:
                stored = stream.read()
            if imp.sha(stored) != media["sha256"] or len(stored) != media["bytes"]:
                raise ValueError("S3_HASH_MISMATCH")
            count += 1
            total_bytes += len(stored)
            hashes[media["sha256"]] += 1
            rgb[media["inspection"]["rgb_pixel_sha256"]] += 1
            missing.update(record["missing_fields"])
            types[record["type"]] += 1
            periods[imp.period(record)] += 1
            if record["primary_creator_id"]:
                artists[record["primary_creator_id"]] += 1
        membership = conn.execute("SELECT count(*) FROM muse.collection_item WHERE corpus_id=%s", (manifest["corpus_id"],)).fetchone()[0]
        if membership < count or manifest["stage"] == "final" and membership != count:
            raise ValueError("COLLECTION_COUNT_MISMATCH")
    dims = [(r["media"]["inspection"]["width"], r["media"]["inspection"]["height"]) for r in manifest["records"]]
    saturations = [r["media"]["inspection"]["audit_mean_saturation"] for r in manifest["records"]]
    report = {"status": "PASSED", "at": imp.utc(), "corpus_id": manifest["corpus_id"],
              "manifest_sha256": imp.sha(Path(path).read_bytes()), "checked_count": count,
              "offline_local_decoded_and_hashed": count, "s3_full_sha256_checked": count,
              "sql_metadata_media_and_membership_checked": count, "total_image_bytes": total_bytes,
              "distinct_file_sha256": len(hashes), "distinct_rgb_pixel_sha256": len(rgb),
              "duplicate_files": {h: n for h, n in hashes.items() if n > 1},
              "duplicate_decoded_images": {h: n for h, n in rgb.items() if n > 1},
              "missing_metadata": dict(missing), "types": dict(types), "periods_by_source_start": dict(periods),
              "known_primary_creators": len(artists), "max_per_known_primary_creator": max(artists.values(), default=0),
              "width_range": [min(w for w,h in dims), max(w for w,h in dims)],
              "height_range": [min(h for w,h in dims), max(h for w,h in dims)],
              "mean_saturation_range": [min(saturations), max(saturations)],
              "low_mean_saturation_below_0_08": sum(s < .08 for s in saturations),
              "high_mean_saturation_at_least_0_25": sum(s >= .25 for s in saturations),
              "date_interval_count": sum(r["date_precision"] == "interval" for r in manifest["records"]),
              "elapsed_s": round(time.monotonic() - started, 3),
              "identity_scope": "All source accession-to-URL bindings and content hashes checked. Visual inspection is a sample, not human verification of all museum identifications."}
    imp.save(report_path, report)
    print(json.dumps(report, ensure_ascii=False), flush=True)


def contact_sheet(path, output):
    manifest = imp.read(path)
    records = manifest["records"]
    indexes = sorted(set(round(i * (len(records) - 1) / 23) for i in range(24)))
    from PIL import ImageDraw, ImageFont
    font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    font = ImageFont.truetype(font_path, 13) if Path(font_path).exists() else ImageFont.load_default()
    sheet = Image.new("RGB", (1200, 6 * 250), "#eeece6")
    draw = ImageDraw.Draw(sheet)
    sample = []
    for tile, index in enumerate(indexes):
        record = records[index]
        x, y = (tile % 4) * 300, (tile // 4) * 250
        with Image.open(imp.ROOT / record["media"]["local_path"]) as image:
            thumb = ImageOps.exif_transpose(image).convert("RGB")
            thumb.thumbnail((280, 190))
            sheet.paste(thumb, (x + (300-thumb.width)//2, y))
        draw.text((x+6,y+192), f"{record['artwork_id']} / {record['accession_number']}", font=font, fill="black")
        draw.text((x+6,y+210), (record["title"] or "[title missing]")[:36], font=font, fill="black")
        draw.text((x+6,y+228), (record["date_display"] or "[date missing]")[:36], font=font, fill="black")
        sample.append({"position": index+1, "artwork_id": record["artwork_id"],
                       "source_url": record["source_url"], "sha256": record["media"]["sha256"]})
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output)
    imp.save(Path(output).with_suffix(".json"), {"rule": "24 evenly spaced manifest positions", "sample": sample})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    inspection = sub.add_parser("inspect")
    inspection.add_argument("--count", type=int, required=True)
    for command in ("publish", "verify", "contact-sheet"):
        p = sub.add_parser(command)
        p.add_argument("--manifest", required=True)
        p.add_argument("--output", required=True)
    args = parser.parse_args()
    if args.command == "inspect":
        inspect_receipts(args.count)
    elif args.command == "publish":
        publish(args.manifest, args.output)
    elif args.command == "verify":
        verify(args.manifest, args.output)
    else:
        contact_sheet(args.manifest, args.output)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        imp.event("command_failed", module="publish", error_type=type(exc).__name__,
                  message=str(exc) if isinstance(exc, ValueError) else None)
        raise
