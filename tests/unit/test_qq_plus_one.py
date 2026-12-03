import unittest

from plugins.deepark_companion.plus_one import PlusOneTracker


class PlusOneTrackerTests(unittest.TestCase):
    def setUp(self):
        self.tracker = PlusOneTracker()

    def test_requires_distinct_consecutive_messages_in_the_same_group(self):
        self.assertIsNone(self.tracker.observe("group", "m1", "A", 0))
        self.assertIsNone(self.tracker.observe("group", "m1", "A", 1))
        self.assertIsNone(self.tracker.observe("other", "m2", "A", 1))
        self.assertIsNone(self.tracker.observe("group", "m2", None, 2))
        self.assertIsNone(self.tracker.observe("group", "m3", "A", 3))
        self.assertIsNotNone(self.tracker.observe("group", "m4", "A", 4))

    def test_same_active_run_can_repeat_at_180_seconds(self):
        self.tracker.observe("group", "m1", "A", 0)
        run = self.tracker.observe("group", "m2", "A", 1)
        self.assertTrue(self.tracker.ready("group", run, 1))
        self.tracker.record_attempt("group", 1)
        self.assertIsNone(self.tracker.observe("group", "m3", "A", 180.999))
        self.assertFalse(self.tracker.ready("group", run, 180.999))
        self.assertIs(self.tracker.observe("group", "m4", "A", 181), run)
        self.assertTrue(self.tracker.ready("group", run, 181))
        self.tracker.record_attempt("group", 181)
        self.assertFalse(self.tracker.ready("group", run, 181))

    def test_inactivity_discards_the_run_without_carrying_cooldown_to_a_new_run(self):
        self.tracker.observe("group", "m1", "A", 0)
        run = self.tracker.observe("group", "m2", "A", 1)
        self.tracker.record_attempt("group", 1)
        self.tracker.expire(181)
        self.assertFalse(self.tracker.ready("group", run, 181))
        self.assertIsNone(self.tracker.observe("group", "m3", "A", 181))
        new_run = self.tracker.observe("group", "m4", "A", 182)
        self.assertIsNotNone(new_run)
        self.assertIsNot(new_run, run)
        self.assertTrue(self.tracker.ready("group", new_run, 182))

    def test_interruption_and_fresh_tracker_cannot_reuse_a_pending_run(self):
        self.tracker.observe("group", "m1", "A", 0)
        run = self.tracker.observe("group", "m2", "A", 1)
        self.assertFalse(PlusOneTracker().ready("group", run, 2))
        self.tracker.interrupt("group")
        self.assertFalse(self.tracker.ready("group", run, 2))
        self.assertIsNone(self.tracker.observe("group", "m3", "A", 3))
