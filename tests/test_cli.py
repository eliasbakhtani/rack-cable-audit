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
