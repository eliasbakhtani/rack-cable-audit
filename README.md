# rack-cable-audit

Offline rack cable cutsheet auditor for day-1 switch and GPU host bring-up.

When you wire 100+ DAC and optical links between leaf switches and GPU nodes, the failures are rarely subtle: two adjacent ports crossed in a bundle, a 3m cable pulled where the cutsheet called for 2m, a transceiver EEPROM returning `NOTPRESENT` for its serial, or a leaf switch still sitting at `ONIE:/ #` because nobody imaged it yet. Diffing spreadsheets against raw console dumps by hand misses swapped pairs and burns hours chasing 32 false "missing cable" errors on an unprovisioned switch.

`rack-cable-audit` takes a planned cutsheet (`.csv` or restricted flat `.yaml`) and a folder of per-unit console captures (transceiver EEPROM blocks + LLDP/IB neighbor tables), normalizes endpoint notation, detects ONIE installer mode before parsing ports, catches swaps via both neighbor tables and shared DAC/AOC serials (while refusing to match bogus placeholder serials), and prints a deterministic discrepancy table. Pure Python 3.11+ standard library, zero runtime dependencies.

## Quickstart

Run directly from a checkout against the bundled synthetic rack fixtures:

```bash
PYTHONPATH=src python -m rack_cable_audit demo
```

Or install in editable mode and use the console script:

```bash
pip install -e .
rack-cable-audit demo
rack-cable-audit audit --cutsheet fixtures/demo_rack/cutsheet.csv --captures fixtures/demo_rack/captures
rack-cable-audit audit --cutsheet fixtures/demo_rack/cutsheet.yaml --captures fixtures/demo_rack/captures --format json
```

### Sample `demo` output

```text
Rack Cable Audit: BLOCKED (links=10, units_expected=6, units_captured=6, blocked=1, fail=9, warn=1)

SEVERITY  CODE                    CABLE_ID  ENDPOINT  DETAIL
--------  ----------------------  --------  --------  ------------------------------------------------------------------------------------------------
BLOCKED   SWITCH_IN_ONIE_MODE     -         U42       unit is in ONIE installer mode (ONIE:/ #); skipping per-port checks until NOS is installed
FAIL      BAD_EEPROM_SERIAL       C006      U41:P06   transceiver reported bogus EEPROM serial 'NOTPRESENT'
FAIL      MISSING_CABLE           C007      U04:P01   port unpopulated; expected OPT-800G-DR8-10M (10m) to U41:P07
FAIL      MISSING_CABLE           C007      U41:P07   port unpopulated; expected OPT-800G-DR8-10M (10m) to U04:P01
FAIL      SWAPPED_ENDPOINT        C003      U02:P01   expected peer U41:P03, observed U41:P04 (neighbor=U41:P04; shared-serial SYN26010004 on U41:P04)
FAIL      SWAPPED_ENDPOINT        C004      U02:P02   expected peer U41:P04, observed U41:P03 (neighbor=U41:P03; shared-serial SYN26010003 on U41:P03)
FAIL      SWAPPED_ENDPOINT        C003      U41:P03   expected peer U02:P01, observed U02:P02 (neighbor=U02:P02; shared-serial SYN26010003 on U02:P02)
FAIL      SWAPPED_ENDPOINT        C004      U41:P04   expected peer U02:P02, observed U02:P01 (neighbor=U02:P01; shared-serial SYN26010004 on U02:P01)
FAIL      WRONG_PART_OR_LENGTH    C005      U03:P01   length expected 2m, observed 3m
FAIL      WRONG_PART_OR_LENGTH    C005      U41:P05   length expected 2m, observed 3m
WARN      UNEXPECTED_EXTRA_CABLE  -         U41:P32   populated port absent from cutsheet (PN=CAB-400G-DAC-2M, SN=SYN26010012, length=2m)
```

## Exit codes

- `0` — Clean audit; zero findings across all expected units and links.
- `1` — Discrepancies found (`FAIL` or `WARN`), with no unit-level blockers.
- `2` — Audit blocked (`SWITCH_IN_ONIE_MODE` or `MISSING_UNIT_CAPTURE`) or invalid input (malformed cutsheet, duplicate endpoint assignment, unreadable capture).

## Supported formats

- **Cutsheets (`.csv`)**: Header `cable_id,end_a,end_b,expected_pn,expected_length_m,media,speed_gbps`. Lengths accept meters (`2.0m`, `2.0`) or feet (`6.5ft`). Duplicate endpoints inside a cutsheet fail fast with exit `2`.
- **Cutsheets (`.yaml` / `.yml`)**: Restricted flat list under `links:` using the same 7 scalar keys (parsed with stdlib only; nested mappings, flow syntax, and tabs are rejected).
- **Endpoint notation**: Normalizes rack-unit shorthand (`U41:P01`, `u41p1`, `U41-P1`, `U41.1`, `U41 Port 1` -> `U41:P01`) and host/interface notation (`leaf-01:Et1/1` -> `leaf-01:Ethernet1/1`, `gpu-01:mlx5_0/1` -> `gpu-01:mlx5_0/1`).
- **Console captures (`.txt` / `.log`)**: Plain UTF-8 text (10 MiB cap per file). Unit identity is read from `# unit: <id>` / `Unit: <id>` or inferred from the filename prefix (`U41_leaf.txt` -> `U41`). Parses `Port N:` / `Interface: <name>` EEPROM blocks and `# section: lldp` (or `LocalPort RemoteDevice RemotePort`) neighbor tables.
- **Output formats**: `--format table` (default), `--format json` (strict JSON with `allow_nan=False`), and `--format csv`.

## Finding codes

| Severity | Code | Meaning |
| --- | --- | --- |
| `BLOCKED` | `SWITCH_IN_ONIE_MODE` | Capture shows ONIE installer prompt/logs; per-port checks are suppressed for this unit. |
| `BLOCKED` | `MISSING_UNIT_CAPTURE` | Unit referenced in the cutsheet has no capture file; uncaptured units are never assumed clean. |
| `FAIL` | `MISSING_CABLE` | Expected endpoint is absent or marked not present on a captured non-ONIE unit. |
| `FAIL` | `SWAPPED_ENDPOINT` | Observed LLDP/IB neighbor or shared valid DAC/AOC serial connects to a different peer than planned. |
| `FAIL` | `BAD_EEPROM_SERIAL` | Present transceiver reports a missing or placeholder serial (`NOTPRESENT`, `N/A`, `UNKNOWN`, etc.). |
| `FAIL` | `WRONG_PART_OR_LENGTH` | Observed part number mismatches or cable length differs by more than `0.05m`. |
| `WARN` | `UNEXPECTED_EXTRA_CABLE` | Populated live port is not listed in the cutsheet. |

## Development

```bash
ruff check src tests
PYTHONPATH=src python -m unittest discover -s tests -v
```

## Known limitations

- **Offline parser only**: `rack-cable-audit` reads saved text captures; it does not open SSH/serial sessions or poll switches live.
- **No optical breakout or split-cable modeling**: Cutsheets model 1:1 point-to-point endpoints only (1x800G-to-2x400G breakout fanouts require separate sub-port rows and cannot be inferred automatically from a single EEPROM serial).
- **Restricted YAML subset**: The stdlib YAML loader only accepts a flat `links:` list of scalar key-value pairs; anchors, multiline strings, and nested objects require converting to CSV or flat YAML first.
