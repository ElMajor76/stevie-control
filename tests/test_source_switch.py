"""Tests for shared SourceSwitch and LeAudioSwitch transition state machines."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from philips_stevie.source_switch import (  # noqa: E402
    LE_AUDIO_FINAL_CHECK_MS,
    LE_AUDIO_REREAD_MS,
    SOURCE_SWITCH_TIMEOUT_S,
    LeAudioSwitch,
    SourceSwitch,
)


class SourceSwitchTest(unittest.TestCase):
    def test_locks_until_real_confirmation_and_ignores_ack_and_stale_sys2(self) -> None:
        sw = SourceSwitch(initial="PHONO")
        self.assertTrue(sw.request("AURA", now=10.0))
        self.assertTrue(sw.pending)
        self.assertEqual(sw.displayed, "AURA")
        # Duplicate request while pending is refused.
        self.assertFalse(sw.request("BLUETOOTH", now=10.1))
        self.assertEqual(sw.target, "AURA")
        # ACK (7, 1, 98) does not clear pending.
        self.assertEqual(sw.on_event({"type": "source_ack", "name": "AURA"}, now=10.2), "pending")
        self.assertTrue(sw.pending)
        # Stale sys2 still reporting old source updates confirmed but does not flicker displayed.
        self.assertEqual(sw.on_reported_source("PHONO", now=11.0), "pending")
        self.assertEqual(sw.confirmed, "PHONO")
        self.assertEqual(sw.displayed, "AURA")
        # Real confirmation for target clears pending.
        self.assertEqual(sw.on_event({"type": "source", "name": "AURA"}, now=13.7), "confirmed")
        self.assertFalse(sw.pending)
        self.assertEqual(sw.confirmed, "AURA")
        self.assertEqual(sw.displayed, "AURA")

    def test_error_and_timeout_and_cancel_clear_pending(self) -> None:
        sw = SourceSwitch(initial="PHONO")
        sw.request("AURA", now=1.0)
        self.assertEqual(sw.on_event({"type": "source_error", "code": 8}, now=1.5), "error")
        self.assertFalse(sw.pending)
        self.assertEqual(sw.displayed, "PHONO")

        sw.request("AURA", now=2.0)
        self.assertFalse(sw.expired(2.0 + SOURCE_SWITCH_TIMEOUT_S - 0.1))
        self.assertFalse(sw.finish_timeout(2.0 + SOURCE_SWITCH_TIMEOUT_S - 0.1))
        self.assertTrue(sw.expired(2.0 + SOURCE_SWITCH_TIMEOUT_S))
        self.assertTrue(sw.finish_timeout(2.0 + SOURCE_SWITCH_TIMEOUT_S))
        self.assertFalse(sw.pending)
        self.assertEqual(sw.displayed, "PHONO")

        sw.request("BLUETOOTH", now=20.0)
        sw.cancel()
        self.assertFalse(sw.pending)
        self.assertEqual(sw.displayed, "PHONO")


class LeAudioSwitchTest(unittest.TestCase):
    def test_waits_for_matching_real_state(self) -> None:
        sw = LeAudioSwitch(initial=False)
        sw.request(True)
        self.assertTrue(sw.pending)
        self.assertTrue(sw.displayed)
        # Old state readback stays pending.
        self.assertEqual(sw.on_state(False), "pending")
        self.assertTrue(sw.pending)
        self.assertTrue(sw.displayed)
        # Matching real state confirms.
        self.assertEqual(sw.on_state(True), "confirmed")
        self.assertFalse(sw.pending)
        self.assertTrue(sw.confirmed)

    def test_timeout_and_constants(self) -> None:
        self.assertEqual(LE_AUDIO_REREAD_MS, (500, 1500, 3500))
        self.assertGreater(LE_AUDIO_FINAL_CHECK_MS, LE_AUDIO_REREAD_MS[-1])
        sw = LeAudioSwitch(initial=False)
        sw.request(True)
        self.assertTrue(sw.finish_timeout())
        self.assertFalse(sw.pending)
        self.assertFalse(sw.displayed)
        self.assertFalse(sw.finish_timeout())


if __name__ == "__main__":
    unittest.main()
