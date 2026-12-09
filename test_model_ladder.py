"""The model ladder must grow with new models and shrink with retired ones --
and never promote a downgrade, never retire on a busy signal.

Run:  python -m pytest test_model_ladder.py -q

No network: Google is replaced by a fake that answers the way the real API
did when probed on 2026-12-07.
"""
import json
import os
import tempfile
import unittest

import model_ladder as ml

BASE = ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash",
        "gemini-3-flash", "gemini-3.1-pro", "gemini-3-pro"]

LIVE = ["gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.5-flash-lite",
        "gemini-3-flash-preview", "gemini-3.1-pro-preview",
        "gemini-3.1-flash-lite", "gemini-3.5-flash", "gemini-3.6-flash",
        "gemini-3.7-flash", "gemini-3.8-flash", "gemini-4-argon",
        "gemini-4-carbon", "gemini-4-hydrogen", "gemini-4-neon",
        "gemini-flash-latest", "gemini-omni-1.2-flash", "gemma-4-31b-it",
        "gemini-3.5-transcribe",
        # listed, and a prefix match for the retired "gemini-3-pro" -- but an
        # image model, so it must not keep that entry alive
        "gemini-3-pro-image", "gemini-3-pro-image-preview"]


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


def paid429():
    return Resp(429, {"error": {"status": "RESOURCE_EXHAUSTED", "message": "quota",
                                "details": [{"@type": "QuotaFailure", "violations": [
                                    {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}})


def capped429():
    return Resp(429, {"error": {"status": "RESOURCE_EXHAUSTED", "message": "quota",
                                "details": [{"@type": "QuotaFailure", "violations": [
                                    {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                                     "quotaValue": "20"}]}]}})


def gone404():
    return Resp(404, {"error": {"status": "NOT_FOUND",
                                "message": "no longer available to new users"}})


# what each name did when actually probed
MEASURED = {
    "gemini-2.5-pro": gone404, "gemini-2.5-flash": gone404,
    "gemini-3.5-flash": lambda: Resp(200, {"modelVersion": "gemini-3.6-flash"}),
    "gemini-3.7-flash": lambda: Resp(200, {"modelVersion": "gemini-3.8-flash"}),
    "gemini-4-argon": gone404, "gemini-4-carbon": paid429, "gemini-4-neon": paid429,
}


class FakeGoogle:
    def __init__(self, table):
        self.table, self.asked = table, []

    def __call__(self, url, **kw):
        model = url.split("/models/")[1].split(":")[0]
        self.asked.append(model)
        return self.table[model]()


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._state, self._pending = ml.STATE_FILE, ml.PENDING_FILE
        ml.STATE_FILE = os.path.join(self.dir, "model_ladder.json")
        ml.PENDING_FILE = os.path.join(self.dir, "PENDING.md")

    def tearDown(self):
        ml.STATE_FILE, ml.PENDING_FILE = self._state, self._pending

    def pending(self):
        if not os.path.exists(ml.PENDING_FILE):
            return ""
        return open(ml.PENDING_FILE, encoding="utf-8").read()


class Classify(unittest.TestCase):
    def test_measured_responses(self):
        self.assertEqual(ml.classify(200, {"modelVersion": "x"}, "x"), ("answers", "x"))
        self.assertEqual(ml.classify(404, gone404()._body, "m")[0], "retired")
        self.assertEqual(ml.classify(429, paid429()._body, "m")[0], "paid")
        self.assertEqual(ml.classify(429, capped429()._body, "m")[0], "capped")
        self.assertEqual(ml.classify(503, {}, "m")[0], "busy")
        self.assertEqual(ml.classify(400, {}, "m")[0], "unusable")

    def test_version(self):
        self.assertEqual(ml.version("gemini-4-hydrogen"), 4.0)
        self.assertEqual(ml.version("gemini-3.8-flash"), 3.8)
        self.assertIsNone(ml.version("gemini-flash-latest"))


class Discover(Tmp):
    def test_first_run_on_todays_list(self):
        """Exactly the verdicts reached by hand today, with nothing promoted."""
        state = {}
        fake = FakeGoogle(MEASURED)
        ml.discover(BASE, state, "gemini", LIVE, "k", post=fake, max_probes=20)
        models = state["gemini"]["models"]
        self.assertEqual(models["gemini-3.5-flash"]["status"], "alias")
        self.assertEqual(models["gemini-3.7-flash"]["status"], "alias")
        self.assertEqual(models["gemini-4-argon"]["status"], "retired")
        self.assertEqual(models["gemini-4-neon"]["status"], "paid")
        self.assertEqual(models["gemini-4-carbon"]["status"], "paid")
        # never even asked about: lite, -latest, omni, gemma, transcribe,
        # and anything already on the ladder
        for m in ("gemini-2.5-flash-lite", "gemini-3.1-flash-lite", "gemini-flash-latest",
                  "gemini-omni-1.2-flash", "gemma-4-31b-it", "gemini-3.5-transcribe",
                  "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3-flash-preview"):
            self.assertNotIn(m, fake.asked)
        self.assertEqual(ml.effective(BASE, state, "gemini"), BASE)

    def test_newer_generation_goes_first(self):
        state = {}
        table = dict(MEASURED)
        table["gemini-5-flash"] = lambda: Resp(200, {"modelVersion": "gemini-5-flash"})
        ml.discover(BASE, state, "gemini", LIVE + ["gemini-5-flash"], "k",
                    post=FakeGoogle(table), max_probes=20)
        self.assertEqual(ml.effective(BASE, state, "gemini")[0], "gemini-5-flash")
        self.assertIn("gemini-5-flash added FIRST", self.pending())

    def test_capped_free_model_still_counts_as_free(self):
        state = {}
        table = dict(MEASURED)
        table["gemini-5-flash"] = capped429
        ml.discover(BASE, state, "gemini", LIVE + ["gemini-5-flash"], "k",
                    post=FakeGoogle(table), max_probes=20)
        self.assertEqual(ml.effective(BASE, state, "gemini")[0], "gemini-5-flash")

    def test_older_generation_goes_above_pro_not_first(self):
        state = {}
        table = dict(MEASURED)
        table["gemini-3.9-flash"] = lambda: Resp(200, {"modelVersion": "gemini-3.9-flash"})
        ml.discover(BASE, state, "gemini", LIVE + ["gemini-3.9-flash"], "k",
                    post=FakeGoogle(table), max_probes=20)
        eff = ml.effective(BASE, state, "gemini")
        self.assertEqual(eff[0], "gemini-4-hydrogen")
        self.assertEqual(eff.index("gemini-3.9-flash"), eff.index("gemini-3.1-pro") - 1)

    def test_lite_is_never_promoted_even_if_newer(self):
        state = {}
        fake = FakeGoogle(MEASURED)
        ml.discover(BASE, state, "gemini", LIVE + ["gemini-6-flash-lite"], "k",
                    post=fake, max_probes=20)
        self.assertNotIn("gemini-6-flash-lite", fake.asked)

    def test_busy_is_retried_and_not_judged(self):
        state = {}
        table = dict(MEASURED)
        table["gemini-5-flash"] = lambda: Resp(503, {})
        more = ml.discover(BASE, state, "gemini", LIVE + ["gemini-5-flash"], "k",
                           post=FakeGoogle(table), max_probes=20)
        self.assertTrue(more)
        self.assertEqual(state["gemini"]["models"]["gemini-5-flash"]["status"], "busy")
        self.assertNotIn("gemini-5-flash", ml.effective(BASE, state, "gemini"))
        # next run asks again
        fake = FakeGoogle(dict(table, **{"gemini-5-flash": lambda: Resp(200, {"modelVersion": "gemini-5-flash"})}))
        ml.discover(BASE, state, "gemini", LIVE + ["gemini-5-flash"], "k", post=fake, max_probes=20)
        self.assertIn("gemini-5-flash", fake.asked)
        self.assertNotIn("gemini-4-neon", fake.asked)   # judged; not due for 30 days

    def test_probe_budget(self):
        state = {}
        fake = FakeGoogle(MEASURED)
        more = ml.discover(BASE, state, "gemini", LIVE, "k", post=fake, max_probes=2)
        self.assertEqual(len(fake.asked), 2)
        self.assertTrue(more)


class Retire(Tmp):
    def test_absent_three_days_retires_prefix_entry(self):
        state = {}
        days = iter(["2026-12-07", "2026-12-07", "2026-12-08", "2026-12-09"])
        real = ml.today
        try:
            for _ in range(4):
                d = next(days)
                ml.today = lambda d=d: d
                ml.check_missing(BASE, state, "gemini", LIVE)
                if d != "2026-12-09":
                    self.assertIn("gemini-3-pro", ml.effective(BASE, state, "gemini"))
        finally:
            ml.today = real
        eff = ml.effective(BASE, state, "gemini")
        self.assertNotIn("gemini-3-pro", eff)
        # and nothing that IS listed was touched
        self.assertIn("gemini-3-flash", eff)
        self.assertIn("gemini-3.1-pro", eff)

    def test_empty_listing_retires_nothing(self):
        state = {}
        for _ in range(5):
            ml.check_missing(BASE, state, "gemini", [])
        self.assertEqual(ml.effective(BASE, state, "gemini"), BASE)

    def test_404_while_working_is_permanent(self):
        ml.record_retired("gemini", "gemini-3.6-flash", "gemini 404: no longer available")
        state = ml.load()
        self.assertNotIn("gemini-3.6-flash", ml.effective(BASE, state, "gemini"))
        self.assertIn("gemini-3.6-flash retired", self.pending())

    def test_alias_of_a_ladder_engine_is_dropped(self):
        base = ["gemini-3.7-flash", "gemini-3.8-flash", "gemini-3.6-flash"]
        ml.record_alias("gemini", "gemini-3.7-flash", "gemini-3.8-flash", base)
        self.assertEqual(ml.effective(base, ml.load(), "gemini"),
                         ["gemini-3.8-flash", "gemini-3.6-flash"])

    def test_alias_to_something_off_the_ladder_is_kept(self):
        """Then it is the only way to reach that engine; keep it."""
        base = ["gemini-3.7-flash", "gemini-3.6-flash"]
        ml.record_alias("gemini", "gemini-3.7-flash", "gemini-3.8-flash", base)
        self.assertEqual(ml.effective(base, ml.load(), "gemini"), base)


class Veto(Tmp):
    def test_strictly_worse_moves_below_the_displaced_model(self):
        state = {"gemini": {"models": {"gemini-4-hydrogen": {
            "status": "vetoed", "below": "gemini-3.8-flash"}}}}
        eff = ml.effective(BASE, state, "gemini")
        self.assertEqual(eff[:3], ["gemini-3.8-flash", "gemini-4-hydrogen", "gemini-3.6-flash"])

    def test_veto_runs_strict_and_scores(self):
        calls = []

        class SM:
            @staticmethod
            def summarize(yt_id, model, dry, force, vd, dest, strict=False):
                calls.append((model, strict))
                said = {"gemini-4-hydrogen": "Approved the goals.",
                        "gemini-3.8-flash": "Fallon presented; Andrea spoke."}[model]
                return {"video_id": yt_id, "model": model, "overview": said, "items": []}

        real = ml.BAKEOFF_DIR
        ml.BAKEOFF_DIR = os.path.join(self.dir, "bake")
        try:
            state = {}
            more = ml.veto(SM, BASE, state, "gemini", LIVE, {})
        finally:
            ml.BAKEOFF_DIR = real
        self.assertFalse(more)
        self.assertTrue(all(strict for _, strict in calls))
        self.assertEqual(ml.effective(BASE, state, "gemini")[0], "gemini-3.8-flash")
        self.assertIn("moved below gemini-3.8-flash", self.pending())

    def test_a_tie_keeps_the_newer_model(self):
        class SM:
            @staticmethod
            def summarize(yt_id, model, dry, force, vd, dest, strict=False):
                return {"video_id": yt_id, "model": model,
                        "overview": "Fallon presented; Andrea spoke.", "items": []}

        real = ml.BAKEOFF_DIR
        ml.BAKEOFF_DIR = os.path.join(self.dir, "bake")
        try:
            state = {}
            ml.veto(SM, BASE, state, "gemini", LIVE, {})
        finally:
            ml.BAKEOFF_DIR = real
        self.assertEqual(ml.effective(BASE, state, "gemini")[0], "gemini-4-hydrogen")

    def test_busy_bakeoff_is_left_for_next_run(self):
        class SM:
            @staticmethod
            def summarize(*a, **k):
                raise RuntimeError("gemini 503: high demand")

        real = ml.BAKEOFF_DIR
        ml.BAKEOFF_DIR = os.path.join(self.dir, "bake")
        try:
            state = {}
            self.assertTrue(ml.veto(SM, BASE, state, "gemini", LIVE, {}))
        finally:
            ml.BAKEOFF_DIR = real
        self.assertEqual(ml.effective(BASE, state, "gemini")[0], "gemini-4-hydrogen")

    def test_tally_is_penalised(self):
        s, hits = ml.score({"overview": "Fallon. The vote passed 5-2.", "items": []})
        self.assertEqual(s, -1)


class Candidates(Tmp):
    def test_summarize_meeting_uses_the_effective_ladder(self):
        import summarize_meeting as sm
        ml.record_retired("gemini", "gemini-3.8-flash", "404")
        sm._MODEL_CACHE["gemini"] = LIVE
        sm._WINNER.pop("gemini", None)
        try:
            got = sm.candidates("gemini", key="k")
        finally:
            sm._MODEL_CACHE.pop("gemini", None)
        self.assertEqual(got[0], "gemini-4-hydrogen")
        self.assertNotIn("gemini-3.8-flash", got)
        self.assertIn("gemini-3-flash-preview", got)
        # an explicit request is still honoured, for bakeoffs
        sm._MODEL_CACHE["gemini"] = LIVE
        try:
            self.assertEqual(sm.candidates("gemini-3.8-flash", key="k")[0], "gemini-3.8-flash")
        finally:
            sm._MODEL_CACHE.pop("gemini", None)


if __name__ == "__main__":
    unittest.main()
