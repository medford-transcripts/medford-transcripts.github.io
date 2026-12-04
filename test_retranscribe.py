"""Re-transcription must never put a name on the wrong voice, nor loop forever.

Run:  python -m pytest test_retranscribe.py -q
"""
import json
import os
import tempfile
import unittest

import retranscribe as r
import utils


class CarryNames(unittest.TestCase):
    OLD = [(0, 100, "SPEAKER_00"), (100, 200, "SPEAKER_01"), (200, 300, "SPEAKER_02")]
    IDS = {"SPEAKER_00": "Ann", "SPEAKER_01": "Bob", "SPEAKER_02": "SPEAKER_02"}

    def test_names_follow_the_voice_not_the_number(self):
        new = [(0, 99, "SPEAKER_01"), (101, 199, "SPEAKER_00"), (200, 300, "SPEAKER_02")]
        ids, prov = r.carry_names(new, self.OLD, self.IDS, {"SPEAKER_00": {"source": "manual"}})
        self.assertEqual(ids, {"SPEAKER_01": "Ann", "SPEAKER_00": "Bob", "SPEAKER_02": "SPEAKER_02"})
        self.assertEqual(prov["SPEAKER_01"]["source"], "manual")
        self.assertEqual(prov["SPEAKER_00"]["source"], "unknown")

    def test_a_mixed_cluster_stays_unnamed(self):
        ids, _ = r.carry_names([(50, 150, "SPEAKER_00")], self.OLD, self.IDS, {})
        self.assertEqual(ids, {"SPEAKER_00": "SPEAKER_00"})

    def test_named_voice_merged_with_unnamed_stays_unnamed(self):
        ids, _ = r.carry_names([(150, 250, "SPEAKER_07")], self.OLD, self.IDS, {})
        self.assertEqual(ids["SPEAKER_07"], "SPEAKER_07")

    def test_too_little_speech_stays_unnamed(self):
        ids, _ = r.carry_names([(0, 5, "SPEAKER_00")], self.OLD, self.IDS, {})
        self.assertEqual(ids["SPEAKER_00"], "SPEAKER_00")

    def test_person_split_across_old_clusters_is_one_label(self):
        ids, prov = r.carry_names([(0, 200, "SPEAKER_00")], self.OLD,
                                  {"SPEAKER_00": "Ann", "SPEAKER_01": "Ann"},
                                  {"SPEAKER_00": {"source": "manual"}})
        self.assertEqual(ids["SPEAKER_00"], "Ann")
        self.assertEqual(prov["SPEAKER_00"]["source"], "unknown")

    def test_no_overlap_is_unnamed(self):
        ids, _ = r.carry_names([(900, 990, "SPEAKER_00")], self.OLD, self.IDS, {})
        self.assertEqual(ids["SPEAKER_00"], "SPEAKER_00")


class Files(unittest.TestCase):
    BASE = "2024-01-01_abcdefghijk"

    def setUp(self):
        self.was = os.getcwd()
        self.tmp = tempfile.TemporaryDirectory()
        os.chdir(self.tmp.name)
        os.makedirs(self.BASE)
        with open(os.path.join(self.BASE, self.BASE + ".srt"), "w") as fp:
            fp.write("1\n00:00:00,000 --> 00:01:00,000\n[SPEAKER_05]: hello\n\n")
        with open(os.path.join(self.BASE, "speaker_ids.json"), "w") as fp:
            json.dump({"SPEAKER_05": "Ann"}, fp)
        open(os.path.join(self.BASE, self.BASE + ".srt.orig"), "w").close()
        self.vd = {"abcdefghijk": {"upload_date": "2024-01-01"}}

    def tearDown(self):
        os.chdir(self.was)
        self.tmp.cleanup()

    def why(self, manual=False, refs=None):
        return r.eligible("abcdefghijk", self.vd, lambda y: manual, refs or {})

    def test_eligibility(self):
        self.assertIsNone(self.why())
        self.assertEqual(self.why(manual=True), "hand-corrected")
        self.assertIsNotNone(self.why(refs={"abcdefghijk": 1}))
        open(os.path.join(self.BASE, "model.pkl"), "w").close()
        self.assertEqual(self.why(), "already has model.pkl")

    def test_a_failing_meeting_is_given_up_on(self):
        for _ in range(r.MAX_ATTEMPTS):
            self.assertIsNone(self.why())
            r.begin(self.BASE)
        self.assertIn("failed", self.why())

    def test_retry_carries_from_the_original_not_the_half_done_one(self):
        r.begin(self.BASE)
        with open(os.path.join(self.BASE, "speaker_ids.json"), "w") as fp:
            json.dump({"SPEAKER_05": "WRONG"}, fp)
        r.begin(self.BASE)
        ids = r.install_names(self.BASE, {"segments": [
            {"start": 0, "end": 60, "speaker": "SPEAKER_00"},
            {"start": 61, "end": 62}]})
        self.assertEqual(ids, {"SPEAKER_00": "Ann"})
        self.assertFalse(os.path.exists(os.path.join(self.BASE, self.BASE + ".srt.orig")))


class Order(unittest.TestCase):
    def test_backseat_is_really_last(self):
        data = {"recent_backseat": {"date": "2026-11-01", "backseat": True},
                "ancient": {"date": "2014-01-01"},
                "recent": {"date": "2026-11-01"}}
        saved = {}
        get, save = utils.get_video_data, utils.save_video_data
        utils.get_video_data, utils.save_video_data = (lambda: data), saved.update
        try:
            utils.update_priority(newest=True)
        finally:
            utils.get_video_data, utils.save_video_data = get, save
        self.assertEqual(list(saved), ["recent", "ancient", "recent_backseat"])


if __name__ == "__main__":
    unittest.main()
