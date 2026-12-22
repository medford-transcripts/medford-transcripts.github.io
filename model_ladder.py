"""
Keep the summary model ladder current by itself: grow it as models are
released, shrink it as they are retired.

WHY. MODEL_LADDER in summarize_meeting.py was hand-edited every time Google
moved: 2.5-pro retired (every run produced nothing until someone noticed),
2.5-flash retired (and, being last, made its 404 the reported cause of
failures that were really 503s), 3.5 and 3.7 turned into silent aliases of
3.6 and 3.8, and Gemini 4 shipped without the ladder knowing. Each was found
by a human weeks late. This module does the noticing.

WHAT IT CHANGES, AND WHAT IT NEVER DOES.
  * The base list in summarize_meeting.MODEL_LADDER stays the hand-written
    prior. Everything automatic lives in model_ladder.json (tracked), so a
    change is a visible diff, not a mutation of code -- and every change is
    also appended to PENDING.md and printed in the nightly log.
  * NEW MODELS: placement rule (b), Jason's call 2026-12-07. A free model of
    a NEWER GENERATION than the current top goes FIRST -- the prior is that
    the newer model is usually better, the same reasoning that put 3.8 over
    3.6 by hand. Anything else goes just above the Pro entries (Pro is never
    free on this key; see summarize_meeting), where it only adds quota.
  * THE VETO. Whatever sits at the top with no bakeoff score gets one
    STRICT summary of the bakeoff meeting (no fallback -- a fallback is how
    a 3.6 summary was once filed as hydrogen's). If it scores strictly WORSE
    than the model it displaced, it moves to just below that model. A tie
    keeps it: the rubric is four checks on one meeting, weak evidence of
    equality and not evidence against the prior.
  * RETIREMENT: a 404 / "no longer available", OR absence from the live
    model list on RETIRE_AFTER_MISSING_DAYS separate days (one flaky listing
    must not drop a model), OR answering as a different model already on the
    ladder (an alias walks the same quota bucket twice while looking like
    two). NEVER on 503 or 429: busy and out-of-allowance come back.
  * Lite, audio, image, embedding, Gemma, agent and "-latest" names are not
    candidates at all. A lite model placed first by version number would be a
    silent downgrade, which is the one rule summarize_meeting will not break;
    a "-latest" alias moves underneath us by design.

COST. A probe is one two-word request, once per new name, ever (re-checked
monthly if it was paid-only or retired). Paid-only, retired and busy answers
cost nothing against the free allowance; a successful probe costs one request
from that model's own bucket. A bakeoff is one full summary, once per model.

Run by hand:
    python model_ladder.py            # maintain now and print the ladder
    python model_ladder.py --status   # print only, no API calls
"""

import argparse
import datetime
import io
import json
import os
import re
import sys

import requests

STATE_FILE = "model_ladder.json"
PENDING_FILE = "PENDING.md"
PENDING_HEADING = "## Model ladder -- automatic changes (model_ladder.py)"

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"

# The 2026-09-14 School Committee meeting: the one with a member's written
# recap, which is what makes compare_summaries' checks possible at all.
BAKEOFF_ID = "1wG48dRbAM0"
BAKEOFF_DIR = "_summary_test"

MAX_PROBES_PER_RUN = 6
RETIRE_AFTER_MISSING_DAYS = 3
RECHECK_DAYS = 30            # paid-only / retired / alias: look again monthly
MAINTAIN_EVERY_HOURS = 20    # once a day, unless something is unfinished

# Names that are never ladder candidates. See the module docstring.
NOT_CANDIDATES = re.compile(
    r"lite|tts|image|audio|embed|live|omni|transcribe|banana|robotics|"
    r"computer|-latest|learnlm|aqa|gemma|lyria|antigravity|research|veo|imagen|"
    r"customtools")


def today():
    return datetime.date.today().isoformat()


def now_iso():
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------------------
# state

def load(path=None):
    path = path or STATE_FILE
    try:
        with io.open(path, encoding="utf-8") as fp:
            return json.load(fp)
    except (IOError, OSError, ValueError):
        return {}


def save(state, path=None):
    path = path or STATE_FILE
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="") as fp:
        json.dump(state, fp, indent=1, sort_keys=True)
    os.replace(tmp, path)


def pstate(state, provider):
    p = state.setdefault(provider, {})
    p.setdefault("models", {})      # name -> {"status": ..., "date": ..., ...}
    p.setdefault("missing", {})     # ladder entry -> [dates absent from list]
    p.setdefault("bakeoff", {})     # served id -> {"score", "hits", "date"}
    return p


def log_change(msg, pending_path=None):
    """Print it, and append it to PENDING.md under its own heading."""
    pending_path = pending_path or PENDING_FILE
    line = "- %s %s" % (today(), msg)
    print("  LADDER: " + msg)
    try:
        text = ""
        if os.path.exists(pending_path):
            with io.open(pending_path, encoding="utf-8") as fp:
                text = fp.read()
        with io.open(pending_path, "a", encoding="utf-8", newline="") as fp:
            if PENDING_HEADING not in text:
                fp.write("\n\n%s\n\nEach line is a change the summary pipeline "
                         "made to its own model ladder. State: model_ladder.json; "
                         "undo by editing that file.\n\n" % PENDING_HEADING)
            fp.write(line + "\n")
    except (IOError, OSError) as e:
        print("  (could not write %s: %s)" % (pending_path, e))


# ---------------------------------------------------------------------------
# the ladder as it stands

def version(name):
    """Generation number in a gemini id, or None. gemini-4-hydrogen -> 4.0."""
    m = re.match(r"gemini-(\d+(?:\.\d+)?)\b", name or "")
    return float(m.group(1)) if m else None


def _matches(entry, name):
    """Ladder entries are PREFIXES: "gemini-3.1-pro" is "gemini-3.1-pro-preview"."""
    return bool(entry) and (name or "").startswith(entry)


def gone(state, provider, name):
    """Is this exact name (or the ladder prefix it came from) retired/aliased?"""
    models = pstate(state, provider)["models"]
    for n, info in models.items():
        if info.get("status") in ("retired", "alias") and _matches(n, name):
            return True
    return False


def effective(base, state, provider):
    """Base ladder plus automatic additions, minus retirements, vetoes applied."""
    p = pstate(state, provider)
    models = p["models"]
    promoted = sorted((n for n, i in models.items() if i.get("status") == "promoted"),
                      key=lambda n: (version(n) or 0, models[n].get("date", "")),
                      reverse=True)
    order = promoted + [b for b in base if b not in promoted]
    appended = sorted((n for n, i in models.items() if i.get("status") == "appended"),
                      key=lambda n: -(version(n) or 0))
    pro_at = next((i for i, n in enumerate(order) if "-pro" in n), len(order))
    for n in appended:
        if n not in order:
            order.insert(pro_at, n)
            pro_at += 1
    for n, info in models.items():
        if info.get("status") != "vetoed":
            continue
        below = info.get("below")
        if n in order:
            order.remove(n)
        at = next((i for i, e in enumerate(order) if below and _matches(e, below)), None)
        if at is None:
            at = next((i for i, e in enumerate(order) if "-pro" in e), len(order)) - 1
        order.insert(at + 1, n)
    return [n for n in order if not gone(state, provider, n)]


def resolve(order, live):
    """Ladder entries -> the live ids they would request (prefix match)."""
    out = []
    for pref in order:
        if live:
            hits = sorted((m for m in live if _matches(pref, m)), key=len)
            hits = [m for m in hits if not NOT_CANDIDATES.search(m[len(pref):])]
            if hits:
                out.append(hits[0])
        else:
            out.append(pref)
    seen = set()
    return [m for m in out if not (m in seen or seen.add(m))]


# ---------------------------------------------------------------------------
# what ask() learns while working -- recorded the moment it happens

def record_retired(provider, model, reason, path=None):
    state = load(path)
    models = pstate(state, provider)["models"]
    if models.get(model, {}).get("status") == "retired":
        return
    models[model] = {"status": "retired", "date": today(), "reason": reason[:160]}
    save(state, path)
    log_change("%s retired: %s" % (model, reason[:120]))


def record_alias(provider, model, served, base, path=None):
    """model answered as `served`. Only an alias of ANOTHER ladder engine is
    dropped -- that is the case where one bucket would be walked twice."""
    state = load(path)
    order = effective(base, state, provider)
    if not any(_matches(e, served) for e in order if not _matches(e, model)):
        return
    models = pstate(state, provider)["models"]
    if models.get(model, {}).get("status") == "alias":
        return
    models[model] = {"status": "alias", "date": today(), "served_by": served}
    save(state, path)
    log_change("%s dropped: it is answered by %s, already on the ladder"
               % (model, served))


# ---------------------------------------------------------------------------
# discovery

def classify(status, body, model):
    """(verdict, detail) for a probe response.

    answers  -- 200; detail is modelVersion, what actually served it
    retired  -- 404 / NOT_FOUND
    capped   -- 429 on a FREE quota that is merely spent (quotaValue > 0)
    paid     -- 429 with no free-tier value at all (measured: neon, carbon)
    busy     -- 5xx or no response; ask again next run
    unusable -- anything else (400 on an unsupported model, 403)
    """
    if status == 200:
        return "answers", (body or {}).get("modelVersion") or model
    err = (body or {}).get("error") or {}
    msg = err.get("message") or ""
    if status == 404 or err.get("status") == "NOT_FOUND":
        return "retired", msg[:120]
    if status == 429:
        values = []
        for d in err.get("details") or []:
            for v in d.get("violations") or []:
                try:
                    values.append(int(v.get("quotaValue")))
                except (TypeError, ValueError):
                    pass
        return ("capped", msg[:80]) if any(v > 0 for v in values) else ("paid", msg[:80])
    if status >= 500:
        return "busy", msg[:80]
    return "unusable", ("%s %s" % (status, msg))[:120]


def probe(model, key, post=requests.post):
    try:
        r = post(GEMINI_URL % model, params={"key": key}, timeout=90,
                 headers={"content-type": "application/json"},
                 json={"contents": [{"parts": [{"text": "Reply with the word ok"}]}],
                       "generationConfig": {"maxOutputTokens": 256}})
    except requests.RequestException as e:
        return "busy", str(e)[:80]
    try:
        body = r.json()
    except ValueError:
        body = {}
    return classify(r.status_code, body, model)


def _due(info):
    """Should a previously-checked name be probed again?"""
    if not info:
        return True
    st = info.get("status")
    if st in ("promoted", "appended", "vetoed"):
        return False
    if st == "busy":
        return True
    try:
        last = datetime.date.fromisoformat(info.get("date", "")[:10])
    except ValueError:
        return True
    return (datetime.date.today() - last).days >= RECHECK_DAYS


def discover(base, state, provider, live, key, post=requests.post,
             max_probes=MAX_PROBES_PER_RUN):
    """Probe live names the ladder has not judged. Returns True if work remains."""
    p = pstate(state, provider)
    models = p["models"]
    order = effective(base, state, provider)
    on_ladder = set(resolve(order, live))
    todo = [m for m in live
            if m.startswith("gemini-") and not NOT_CANDIDATES.search(m)
            and m not in on_ladder and not any(_matches(e, m) for e in order)
            and _due(models.get(m))]
    probes = 0
    for m in todo:
        if probes >= max_probes:
            return True
        probes += 1
        verdict, detail = probe(m, key, post)
        print("  probe %-28s %-8s %s" % (m, verdict, detail or ""))
        if verdict == "answers" and detail != m and not detail.startswith(m):
            models[m] = {"status": "alias", "date": today(), "served_by": detail}
            continue
        if verdict in ("answers", "capped"):
            top = resolve(effective(base, state, provider), live)
            top_v = version(top[0]) if top else None
            v = version(m)
            if v is not None and (top_v is None or v > top_v):
                models[m] = {"status": "promoted", "date": today(),
                             "reason": "newer generation (%s) than %s" % (v, top[0] if top else "nothing")}
                log_change("%s added FIRST -- newer generation than %s; "
                           "bakeoff pending" % (m, top[0] if top else "nothing"))
            else:
                models[m] = {"status": "appended", "date": today()}
                log_change("%s added above the Pro entries (extra free quota)" % m)
            continue
        models[m] = {"status": verdict, "date": today(), "detail": detail}
    return any(i.get("status") == "busy" for i in models.values())


def check_missing(base, state, provider, live):
    """Retire ladder entries absent from the live list on N separate days."""
    if not live:
        return                          # a failed listing proves nothing
    p = pstate(state, provider)
    for entry in effective(base, state, provider):
        # PRESENT MEANS A USABLE MATCH, the same test resolve() applies. A bare
        # prefix test kept "gemini-3-pro" alive for ever on the strength of
        # "gemini-3-pro-image", an image model the ladder would never call.
        if resolve([entry], live):
            p["missing"].pop(entry, None)
            continue
        days = p["missing"].setdefault(entry, [])
        if today() not in days:
            days.append(today())
        if len(days) >= RETIRE_AFTER_MISSING_DAYS:
            p["models"][entry] = {"status": "retired", "date": today(),
                                  "reason": "absent from the model list on %s" % ", ".join(days)}
            p["missing"].pop(entry, None)
            log_change("%s retired: absent from Google's model list on %d days"
                       % (entry, len(days)))


# ---------------------------------------------------------------------------
# the veto

def score(summary):
    """(score, hits) on compare_summaries' checks. Higher is better.

    The student-name check counts EITHER name: "Andrea" is the transcript's
    ASR error, so a model that says it is faithfully reporting what is there.
    A vote tally is forbidden by the prompt and costs two points.
    """
    import compare_summaries as cs
    text = cs.blob(summary)
    hits = [label for label, rx, _ in cs.CHECKS if re.search(rx, text, re.I)]
    s = sum(1 for h in hits if not h.startswith("vote"))
    if any(h.startswith("vote") for h in hits):
        s -= 2
    return s, hits


def _existing_bakeoff(served, bakeoff_dir=None):
    bakeoff_dir = bakeoff_dir or BAKEOFF_DIR   # at call time, so a test can redirect it
    if not os.path.isdir(bakeoff_dir):
        return None
    for fn in sorted(os.listdir(bakeoff_dir)):
        if not fn.endswith(".json"):
            continue
        try:
            with io.open(os.path.join(bakeoff_dir, fn), encoding="utf-8") as fp:
                d = json.load(fp)
        except (IOError, OSError, ValueError):
            continue
        if d.get("video_id") in (None, BAKEOFF_ID) and \
                (d.get("model_version") or d.get("model")) == served:
            return d
    return None


def bakeoff_score(sm, state, provider, model, video_data):
    """Score for `model`, running one strict summary if there is none yet.
    Returns None if the model would not answer now (try again next run)."""
    p = pstate(state, provider)
    if model in p["bakeoff"]:
        return p["bakeoff"][model]["score"]
    d = _existing_bakeoff(model)
    if d is None:
        os.makedirs(BAKEOFF_DIR, exist_ok=True)
        dest = os.path.join(BAKEOFF_DIR, model + ".json")
        print("  bakeoff: %s on %s (strict, no fallback)" % (model, BAKEOFF_ID))
        try:
            d = sm.summarize(BAKEOFF_ID, model, False, True, video_data, dest,
                             strict=True)
        except Exception as e:
            print("  bakeoff: %s did not answer (%s); next run"
                  % (model, " ".join(str(e).split())[:100]))
            return None
        if not d:
            return None
        served = d.get("model_version") or d.get("model")
        if served != model:
            # strict mode stops a FALLBACK, not a silent server-side alias
            print("  bakeoff: %s was answered by %s; not scoring it" % (model, served))
            os.remove(dest)
            return None
    s, hits = score(d)
    p["bakeoff"][model] = {"score": s, "hits": hits, "date": today()}
    return s


def veto(sm, base, state, provider, live, video_data):
    """Bakeoff the top model if it has no score; demote it if strictly worse.
    Returns True if the bakeoff is still outstanding."""
    order = effective(base, state, provider)
    ids = resolve(order, live)
    if len(ids) < 2:
        return False
    top, ref = ids[0], ids[1]
    p = pstate(state, provider)
    if top in p["bakeoff"]:
        return False
    ref_s = bakeoff_score(sm, state, provider, ref, video_data)
    if ref_s is None:
        return True
    top_s = bakeoff_score(sm, state, provider, top, video_data)
    if top_s is None:
        return True
    if top_s < ref_s:
        entry = next(e for e in order if _matches(e, top))
        p["models"][entry] = {"status": "vetoed", "date": today(), "below": ref,
                              "reason": "bakeoff %d < %s's %d" % (top_s, ref, ref_s)}
        log_change("%s moved below %s: bakeoff score %d vs %d (%s vs %s)"
                   % (top, ref, top_s, ref_s, p["bakeoff"][top]["hits"],
                      p["bakeoff"][ref]["hits"]))
    else:
        log_change("%s keeps the top: bakeoff score %d vs %s's %d"
                   % (top, top_s, ref, ref_s))
    return False


# ---------------------------------------------------------------------------

def maintain(sm, provider="gemini", force=False, path=None, video_data=None):
    """Discovery, retirement-by-absence and the veto. Never raises: a run
    that a stale ladder would have completed must not die here."""
    if provider != "gemini":
        return            # the others are paid; nothing to discover for free
    try:
        state = load(path)
        p = pstate(state, provider)
        last = p.get("last_maintenance")
        if not force and last and not p.get("unfinished"):
            age = datetime.datetime.now() - datetime.datetime.fromisoformat(last)
            if age < datetime.timedelta(hours=MAINTAIN_EVERY_HOURS):
                return
        key = sm.api_key(provider)
        base = sm.MODEL_LADDER[provider]
        live = sm.list_models(provider, key)
        if not live:
            print("  ladder maintenance skipped: model list unavailable")
            return
        print("ladder maintenance (%s, %d models listed)" % (provider, len(live)))
        check_missing(base, state, provider, live)
        more = discover(base, state, provider, live, key)
        save(state, path)
        if video_data is None:
            import utils
            video_data = utils.get_video_data()
        more = veto(sm, base, state, provider, live, video_data) or more
        p["last_maintenance"] = now_iso()
        p["unfinished"] = bool(more)
        save(state, path)
        print("  ladder now: %s" % " > ".join(resolve(effective(base, state, provider), live)))
    except Exception as e:
        print("  ladder maintenance FAILED (%s); using the ladder as it stands"
              % str(e)[:160])


def status(sm, provider="gemini", path=None):
    state = load(path)
    p = pstate(state, provider)
    base = sm.MODEL_LADDER[provider]
    print("base (summarize_meeting.py): %s" % ", ".join(base))
    print("effective:                   %s" % ", ".join(effective(base, state, provider)))
    for n, info in sorted(p["models"].items()):
        print("  %-28s %-9s %s" % (n, info.get("status"),
                                    info.get("reason") or info.get("served_by")
                                    or info.get("detail") or ""))
    for n, b in sorted(p["bakeoff"].items()):
        print("  bakeoff %-20s score %d  %s" % (n, b["score"], ", ".join(b["hits"])))
    print("last maintenance: %s%s" % (p.get("last_maintenance"),
                                      " (unfinished)" if p.get("unfinished") else ""))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true", help="print only; no API calls")
    ap.add_argument("--provider", default="gemini")
    args = ap.parse_args()
    import summarize_meeting
    if not args.status:
        maintain(summarize_meeting, args.provider, force=True)
    status(summarize_meeting, args.provider)
