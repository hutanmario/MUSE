"""Probe negative și de reluare; fără acces la rețea sau servicii mutate."""
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from muse.catalog import import_cma as imp
from muse.catalog.publish import inspect_bytes, put_immutable


def source(identity=1, **overrides):
    return {"id": identity, "accession_number": f"1900.{identity}", "share_license_status": "CC0",
            "title": "Source title", "url": f"https://clevelandart.org/art/1900.{identity}",
            "type": "Painting", "creators": [], "creation_date": "c. 1900",
            "creation_date_earliest": 1895, "creation_date_latest": 1905,
            "images": {"web": {"url": f"https://openaccess-cdn.clevelandart.org/1900.{identity}/1900.{identity}_web.jpg"}},
            **overrides}


class CatalogueTests(unittest.TestCase):
    def test_reject_rights_before_image_import(self):
        for rights in [None, "Copyrighted", "Other", "cc0"]:
            with self.subTest(rights=rights), self.assertRaisesRegex(ValueError, "RIGHTS"):
                imp.normalise(source(share_license_status=rights))

    def test_reject_wrong_or_external_source_identity(self):
        for identity in [True, -1, "12"]:
            with self.subTest(identity=identity), self.assertRaisesRegex(ValueError, "SOURCE_ID"):
                imp.normalise(source(id=identity))
        record = source()
        for url in ["http://openaccess-cdn.clevelandart.org/1900.1/1900.1_web.jpg",
                    "https://example.org/1900.1/1900.1_web.jpg",
                    "https://openaccess-cdn.clevelandart.org/1900.2/1900.2_web.jpg"]:
            record["images"]["web"]["url"] = url
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "MEDIA_ID_OR_URL"):
                imp.normalise(record)

    def test_preserve_uncertain_and_missing_metadata(self):
        r = imp.normalise(source())
        self.assertEqual(r["date_display"], "c. 1900")
        self.assertEqual((r["date_start"], r["date_end"]), (1895, 1905))
        self.assertIn("artist", r["missing_fields"])
        absent = imp.normalise(source(creation_date=None, creation_date_earliest=None, creation_date_latest=None))
        self.assertEqual(absent["date_precision"], "missing")
        self.assertIsNone(absent["artist_display"])
        reversed_dates = imp.normalise(source(creation_date_earliest=2000, creation_date_latest=1900))
        self.assertIn("reversed_date_interval", reversed_dates["metadata_issues"])
        self.assertIsNone(reversed_dates["date_start"])

    def test_contributor_roles_and_attribution_are_not_flattened_into_artists(self):
        record=source(creators=[
            {"id":1,"description":"Original Artist","role":"artist","qualifier":"after"},
            {"id":2,"description":"Publisher Name","role":"publisher"}])
        r=imp.normalise(record)
        self.assertEqual(r["artist_display"],"after Original Artist")
        self.assertIn("publisher: Publisher Name",r["creator_display"])
        only_publisher=imp.normalise(source(creators=record["creators"][1:]))
        self.assertIsNone(only_publisher["artist_display"])
        self.assertIn("artist",only_publisher["missing_fields"])

    def test_selection_is_order_independent_caps_creators_and_spans_periods(self):
        records = []
        for i in range(40):
            r = imp.normalise(source(i+1))
            r["date_start"] = [1400,1600,1750,1850,1950][i % 5]
            r["primary_creator_id"] = str(i % 4)
            records.append(r)
        selected = imp.select(records, {"Painting": 12}, creator_cap=3)
        self.assertEqual(selected, imp.select(list(reversed(records)), {"Painting": 12}, creator_cap=3))
        self.assertEqual(len({r["artwork_id"] for r in selected}), 12)
        self.assertEqual(len({imp.period(r) for r in selected}), 5)
        for artist in {r["primary_creator_id"] for r in selected}:
            self.assertLessEqual(sum(r["primary_creator_id"] == artist for r in selected), 3)
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            imp.select(records, {"Painting": 13}, creator_cap=3)

    def test_resume_accepts_verified_file_and_rejects_corruption_or_path_escape(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(imp,"ROOT",root), patch.object(imp,"DATA",root/"date/muse"):
                raw = b"verified original bytes"
                path = imp.DATA/"media/cma"/(imp.sha(raw)+".jpg")
                path.parent.mkdir(parents=True)
                path.write_bytes(raw)
                r = imp.normalise(source())
                receipt = {"artwork_id":r["artwork_id"],"source_url":r["media"]["source_url"],
                           "profile":imp.PROFILE,"sha256":imp.sha(raw),"local_path":str(path.relative_to(root))}
                receipt_path = imp.DATA/"receipts/1.json"
                imp.save(receipt_path, receipt)
                self.assertEqual(imp.cached_receipt(r), receipt)
                path.write_bytes(b"corrupted")
                with self.assertRaisesRegex(ValueError,"CACHE_INTEGRITY"):
                    imp.cached_receipt(r)
                receipt["local_path"] = "../outside.jpg"
                imp.save(receipt_path,receipt)
                with self.assertRaisesRegex(ValueError,"OUTSIDE_CORPUS"):
                    imp.cached_receipt(r)

    def test_image_rejects_invalid_or_too_small_and_decodes_original(self):
        from PIL import Image, UnidentifiedImageError
        with self.assertRaises(UnidentifiedImageError):
            inspect_bytes(b"not an image")
        small=io.BytesIO()
        Image.new("RGB",(32,32)).save(small,format="JPEG")
        with self.assertRaisesRegex(ValueError,"TOO_SMALL"):
            inspect_bytes(small.getvalue())
        proper=io.BytesIO()
        Image.new("RGB",(320,240),"#80a040").save(proper,format="JPEG")
        result=inspect_bytes(proper.getvalue())
        self.assertEqual((result["width"],result["height"]),(320,240))
        self.assertEqual(result["exif_orientation"],1)

    def test_source_panorama_is_kept_with_original_proportions(self):
        from PIL import Image
        panorama=io.BytesIO()
        Image.new("RGB",(900,118),"#bba080").save(panorama,format="JPEG")
        result=inspect_bytes(panorama.getvalue())
        self.assertEqual((result["oriented_width"],result["oriented_height"]),(900,118))

    def test_extreme_scroll_below_minimum_area_is_not_upscaled(self):
        from PIL import Image
        strip=io.BytesIO()
        Image.new("RGB",(900,16),"#bba080").save(strip,format="JPEG")
        with self.assertRaisesRegex(ValueError,"MEDIA_TOO_SMALL"):
            inspect_bytes(strip.getvalue())

    def test_existing_s3_conflict_is_never_overwritten(self):
        class ExistingObject:
            def get_object(self,**kwargs):
                return {"Body":io.BytesIO(b"existing different object")}
            def put_object(self,**kwargs):
                raise AssertionError("An existing S3 object must never be overwritten")
        media={"s3_key":"muse/collection/cma/x.jpg","sha256":imp.sha(b"expected"),"bytes":8}
        with self.assertRaisesRegex(ValueError,"S3_CONTENT_CONFLICT"):
            put_immutable(ExistingObject(),"isolated-test",media,b"expected")

    def test_expansion_requires_a_measured_pilot_gate(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(imp,"DATA",Path(folder)):
                imp.save(Path(folder)/"selection.json",{"records":[None]*150})
                with self.assertRaisesRegex(ValueError,"PILOT_GATE_REQUIRED"):
                    imp.download(150)


if __name__ == "__main__":
    unittest.main(verbosity=2)
