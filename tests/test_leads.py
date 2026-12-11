import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from platform_app.leads import QuoteError, submit_quote


class QuoteTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db_path = Path(directory.name) / "quotes.sqlite3"
        self.payload = {
            "request_id": "Quote-1",
            "company": "Synthetic Power Works",
            "country": "DE",
            "sku": "LAB-24",
            "consent": True,
        }

    def submit(self, **changes):
        return submit_quote(self.db_path, **(self.payload | changes))

    def stored_quotes(self):
        with closing(sqlite3.connect(self.db_path)) as connection:
            connection.row_factory = sqlite3.Row
            return [
                dict(row)
                for row in connection.execute(
                    """SELECT request_id, company, country, sku, route
                       FROM quote_requests ORDER BY request_id"""
                )
            ]

    def test_routes_and_persistence(self):
        expected = []
        for index, (country, route) in enumerate(
            (("de", "eu-sales"), ("iN", "apac-sales"), ("zz", "global-sales")),
            start=1,
        ):
            with self.subTest(country=country):
                request_id = f"Quote-{index}"
                company = f"Synthetic Power Works {index}"
                record = self.submit(
                    request_id=f" {request_id} ",
                    company=f"\t{company} ",
                    country=f" {country}\n",
                    sku=" lab-24 ",
                )
                expected.append({
                    "request_id": request_id,
                    "company": company,
                    "country": country.upper(),
                    "sku": "LAB-24",
                    "route": route,
                })
                self.assertEqual(record, expected[-1])
                self.assertEqual(self.stored_quotes(), expected)

    def test_normalized_replay_stores_one_row(self):
        original = self.submit()
        replay = self.submit(
            request_id=" Quote-1 ", company=" Synthetic Power Works ",
            country=" de ", sku=" lab-24 ",
        )
        self.assertEqual(replay, original)
        self.assertEqual(self.stored_quotes(), [original])

    def test_request_ids_are_case_sensitive(self):
        upper = self.submit()
        lower = self.submit(request_id="quote-1")
        self.assertEqual(lower, upper | {"request_id": "quote-1"})
        self.assertEqual(self.stored_quotes(), [upper, lower])

    def test_conflicting_replays_preserve_original(self):
        original = self.submit()
        for changes in (
            {"company": "Synthetic Voltage Works"},
            {"country": "IN"},
            {"sku": "LAB-48"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(QuoteError):
                    self.submit(**changes)
                self.assertEqual(self.stored_quotes(), [original])

    def test_requires_explicit_consent(self):
        original = self.submit()
        payload = self.payload | {"request_id": "Quote-2"}
        del payload["consent"]
        with self.assertRaises(QuoteError):
            submit_quote(self.db_path, **payload)
        for consent in (None, False, 1, "true"):
            with self.subTest(consent=consent):
                with self.assertRaises(QuoteError):
                    submit_quote(self.db_path, **payload, consent=consent)
        with self.assertRaises(QuoteError):
            self.submit(consent=False)
        self.assertEqual(self.stored_quotes(), [original])

    def test_rejects_invalid_fields(self):
        self.assertTrue(issubclass(QuoteError, ValueError))
        original = self.submit()
        cases = {
            "request_id": ("", "  ", "Quote_2", "Q 2", "Quoté-2", 2),
            "company": ("", " \t ", None),
            "country": ("", "D", "DEU", "D1", "DÉ", "ß", None),
            "sku": ("", "LAB_2", "LAB 2", "ß-24", 24),
        }
        for field, values in cases.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    changes = {"request_id": "Quote-2", field: value}
                    with self.assertRaises(QuoteError):
                        self.submit(**changes)
                    self.assertEqual(self.stored_quotes(), [original])
