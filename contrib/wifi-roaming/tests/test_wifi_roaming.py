"""Synthetic unit tests for contrib/wifi-roaming tools (zero real site data)."""

from __future__ import annotations

import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOL_DIR = Path(__file__).resolve().parents[1]
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))

import ac_patch  # noqa: E402
import channel_planner  # noqa: E402
import iface_probe  # noqa: E402
import lqm_analyzer  # noqa: E402


class TestAcPatch(unittest.TestCase):
    def test_minimal_patch_drops_null_sentinels_and_unchanged_fields(self) -> None:
        current = {"channel": "1", "bandwidth": "2", "power": "10", "twt": "null"}
        desired = {
            "channel": "11",
            "bandwidth": "2",
            "power": "5",
            "twt": "null",
            "ofdma": "NULL",
            "mu_mimo": None,
            "empty": "",
        }
        patch = ac_patch.compute_minimal_patch(current, desired)
        self.assertEqual(patch, {"channel": "11", "power": "5"})
        rollback = ac_patch.build_rollback_patch(current, patch)
        self.assertEqual(rollback, {"channel": "1", "power": "10"})

    def test_diff_snapshots_detects_unexpected_drift(self) -> None:
        before = {"channel": "44", "power": "10", "wmm": "on"}
        after = {"channel": "157", "power": "10", "wmm": "off"}
        result = ac_patch.diff_snapshots(before, after, expected_keys={"channel"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["unexpected_keys"], ["wmm"])

        clean = ac_patch.diff_snapshots(
            before,
            {"channel": "157", "power": "10", "wmm": "on"},
            expected_keys={"channel"},
        )
        self.assertTrue(clean["ok"])
        self.assertEqual(clean["changed_count"], 1)

    def test_redaction_masks_nested_secret_keys(self) -> None:
        record = ac_patch.make_evidence_record(
            "plan",
            "ok",
            {
                "host": "192.0.2.1",
                "password": "example-secret-value",
                "nested": {"stok": "abc123", "psk": "xyz789", "channel": 44},
            },
            correlation_id="corr-001",
        )
        self.assertEqual(record["correlation_id"], "corr-001")
        self.assertEqual(record["data"]["password"], "<redacted>")
        self.assertEqual(record["data"]["nested"]["stok"], "<redacted>")
        self.assertEqual(record["data"]["nested"]["psk"], "<redacted>")
        self.assertEqual(record["data"]["nested"]["channel"], 44)

    def test_cli_plan_checks_backup_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cur = root / "cur.json"
            des = root / "des.json"
            bak = root / "bak.json"
            cur.write_text(json.dumps({"channel": "1", "power": "10"}), encoding="utf-8")
            des.write_text(json.dumps({"channel": "11", "twt": "null"}), encoding="utf-8")
            self.assertEqual(
                ac_patch.main(
                    ["plan", "--current", str(cur), "--desired", str(des), "--backup", str(bak)]
                ),
                2,
            )
            bak.write_text(cur.read_text(encoding="utf-8"), encoding="utf-8")
            self.assertEqual(
                ac_patch.main(
                    ["plan", "--current", str(cur), "--desired", str(des), "--backup", str(bak)]
                ),
                0,
            )


class TestChannelPlanner(unittest.TestCase):
    def test_triangle_is_zero_conflict_with_three_channels(self) -> None:
        aps = ["ap-a", "ap-b", "ap-c"]
        edges = [
            {"a": "ap-a", "b": "ap-b", "weight": 10},
            {"a": "ap-b", "b": "ap-c", "weight": 8},
            {"a": "ap-a", "b": "ap-c", "weight": 6},
        ]
        res = channel_planner.solve_coloring(aps, edges, (1, 6, 11))
        self.assertEqual(res["conflict_weight"], 0)
        self.assertEqual(res["method"], "exact")

    def test_example_site_and_wifi6_mirror_preserve_conflict_weight(self) -> None:
        example_path = TOOL_DIR / "examples" / "site.example.json"
        site = json.loads(example_path.read_text(encoding="utf-8"))
        plan = channel_planner.plan_site(site, preferred_5g_channel=44)
        self.assertLess(
            plan["plan_5g_40mhz"]["conflict_weight"],
            plan["plan_5g_80mhz"]["conflict_weight"],
        )
        assign_80 = plan["plan_5g_80mhz"]["assignment"]
        mirrored = channel_planner.mirror_swap_palette(assign_80, (44, 157))
        self.assertEqual(
            channel_planner.conflict_weight(assign_80, site["edges"]),
            channel_planner.conflict_weight(mirrored, site["edges"]),
        )
        # Force sole Wi-Fi 6 AP onto preferred channel 44 to confirm recommendation.
        forced = {k: (44 if k == "ap-b2" else v) for k, v in assign_80.items()}
        check = channel_planner.evaluate_wifi6_mirror(site["aps"], forced, (44, 157), 44)
        self.assertTrue(check["recommend_mirror"])
        self.assertEqual(check["mirrored_assignment"]["ap-b2"], 157)

    def test_greedy_fallback_for_large_graph(self) -> None:
        aps = [f"ap-{i:02d}" for i in range(14)]
        edges = [{"a": aps[i], "b": aps[i + 1], "weight": 5} for i in range(13)]
        res = channel_planner.solve_coloring(aps, edges, (1, 6, 11), exact_limit=8)
        self.assertEqual(res["method"], "greedy")
        self.assertEqual(res["conflict_weight"], 0)


class TestLqmAnalyzer(unittest.TestCase):
    def test_parses_two_channels_and_awdl_transitions(self) -> None:
        sample = [
            "2027-01-01 10:00:01.000 Df airportd[100:1] [corewifi] LQM: rssi=-38dBm per_ant_rssi=(-40dBm, -42dBm) noise=-79dBm snr=34 cca=6.0% ccaSelfTotal=4 ccaOtherTotal=2 interferenceTotal=0 txRate=576.0Mbps txFrames=100 txFail=0 txRetrans=40 rxRate=864.0Mbps rxFrames=80 beaconRecv=35 beaconSched=50 txFwFrames=20 txFwFail=0 txFwRetrans=10 network = <redacted> bssid = <redacted> channel = 157 BW = 80 band = 2",
            "2027-01-01 10:00:01.001 Df airportd[100:1] [corewifi] LQM-WiFi: RX AMPDU (HighBand) rxAmpdu=200 txBACK(Ucode)=0 rxMpduInAmpdu=200 rxholes=1 rxdup=30 rxstuck=0",
            "2027-01-01 10:00:02.000 Df airportd[100:1] Info: channel score: p95-lat = 120, RT = 0x0, p50-lat = 12, est-max-thput = 500",
            "2027-01-01 10:00:03.000 Df airportd[100:1] AutoJoin: AWDL is no longer active, Checking country",
            "2027-01-01 10:00:05.000 Df airportd[100:1] [corewifi] LQM: rssi=-52dBm per_ant_rssi=(-52dBm, -58dBm) noise=-90dBm snr=21 cca=4.0% ccaSelfTotal=1 ccaOtherTotal=2 interferenceTotal=0 txRate=866.7Mbps txFrames=200 txFail=0 txRetrans=10 rxRate=866.7Mbps rxFrames=150 beaconRecv=49 beaconSched=50 txFwFrames=10 txFwFail=0 txFwRetrans=0 network = <redacted> bssid = <redacted> channel = 44 BW = 80 band = 2",
            "2027-01-01 10:00:05.001 Df airportd[100:1] [corewifi] LQM-WiFi: RX AMPDU (HighBand) rxAmpdu=180 txBACK(Ucode)=180 rxMpduInAmpdu=180 rxholes=0 rxdup=0 rxstuck=0",
            "2027-01-01 10:00:06.000 Df airportd[100:1] Info: channel score: p95-lat = 2, RT = 0x0, p50-lat = 1, est-max-thput = 850",
        ]
        report = lqm_analyzer.parse_logs(sample)
        self.assertEqual(list(report["channels"].keys()), ["44", "157"])
        ch157 = report["channels"]["157"]
        ch44 = report["channels"]["44"]
        self.assertEqual(ch157["rx_dup"]["avg"], 30.0)
        self.assertEqual(ch157["beacon_recv_pct"]["avg"], 70.0)
        self.assertEqual(ch157["tx_retrans_pct"]["avg"], 40.0)
        self.assertEqual(ch44["rx_dup"]["avg"], 0.0)
        self.assertEqual(ch44["beacon_recv_pct"]["avg"], 98.0)
        self.assertEqual(len(report["awdl_events"]), 1)
        self.assertEqual(report["awdl_events"][0]["event"], "awdl_inactive")
        md = lqm_analyzer.render_markdown(report)
        self.assertIn("| 157 |", md)
        self.assertIn("| 44 |", md)


class TestIfaceProbe(unittest.TestCase):
    def test_bind_darwin_uses_ip_bound_if(self) -> None:
        fake_sock = mock.Mock()
        with mock.patch.object(socket, "if_nametoindex", return_value=7):
            meta = iface_probe.bind_socket_to_interface(fake_sock, "en0", platform="darwin")
        self.assertEqual(meta["option"], "IP_BOUND_IF")
        self.assertEqual(meta["if_index"], 7)
        fake_sock.setsockopt.assert_called_once()

    def test_bind_linux_uses_so_bindtodevice(self) -> None:
        fake_sock = mock.Mock()
        meta = iface_probe.bind_socket_to_interface(fake_sock, "eth0", platform="linux")
        self.assertEqual(meta["option"], "SO_BINDTODEVICE")
        fake_sock.setsockopt.assert_called_once()

    def test_probe_tcp_reports_closed_without_network(self) -> None:
        fake_sock = mock.Mock()
        fake_sock.connect_ex.return_value = 61
        with mock.patch.object(socket, "socket", return_value=fake_sock):
            res = iface_probe.probe_tcp("192.0.2.1", 23, timeout=0.5)
        self.assertEqual(res["status"], "closed")
        self.assertEqual(res["host"], "192.0.2.1")
        fake_sock.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
