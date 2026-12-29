"""Unit tests for the CLI entry point and table/json/csv formatters."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path

from rack_cable_audit.cli import main

SCENARIOS_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "scenarios"


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
        code = main(argv)
    return code, stdout_buf.getvalue(), stderr_buf.getvalue()


class TestCLI(unittest.TestCase):
    def test_cli_demo_table_output_and_exit_2(self) -> None:
        code, out, err = _run_cli(["demo", "--format", "table"])
        self.assertEqual(code, 2)
        self.assertEqual(err, "")
        self.assertIn("Rack Cable Audit: BLOCKED", out)
        self.assertIn("verdict=INCOMPLETE_COLLECTION", out)
        self.assertNotIn("Minimal Physical Swap Plan:", out)
        for expected_code in (
            "SWITCH_IN_ONIE_MODE",
            "BAD_EEPROM_SERIAL",
            "MISSING_CABLE",
            "SWAPPED_ENDPOINT",
            "WRONG_PART_OR_LENGTH",
            "UNEXPECTED_EXTRA_CABLE",
        ):
            self.assertIn(expected_code, out)

    def test_cli_demo_json_output_valid_strict(self) -> None:
        code, out, err = _run_cli(["demo", "--format", "json"])
        self.assertEqual(code, 2)
        self.assertEqual(err, "")
        payload = json.loads(out)
        self.assertEqual(payload["status"], "BLOCKED")
        self.assertEqual(payload["verdict"], "INCOMPLETE_COLLECTION")
        self.assertEqual(payload["confidence"], "low")
        self.assertFalse(payload["exact_moves_allowed"])
        self.assertEqual(payload["swap_plan"], [])
        self.assertEqual(payload["exit_code"], 2)
        self.assertEqual(payload["summary"]["links_expected"], 10)
        self.assertEqual(payload["summary"]["blocked"], 1)
        self.assertEqual(payload["summary"]["warn"], 1)
        self.assertEqual(payload["findings"][0]["code"], "SWITCH_IN_ONIE_MODE")
        self.assertEqual(payload["findings"][0]["endpoint"], "U42")

    def test_cli_demo_csv_output_parseable(self) -> None:
        code, out, err = _run_cli(["demo", "--format", "csv"])
        self.assertEqual(code, 2)
        self.assertEqual(err, "")
        rows = list(csv.DictReader(out.splitlines()))
        self.assertGreaterEqual(len(rows), 10)
        self.assertEqual(rows[0]["severity"], "BLOCKED")
        self.assertEqual(rows[0]["code"], "SWITCH_IN_ONIE_MODE")

    def test_cli_clean_swaps_renders_swap_plan_in_table_and_json(self) -> None:
        scen = SCENARIOS_DIR / "clean_swaps"
        code, out, err = _run_cli(
            [
                "audit",
                "--cutsheet",
                str(scen / "cutsheet.csv"),
                "--captures",
                str(scen / "captures"),
            ]
        )
        self.assertEqual(code, 1)
        self.assertEqual(err, "")
        self.assertIn("verdict=FAIL_HIGH_CONFIDENCE", out)
        self.assertIn("Minimal Physical Swap Plan:", out)
        self.assertIn("Swap U41:P03 (SYN26020003) <-> U41:P04 (SYN26020004)", out)
        self.assertIn("leave plugged in: U02:P01, U03:P01", out)

        jcode, jout, jerr = _run_cli(
            [
                "audit",
                "--cutsheet",
                str(scen / "cutsheet.csv"),
                "--captures",
                str(scen / "captures"),
                "--format",
                "json",
            ]
        )
        self.assertEqual(jcode, 1)
        self.assertEqual(jerr, "")
        payload = json.loads(jout)
        self.assertEqual(payload["verdict"], "FAIL_HIGH_CONFIDENCE")
        self.assertTrue(payload["exact_moves_allowed"])
        self.assertEqual(len(payload["swap_plan"]), 1)
        self.assertEqual(payload["swap_plan"][0]["endpoint_a"], "U41:P03")
        self.assertEqual(payload["swap_plan"][0]["endpoint_b"], "U41:P04")

    def test_cli_unit_offset_bom_and_align_flag(self) -> None:
        scen = SCENARIOS_DIR / "unit_offset_and_bom"
        code, out, err = _run_cli(
            [
                "audit",
                "--cutsheet",
                str(scen / "cutsheet.csv"),
                "--captures",
                str(scen / "captures"),
                "--bom",
                str(scen / "bom.json"),
            ]
        )
        self.assertEqual(code, 2)
        self.assertEqual(err, "")
        self.assertIn("Unit Offset Hints: U40 -> U41", out)
        self.assertIn("UNIT_LABEL_OFFSET_SUSPECT", out)
        self.assertIn("PN_UNVERIFIED", out)

        acode, aout, aerr = _run_cli(
            [
                "audit",
                "--cutsheet",
                str(scen / "cutsheet.csv"),
                "--captures",
                str(scen / "captures"),
                "--bom",
                str(scen / "bom.json"),
                "--align-unit-offsets",
                "--format",
                "json",
            ]
        )
        self.assertEqual(acode, 1)
        self.assertEqual(aerr, "")
        payload = json.loads(aout)
        self.assertEqual(payload["verdict"], "PN_UNVERIFIED")
        self.assertEqual(payload["applied_unit_remaps"], [{"from": "U40", "to": "U41"}])

    def test_cli_limit_unit_flag_and_invalid_bom_error(self) -> None:
        scen = SCENARIOS_DIR / "clean_swaps"
        code, out, err = _run_cli(
            [
                "audit",
                "--cutsheet",
                str(scen / "cutsheet.csv"),
                "--captures",
                str(scen / "captures"),
                "--limit-unit",
                "U01",
                "--format",
                "json",
            ]
        )
        self.assertEqual(code, 2)
        self.assertEqual(err, "")
        payload = json.loads(out)
        self.assertEqual(payload["verdict"], "INCOMPLETE_SCOPE")
        self.assertEqual(payload["summary"]["scoped_out_links"], 4)
        self.assertEqual(payload["swap_plan"], [])

        with tempfile.TemporaryDirectory() as tmp:
            bad_bom = Path(tmp) / "bad_bom.json"
            bad_bom.write_text(
                '{"entries": [{"length_m": true, "primary_pn": "X"}]}',
                encoding="utf-8",
            )
            bcode, bout, berr = _run_cli(
                [
                    "audit",
                    "--cutsheet",
                    str(scen / "cutsheet.csv"),
                    "--captures",
                    str(scen / "captures"),
                    "--bom",
                    str(bad_bom),
                ]
            )
            self.assertEqual(bcode, 2)
            self.assertEqual(bout, "")
            self.assertIn("ERROR:", berr)

    def test_cli_audit_clean_exit_0_and_warn_exit_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cutsheet = root / "cutsheet.csv"
            cutsheet.write_text(
                "cable_id,end_a,end_b,expected_pn,expected_length_m,media,speed_gbps\n"
                "C001,U41:P01,U01:P01,CAB-400G-DAC-2M,2.0m,DAC,400\n",
                encoding="utf-8",
            )
            captures = root / "captures"
            captures.mkdir()
            u41 = captures / "U41_leaf.txt"
            u41.write_text(
                "# unit: U41\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
                "# section: lldp\n"
                "P01 U01 P01\n",
                encoding="utf-8",
            )
            (captures / "U01_host.txt").write_text(
                "# unit: U01\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
                "# section: lldp\n"
                "P01 U41 P01\n",
                encoding="utf-8",
            )

            code, out, _ = _run_cli(
                ["audit", "--cutsheet", str(cutsheet), "--captures", str(captures)]
            )
            self.assertEqual(code, 0)
            self.assertIn("No cable discrepancies found.", out)

            u41.write_text(
                "# unit: U41\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
                "Port 32:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN32\n  Length: 2.0m\n"
                "# section: lldp\n"
                "P01 U01 P01\n",
                encoding="utf-8",
            )
            code, out, _ = _run_cli(
                ["audit", "--cutsheet", str(cutsheet), "--captures", str(captures)]
            )
            self.assertEqual(code, 1)
            self.assertIn("UNEXPECTED_EXTRA_CABLE", out)

    def test_cli_audit_invalid_cutsheet_returns_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cutsheet = root / "bad.csv"
            cutsheet.write_text(
                "cable_id,end_a,end_b,expected_pn,expected_length_m,media,speed_gbps\n"
                "C001,U41:P01,U01:P01,CAB-1,2.0m,DAC,400\n"
                "C002,u41-p1,U01:P02,CAB-1,2.0m,DAC,400\n",
                encoding="utf-8",
            )
            captures = root / "captures"
            captures.mkdir()
            code, out, err = _run_cli(
                ["audit", "--cutsheet", str(cutsheet), "--captures", str(captures)]
            )
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertIn("ERROR:", err)


if __name__ == "__main__":
    unittest.main()
