"""Validate a local power supply catalog export."""

import csv
import re
from decimal import Decimal, InvalidOperation
from io import StringIO


_COLUMNS = ["sku", "name", "power_watts", "lifecycle"]
_SKU_PATTERN = re.compile(r"[A-Z0-9][A-Z0-9-]*")


class CatalogError(ValueError):
    """The catalog export failed validation."""


def load_catalog(csv_text: str) -> dict[str, dict[str, str | Decimal]]:
    """Return products keyed by normalized SKU after validating the export."""
    reader = csv.reader(StringIO(csv_text, newline=""), strict=True)
    catalog: dict[str, dict[str, str | Decimal]] = {}
    row_number = 1

    try:
        header = next(reader, None)
        if header is None:
            raise CatalogError("Catalog is empty. Supply a header and at least one product row.")
        if header != _COLUMNS:
            raise CatalogError("Row 1: expected header sku,name,power_watts,lifecycle.")

        while True:
            row_number = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if len(row) != len(_COLUMNS):
                raise CatalogError(f"Row {row_number}: expected 4 fields, found {len(row)}.")

            raw_sku, name, raw_power, lifecycle = (field.strip() for field in row)
            sku = raw_sku.upper()
            if not raw_sku.isascii() or not _SKU_PATTERN.fullmatch(sku):
                raise CatalogError(
                    f"Row {row_number}: sku must start with an ASCII letter or digit "
                    "and contain only ASCII letters, digits, and hyphens."
                )
            if sku in catalog:
                raise CatalogError(f"Row {row_number}: duplicate sku {sku!r}.")
            if not name:
                raise CatalogError(f"Row {row_number}: name is required.")

            try:
                power_watts = Decimal(raw_power)
            except InvalidOperation as exc:
                raise CatalogError(f"Row {row_number}: power_watts must be a decimal number.") from exc
            if not power_watts.is_finite() or power_watts <= 0:
                raise CatalogError(f"Row {row_number}: power_watts must be positive and finite.")

            lifecycle = lifecycle.lower()
            if lifecycle not in {"active", "discontinued"}:
                raise CatalogError(f"Row {row_number}: lifecycle must be active or discontinued.")

            catalog[sku] = {
                "name": name,
                "power_watts": power_watts,
                "lifecycle": lifecycle,
            }
    except csv.Error as exc:
        raise CatalogError(f"Row {row_number}: malformed CSV ({exc}).") from exc

    if not catalog:
        raise CatalogError("Catalog is empty. Add at least one product row after the header.")
    return catalog
