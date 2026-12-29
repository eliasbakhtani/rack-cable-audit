"""Unit tests for console capture parsing, fault detection, and serial guards."""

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
                self.assertEqual(cap.collection_issue, "SWITCH_IN_ONIE_MODE")
                self.assertIsNotNone(cap.collection_detail)
                self.assertEqual(cap.ports, {})
                self.assertEqual(cap.neighbors, {})

    def test_console_port_busy_detection(self) -> None:
        markers = (
            "Error: port already in use",
            "Console line is busy",
            "Console busy -- retry later",
            "Session held by operator-3",
            "open /dev/ttyS0: Device or resource busy",
        )
        for marker in markers:
            with self.subTest(marker=marker):
                cap = parse_capture_text(f"# unit: U43\n{marker}\n")
                self.assertFalse(cap.onie_mode)
                self.assertEqual(cap.collection_issue, "CONSOLE_PORT_BUSY")
                self.assertIsNotNone(cap.collection_detail)
                self.assertEqual(cap.ports, {})

    def test_console_unreachable_detection(self) -> None:
        markers = (
            "ssh: connect to host 10.0.0.44: No route to host",
            "Connection timed out after 30s",
            "Connection refused on port 2044",
            "Network is unreachable",
        )
        for marker in markers:
            with self.subTest(marker=marker):
                cap = parse_capture_text(f"# unit: U44\n{marker}\n")
                self.assertFalse(cap.onie_mode)
                self.assertEqual(cap.collection_issue, "CONSOLE_UNREACHABLE")
                self.assertIsNotNone(cap.collection_detail)
                self.assertEqual(cap.ports, {})

    def test_console_baud_mismatch_banner_and_garbage_heuristic(self) -> None:
        banner_cap = parse_capture_text(
            "# unit: U42\nWarning: serial console configured at 9600, switch expects 115200\n"
        )
        self.assertEqual(banner_cap.collection_issue, "CONSOLE_BAUD_MISMATCH")
        self.assertEqual(banner_cap.ports, {})

        explicit_cap = parse_capture_text("# unit: U42\nError: baud mismatch detected on ttyS2\n")
        self.assertEqual(explicit_cap.collection_issue, "CONSOLE_BAUD_MISMATCH")

        garbage_cap = parse_capture_text(
            "# unit: U42\n"
            "\ufffd\ufffd~x\ufffd`f\ufffd\n"
            "\ufffdx\ufffd`\ufffd~x\ufffd\n"
            "\ufffd\ufffd`~\ufffdx\ufffd\n"
        )
        self.assertEqual(garbage_cap.collection_issue, "CONSOLE_BAUD_MISMATCH")
        self.assertIn("framing garbage", garbage_cap.collection_detail or "")

        ctrl_cap = parse_capture_text(
            "# unit: U42\n"
            "\x00\x01\x02abc\x03\x04\n"
            "\x05\x06def\x07\x08\x0e\n"
            "\x0f\x10ghi\x11\x12\x13\n"
        )
        self.assertEqual(ctrl_cap.collection_issue, "CONSOLE_BAUD_MISMATCH")

    def test_baud_heuristic_does_not_trigger_when_valid_port_exists(self) -> None:
        cap = parse_capture_text(
            "# unit: U41\n"
            "Port 1:\n"
            "  Part Number: CAB-400G-DAC-2M\n"
            "  Serial Number: SYN26010001\n"
            "  Length: 2.0m\n"
            "\ufffd\ufffd\ufffd\ufffd\n"
        )
        self.assertIsNone(cap.collection_issue)
        self.assertIn("P01", cap.ports)

    def test_truncated_trailing_port_recorded_as_incomplete_not_present(self) -> None:
        trailers = (
            "",
            "[TRUNCATED]\n",
            "COMMAND TIMED OUT\n",
            "Connection closed by foreign host.\n",
        )
        for trailer in trailers:
            text = (
                "# unit: U41\n"
                "Port 1:\n"
                "  Part Number: CAB-400G-DAC-2M\n"
                "  Serial Number: SYN26010001\n"
                "  Length: 2.0m\n"
                "Port 8:\n"
                f"{trailer}"
            )
            with self.subTest(trailer=trailer):
                cap = parse_capture_text(text)
                self.assertIsNone(cap.collection_issue)
                self.assertIn("P01", cap.ports)
                self.assertNotIn("P08", cap.ports)
                self.assertEqual(cap.incomplete_ports, ("P08",))

    def test_explicit_absent_or_na_serial_remains_completed_observation(self) -> None:
        cap = parse_capture_text(
            "# unit: U41\n"
            "Port 6:\n"
            "  Serial Number: N/A\n"
            "Port 7:\n"
            "  State: Not Present\n"
            "Port 8:\n"
            "  State: Absent\n"
        )
        self.assertEqual(cap.incomplete_ports, ())
        self.assertTrue(cap.ports["P06"].present)
        self.assertEqual(cap.ports["P06"].serial_number, "N/A")
        self.assertFalse(cap.ports["P07"].present)
        self.assertFalse(cap.ports["P08"].present)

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
        self.assertIsNone(cap.collection_issue)
        self.assertEqual(cap.incomplete_ports, ())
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
