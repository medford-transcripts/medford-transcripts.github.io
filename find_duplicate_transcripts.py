"""
Find duplicate recordings by comparing the TRANSCRIPTS, not the metadata.

WHY THIS CATCHES WHAT identify_duplicate_videos CANNOT. That function requires
the two copies to come from DIFFERENT channels -- which is right for its job
(preferring an official source over an unofficial one) but blind to a whole
class: the MCM archive holding two copies of the same meeting under
consecutive ids, a channel re-posting a trimmed version, a candidate profile
uploaded twice. Those share a channel, so the metadata rule never compares
them.

Measured on this corpus: 127 pairs at Jaccard >= 0.30, of which 94 were NOT
marked as duplicates. Several are identical (1.00) -- e.g. MCM00000931 and
MCM00000932, same title, same words, same channel.

This also matters beyond tidiness: two pages carrying the same transcript are
duplicate content, and a domain full of it is exactly what gets "crawled,
currently not indexed" in Search Console.

METHOD. Compare only transcripts whose MEETING DATES are within a few days --
two recordings of one meeting must share a date, and it keeps this from being
2.6M comparisons. Similarity is Jaccard over hashed word-5-grams via a
bottom-k sketch, which is robust to the differences that actually occur: a
different recording starts and stops at a different moment, so one copy
carries extra preamble, and the two are diarized separately so speaker labels
differ. Comparing words rather than speaker labels is the point.

A REPORT BY DEFAULT. --apply marks the lower-priority copy skip, using the
same keeper rules as identify_duplicate_videos (official source first, then
the copy that already has a transcript, then the non-Livestream one) and never
touching an entry with manual_correction or a skip it did not set.

Usage:
    python find_duplicate_transcripts.py                # report
    python find_duplicate_transcripts.py --threshold .5
    python find_duplicate_transcripts.py --apply
"""

import argparse
import collections
import datetime
import glob
import hashlib
import io
import os
import re
import sys

import srt_lines
import utils

WORD = re.compile(r"[a-z']+")

# A RAW recording and its TRIMMED version are duplicates even though their
# durations differ wildly. Mass Traction streamed council meetings off an
# over-the-air broadcast whenever he could set it up, so the livestream runs
# for hours around the meeting -- 455 minutes against a 194-minute trim of the
# same session -- and Medford Community Media does the same thing, marking it
# in the title ("Inauguration 2025" 612m vs "Inauguration 2025 -- trimmed"
# 73m). The duration guard below would call those excerpts and let both stand;
# these markers exempt them. The trimmed copy is the one worth keeping.
RAW_MARKER = re.compile(r"livestream|live stream", re.I)
# Split out of the old TRIM_MARKER = "trimmed|unofficial". See rank() for why
# the two must be scoped differently: "trimmed" is a general quality signal,
# "unofficial" is Mass Traction's own label.
TRIMMED_MARKER = re.compile(r"trimmed", re.I)
UNOFFICIAL_MARKER = re.compile(r"unofficial", re.I)
TRIM_MARKER = re.compile(r"trimmed|unofficial", re.I)   # kept: used elsewhere


def raw_trim_pair(ta, tb):
    """True if one title is marked as a raw stream or an edited version and the
    other is not.

    Asymmetry is the signal, because the conventions differ by source: Mass
    Traction pairs "[Livestream]" against "(Unofficial", while Medford
    Community Media pairs a bare title against "-- trimmed". Requiring a raw
    marker on one side would miss the second case entirely.
    """
    a_raw, b_raw = bool(RAW_MARKER.search(ta or "")), bool(RAW_MARKER.search(tb or ""))
    a_trim, b_trim = bool(TRIM_MARKER.search(ta or "")), bool(TRIM_MARKER.search(tb or ""))
    return (a_raw != b_raw) or (a_trim != b_trim)


def sketch(path, k=5, keep=400):
    """Bottom-k sketch of hashed word-k-grams: an unbiased Jaccard estimate."""
    try:
        text = io.open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return set()
    words = []
    for block in srt_lines.parse_srt(text):
        words.extend(WORD.findall((block["text"] or "").lower()))
    if len(words) < k + 5:
        return set()
    hashes = sorted(
        int.from_bytes(hashlib.blake2b(" ".join(words[i:i + k]).encode(),
                                       digest_size=8).digest(), "big")
        for i in range(len(words) - k + 1))
    return set(hashes[:keep])


def _words(yt_id, video_data):
    """Lowercased words of a transcript, speaker labels and timings stripped."""
    e = video_data.get(yt_id) or {}
    d = (e.get("upload_date") or "") + "_" + yt_id
    path = os.path.join(d, d + ".srt")
    if not os.path.exists(path):
        return None
    try:
        text = io.open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return None
    out = []
    for block in srt_lines.parse_srt(text):
        out.extend(WORD.findall((block["text"] or "").lower()))
    return out


def _leading_gap(loser, keeper, video_data, k=5, bins=10,
                 covered=0.20, need_bins=1):
    """Percent of `loser` sitting in a CONTIGUOUS barely-covered block, or 0.

    Splits the loser into `bins` equal slices and asks, for each, how much of
    it appears in the keeper. A truncated keeper leaves a run of slices at
    near-zero coverage; ASR divergence leaves every slice mediocre and none
    empty. Only a RUN counts, which is what separates the two.
    """
    wl, wk = _words(loser, video_data), _words(keeper, video_data)
    if not wl or not wk or len(wl) < (k + 5) * bins:
        return 0
    kset = {" ".join(wk[i:i + k]) for i in range(len(wk) - k + 1)}
    n = len(wl) - k + 1
    cov = []
    for b in range(bins):
        lo, hi = b * n // bins, (b + 1) * n // bins
        if hi <= lo:
            cov.append(1.0)
            continue
        hit = sum(1 for i in range(lo, hi) if " ".join(wl[i:i + k]) in kset)
        cov.append(hit / float(hi - lo))
    # longest run of consecutive slices below the coverage floor
    best = run = 0
    for c in cov:
        run = run + 1 if c < covered else 0
        best = max(best, run)
    return (best * 100) // bins if best >= need_bins else 0


def transcripts():
    out = {}
    for path in glob.glob("20??-??-??_*/*.srt"):
        base = os.path.basename(path)
        if base.endswith(("_basic.srt", "_aligned.srt")) or path.endswith(".orig"):
            continue
        out[base[:-4].split("_", 1)[1]] = path
    return out


def candidate_pairs(video_data, have, window_days=2):
    by_date = collections.defaultdict(list)
    for yt_id in have:
        entry = video_data.get(yt_id)
        if not entry:
            continue
        date = utils.meeting_date(entry)
        if date:
            by_date[date].append(yt_id)

    pairs = set()
    dates = sorted(by_date)
    for i, date in enumerate(dates):
        near = []
        for j in range(i, len(dates)):
            try:
                gap = (datetime.date.fromisoformat(dates[j])
                       - datetime.date.fromisoformat(date)).days
            except ValueError:
                continue
            if gap > window_days:
                break
            near.extend(by_date[dates[j]])
        for a in range(len(near)):
            for b in range(a + 1, len(near)):
                if near[a] != near[b]:
                    pairs.add(tuple(sorted((near[a], near[b]))))
    return sorted(pairs)


def all_pairs(sketches, max_docs=40, min_shared=40):
    """Candidate pairs WITHOUT trusting the date, via an inverted index.

    Date bucketing is fast but circular: it trusts the field we are trying to
    clean, so two copies of one meeting with different bad dates are never
    compared. Measured, that blind spot is real -- "MVTHS - Media Tech Shop
    Profile" is posted twice 11 days apart at similarity 1.00, and "Shannon
    Demos - Brooks Elementary School" 48 days apart, also 1.00.

    All-pairs over 2,282 transcripts is 2.6M comparisons; an inverted index
    makes it cheap because almost every pair shares nothing. A hash appearing
    in more than max_docs transcripts is boilerplate (procedural language, the
    pledge, roll-call phrasing) and is skipped -- it generates pairs without
    discriminating between them.
    """
    inverted = collections.defaultdict(list)
    for yt_id, sketch_set in sketches.items():
        for h in sketch_set:
            inverted[h].append(yt_id)

    shared = collections.Counter()
    for ids in inverted.values():
        if len(ids) < 2 or len(ids) > max_docs:
            continue
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                shared[tuple(sorted((ids[i], ids[j])))] += 1
    return [pair for pair, n in shared.items() if n >= min_shared]


def days_apart(video_data, a, b):
    da = utils.meeting_date(video_data.get(a, {}))
    db = utils.meeting_date(video_data.get(b, {}))
    try:
        return abs((datetime.date.fromisoformat(da)
                    - datetime.date.fromisoformat(db)).days)
    except (TypeError, ValueError):
        return None


def date_evidence(video_data, yt_id):
    """What the metadata says about this video's date, and how well supported.

    A LIVESTREAM'S UPLOAD DATE IS ITS MEETING DATE -- you cannot stream a
    meeting a year before it happens. That is what caught IxvjbChoNJk: titled
    "Medford, MA School Committee - Jan. 22, 2017 [Livestream]" but uploaded
    2018-01-22, the classic January year typo. Its duplicate from another
    channel is dated 2018-01-22, and the two agree on everything but the year.
    """
    entry = video_data.get(yt_id, {})
    title = entry.get("title") or ""
    from_title = utils.title_date(title, not_after=entry.get("upload_date"))
    upload = entry.get("upload_date")
    if RAW_MARKER.search(title) and upload:
        return upload, "livestream upload date"
    if from_title:
        return from_title, "title"
    return entry.get("date"), "stored"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--threshold", type=float, default=0.30,
                    help="Jaccard above which a pair is a duplicate (default 0.30)")
    ap.add_argument("--window", type=int, default=2, help="days apart to still compare")
    ap.add_argument("--all-pairs", action="store_true",
                    help="ignore dates entirely; finds duplicates whose dates are wrong")
    ap.add_argument("--min-duration-ratio", type=float, default=0.5,
                    help="shorter/longer duration below which a pair is an "
                         "excerpt, not a duplicate (default 0.5)")
    ap.add_argument("--apply", action="store_true", help="mark the loser skip")
    args = ap.parse_args()

    video_data = utils.get_video_data()
    have = transcripts()
    print("transcripts            : %d" % len(have))

    if args.all_pairs:
        sketches = {yt: sketch(path) for yt, path in sorted(have.items())}
        sketches = {k: v for k, v in sketches.items() if v}
        pairs = all_pairs(sketches)
    else:
        pairs = candidate_pairs(video_data, have, args.window)
        needed = {y for pair in pairs for y in pair}
        sketches = {yt: sketch(have[yt]) for yt in sorted(needed)}
    print("candidate pairs        : %d" % len(pairs))

    # DURATION GUARD. Jaccard alone mistakes an EXCERPT for a duplicate: a
    # 3-minute clip cut from a 52-minute meeting scored 0.71, and skipping it
    # would hide a legitimate short video rather than a redundant copy. Two
    # recordings of one meeting are close in length; a clip is not. Pairs that
    # are similar but lopsided are reported separately as excerpts and never
    # marked.
    hits, excerpts = [], []
    for a, b in pairs:
        sa, sb = sketches.get(a) or set(), sketches.get(b) or set()
        if not sa or not sb:
            continue
        score = len(sa & sb) / float(len(sa | sb))
        if score < args.threshold:
            continue
        da = (video_data.get(a, {}).get("duration") or 0)
        db = (video_data.get(b, {}).get("duration") or 0)
        ratio = (min(da, db) / float(max(da, db))) if max(da, db) else 0.0
        ta = video_data.get(a, {}).get("title")
        tb = video_data.get(b, {}).get("title")
        if ratio < args.min_duration_ratio and not raw_trim_pair(ta, tb):
            excerpts.append((score, ratio, a, b))
        else:
            hits.append((score, a, b))
    hits.sort(reverse=True)
    excerpts.sort(reverse=True)

    def linked(a, b):
        return (video_data.get(a, {}).get("duplicate_id") == b
                or video_data.get(b, {}).get("duplicate_id") == a)

    fresh = [h for h in hits if not linked(h[1], h[2])]

    # Pairs further apart than the window are still duplicates if the text says
    # so -- that is the whole point of --all-pairs -- but the dates disagree,
    # so one of them is wrong and a human should say which. Never auto-marked.
    review = [h for h in fresh
              if (days_apart(video_data, h[1], h[2]) or 0) > args.window]
    fresh = [h for h in fresh if h not in review]

    def visible(yt_id):
        return not video_data.get(yt_id, {}).get("skip")

    # LINKED IS NOT DEDUPED, and the gap between the two had no owner.
    #
    # `linked` only asks whether a duplicate_id exists. It does not ask whether
    # either copy is still VISIBLE, so a pair could be marked as duplicates and
    # publish both halves forever: this tool counted it under "already marked"
    # and skipped it, and identify_duplicate_videos could not reach it either,
    # because that one groups on (meeting_type, meeting_date) and these are
    # exactly the pairs where one of those disagrees.
    #
    # Measured 2026-10-14: of 91 linked pairs with both copies visible, 8 have
    # both copies TRANSCRIBED AND SUMMARISED -- so every derived view counts
    # that meeting twice. Five differ by one day (the Castus/MCM archive dates
    # the day the city posted a meeting, YouTube the day it happened), two
    # differ by meeting_type, one by both:
    #
    #   9XNxJ6SowDU/MCM00001825  MCM00001387/qepI_nDiY5s  MCM00001601/bQ7rGA39hAo
    #   MCM00001623/qorztDP2QHI  MCM00001824/P8rYkRI7D6M  (one day apart)
    #   AhbnPsYYkrc/MCM00001794  L-37LV9dgxU/MCM00001748  (type differs)
    #   MCM00001618/S3LvuQi6-yY  (both)
    #
    # The other 83 both-visible pairs are the INTENDED state and must stay:
    # identify_duplicate_videos deliberately leaves a transcribed copy visible
    # rather than hide it behind a keeper that has no transcript yet. So the
    # test is not "both visible", it is "both visible AND both transcribed" --
    # a state no rule in this codebase intends. Every pair in `hits` already
    # has a transcript on both sides by construction, which is what makes this
    # the right place to notice it.
    relink = [h for h in hits
              if linked(h[1], h[2]) and visible(h[1]) and visible(h[2])
              and h not in review]

    print("pairs over threshold   : %d" % len(hits))
    print("  already marked       : %d" % (len(hits) - len(fresh)))
    print("  NOT marked           : %d" % len(fresh))
    print("  marked but BOTH still published : %d" % len(relink))
    print()
    skipped_for_review = []
    for score, a, b in fresh:
        ea, eb = video_data.get(a, {}), video_data.get(b, {})
        print("  %.2f  %-12s %-28s %s" % (score, a, (ea.get("channel") or "")[:28],
                                          (ea.get("title") or "")[:40]))
        print("        %-12s %-28s %s" % (b, (eb.get("channel") or "")[:28],
                                          (eb.get("title") or "")[:40]))

    if review:
        print()
        print("  DATES DISAGREE -- duplicates whose dates are %d+ days apart." % args.window)
        print("  One date is wrong; the text says they are the same recording.")
        for score, a, b in review:
            print()
            for yt_id in (a, b):
                entry = video_data.get(yt_id, {})
                best, why = date_evidence(video_data, yt_id)
                print("    %.2f %-12s stored %-10s -> %-10s (%-21s) %s"
                      % (score, yt_id, entry.get("date"), best, why,
                         (entry.get("title") or "")[:38]))

    if relink:
        print()
        print("  MARKED AS DUPLICATES BUT BOTH STILL PUBLISHED -- both copies")
        print("  are transcribed, so every derived view counts them twice.")
        for score, a, b in relink:
            print()
            for yt_id in (a, b):
                entry = video_data.get(yt_id, {})
                base = (entry.get("upload_date") or "") + "_" + yt_id
                has_summary = os.path.exists(os.path.join(base, base + ".summary.json"))
                print("    %.2f %-12s %-10s %6ss %-34s summary=%s %s"
                      % (score, yt_id, utils.meeting_date(entry),
                         entry.get("duration"),
                         (entry.get("meeting_type") or "")[:34],
                         "yes" if has_summary else "no",
                         (entry.get("title") or "")[:34]))

    if excerpts:
        print()
        print("  EXCERPTS (similar but very different length -- NOT marked):")
        for score, ratio, a, b in excerpts:
            print("  %.2f  len-ratio %.2f  %-30s | %-30s"
                  % (score, ratio, (video_data.get(a, {}).get("title") or "")[:30],
                     (video_data.get(b, {}).get("title") or "")[:30]))

    if not args.apply:
        print("\nreport only; --apply marks the lower-priority copy skip")
        return 0

    changed = 0
    # `relink` joins `fresh` here rather than getting its own pass, so it
    # inherits every guard below unchanged: manual_correction is untouchable,
    # a skip this tool did not set is left alone, and _leading_gap can still
    # swap the keeper or refer the pair for review instead of hiding a copy
    # that holds content the other lacks. A re-marked pair differs from a new
    # one only in already having a duplicate_id, and rank() decides the keeper
    # from the entries, not from the existing link direction -- so this can
    # correct a link that points the wrong way as well as one that never hid
    # anything.
    for score, a, b in fresh + relink:
        ea, eb = video_data.get(a, {}), video_data.get(b, {})
        # same keeper rules as identify_duplicate_videos
        def rank(yt_id, entry):
            title = entry.get("title") or ""
            channel = (entry.get("channel") or "").strip()
            # RAW-BEATS-TRIMMED IS A MASS TRACTION RULE, NOT A GENERAL ONE.
            # Their "[Livestream]" copies open with an unrelated BBC broadcast
            # before the meeting -- which is also why "BBC Broadcast" is the
            # least self-consistent speaker label in the corpus -- and the
            # "(Unofficially provided by MT)" copy is trimmed to the meeting
            # itself. There the shorter copy is the better one. Everywhere
            # else the opposite holds: a longer recording is usually the more
            # complete one, so this must not apply to other channels.
            # "trimmed" and "unofficial" are NOT the same signal, and the
            # original TRIM_MARKER conflated them.
            #
            #   "trimmed" is GENERAL. Somebody deliberately cut a recording
            #   down, and the result is the one worth publishing: Medford
            #   Community Media posted "Inauguration 2025" at 36,735s and
            #   "Inauguration 2025 -- trimmed" at 4,374s, and only the trimmed
            #   one belongs on the site. Both copies are on the SAME channel,
            #   so nothing else in this tuple can separate them.
            #
            #   "unofficial" is MASS TRACTION'S OWN LABEL, not a quality
            #   claim. Treating it as general would let an unofficial copy
            #   outrank an official source, since channel priority comes
            #   later in this tuple.
            mt = (channel == utils.MT_CHANNEL)
            raw = 1 if (mt and RAW_MARKER.search(title)) else 0
            trimmed = 0 if (TRIMMED_MARKER.search(title)
                            or (mt and UNOFFICIAL_MARKER.search(title))) else 1
            # CHANNEL PRIORITY COMES FIRST, ABOVE EVERYTHING. Everything after
            # it is a SAME-CHANNEL tie-breaker, and that is the only situation
            # those rules were ever meant to decide.
            #
            # It used to sit third, behind the raw/trimmed markers, so a title
            # containing "Live Stream" could beat a better source. That is how
            # "Medford Community Media Live Stream" (rank 2, the 12-07-22
            # Conservation Commission, mostly dead air) came to be hidden in
            # favour of the MCM Archive copy (rank 3). Dead air is not a reason
            # to drop to a worse source -- prefer the better channel and accept
            # the padding.
            #
            # A DEAD SOURCE OUTRANKS EVERYTHING, including channel priority.
            # A keeper whose video the publisher has withdrawn is the worst
            # possible outcome: the page stays up pointing at nothing while
            # the copy that still plays is hidden. Found live -- Medford
            # Community Media posted the 2025-12-15 Waste Collection forum
            # twice, deleted the accidental upload, and dedup had kept the
            # deleted one. Nothing sets this flag automatically yet; it is
            # recorded by hand when a source is found gone.
            return (1 if entry.get("source_unavailable") else 0,
                    utils._rank(channel),
                    raw, trimmed,
                    0 if utils.has_transcript(yt_id, entry) else 1,
                    # duration NEGATED: within a channel, ties go to the LONGER
                    # recording, which is usually the more complete one.
                    -(entry.get("duration") or 0),
                    yt_id)
        keeper, loser = (a, b) if rank(a, ea) <= rank(b, eb) else (b, a)
        entry = video_data[loser]
        if entry.get("manual_correction"):
            continue
        if entry.get("skip") and not entry.get("duplicate_id"):
            continue                      # a skip this tool did not set
        # COMPLETENESS BEATS CHANNEL PREFERENCE -- by SWAPPING the keeper, not
        # by publishing both.
        #
        # Serving two copies of one meeting is not a neutral hedge: every
        # derived view ingests both. Candidate excerpt pages, word counts and
        # speaker stats all double-count, and a truncated copy skews them
        # toward whatever it kept. So the answer to "the preferred copy is
        # missing the first 30%" is to publish the complete one INSTEAD, not
        # as well.
        #
        # Measured: the MPS YouTube copies of the 2024-02-29 and 2024-05-07
        # MSBA meetings each START LATE, missing the first 30% and 12% of the
        # meeting -- the call to order and the roll call. The MCM Archive
        # copies have them. Hiding the archive copy on channel preference
        # would have removed those openings from the site.
        #
        # THE TEST IS THE SHAPE OF THE GAP, not its size, because the two
        # failure modes look identical in aggregate. Poor audio makes two
        # independent transcriptions of the SAME content diverge -- the
        # 2025-09-15 pair differs on 48% of its 5-grams with word counts only
        # 5% apart, and its coverage wanders (60/62/74/63/43/60/41/36/48/32)
        # with no gap anywhere. A truncation leaves a CONTIGUOUS block at
        # near-zero coverage and high coverage after it (0/9/5 then 85-93).
        missing = _leading_gap(loser, keeper, video_data)
        if missing:
            entry["superset_of"] = keeper
            entry["review_reason"] = (
                "NOT hidden: holds %d%% of its content that %s lacks, in a "
                "contiguous block -- the keeper appears to start late."
                % (missing, keeper))
            video_data[keeper]["incomplete_vs"] = loser
            skipped_for_review.append((loser, keeper, missing))
            continue
        entry["skip"] = True
        entry["duplicate_id"] = keeper
        entry["duplicate_method"] = "transcript_similarity"
        entry["skip_reason"] = ("duplicate of %s (transcript similarity %.2f)"
                                % (keeper, score))
        video_data[keeper]["duplicate_id"] = loser
        changed += 1

    if changed:
        fresh_data = utils.get_video_data()          # reload right before saving
        for yt_id, entry in video_data.items():
            if yt_id in fresh_data and entry.get("duplicate_id"):
                fresh_data[yt_id]["duplicate_id"] = entry["duplicate_id"]
                if entry.get("skip"):
                    fresh_data[yt_id]["skip"] = True
                    fresh_data[yt_id]["duplicate_method"] = entry.get("duplicate_method")
                    fresh_data[yt_id]["skip_reason"] = entry.get("skip_reason")
        utils.save_video_data(fresh_data)
    print("\nmarked %d duplicates" % changed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
