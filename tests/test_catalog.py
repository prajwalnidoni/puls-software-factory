import unittest
from decimal import Decimal

from platform_app.catalog import CatalogError, load_catalog


HEADER = "sku,name,power_watts,lifecycle\n"
VALID_ROW = "LAB-1,Test supply,120,active\n"


class CatalogTests(unittest.TestCase):
    def test_loads_two_normalized_products(self):
        catalog = load_catalog(
            HEADER
            + ' lab-24 ,"  Série A, 24 V  ", 240.50 , ACTIVE \n'
            + " 7-lab , Test supply B , 7.5e1 , Discontinued \n"
        )
        self.assertEqual(
            catalog,
            {
                "LAB-24": {
                    "name": "Série A, 24 V",
                    "power_watts": Decimal("240.50"),
                    "lifecycle": "active",
                },
                "7-LAB": {
                    "name": "Test supply B",
                    "power_watts": Decimal("75"),
                    "lifecycle": "discontinued",
                },
            },
        )
        for product in catalog.values():
            self.assertIsInstance(product["power_watts"], Decimal)

    def test_rejects_normalized_duplicate(self):
        with self.assertRaisesRegex(CatalogError, r"Row 3: duplicate sku 'LAB-1'"):
            load_catalog(HEADER + VALID_ROW + " lab-1 ,Test supply B,240,active\n")

    def test_rejects_invalid_fields(self):
        cases = (
            ("LAB-1,Test supply,120,retired", "lifecycle"),
            ("LAB-1,Test supply,120, ", "lifecycle"),
            ("LAB-1, ,120,active", "name"),
            (" ,Test supply,120,active", "sku"),
            ("-LAB,Test supply,120,active", "sku"),
            ("LAB_1,Test supply,120,active", "sku"),
            ("LAB 1,Test supply,120,active", "sku"),
            ("ß-1,Test supply,120,active", "sku"),
        )
        for row, field in cases:
            with self.subTest(row=row):
                with self.assertRaisesRegex(CatalogError, rf"Row 2: {field}"):
                    load_catalog(HEADER + row)

    def test_rejects_invalid_headers_and_empty_catalogs(self):
        for header in (
            "name,sku,power_watts,lifecycle\n",
            "sku,name,power_watts,lifecycle,notes\n",
            "sku,name,lifecycle\n",
            "SKU,name,power_watts,lifecycle\n",
            "sku, name,power_watts,lifecycle\n",
        ):
            with self.subTest(header=header):
                with self.assertRaisesRegex(CatalogError, r"Row 1: expected header"):
                    load_catalog(header + VALID_ROW)
        for export in ("", HEADER):
            with self.subTest(export=export):
                with self.assertRaisesRegex(CatalogError, "Catalog is empty"):
                    load_catalog(export)

    def test_rejects_malformed_records(self):
        cases = (
            ("LAB-2,Test supply,120\n", "expected 4 fields, found 3"),
            ("LAB-2,Test supply,120,active,\n", "expected 4 fields, found 5"),
            ("\n", "expected 4 fields, found 0"),
            ('LAB-2,"Unclosed name,120,active\n', "malformed CSV"),
            ('LAB-2,"Test supply"extra,120,active\n', "malformed CSV"),
        )
        for row, message in cases:
            with self.subTest(row=row):
                with self.assertRaisesRegex(CatalogError, rf"Row 3: {message}"):
                    load_catalog(HEADER + VALID_ROW + row)

    def test_reports_physical_line_after_multiline_record(self):
        export = HEADER + 'LAB-1,"Test\nsupply",120,active\nLAB-2,,240,active\n'
        with self.assertRaisesRegex(CatalogError, r"Row 4: name is required"):
            load_catalog(export)

    def test_rejects_invalid_wattage(self):
        self.assertTrue(issubclass(CatalogError, ValueError))
        for power in ("", "high", "0", "-0.00", "-2.5", "NaN", "sNaN", "Infinity", "-Inf"):
            with self.subTest(power=power):
                with self.assertRaisesRegex(CatalogError, r"Row 2: power_watts"):
                    load_catalog(HEADER + f"LAB-1,Test supply,{power},active\n")
