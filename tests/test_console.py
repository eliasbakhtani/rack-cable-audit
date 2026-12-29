"""Unit tests for console capture parsing, ONIE detection, and serial guards."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rack_cable_audit import console
from rack_cable_audit.console import (
    BAD_SERIALS,
    CaptureError,
    is_bad_serial,
    load_captures_dir,
    parse_capture_file,
    parse_capture_text,
)

DEMO_CAPTURES = Path(__file__).resolve().parents[1] / "fixtures" / "demo_rack" / "captures"


class TestConsole(unittest.TestCase):
    def test_onie_detection_short_circuits_port_parsing(self) -> None:
        markers = (
            "ONIE:/ #",
            "ONIE started in NOS install mode.",
            "Installer Mode Enabled",
            "Check /var/log/onie.log for errors",
        )
        for marker in markers:
            text = (
                "# unit: U42\n"
                f"{marker}\n"
                "Port 1:\n"
                "  Part Number: CAB-400G-DAC-2M\n"
                "  Serial Number: SYN26019999\n"
            )
            with self.subTest(marker=marker):
                cap = parse_capture_text(text)
                self.assertEqual(cap.unit, "U42")
                self.assertTrue(cap.onie_mode)
                self.assertEqual(cap.ports, {})
                self.assertEqual(cap.neighbors, {})

    def test_unit_identity_from_header_and_filename(self) -> None:
        cap_header = parse_capture_text("Unit: leaf-01\nPort 1:\n  Part Number: X\n")
        self.assertEqual(cap_header.unit, "leaf-01")

        cap_file = parse_capture_text(
            "Port 1:\n  Part Number: CAB-1\n",
            source_path=Path("U41_leaf.txt"),
        )
        self.assertEqual(cap_file.unit, "U41")

        cap_host_file = parse_capture_text(
            "Interface: Et1/1\n  Part Number: CAB-1\n",
            source_path=Path("leaf-01_dump.txt"),
        )
        self.assertEqual(cap_host_file.unit, "leaf-01")
        self.assertIn("Ethernet1/1", cap_host_file.ports)

    def test_parse_demo_leaf_transceivers_and_lldp(self) -> None:
        cap = parse_capture_file(DEMO_CAPTURES / "U41_leaf.txt")
        self.assertEqual(cap.unit, "U41")
        self.assertFalse(cap.onie_mode)
        self.assertTrue(cap.ports["P01"].present)
        self.assertEqual(cap.ports["P01"].serial_number, "SYN26010001")
        self.assertAlmostEqual(cap.ports["P05"].length_m or 0.0, 3.0)
        self.assertEqual(cap.ports["P06"].serial_number, "NOTPRESENT")
        self.assertFalse(cap.ports["P07"].present)
        self.assertIn("P32", cap.ports)
        self.assertEqual(cap.neighbors["P03"].remote_unit, "U02")
        self.assertEqual(cap.neighbors["P03"].remote_port, "P02")

    def test_parse_host_interface_transceivers_and_lldp(self) -> None:
        text = (
            "# unit: leaf-01\n"
            "Interface: Et1/1\n"
            "  Vendor: FiberCore\n"
            "  Part Number: OPT-800G-DR8-10M\n"
            "  Serial Number: SYN26010077\n"
            "  Length: 10.0m\n"
            "  Medium Type: Optical\n"
            "\n"
            "LocalPort  RemoteDevice  RemotePort\n"
            "Et1/1      gpu-01        mlx5_0/1\n"
        )
        cap = parse_capture_text(text)
        self.assertEqual(cap.unit, "leaf-01")
        self.assertIn("Ethernet1/1", cap.ports)
        self.assertEqual(cap.ports["Ethernet1/1"].serial_number, "SYN26010077")
        nbr = cap.neighbors["Ethernet1/1"]
        self.assertEqual((nbr.remote_unit, nbr.remote_port), ("gpu-01", "mlx5_0/1"))

    def test_bad_serials_classification(self) -> None:
        for bogus in BAD_SERIALS:
            with self.subTest(bogus=bogus):
                self.assertTrue(is_bad_serial(bogus))
                self.assertTrue(is_bad_serial(f"  {bogus.lower()}  "))
        self.assertTrue(is_bad_serial(None))
        self.assertFalse(is_bad_serial("SYN26010001"))

    def test_capture_size_cap_and_utf8_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_utf8 = Path(tmp) / "U41_bad.txt"
            bad_utf8.write_bytes(b"\xff\xfe\x00\x80")
            with self.assertRaises(CaptureError) as ctx:
                parse_capture_file(bad_utf8)
            self.assertIn("UTF-8", str(ctx.exception))

            big = Path(tmp) / "U41_big.txt"
            big.write_text("# unit: U41\n" + ("x" * 200), encoding="utf-8")
            with (
                mock.patch.object(console, "MAX_CAPTURE_BYTES", 64),
                self.assertRaises(CaptureError) as size_ctx,
            ):
                parse_capture_file(big)
            self.assertIn("safety limit", str(size_ctx.exception))

    def test_load_captures_dir_rejects_duplicate_unit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "U41_a.txt").write_text("# unit: U41\n", encoding="utf-8")
            (Path(tmp) / "U41_b.txt").write_text("# unit: U41\n", encoding="utf-8")
            with self.assertRaises(CaptureError) as ctx:
                load_captures_dir(tmp)
            self.assertIn("Duplicate capture for unit U41", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
