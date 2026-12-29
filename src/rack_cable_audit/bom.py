"""Length-bucket to BOM part-number alias catalog and resolver."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rack_cable_audit.cutsheet import CableLink, CutsheetError, parse_length_m, parse_speed_gbps

MAX_BOM_BYTES = 10 * 1024 * 1024
BOM_LENGTH_TOLERANCE_M = 0.05
_FLOAT_EPSILON = 1e-9
MIN_PREFIX_MATCH_LEN = 6

_NON_ALNUM_RE = re.compile(r"[^A-Z0-9]+")


class BomError(ValueError):
    """Raised when a BOM alias JSON catalog is malformed or invalid."""


@dataclass(frozen=True)
class BomCandidate:
    """Single BOM length-bucket entry mapping to a primary part number and aliases."""

    length_m: float
    primary_pn: str
    aliases: tuple[str, ...] = ()
    aliases_complete: bool = True
    media: str | None = None
    speed_gbps: int | None = None


@dataclass(frozen=True)
class BomCatalog:
    """Validated collection of BOM length-bucket candidates."""

    entries: tuple[BomCandidate, ...]


@dataclass(frozen=True)
class BomResolution:
    """Result of resolving a cutsheet link against a :class:`BomCatalog`."""

    status: str
    candidate: BomCandidate | None = None
    candidates: tuple[BomCandidate, ...] = ()
    reason: str = ""


def normalize_pn(raw: str) -> str:
    """Normalize a part number to uppercase alphanumeric characters for comparison."""
    return _NON_ALNUM_RE.sub("", raw.strip().upper())


def _is_safe_revision_prefix(longer: str, shorter: str) -> bool:
    if len(shorter) < MIN_PREFIX_MATCH_LEN or not longer.startswith(shorter):
        return False
    if len(longer) == len(shorter):
        return True
    # Avoid matching distinct numeric lengths/codes (e.g. OPT800G10 vs OPT800G100).
    return not (shorter[-1].isdigit() and longer[len(shorter)].isdigit())


def pn_matches_candidate(observed_pn: str, candidate: BomCandidate) -> bool:
    """Return True if ``observed_pn`` matches ``candidate`` primary PN or any alias.

    Supports exact normalized matches and safe ``>= 6``-character revision-suffix
    prefix matches.
    """
    obs = normalize_pn(observed_pn)
    if not obs:
        return False

    for known_raw in (candidate.primary_pn, *candidate.aliases):
        known = normalize_pn(known_raw)
        if not known:
            continue
        if obs == known:
            return True
        if _is_safe_revision_prefix(obs, known) or _is_safe_revision_prefix(known, obs):
            return True
    return False


def resolve_expected_pn(link: CableLink, bom: BomCatalog) -> BomResolution:
    """Resolve a :class:`CableLink` to matching BOM candidate(s) by length/media/speed."""
    link_media = link.media.strip().upper()
    matches: list[BomCandidate] = []
    for entry in bom.entries:
        if abs(entry.length_m - link.expected_length_m) > BOM_LENGTH_TOLERANCE_M + _FLOAT_EPSILON:
            continue
        if entry.media is not None and entry.media != link_media:
            continue
        if entry.speed_gbps is not None and entry.speed_gbps != link.speed_gbps:
            continue
        matches.append(entry)

    if not matches:
        return BomResolution(
            status="UNRESOLVED",
            candidate=None,
            candidates=(),
            reason=(
                f"no BOM entry matched length={link.expected_length_m:g}m, "
                f"media={link.media}, speed={link.speed_gbps}G"
            ),
        )
    if len(matches) == 1:
        return BomResolution(
            status="MATCHED",
            candidate=matches[0],
            candidates=(matches[0],),
            reason=f"matched BOM primary PN {matches[0].primary_pn}",
        )
    pns = ", ".join(c.primary_pn for c in matches)
    return BomResolution(
        status="AMBIGUOUS",
        candidate=None,
        candidates=tuple(matches),
        reason=f"ambiguous BOM bucket ({len(matches)} candidates: {pns})",
    )


def _reject_nonfinite_constant(token: str) -> Any:
    raise BomError(f"Non-finite JSON constant not allowed in BOM catalog: {token!r}")


def _parse_bom_length(raw: Any, idx: int) -> float:
    if isinstance(raw, bool):
        raise BomError(f"BOM entry #{idx} field 'length_m' cannot be a boolean")
    if isinstance(raw, (int, float)):
        val = float(raw)
        if not math.isfinite(val) or val <= 0:
            raise BomError(f"BOM entry #{idx} field 'length_m' must be positive and finite")
        return round(val, 4)
    if isinstance(raw, str):
        try:
            return parse_length_m(raw)
        except CutsheetError as exc:
            raise BomError(f"BOM entry #{idx} invalid 'length_m': {exc}") from exc
    raise BomError(f"BOM entry #{idx} field 'length_m' must be a positive number or length string")


def _parse_bom_speed(raw: Any, idx: int) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise BomError(f"BOM entry #{idx} field 'speed_gbps' cannot be a boolean")
    if isinstance(raw, int):
        if raw <= 0:
            raise BomError(f"BOM entry #{idx} field 'speed_gbps' must be positive")
        return raw
    if isinstance(raw, str):
        try:
            return parse_speed_gbps(raw)
        except CutsheetError as exc:
            raise BomError(f"BOM entry #{idx} invalid 'speed_gbps': {exc}") from exc
    raise BomError(f"BOM entry #{idx} field 'speed_gbps' must be a positive integer")


def _parse_entry(raw: Any, idx: int) -> BomCandidate:
    if not isinstance(raw, dict):
        raise BomError(f"BOM entry #{idx} must be a JSON object")

    if "length_m" not in raw:
        raise BomError(f"BOM entry #{idx} missing required field 'length_m'")
    length_m = _parse_bom_length(raw["length_m"], idx)

    if "primary_pn" not in raw or not isinstance(raw["primary_pn"], str):
        raise BomError(f"BOM entry #{idx} missing required string field 'primary_pn'")
    primary_pn = raw["primary_pn"].strip()
    if not primary_pn:
        raise BomError(f"BOM entry #{idx} field 'primary_pn' cannot be empty")

    raw_media = raw.get("media")
    media: str | None = None
    if raw_media is not None:
        if not isinstance(raw_media, str) or not raw_media.strip():
            raise BomError(f"BOM entry #{idx} field 'media' must be a non-empty string")
        media = raw_media.strip().upper()

    speed_gbps = _parse_bom_speed(raw.get("speed_gbps"), idx)

    raw_aliases = raw.get("aliases", [])
    if not isinstance(raw_aliases, list):
        raise BomError(f"BOM entry #{idx} field 'aliases' must be a list of strings")
    aliases: list[str] = []
    for alias_idx, alias in enumerate(raw_aliases, start=1):
        if not isinstance(alias, str) or not alias.strip():
            raise BomError(
                f"BOM entry #{idx} alias #{alias_idx} must be a non-empty string"
            )
        aliases.append(alias.strip())

    raw_complete = raw.get("aliases_complete", True)
    if not isinstance(raw_complete, bool):
        raise BomError(f"BOM entry #{idx} field 'aliases_complete' must be a boolean")

    return BomCandidate(
        length_m=length_m,
        primary_pn=primary_pn,
        aliases=tuple(aliases),
        aliases_complete=raw_complete,
        media=media,
        speed_gbps=speed_gbps,
    )


def parse_bom_json(text: str) -> BomCatalog:
    """Parse and validate a JSON BOM alias catalog from string text."""
    try:
        data = json.loads(text, parse_constant=_reject_nonfinite_constant)
    except BomError:
        raise
    except json.JSONDecodeError as exc:
        raise BomError(f"Invalid BOM JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise BomError("BOM catalog root must be a JSON object")
    if "entries" not in data or not isinstance(data["entries"], list):
        raise BomError("BOM catalog must contain an 'entries' list")

    entries = tuple(_parse_entry(item, idx) for idx, item in enumerate(data["entries"], start=1))
    return BomCatalog(entries=entries)


def load_bom(path: Path | str) -> BomCatalog:
    """Load and validate a JSON BOM alias catalog file with size and UTF-8 guards."""
    bom_path = Path(path)
    if not bom_path.is_file():
        raise BomError(f"BOM file not found: {bom_path}")
    size = bom_path.stat().st_size
    if size > MAX_BOM_BYTES:
        raise BomError(f"BOM file exceeds {MAX_BOM_BYTES} byte safety limit: {bom_path}")
    try:
        raw_bytes = bom_path.read_bytes()
    except OSError as exc:
        raise BomError(f"Failed to read BOM file {bom_path}: {exc}") from exc
    if len(raw_bytes) > MAX_BOM_BYTES:
        raise BomError(f"BOM file exceeds {MAX_BOM_BYTES} byte safety limit: {bom_path}")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BomError(f"BOM file is not valid UTF-8: {bom_path}") from exc
    return parse_bom_json(text)
