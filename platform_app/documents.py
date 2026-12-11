"""Resolve stable datasheet URLs against a local manifest."""

import re
from collections.abc import Iterable
from urllib.parse import unquote


_SKU = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
_LOCALE = re.compile(r"[A-Za-z]{2,8}(?:[-_][A-Za-z0-9]{1,8})*")
_BAD_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")


def _normalize(value: object, pattern: re.Pattern[str], label: str) -> str:
    if isinstance(value, str):
        value = value.strip()
        if pattern.fullmatch(value):
            return value
    raise ValueError(f"Invalid {label}")


def _local_asset(path: object) -> str:
    if (
        not isinstance(path, str)
        or not path.startswith("/assets/")
        or any(char.isspace() or char in "?#" for char in path)
        or _BAD_ESCAPE.search(path)
    ):
        raise ValueError("Invalid datasheet asset path")

    for segment in path.removeprefix("/assets/").split("/"):
        decoded = unquote(segment, errors="strict")
        if (
            decoded in {"", ".", ".."}
            or any(char in "/\\%" or ord(char) < 32 or ord(char) == 127 for char in decoded)
        ):
            raise ValueError("Invalid datasheet asset path")
    return path


def resolve_datasheet(
    sku: str, locale: str, records: Iterable[dict[str, object]]
) -> dict[str, str | int] | None:
    """Return the latest published datasheet in the requested locale or English."""
    sku = _normalize(sku, _SKU, "SKU").upper()
    locale = _normalize(locale, _LOCALE, "locale").lower().replace("_", "-")
    candidates: dict[str, list[dict[str, object]]] = {"en": [], locale: []}

    for record in records:
        if record["state"] != "published":
            continue
        if _normalize(record["sku"], _SKU, "manifest SKU").upper() != sku:
            continue
        record_locale = _normalize(record["locale"], _LOCALE, "manifest locale")
        record_locale = record_locale.lower().replace("_", "-")
        if record_locale in candidates:
            candidates[record_locale].append(record)

    chosen_locale = locale if candidates[locale] else "en"
    revisions = candidates[chosen_locale]
    if not revisions:
        return None

    highest = 0
    latest = []
    for record in revisions:
        version = record["version"]
        if type(version) is not int or version < 1:
            raise ValueError("Invalid datasheet version")
        if version > highest:
            highest = version
            latest = [record]
        elif version == highest:
            latest.append(record)

    if len(latest) > 1:
        raise ValueError("Ambiguous highest published datasheet revision")
    return {
        "stable_path": f"/documents/{sku}/datasheet",
        "asset_path": _local_asset(latest[0]["asset_path"]),
        "locale": chosen_locale,
        "version": highest,
    }
