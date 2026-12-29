"""Cutsheet loading, validation, and canonical endpoint normalization."""

from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass
from pathlib import Path

REQUIRED_FIELDS: tuple[str, ...] = (
    "cable_id",
    "end_a",
    "end_b",
    "expected_pn",
    "expected_length_m",
    "media",
    "speed_gbps",
)

_RACK_UNIT_ENDPOINT_RE = re.compile(
    r"^[Uu](\d+)\s*(?:[:\-./\s]+(?:[Pp](?:ort)?\s*)?|[Pp](?:ort)?\s*)(\d+)$"
)
_RACK_UNIT_ONLY_RE = re.compile(r"^[Uu](\d+)$")
_HOST_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_PORT_NUM_RE = re.compile(r"^(?:[Pp](?:ort)?\s*)?(\d+)$")
_ETHERNET_SHORT_RE = re.compile(r"^(?:[Ee]t|[Ee]th|[Ee]thernet)(\d+(?:/\d+)*)$")
_LENGTH_RE = re.compile(r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(m|ft)?$", re.I)
_SPEED_RE = re.compile(r"^(\d+)(?:\s*(?:g|gbps))?$", re.I)

FEET_TO_METERS = 0.3048
MAX_CUTSHEET_BYTES = 10 * 1024 * 1024


class CutsheetError(ValueError):
    """Raised when a cutsheet file is malformed or internally inconsistent."""


def normalize_unit(raw: str) -> str:
    """Normalize a rack-unit identifier (e.g. ``u41`` -> ``U41``) or hostname."""
    text = raw.strip()
    if not text:
        raise CutsheetError("Empty unit identifier")
    rack_match = _RACK_UNIT_ONLY_RE.match(text)
    if rack_match:
        unit_num = int(rack_match.group(1))
        if unit_num <= 0:
            raise CutsheetError(f"Invalid rack unit number in {raw!r}")
        return f"U{unit_num:02d}"
    if not _HOST_TOKEN_RE.match(text):
        raise CutsheetError(f"Invalid unit/host identifier: {raw!r}")
    return text.lower()


def normalize_port(raw: str) -> str:
    """Normalize a port/interface label (e.g. ``1`` -> ``P01``, ``Et1/1`` -> ``Ethernet1/1``)."""
    text = raw.strip()
    if not text:
        raise CutsheetError("Empty port identifier")
    port_num_match = _PORT_NUM_RE.match(text)
    if port_num_match:
        port_num = int(port_num_match.group(1))
        if port_num <= 0:
            raise CutsheetError(f"Invalid port number in {raw!r}")
        return f"P{port_num:02d}"
    eth_match = _ETHERNET_SHORT_RE.match(text)
    if eth_match:
        return f"Ethernet{eth_match.group(1)}"
    if any(ch.isspace() for ch in text):
        raise CutsheetError(f"Invalid port/interface identifier: {raw!r}")
    return text


def normalize_endpoint(raw: str) -> tuple[str, str]:
    """Normalize a rack-unit or host/interface endpoint into ``(unit, port)``.

    Examples:
        ``U41:P01``, ``u41p1``, ``U41-P1``, ``U41.1``, ``U41 Port 1`` -> ``("U41", "P01")``
        ``leaf-01:Et1/1`` -> ``("leaf-01", "Ethernet1/1")``
        ``gpu-01:mlx5_0/1`` -> ``("gpu-01", "mlx5_0/1")``
    """
    text = raw.strip()
    if not text:
        raise CutsheetError("Endpoint cannot be empty")

    rack_match = _RACK_UNIT_ENDPOINT_RE.match(text)
    if rack_match:
        unit_num = int(rack_match.group(1))
        port_num = int(rack_match.group(2))
        if unit_num <= 0 or port_num <= 0:
            raise CutsheetError(f"Rack unit and port must be positive: {raw!r}")
        return (f"U{unit_num:02d}", f"P{port_num:02d}")

    if ":" not in text:
        raise CutsheetError(f"Unrecognized endpoint format: {raw!r}")

    raw_unit, raw_port = text.split(":", 1)
    unit = normalize_unit(raw_unit)
    port = normalize_port(raw_port)
    return (unit, port)


def parse_length_m(raw: str | int | float) -> float:
    """Parse a positive finite cable length in meters (accepts ``m``, bare number, or ``ft``)."""
    if isinstance(raw, bool):
        raise CutsheetError(f"Invalid cable length: {raw!r}")
    if isinstance(raw, (int, float)):
        value = float(raw)
        if not math.isfinite(value) or value <= 0:
            raise CutsheetError(f"Cable length must be positive and finite: {raw!r}")
        return round(value, 4)

    text = str(raw).strip()
    match = _LENGTH_RE.match(text)
    if not match:
        raise CutsheetError(f"Invalid cable length: {raw!r}")
    value = float(match.group(1))
    unit = (match.group(2) or "m").lower()
    if not math.isfinite(value) or value <= 0:
        raise CutsheetError(f"Cable length must be positive and finite: {raw!r}")
    if unit == "ft":
        value *= FEET_TO_METERS
    return round(value, 4)


def parse_speed_gbps(raw: str | int) -> int:
    """Parse a positive integer link speed in Gbps."""
    if isinstance(raw, bool):
        raise CutsheetError(f"Invalid link speed: {raw!r}")
    text = str(raw).strip()
    match = _SPEED_RE.match(text)
    if not match:
        raise CutsheetError(f"Invalid link speed: {raw!r}")
    speed = int(match.group(1))
    if speed <= 0:
        raise CutsheetError(f"Link speed must be positive: {raw!r}")
    return speed


@dataclass(frozen=True)
class CableLink:
    """One planned point-to-point cable link from the rack cutsheet."""

    cable_id: str
    end_a: tuple[str, str]
    end_b: tuple[str, str]
    expected_pn: str
    expected_length_m: float
    media: str
    speed_gbps: int


@dataclass(frozen=True)
class Cutsheet:
    """Validated collection of planned rack cable links."""

    links: tuple[CableLink, ...]

    def expected_units(self) -> tuple[str, ...]:
        units: set[str] = set()
        for link in self.links:
            units.add(link.end_a[0])
            units.add(link.end_b[0])
        return tuple(sorted(units))

    def endpoint_index(self) -> dict[tuple[str, str], tuple[CableLink, tuple[str, str]]]:
        """Map each canonical endpoint to ``(link, expected_peer)``."""
        index: dict[tuple[str, str], tuple[CableLink, tuple[str, str]]] = {}
        for link in self.links:
            index[link.end_a] = (link, link.end_b)
            index[link.end_b] = (link, link.end_a)
        return index


def _read_text_safe(path: Path) -> str:
    if not path.is_file():
        raise CutsheetError(f"Cutsheet file not found: {path}")
    size = path.stat().st_size
    if size > MAX_CUTSHEET_BYTES:
        raise CutsheetError(
            f"Cutsheet file exceeds {MAX_CUTSHEET_BYTES} byte safety limit: {path}"
        )
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise CutsheetError(f"Cutsheet file is not valid UTF-8: {path}") from exc


def _build_cutsheet(rows: list[dict[str, str]], source: Path) -> Cutsheet:
    if not rows:
        raise CutsheetError(f"Cutsheet contains no links: {source}")

    links: list[CableLink] = []
    seen_ids: set[str] = set()
    seen_endpoints: dict[tuple[str, str], str] = {}

    for row_idx, row in enumerate(rows, start=1):
        missing = [field for field in REQUIRED_FIELDS if field not in row]
        if missing:
            raise CutsheetError(
                f"Link #{row_idx} in {source.name} is missing fields: {', '.join(missing)}"
            )

        cable_id = str(row["cable_id"]).strip()
        if not cable_id:
            raise CutsheetError(f"Link #{row_idx} in {source.name} has empty cable_id")
        if cable_id in seen_ids:
            raise CutsheetError(f"Duplicate cable_id {cable_id!r} in {source.name}")
        seen_ids.add(cable_id)

        expected_pn = str(row["expected_pn"]).strip()
        if not expected_pn:
            raise CutsheetError(f"Link {cable_id!r} has empty expected_pn")

        media = str(row["media"]).strip()
        if not media:
            raise CutsheetError(f"Link {cable_id!r} has empty media")

        end_a = normalize_endpoint(str(row["end_a"]))
        end_b = normalize_endpoint(str(row["end_b"]))
        if end_a == end_b:
            raise CutsheetError(
                f"Link {cable_id!r} connects endpoint {end_a[0]}:{end_a[1]} to itself"
            )

        for ep in (end_a, end_b):
            if ep in seen_endpoints:
                prior = seen_endpoints[ep]
                raise CutsheetError(
                    f"Duplicate endpoint {ep[0]}:{ep[1]} assigned to both {prior!r} and "
                    f"{cable_id!r}"
                )
            seen_endpoints[ep] = cable_id

        expected_length_m = parse_length_m(row["expected_length_m"])
        speed_gbps = parse_speed_gbps(row["speed_gbps"])

        links.append(
            CableLink(
                cable_id=cable_id,
                end_a=end_a,
                end_b=end_b,
                expected_pn=expected_pn,
                expected_length_m=expected_length_m,
                media=media,
                speed_gbps=speed_gbps,
            )
        )

    return Cutsheet(links=tuple(links))


def _load_csv(path: Path) -> Cutsheet:
    text = _read_text_safe(path)
    reader = csv.DictReader(text.splitlines())
    if reader.fieldnames is None:
        raise CutsheetError(f"Empty CSV cutsheet: {path}")

    normalized_headers = [h.strip() for h in reader.fieldnames]
    missing_cols = [col for col in REQUIRED_FIELDS if col not in normalized_headers]
    if missing_cols:
        raise CutsheetError(
            f"CSV cutsheet {path.name} missing required columns: {', '.join(missing_cols)}"
        )

    rows: list[dict[str, str]] = []
    for line_no, raw_row in enumerate(reader, start=2):
        if None in raw_row:
            raise CutsheetError(f"CSV row {line_no} in {path.name} has extra trailing columns")
        cleaned = {
            k.strip(): (v.strip() if v is not None else "")
            for k, v in raw_row.items()
            if k is not None
        }
        if not any(cleaned.values()):
            continue
        rows.append(cleaned)

    return _build_cutsheet(rows, path)


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double and (idx == 0 or line[idx - 1] == " "):
            return line[:idx]
    return line


def _unquote_yaml_scalar(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _parse_yaml_kv(text: str, line_no: int, source: Path) -> tuple[str, str]:
    if ":" not in text:
        raise CutsheetError(f"Malformed YAML line {line_no} in {source.name}: {text!r}")
    key, raw_val = text.split(":", 1)
    key = key.strip()
    if not key or any(ch.isspace() for ch in key):
        raise CutsheetError(f"Invalid YAML key at line {line_no} in {source.name}: {key!r}")
    val = _unquote_yaml_scalar(raw_val)
    if val.startswith(("{", "[", "&", "*")):
        raise CutsheetError(
            f"Unsupported YAML syntax at line {line_no} in {source.name}; "
            "only flat key: value scalars are supported"
        )
    return key, val


def _load_yaml(path: Path) -> Cutsheet:
    """Parse a restricted flat YAML list under top-level ``links:`` without third-party libs."""
    text = _read_text_safe(path)
    rows: list[dict[str, str]] = []
    in_links = False
    current: dict[str, str] | None = None
    item_indent: int | None = None

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        if "\t" in raw_line:
            raise CutsheetError(f"Tabs are not allowed in YAML at line {line_no} in {path.name}")
        cleaned = _strip_yaml_comment(raw_line).rstrip()
        if not cleaned.strip():
            continue

        indent = len(cleaned) - len(cleaned.lstrip(" "))
        stripped = cleaned.lstrip(" ")

        if indent == 0:
            if stripped == "links:":
                if in_links:
                    raise CutsheetError(
                        f"Duplicate 'links:' block at line {line_no} in {path.name}"
                    )
                in_links = True
                continue
            raise CutsheetError(
                f"Unsupported top-level key at line {line_no} in {path.name}: {stripped!r} "
                "(expected 'links:')"
            )

        if not in_links:
            raise CutsheetError(f"Unexpected indented content before 'links:' at line {line_no}")

        if stripped.startswith("- ") or stripped == "-":
            if item_indent is None:
                item_indent = indent
            elif indent != item_indent:
                raise CutsheetError(
                    f"Inconsistent list indentation at line {line_no} in {path.name}"
                )
            if current is not None:
                rows.append(current)
            current = {}
            rest = stripped[1:].strip()
            if rest:
                key, val = _parse_yaml_kv(rest, line_no, path)
                current[key] = val
            continue

        if current is None or item_indent is None or indent <= item_indent:
            raise CutsheetError(
                f"Unexpected field indentation at line {line_no} in {path.name}: {stripped!r}"
            )
        key, val = _parse_yaml_kv(stripped, line_no, path)
        if key in current:
            raise CutsheetError(f"Duplicate key {key!r} in link entry at line {line_no}")
        current[key] = val

    if current is not None:
        rows.append(current)

    return _build_cutsheet(rows, path)


def load_cutsheet(path: Path | str) -> Cutsheet:
    """Load and validate a `.csv`, `.yaml`, or `.yml` rack cutsheet."""
    cutsheet_path = Path(path)
    suffix = cutsheet_path.suffix.lower()
    if suffix == ".csv":
        return _load_csv(cutsheet_path)
    if suffix in (".yaml", ".yml"):
        return _load_yaml(cutsheet_path)
    raise CutsheetError(
        f"Unsupported cutsheet extension {suffix!r}; expected .csv, .yaml, or .yml"
    )
