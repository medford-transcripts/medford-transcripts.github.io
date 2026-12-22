"""Names from speech go to the right person and the right file, and a push
survives someone else having pushed first.

Run:  python -m unittest test_identify_and_publish
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

import identify_from_text as ift
import utils

HERE, OTHER = "2026-01-02_AAAAAAAAAAA", "2026-01-01_BBBBBBBBBBB"


class InTmp(unittest.TestCase):
    def setUp(self):
        self.cwd, self.tmp = os.getcwd(), tempfile.mkdtemp()
        os.chdir(self.tmp)

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)


class Household(unittest.TestCase):
    def test_the_modules_own_assertions(self):
        self.assertFalse(ift.self_test())

    def test_two_at_an_address_vouch_for_neither_surname(self):
        two = ["Alice Smith", "Kathleen Kent"]
        self.assertIsNone(ift.match("Kathleen Foster", two, vouched=two))

    def test_one_at_an_address_still_fixes_a_mangled_surname(self):
        one = ["Betty Crowell"]
        self.assertEqual(ift.match("Betty Rowe", one, vouched=one)[0], one[0])


class NamedAtHome(InTmp):
    def write(self, d, ids, srt=""):
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "speaker_ids.json"), "w") as fp:
            json.dump(ids, fp)
        with open(os.path.join(d, d + ".srt"), "w") as fp:
            fp.write(srt)

    def ids(self, d):
        with open(os.path.join(d, "speaker_ids.json")) as fp:
            return json.load(fp)

    def run_it(self, here, other):
        srt = ("1\n00:00:00,000 --> 00:00:02,000\n"
               "[SPEAKER_00]: My name is Pat Example.\n")
        self.write(HERE, here, srt)
        self.write(OTHER, other)
        real = utils.body_roster
        utils.body_roster = lambda *_: ["Pat Example", "Sam Sample"]
        try:
            return ift.apply_to_meeting(HERE, {}, apply=True, parcels=ift.Parcels("none"))
        finally:
            utils.body_roster = real

    def test_a_raw_cluster_is_named_here(self):
        self.assertIn("SPEAKER_00", self.run_it({"SPEAKER_00": "SPEAKER_00"}, {}))
        self.assertEqual(self.ids(HERE)["SPEAKER_00"], "Pat Example")

    def test_a_placeholder_is_named_at_its_home_and_kept(self):
        ref = "BBBBBBBBBBB_SPEAKER_07"
        self.run_it({"SPEAKER_00": ref}, {"SPEAKER_07": "SPEAKER_07"})
        self.assertEqual(self.ids(HERE)["SPEAKER_00"], ref)
        self.assertEqual(self.ids(OTHER)["SPEAKER_07"], "Pat Example")

    def test_a_home_that_already_has_a_name_is_left_alone(self):
        got = self.run_it({"SPEAKER_00": "BBBBBBBBBBB_SPEAKER_07"},
                          {"SPEAKER_07": "Someone Else"})
        self.assertEqual(got, {})
        self.assertEqual(self.ids(OTHER)["SPEAKER_07"], "Someone Else")


class Publish(InTmp):
    def git(self, d, *a):
        return subprocess.run(["git", "-C", d] + list(a), check=True,
                              capture_output=True, text=True).stdout.strip()

    def put(self, d, name, text):
        with open(os.path.join(d, name), "w") as fp:
            fp.write(text)

    def setUp(self):
        super().setUp()
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", "hub"], check=True)
        for d in ("ours", "theirs"):
            subprocess.run(["git", "clone", "-q", "hub", d], check=True, capture_output=True)
            self.git(d, "config", "user.email", "t@example.com")
            self.git(d, "config", "user.name", "t")
            self.git(d, "config", "core.autocrlf", "false")
            if d == "ours":
                self.git(d, "checkout", "-q", "-B", "main")
                for f in ("page", "source", "shared"):
                    self.put(d, f, "one\n")
                self.git(d, "add", ".")
                self.git(d, "commit", "-qm", "base")
                self.git(d, "push", "-q", "origin", "main")

    def they_push(self, name):
        self.put("theirs", name, "theirs\n")
        self.git("theirs", "add", ".")
        self.git("theirs", "commit", "-qm", "theirs")
        self.git("theirs", "push", "-q", "origin", "main")

    def publish(self):
        self.put("ours", "page", "two\n")
        os.chdir("ours")
        try:
            return utils.git_publish(["page"], "add video")
        finally:
            os.chdir(self.tmp)

    def read(self, name):
        with open(os.path.join("ours", name)) as fp:
            return fp.read()

    def test_lands_with_a_dirty_tree_after_someone_else_pushed(self):
        self.they_push("shared")
        self.put("ours", "source", "half-finished\n")
        self.assertTrue(self.publish())
        self.assertEqual(self.read("shared"), "theirs\n")
        self.assertEqual(self.read("source"), "half-finished\n")

    def test_a_clash_stops_loudly_and_loses_nothing(self):
        self.they_push("page")
        self.put("ours", "source", "half-finished\n")
        self.assertFalse(self.publish())
        self.assertEqual(self.read("page"), "two\n")
        self.assertEqual(self.read("source"), "half-finished\n")
        self.assertFalse(os.path.exists("ours/.git/MERGE_HEAD"))


if __name__ == "__main__":
    unittest.main()
