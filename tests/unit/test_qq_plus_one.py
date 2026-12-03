import datetime
import tempfile
import unittest
from pathlib import Path

from plugins.deepark_companion.core import Store


class PlusOneStoreTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state.db"
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.now = datetime.datetime(2026, 12, 4, 4, tzinfo=datetime.timezone.utc).timestamp()

    def test_requires_distinct_consecutive_events_and_resets_after_another_message(self):
        self.assertIsNone(self.store.observe_plus_one("group", "m1", "A", self.now))
        self.assertIsNone(self.store.observe_plus_one("group", "m1", "A", self.now))
        token = self.store.observe_plus_one("group", "m2", "A", self.now)
        self.assertIsNotNone(token)
        self.assertTrue(self.store.reserve_plus_one("group", token, self.now))
        self.assertIsNone(self.store.observe_plus_one("group", "m3", "A", self.now))
        self.assertIsNone(self.store.observe_plus_one("group", "m4", None, self.now))
        self.assertIsNone(self.store.observe_plus_one("group", "m5", "A", self.now))
        self.assertIsNotNone(self.store.observe_plus_one("group", "m6", "A", self.now))

    def test_reservation_is_atomic_and_survives_reopen(self):
        self.store.observe_plus_one("group", "m1", "A", self.now)
        token = self.store.observe_plus_one("group", "m2", "A", self.now)
        other = Store(self.path)
        self.addCleanup(other.close)
        self.assertTrue(self.store.reserve_plus_one("group", token, self.now))
        self.assertFalse(other.reserve_plus_one("group", token, self.now))
        self.assertIsNone(other.observe_plus_one("group", "m3", "A", self.now + 179.999))
        self.assertFalse(other.reserve_plus_one("group", token, self.now + 179.999))
        self.assertEqual(other.observe_plus_one("group", "m4", "A", self.now + 180), token)
        self.assertTrue(other.reserve_plus_one("group", token, self.now + 180))
        self.assertFalse(self.store.reserve_plus_one("group", token, self.now + 180))
        self.assertIsNone(other.observe_plus_one("other", "m3", "A", self.now + 180))

    def test_stale_muted_quiet_or_over_budget_candidate_cannot_send(self):
        self.store.observe_plus_one("group", "m1", "A", self.now)
        token = self.store.observe_plus_one("group", "m2", "A", self.now)
        self.store.observe_plus_one("group", "m3", "B", self.now)
        self.assertFalse(self.store.reserve_plus_one("group", token, self.now))
        token = self.store.observe_plus_one("group", "m4", "B", self.now)
        self.store.mute("group", True)
        self.assertFalse(self.store.reserve_plus_one("group", token, self.now))
        self.store.mute("group", False)
        self.assertFalse(self.store.reserve_plus_one("group", token, self.now - 4 * 3600))
        self.store.policy["group_reply_hourly_limit"] = 1
        self.assertTrue(self.store.reserve_plus_one("group", token, self.now))
        self.assertFalse(self.store.reserve_reply("group", self.now))

    def test_legacy_claim_is_subject_to_cooldown_from_first_observation(self):
        self.store.observe_plus_one("group", "m1", "A", self.now)
        token = self.store.observe_plus_one("group", "m2", "A", self.now)
        with self.store.db:
            self.store.db.execute("UPDATE plus_one_runs SET attempted=1 WHERE scope='group'")
        self.assertFalse(self.store.reserve_plus_one("group", token, self.now))
        self.assertIsNone(self.store.observe_plus_one("group", "m3", "A", self.now))
        self.assertEqual(self.store.observe_plus_one("group", "m4", "A", self.now + 180), token)
        self.assertTrue(self.store.reserve_plus_one("group", token, self.now + 180))
