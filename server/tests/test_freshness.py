"""A tick, a replay and an adjustment of UTC are never new measurements."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from app.config import defaults
from app.state import TelemetryService, iso_timestamp


class FreshnessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "telemetry.sqlite3"
        self.utc = 1700000000.0
        self.elapsed = 0.0
        self.seq = 0
        self.boot = "a" * 32
        self.config = defaults()
        self.config["profile"] = "simulated_demo"
        self.config["alerts"]["enabled"] = True
        self.open_store()

    def open_store(self):
        self.store = TelemetryService(self.path, config=self.config, clock=lambda: self.utc,
                                      monotonic=lambda: self.elapsed)
        self.addCleanup(self.store.close)
        self.store.set_mqtt_subscription_active(True)

    def advance(self, seconds):
        self.utc += seconds
        self.elapsed += seconds

    def sample(self, after=0, temperature=30, humidity=50, *, step=1):
        self.advance(after)
        packet = dict(device_id="cabinet-01", boot_id=self.boot, seq=self.seq + step,
                      temperature_c=temperature)
        if humidity is not None:
            packet["humidity_pct"] = humidity
        self.assertTrue(self.store.ingest(json.dumps(packet))["accepted"])
        self.seq += step

    def active(self):
        return {event["rule_id"]: event["recovery_observation"]
                for event in self.store.live_events()["active_events"]
                if event["event_type"] == "threshold_exceeded"}

    def test_rollback_does_not_keep_one_sample_online_or_raise_an_alarm(self):
        self.sample()
        self.store.tick()
        self.utc -= 120
        self.advance(31)
        self.store.tick()
        status = self.store.status()
        self.assertEqual((status["data_status"], status["age_seconds"]), ("stale", 31))
        self.assertEqual(self.active(), {})
        event, = self.store.events()["events"]
        self.assertEqual(event["event_type"], "telemetry_stale")
        self.assertEqual(event["started_at"], iso_timestamp(self.utc - 11))

    def test_fast_forward_does_not_expire_a_sample_or_break_valid_continuity(self):
        self.sample()
        self.utc += 3600
        self.advance(15)
        self.store.tick()
        self.assertEqual(self.store.status()["age_seconds"], 15)
        self.assertEqual(self.store.live_events()["active_events"], [])
        self.sample()
        self.sample(15)
        self.assertEqual(self.active(), {"temperature_c_high": "available"})

    def test_fifteen_seconds_of_normal_samples_cannot_recover_on_a_tick(self):
        for i in range(7):
            self.sample(5 if i else 0)
            self.store.tick()
        for _ in range(4):
            self.sample(5, 27)
            self.store.tick()
        self.advance(15)
        self.store.tick()
        self.assertEqual(self.active(), {"temperature_c_high": "available"})
        self.advance(5)
        self.store.tick()
        self.assertEqual(self.active(), {"temperature_c_high": "unknown"})
        for delay in (0, 15, 15):
            self.sample(delay, 27)
        self.assertEqual(self.active(), {})

    def test_every_committed_sample_counts_but_replays_and_ticks_do_not(self):
        self.sample()
        self.store.tick()
        self.sample(10, 28)  # A non-qualifying value between two ticks.
        self.sample(5)
        self.store.tick()
        self.sample(15)
        self.store.tick()
        self.assertEqual(self.active(), {})
        self.advance(15)
        duplicate = dict(device_id="cabinet-01", boot_id=self.boot, seq=self.seq,
                         temperature_c=30, humidity_pct=50)
        self.assertEqual(self.store.ingest(json.dumps(duplicate))["reason"], "duplicate")
        self.store.tick()
        self.assertEqual(self.active(), {})
        self.sample()
        self.assertIn("temperature_c_high", self.active())

    def test_gaps_and_new_boot_reset_both_phases_even_without_a_tick(self):
        for temperature, active in ((30, False), (27, True)):
            self.sample(5, temperature)
            self.sample(10, temperature)
            self.sample(20, temperature)
            self.sample(15, temperature)
            self.assertEqual(bool(self.active()), active)
            self.boot = ("b" if not active else "c") * 32
            self.sample(15, temperature)
            self.assertEqual(bool(self.active()), active)
            self.sample(15, temperature)
            self.sample(15, temperature, step=2)
            self.assertEqual(bool(self.active()), active)
            self.sample(15, temperature)
            self.sample(15, temperature)
            self.assertNotEqual(bool(self.active()), active)

    def test_resubscription_and_write_errors_require_fresh_evidence(self):
        self.sample()
        self.sample(15)
        self.store.set_mqtt_subscription_active(False)
        self.sample(5)
        self.assertEqual(self.store.status()["status"], "broker_disconnected")
        self.assertEqual(self.store.status()["storage_state"], "healthy")
        self.store.set_mqtt_subscription_active(True)
        self.sample(15)
        self.sample(15)
        self.assertEqual(self.active(), {})
        self.sample(15)
        self.sample(5, 27)
        self.sample(15, 27)
        self.store.set_mqtt_subscription_active(False)
        self.sample(5, 27)
        self.store.set_mqtt_subscription_active(True)
        self.assertEqual(self.active(), {"temperature_c_high": "unknown"})
        self.sample(10, 27)
        self.sample(15, 27)
        self.store.db.execute("PRAGMA query_only=ON")
        with self.assertRaises(sqlite3.OperationalError):
            self.sample(5, 27)
        self.assertEqual(self.active(), {"temperature_c_high": "unknown"})
        self.store.db.execute("PRAGMA query_only=OFF")
        self.sample(10, 27)
        self.assertEqual(self.active(), {"temperature_c_high": "available"})
        self.sample(15, 27)
        self.sample(15, 27)
        self.assertEqual(self.active(), {})

    def test_missing_humidity_interrupts_only_its_own_trigger_and_recovery(self):
        self.sample(humidity=29)
        self.sample(15, humidity=29)
        self.sample(5, humidity=None)
        self.sample(10, humidity=29)
        self.assertEqual(self.active(), {"temperature_c_high": "available"})
        self.sample(15, humidity=29)
        self.sample(15, humidity=29)
        self.assertEqual(self.active(), {"temperature_c_high": "available", "humidity_pct_low": "available"})
        self.sample(5, 27, 33)
        self.sample(15, 27, 33)
        self.sample(15, 27, None)
        self.store.tick()
        self.assertEqual(self.active(), {"humidity_pct_low": "unknown"})
        self.assertEqual(self.store.events()["events"][-1]["recovery_observation"], "unknown")
        for delay in (5, 15, 15):
            self.sample(delay, 27, 33)
        self.assertEqual(self.active(), {})

    def test_restart_never_replays_a_recent_high_sample_as_new_evidence(self):
        self.config["alerts"]["trigger_seconds"] = 5
        self.sample()
        self.sample(5)
        self.store.tick()
        self.store.close()
        self.open_store()
        self.store.tick()
        self.advance(5)
        self.store.tick()
        self.assertEqual(self.store.status()["data_status"], "awaiting_data")
        self.assertEqual(self.active(), {})
        self.assertEqual([row["state"] for row in self.store.events()["events"]], ["interrupted"])
        self.advance(15)
        self.assertEqual(self.store.status()["data_status"], "stale")

    def test_future_history_waits_for_a_commit_even_after_utc_catches_up(self):
        self.sample()
        last = self.store.status()["last_persist_success_at"]
        self.store.close()
        self.utc -= 120
        self.open_store()
        for delay in (0, 120, 5):
            self.advance(delay)
            self.store.tick()
            status = self.store.status()
            self.assertEqual(status["data_status"], "awaiting_data")
            self.assertIsNone(status["age_seconds"])
            self.assertEqual(status["last_persist_success_at"], last)
            self.assertEqual(status["storage_state"], "unknown")
        self.sample()
        self.assertEqual(self.store.status()["data_status"], "online")
        self.assertEqual(self.store.status()["storage_state"], "healthy")
        self.assertEqual(self.active(), {})
