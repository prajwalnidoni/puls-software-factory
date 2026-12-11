"""Route consented quote requests into a local SQLite queue."""

import re
import sqlite3
from contextlib import closing
from os import PathLike


_TOKEN = re.compile(r"[A-Za-z0-9-]+")
_COUNTRY = re.compile(r"[A-Za-z]{2}")
_ROUTES = {"DE": "eu-sales", "IN": "apac-sales"}


class QuoteError(ValueError):
    """A quote request is invalid or conflicts with a stored request."""


def _required_text(value: object, field: str) -> str:
    if isinstance(value, str):
        value = value.strip()
        if value:
            return value
    raise QuoteError(f"{field} must be non-empty text")


def submit_quote(
    db_path: str | PathLike[str],
    *,
    request_id: str,
    company: str,
    country: str,
    sku: str,
    consent: bool | None = None,
) -> dict[str, str]:
    """Store a normalized quote or return the existing quote on replay."""
    if consent is not True:
        raise QuoteError("Explicit consent is required")

    request_id = _required_text(request_id, "request_id")
    company = _required_text(company, "company")
    country = _required_text(country, "country")
    sku = _required_text(sku, "sku")
    if not _TOKEN.fullmatch(request_id):
        raise QuoteError("request_id must contain only ASCII letters, digits, and hyphens")
    if not _COUNTRY.fullmatch(country):
        raise QuoteError("country must contain exactly two ASCII letters")
    if not _TOKEN.fullmatch(sku):
        raise QuoteError("sku must contain only ASCII letters, digits, and hyphens")

    country = country.upper()
    payload = {
        "request_id": request_id,
        "company": company,
        "country": country,
        "sku": sku.upper(),
    }
    record = {**payload, "route": _ROUTES.get(country, "global-sales")}

    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """CREATE TABLE IF NOT EXISTS quote_requests (
                request_id TEXT COLLATE BINARY NOT NULL PRIMARY KEY,
                company TEXT NOT NULL,
                country TEXT NOT NULL,
                sku TEXT NOT NULL,
                route TEXT NOT NULL
            )"""
        )
        existing = connection.execute(
            """SELECT request_id, company, country, sku, route
               FROM quote_requests WHERE request_id = ?""",
            (request_id,),
        ).fetchone()
        if existing is not None:
            if any(existing[field] != value for field, value in payload.items()):
                raise QuoteError("request_id already exists with different quote details")
            return dict(existing)

        connection.execute(
            """INSERT INTO quote_requests (request_id, company, country, sku, route)
               VALUES (:request_id, :company, :country, :sku, :route)""",
            record,
        )
        return record
