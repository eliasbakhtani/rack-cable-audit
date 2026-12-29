# rack-cable-audit

Offline rack cable cutsheet auditor for day-1 switch and compute host bring-up.

When wiring 100+ DAC and optical links between leaf switches and hosts, failures follow repeatable patterns: two adjacent ports crossed in a bundle, a 3m cable pulled where the cutsheet called for 2m, a transceiver EEPROM returning `NOTPRESENT` for its serial, a leaf switch sitting at `ONIE:/ #`, a busy or wrong-baud serial console, or a rack unit labeled 1U off from the cutsheet. Diffing spreadsheets against raw console dumps by hand misses minimal single-switch fixes and wastes hours chasing false "missing cable" errors on uncollected switches.

`rack-cable-audit` takes a planned cutsheet (`.csv` or restricted flat `.yaml`), a folder of per-unit console captures (transceiver EEPROM blocks + LLDP/IB neighbor tables), and an optional JSON BOM part-number alias catalog. It classifies console-layer faults before parsing ports, catches swaps via neighbor tables and shared DAC/AOC serials, enforces a strict verdict precedence state machine, suppresses unsafe move advice during collection blockers or rack-wide storms, and emits minimal same-switch physical swap plans only when confidence is high. Pure Python 3.11+ standard library, zero runtime dependencies.

## Quickstart

Run directly from a checkout against the bundled synthetic fixtures:

```bash
PYTHONPATH=src python -m rack_cable_audit demo
PYTHONPATH=src python -m rack_cable_audit audit \
  --cutsheet fixtures/scenarios/clean_swaps/cutsheet.csv \
  --captures fixtures/scenarios/clean_swaps/captures
```

Or install in editable mode and use the console script:

```bash
pip install -e .
rack-cable-audit demo
rack-cable-audit audit --cutsheet fixtures/demo_rack/cutsheet.yaml --captures fixtures/demo_rack/captures --format json
rack-cable-audit audit \
  --cutsheet fixtures/scenarios/unit_offset_and_bom/cutsheet.csv \
  --captures fixtures/scenarios/unit_offset_and_bom/captures \
  --bom fixtures/scenarios/unit_offset_and_bom/bom.json \
  --align-unit-offsets
```

### Sample `clean_swaps` output (minimal physical swap plan)

```text
Rack Cable Audit: FAILED (verdict=FAIL_HIGH_CONFIDENCE, confidence=high, links=6, units_expected=4, units_captured=4, blocked=0, fail=4, warn=0)
Headline: Complete rack capture with 4 failure(s) and 0 warning(s); discrepancies are actionable.

SEVERITY  CODE              CABLE_ID  ENDPOINT  DETAIL
--------  ----------------  --------  --------  ------------------------------------------------------------------------------------------------
FAIL      SWAPPED_ENDPOINT  C003      U02:P01   expected peer U41:P03, observed U41:P04 (neighbor=U41:P04; shared-serial SYN26020004 on U41:P04)
FAIL      SWAPPED_ENDPOINT  C004      U03:P01   expected peer U41:P04, observed U41:P03 (neighbor=U41:P03; shared-serial SYN26020003 on U41:P03)
FAIL      SWAPPED_ENDPOINT  C003      U41:P03   expected peer U02:P01, observed U03:P01 (neighbor=U03:P01; shared-serial SYN26020003 on U03:P01)
FAIL      SWAPPED_ENDPOINT  C004      U41:P04   expected peer U03:P01, observed U02:P01 (neighbor=U02:P01; shared-serial SYN26020004 on U02:P01)

Minimal Physical Swap Plan:
  1. Swap U41:P03 (SYN26020003) <-> U41:P04 (SYN26020004) | leave plugged in: U02:P01, U03:P01 (remaining route issues: 0)
```

### Sample `demo` output (blocked by ONIE switch)

```text
Rack Cable Audit: BLOCKED (verdict=INCOMPLETE_COLLECTION, confidence=low, links=10, units_expected=6, units_captured=6, blocked=1, fail=9, warn=1)
Headline: Incomplete collection (1 blocked unit(s)); resolve console/capture blockers before certifying rack.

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

## Verdict precedence

Verdicts are evaluated strictly in priority order so partial captures, corrupted serials, or rack-wide numbering mismatches never emit misleading move plans:

| Priority | Verdict | Status | Exit | Swap Plan | Condition |
| --- | --- | --- | --- | --- | --- |
| 1 | `COMPARISON_FAULT` | `BLOCKED` | `2` | Suppressed | Any valid transceiver serial appears on `> 2` endpoints. |
| 2 | `INCOMPLETE_SCOPE` | `BLOCKED` | `2` | Suppressed | `--limit-unit` excluded one or more cutsheet links. |
| 3 | `INCOMPLETE_COLLECTION` | `BLOCKED` | `2` | Suppressed | Any unit/port collection blocker (`ONIE`, `BUSY`, `BAUD_MISMATCH`, `UNREACHABLE`, missing capture, or truncated port). Beats rack-wide swap storms and appends a storm warning in the headline when both occur. |
| 4 | `LOW_CONFIDENCE_TOPOLOGY_MISMATCH` | `BLOCKED` | `2` | Suppressed | Complete capture with a rack-wide swap storm (`>= 12` swapped links, or `>= 6` evaluated links with `>= 50%` swapped). |
| 5 | `PN_UNVERIFIED` | `FAILED` | `1` | Suppressed | Zero `FAIL`/`BLOCKED` findings, but one or more PNs hit an ambiguous BOM bucket or incomplete alias list. |
| 6 | `FAIL_HIGH_CONFIDENCE` | `FAILED` | `1` | Allowed | Complete capture with localized `FAIL`s or extra/offset warnings; emits minimal swap plan preferring same-switch swaps over cross-rack re-pulls. |
| 7 | `PASS` | `CLEAN` | `0` | None | Zero findings across all expected units and links. |

## Console fault modes

Before parsing per-port EEPROM fields, `console.py` classifies session-level failures so broken consoles emit a single `BLOCKED` finding instead of false `MISSING_CABLE` port spam:

- `SWITCH_IN_ONIE_MODE`: ONIE installer prompt (`ONIE:/ #`), NOS install mode banner, or `/var/log/onie.log`.
- `CONSOLE_PORT_BUSY`: serial port already in use, line/console busy, session held by another operator, or resource busy.
- `CONSOLE_UNREACHABLE`: no route to host, connection timed out, connection refused, or network unreachable.
- `CONSOLE_BAUD_MISMATCH`: explicit baud mismatch banner (`9600`/`115200`, `baud mismatch`), or `>= 3` body lines with zero valid port headers and `>= 25%` replacement/framing control garbage (`\ufffd`, control chars).
- `INCOMPLETE_PORT_CAPTURE`: a `Port N:` / `Interface:` block opened and terminated by EOF or a truncation marker (`[TRUNCATED]`, `COMMAND TIMED OUT`, `connection closed by foreign host`) with zero parsed fields. Explicit `State: Not Present`/`Absent` and `Serial Number: N/A` remain completed observations.

## Supported formats and CLI flags

- **Cutsheets (`.csv`)**: Header `cable_id,end_a,end_b,expected_pn,expected_length_m,media,speed_gbps`. Lengths accept meters (`2.0m`, `2.0`) or feet (`6.5ft`). Duplicate endpoints fail fast with exit `2`.
- **Cutsheets (`.yaml` / `.yml`)**: Restricted flat list under `links:` using the same 7 scalar keys (stdlib only; nested mappings, flow syntax, and tabs are rejected).
- **Endpoint notation**: Normalizes rack-unit shorthand (`U41:P01`, `u41p1`, `U41-P1`, `U41.1`, `U41 Port 1` -> `U41:P01`) and host/interface notation (`leaf-01:Et1/1` -> `leaf-01:Ethernet1/1`, `gpu-01:mlx5_0/1` -> `gpu-01:mlx5_0/1`).
- **Console captures (`.txt` / `.log`)**: UTF-8 text (10 MiB cap per file). Unit identity is read from `# unit: <id>` / `Unit: <id>` or inferred from the filename prefix (`U41_leaf.txt` -> `U41`).
- **BOM alias catalog (`--bom <path>`)**: Optional JSON file (10 MiB cap, strict finite floats, bool-as-int rejected) with `"entries": [{"length_m", "media"?, "speed_gbps"?, "primary_pn", "aliases", "aliases_complete"}]`. Supports normalized exact matches and `>= 6`-character revision-suffix prefix matches.
- **Scoped runs (`--limit-unit <unit>`)**: Repeatable filter restricting checks to links touching the named unit(s); marks excluded links as `INCOMPLETE_SCOPE` so partial checks cannot return `PASS`.
- **1U offset alignment (`--align-unit-offsets`)**: By default, +/-1U rack-unit label offsets emit diagnostic `UNIT_LABEL_OFFSET_SUSPECT` warnings without mutating labels. Passing `--align-unit-offsets` remaps uniquely matched non-conflicting units before auditing and records applied remaps in the report.
- **Output formats**: `--format table` (default), `--format json` (strict JSON with `allow_nan=False`), and `--format csv`.

## Scenario fixtures

`fixtures/scenarios/` includes five self-contained synthetic scenarios exercising every verdict path:

- `clean_swaps/` — Complete capture with one crossed pair across two hosts (`FAIL_HIGH_CONFIDENCE`, 1-step same-switch swap plan on `U41`).
- `rackwide_storm_complete/` — 8 links with 6 systematically shifted on a complete capture (`LOW_CONFIDENCE_TOPOLOGY_MISMATCH`, swap plan suppressed).
- `partial_collection_baud_busy/` — Baud mismatch + busy console + truncated trailing `Port 8:` alongside a 6-link swap storm (`INCOMPLETE_COLLECTION` beats storm).
- `unit_offset_and_bom/` — 1U switch-label offset (`U40` vs `U41`) + BOM alias match + ambiguous 10m optical bucket (`UNIT_LABEL_OFFSET_SUSPECT` + `PN_UNVERIFIED`).
- `comparison_fault_triple_serial/` — Valid serial duplicated across 3 endpoints (`COMPARISON_FAULT`).

## Development

```bash
ruff check src tests
PYTHONPATH=src python -m unittest discover -s tests -v
```

## Known limitations

- **Offline parser only**: `rack-cable-audit` reads saved text captures; it does not open SSH/serial sessions or poll switches live.
- **Serial-driven swap solver**: The minimal physical swap plan relies on shared valid DAC/AOC serials across both ends of a cable. Purely optical links with distinct pluggable transceiver serials per end still report `SWAPPED_ENDPOINT` via LLDP/IB neighbor tables, but do not produce serial-derived swap steps.
- **No optical breakout or split-cable modeling**: Cutsheets model 1:1 point-to-point endpoints only (1x800G-to-2x400G breakout fanouts require separate sub-port rows and cannot be inferred automatically from a single EEPROM serial).
- **Greedy bounded swap search**: The swap planner evaluates pairwise endpoint swaps greedily up to `max_steps=6`, which finds minimum moves for disjoint transpositions and small cycles without exponential search.
- **Restricted YAML subset**: The stdlib YAML loader only accepts a flat `links:` list of scalar key-value pairs; anchors, multiline strings, and nested objects require converting to CSV or flat YAML first.
