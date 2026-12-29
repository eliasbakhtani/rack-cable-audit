"""Unit tests for cutsheet normalization and CSV/YAML loading."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from rack_cable_audit.cutsheet import (
    CutsheetError,
    load_cutsheet,
    normalize_endpoint,
    parse_length_m,
)

DEMO_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "demo_rack"


class TestCutsheet(unittest.TestCase):
    def test_normalize_rack_unit_variants(self) -> None:
        variants = ("U41:P01", "u41p1", "U41-P1", "U41.1", "U41 Port 1", "u41/port01")
        for raw in variants:
            with self.subTest(raw=raw):
                self.assertEqual(normalize_endpoint(raw), ("U41", "P01"))
        self.assertEqual(normalize_endpoint("U1:P9"), ("U01", "P09"))

    def test_normalize_host_interface_variants(self) -> None:
        self.assertEqual(normalize_endpoint("leaf-01:Ethernet1/1"), ("leaf-01", "Ethernet1/1"))
        self.assertEqual(normalize_endpoint("leaf-01:Et1/1"), ("leaf-01", "Ethernet1/1"))
        self.assertEqual(normalize_endpoint("LEAF-01:Eth1/12"), ("leaf-01", "Ethernet1/12"))
        self.assertEqual(normalize_endpoint("gpu-01:mlx5_0/1"), ("gpu-01", "mlx5_0/1"))

    def test_normalize_endpoint_rejects_invalid(self) -> None:
        for bad in ("", "   ", "U41", "leaf-01", ":P01", "U41:", "U0:P1", "U41:P0"):
            with self.subTest(bad=bad), self.assertRaises(CutsheetError):
                normalize_endpoint(bad)

    def test_parse_length_units_and_validation(self) -> None:
        self.assertAlmostEqual(parse_length_m("2.0m"), 2.0)
        self.assertAlmostEqual(parse_length_m("2.0"), 2.0)
        self.assertAlmostEqual(parse_length_m("6.5ft"), 1.9812, places=4)
        for bad in ("0", "-1.5m", "nan", "inf", "-inf", "2km", "abc", ""):
            with self.subTest(bad=bad), self.assertRaises(CutsheetError):
                parse_length_m(bad)

    def test_load_csv_and_yaml_demo_parity(self) -> None:
        csv_sheet = load_cutsheet(DEMO_DIR / "cutsheet.csv")
        yaml_sheet = load_cutsheet(DEMO_DIR / "cutsheet.yaml")
        self.assertEqual(len(csv_sheet.links), 10)
        self.assertEqual(csv_sheet, yaml_sheet)
        self.assertEqual(
            csv_sheet.expected_units(),
            ("U01", "U02", "U03", "U04", "U41", "U42"),
        )

    def test_duplicate_endpoint_rejected_across_notations(self) -> None:
        content = (
            "cable_id,end_a,end_b,expected_pn,expected_length_m,media,speed_gbps\n"
            "C001,U41:P01,U01:P01,CAB-400G-DAC-2M,2.0m,DAC,400\n"
            "C002,u41p1,U01:P02,CAB-400G-DAC-2M,2.0m,DAC,400\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dup.csv"
            path.write_text(content, encoding="utf-8")
            with self.assertRaises(CutsheetError) as ctx:
                load_cutsheet(path)
        self.assertIn("Duplicate endpoint U41:P01", str(ctx.exception))

    def test_duplicate_cable_id_and_self_loop_rejected(self) -> None:
        dup_id = (
            "cable_id,end_a,end_b,expected_pn,expected_length_m,media,speed_gbps\n"
            "C001,U41:P01,U01:P01,CAB-400G-DAC-2M,2.0m,DAC,400\n"
            "C001,U41:P02,U01:P02,CAB-400G-DAC-2M,2.0m,DAC,400\n"
        )
        self_loop = (
            "cable_id,end_a,end_b,expected_pn,expected_length_m,media,speed_gbps\n"
            "C001,U41:P01,U41-P1,CAB-400G-DAC-2M,2.0m,DAC,400\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "dup_id.csv"
            p1.write_text(dup_id, encoding="utf-8")
            with self.assertRaises(CutsheetError):
                load_cutsheet(p1)

            p2 = Path(tmp) / "self_loop.csv"
            p2.write_text(self_loop, encoding="utf-8")
            with self.assertRaises(CutsheetError):
                load_cutsheet(p2)

    def test_missing_required_fields_rejected(self) -> None:
        bad_csv = "cable_id,end_a,end_b,expected_pn\nC001,U41:P01,U01:P01,CAB-1\n"
        bad_yaml = (
            "links:\n"
            "  - cable_id: C001\n"
            "    end_a: U41:P01\n"
            "    end_b: U01:P01\n"
            "    expected_pn: ''\n"
            "    expected_length_m: 2.0m\n"
            "    media: DAC\n"
            "    speed_gbps: 400\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            p_csv = Path(tmp) / "missing.csv"
            p_csv.write_text(bad_csv, encoding="utf-8")
            with self.assertRaises(CutsheetError):
                load_cutsheet(p_csv)

            p_yaml = Path(tmp) / "empty_pn.yaml"
            p_yaml.write_text(bad_yaml, encoding="utf-8")
            with self.assertRaises(CutsheetError):
                load_cutsheet(p_yaml)

    def test_yaml_rejects_unsupported_syntax(self) -> None:
        cases = (
            "other_key:\n  - cable_id: C001\n",
            "links:\n\t- cable_id: C001\n",
            "links:\n  - cable_id: {nested: true}\n",
        )
        with tempfile.TemporaryDirectory() as tmp:
            for idx, body in enumerate(cases):
                path = Path(tmp) / f"bad_{idx}.yaml"
                path.write_text(body, encoding="utf-8")
                with self.subTest(idx=idx), self.assertRaises(CutsheetError):
                    load_cutsheet(path)


if __name__ == "__main__":
    unittest.main()
