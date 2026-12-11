import unittest

from platform_app.documents import resolve_datasheet


def revision(locale, version, *, state="published", sku="LAB-24", asset_path=None):
    return {
        "sku": sku,
        "locale": locale,
        "version": version,
        "state": state,
        "asset_path": asset_path if asset_path is not None else f"/assets/{locale}-{version}.pdf",
    }


class DatasheetTests(unittest.TestCase):
    def test_normalized_locale_and_latest_published(self):
        records = [
            revision("FR_ca", 3, sku=" lab-24 "),
            revision("fr-CA", 1),
            revision("fr-ca", 9, state="draft"),
            revision("en", 10),
            revision("en", 10, asset_path="/assets/other-english.pdf"),
            revision("fr", 12),
        ]
        self.assertEqual(
            resolve_datasheet("  lab-24  ", "FR-CA", iter(records)),
            {
                "stable_path": "/documents/LAB-24/datasheet",
                "asset_path": "/assets/FR_ca-3.pdf",
                "locale": "fr-ca",
                "version": 3,
            },
        )

    def test_english_fallback(self):
        records = [
            revision("de", 7, state="draft"),
            revision("EN", 4),
            revision("en", 2),
            revision("en", 9, state="draft"),
        ]
        self.assertEqual(
            resolve_datasheet("LAB-24", "de", records),
            {
                "stable_path": "/documents/LAB-24/datasheet",
                "asset_path": "/assets/EN-4.pdf",
                "locale": "en",
                "version": 4,
            },
        )

    def test_no_match(self):
        records = [
            revision("en", 4, sku="LAB-48"),
            revision("en-GB", 4),
            revision("fr", 2),
            revision("fr-CA", 8, state="draft"),
        ]
        self.assertIsNone(resolve_datasheet("LAB-24", "fr_CA", records))
        self.assertIsNone(resolve_datasheet("LAB-24", "en", []))

    def test_ambiguous_highest_revision(self):
        records = [revision("de", 4), revision("DE", 4), revision("de", 1), revision("en", 8)]
        for rows in (records, list(reversed(records))):
            with self.subTest(rows=rows):
                with self.assertRaisesRegex(ValueError, "Ambiguous"):
                    resolve_datasheet("LAB-24", "de", rows)

    def test_public_url_survives_new_revision(self):
        records = [revision("en", 1), revision("EN", 1), revision("en", 2)]
        before = resolve_datasheet("LAB-24", "en", records)
        records.append(revision("en", 3))
        after = resolve_datasheet("lab-24", "en", records)
        self.assertEqual(before["stable_path"], "/documents/LAB-24/datasheet")
        self.assertEqual(after["stable_path"], before["stable_path"])
        self.assertEqual(before["asset_path"], "/assets/en-2.pdf")
        self.assertEqual(after["asset_path"], "/assets/en-3.pdf")
        self.assertEqual(after["version"], 3)

    def test_invalid_requests(self):
        for sku, locale in (
            ("", "en"), (None, "en"), ("../LAB-24", "en"), ("ß-24", "en"),
            ("LAB-24", ""), ("LAB-24", None), ("LAB-24", "en__US"), ("LAB-24", "en/US"),
        ):
            with self.subTest(sku=sku, locale=locale):
                with self.assertRaises(ValueError):
                    resolve_datasheet(sku, locale, [])

    def test_unsafe_assets(self):
        for path in (
            "https://example.invalid/assets/a.pdf", "//example.invalid/a.pdf",
            "/assets/../private/a.pdf", "/assets/%2e%2e/private/a.pdf",
            "/assets/%252e%252e/private/a.pdf", "/assets/x%5c..%5ca.pdf",
            "/assets/x.pdf?download=1", "/assets/", "/assets/x\n.pdf",
        ):
            with self.subTest(path=path):
                with self.assertRaisesRegex(ValueError, "asset path"):
                    resolve_datasheet("LAB-24", "en", [revision("en", 1, asset_path=path)])
