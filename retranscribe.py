"""The back of the line: re-transcribe published meetings that have no model.pkl.

A few hundred early meetings were published before the pipeline saved its
diarization model. Without it there are no word timings and no voiceprints, and
no page regeneration can produce them (see the 2026-10-02 sidecar audit). The
only fix is to run the audio again. retranscribe_ids.txt lists them, one per
line; create_subtitles takes one from it only when a pass found nothing else to
transcribe, so these wait behind every meeting that has no transcript at all.

THREE WAYS A RE-RUN DOES HARM, each guarded here:

  1. HAND CORRECTIONS ARE LOST. The new .srt replaces the old one. eligible()
     refuses anything in manual_corrections.json, as the redo path does, and
     build() refuses anything whose text the automated rules cannot explain.

  2. NAMES LAND ON THE WRONG VOICES. Diarization renumbers: the new SPEAKER_03
     is not the old SPEAKER_03, and speaker_ids.json is keyed by that number.
     Reusing the file would put real people's names on other people's words.
     carry_names() moves each label by WHO WAS SPEAKING WHEN, not by number,
     and leaves a cluster unnamed when the old transcript does not settle it.
     It carries a label the archive already publishes; it identifies nobody new.

  3. OTHER MEETINGS POINT HERE. "<yt_id>_SPEAKER_03" in another meeting's
     speaker_ids.json means the OLD SPEAKER_03, and propagate() would resolve
     it to whoever has that number now. build() leaves those meetings out, and
     eligible() checks again at run time.

A meeting leaves the queue by having a model.pkl, which is written LAST, so a
crash anywhere before that just means it is tried again. MAX_ATTEMPTS stops the
121-times-over loop that an always-failing meeting caused in November 2026.

    python retranscribe.py            # report what would be queued
    python retranscribe.py --write    # write retranscribe_ids.txt
"""

import argparse
import collections
import glob
import json
import os
import re
import shutil
import tempfile

import speaker_provenance as sp
import utils

QUEUE = "retranscribe_ids.txt"
BACKUP_ROOT = os.path.join("medford_tmp", "retranscribe_backup")  # gitignored
MAX_ATTEMPTS = 3

# a new cluster takes an old label only if that label covers this share of the
# time the two transcripts overlap, over at least this many seconds
MIN_SHARE = 0.80
MIN_SECONDS = 15.0

BACKED_UP = ("{base}.srt", "{base}.srt.orig", "{base}_aligned.srt",
             "{base}_basic.srt", "speaker_ids.json", "speaker_provenance.json",
             "{base}.summary.json")


def meeting_base(yt_id, entry):
    return entry["upload_date"] + "_" + yt_id


def queued_ids(path=QUEUE):
    """Ids in file order. Missing file = empty queue."""
    try:
        with open(path, encoding="utf-8") as fp:
            lines = [line.split("#")[0].strip() for line in fp]
    except OSError:
        return []
    return [line for line in lines if line]


def backup_dir(base):
    return os.path.join(BACKUP_ROOT, base)


def attempts(base):
    try:
        with open(os.path.join(backup_dir(base), "attempts"), encoding="utf-8") as fp:
            return int(fp.read())
    except (OSError, ValueError):
        return 0


def eligible(yt_id, video_data, is_manually_corrected, refs):
    """None if this meeting may be re-transcribed, else the reason it may not."""
    entry = video_data.get(yt_id)
    if entry is None:
        return "not in video_data"
    if entry.get("skip"):
        return "skipped"
    base = meeting_base(yt_id, entry)
    if not os.path.exists(os.path.join(base, base + ".srt")):
        return "no transcript (the ordinary queue handles it)"
    if os.path.exists(os.path.join(base, "model.pkl")):
        return "already has model.pkl"
    if is_manually_corrected(yt_id):
        return "hand-corrected"
    if refs.get(yt_id):
        return "other meetings point into it"
    if attempts(base) >= MAX_ATTEMPTS:
        return "failed %d times" % MAX_ATTEMPTS
    return None


def begin(base):
    """Back the old files up and count the attempt.

    Backed up ONCE: a retry must not overwrite the originals with half-finished
    output. Names are carried from this copy, so it has to be the published one.
    """
    dest = backup_dir(base)
    os.makedirs(dest, exist_ok=True)
    done = os.path.join(dest, "complete")
    if not os.path.exists(done):
        for pattern in BACKED_UP:
            name = pattern.format(base=base)
            src = os.path.join(base, name)
            if os.path.exists(src):
                shutil.copy2(src, os.path.join(dest, name))
        open(done, "w").close()
    n = attempts(base) + 1
    with open(os.path.join(dest, "attempts"), "w", encoding="utf-8") as fp:
        fp.write(str(n))


def _seconds(stamp):
    h, m, s = stamp.replace(",", ".").split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def srt_turns(path):
    """[(start, stop, speaker)] for every labelled line of an .srt."""
    out = []
    with open(path, encoding="utf-8", errors="replace") as fp:
        text = fp.read()
    for block in re.split(r"\n\s*\n", text):
        m = re.search(r"(\d+:\d\d:\d\d[,.]\d+) --> (\d+:\d\d:\d\d[,.]\d+)\s*\n"
                      r"\[([^\]]+)\]:", block)
        if m:
            out.append((_seconds(m[1]), _seconds(m[2]), m[3]))
    return out


def overlap_seconds(new_turns, old_turns):
    """{new_speaker: {old_speaker: seconds both transcripts give them}}"""
    table = collections.defaultdict(collections.Counter)
    old = sorted(old_turns)
    longest = max((b - a for a, b, _ in old), default=0)
    lo = 0
    for a, b, who in sorted(new_turns):
        while lo < len(old) and old[lo][0] < a - longest:
            lo += 1
        for oa, ob, owho in old[lo:]:
            if oa >= b:
                break
            shared = min(b, ob) - max(a, oa)
            if shared > 0:
                table[who][owho] += shared
    return table


def carry_names(new_turns, old_turns, old_ids, old_provenance):
    """(speaker_ids, provenance) for the new clusters.

    Every new cluster appears. It gets a name only when one old LABEL (not one
    old cluster: a person split across two clusters is one label) holds
    MIN_SHARE of the shared time. The old provenance source comes along, so
    moving a name does not change its stated basis; where the old clusters
    behind a label disagree about that basis, it is recorded as "unknown".
    """
    ids, prov = {}, {}
    table = overlap_seconds(new_turns, old_turns)
    for new in sorted({t[2] for t in new_turns}):
        ids[new] = new
        by_label = collections.Counter()
        members = collections.defaultdict(list)
        for old, seconds in table.get(new, {}).items():
            label = old_ids.get(old, old)
            by_label[label] += seconds
            members[label].append((seconds, old))
        if not by_label:
            continue
        label, seconds = by_label.most_common(1)[0]
        total = sum(by_label.values())
        if (not sp.is_named(label) or label.startswith("Unidentified")
                or seconds < MIN_SECONDS
                or seconds < MIN_SHARE * total):
            continue
        entries = [old_provenance.get(old) for _, old in members[label]]
        sources = {e.get("source") if isinstance(e, dict) else None for e in entries}
        source = sources.pop() if len(sources) == 1 else "unknown"
        if source not in sp.SOURCES:
            source = "unknown"
        biggest = max(members[label])[1]
        was = old_provenance.get(biggest)
        was = was if isinstance(was, dict) else {}
        ids[new] = label
        prov[new] = sp.make_entry(label, source, score=was.get("score"),
                                  from_=was.get("from"),
                                  previous="before re-transcription: " + biggest)
    return ids, prov


def turns_from_result(result):
    return [(float(s["start"]), float(s["end"]), s["speaker"])
            for s in result["segments"]
            if s.get("speaker") and s.get("start") is not None
            and s.get("end") is not None]


def install_names(base, result):
    """Write the new speaker_ids.json and provenance, from the BACKED-UP old
    files, and drop the .orig snapshot so fix_common_errors takes a new one."""
    dest = backup_dir(base)

    def load(name):
        try:
            with open(os.path.join(dest, name), encoding="utf-8") as fp:
                return json.load(fp)
        except FileNotFoundError:
            return {}

    ids, prov = carry_names(turns_from_result(result),
                            srt_turns(os.path.join(dest, base + ".srt")),
                            load("speaker_ids.json"),
                            load("speaker_provenance.json"))
    sp.atomic_write_json(os.path.join(base, "speaker_ids.json"), ids)
    sp.save_provenance(base, prov)
    orig = os.path.join(base, base + ".srt.orig")
    if os.path.exists(orig):
        os.remove(orig)
    print("retranscribe: carried names to %d of %d clusters in %s"
          % (len(prov), len(ids), base), flush=True)
    return ids


# --------------------------------------------------------------------------
# building the queue

def referenced_ids():
    """{yt_id: n} for meetings ANOTHER meeting's speaker_ids.json points into."""
    out = collections.Counter()
    for path in glob.glob("20*/speaker_ids.json"):
        with open(path, encoding="utf-8") as fp:
            values = json.load(fp).values()
        own = os.path.basename(os.path.dirname(path))[11:]
        for value in values:
            m = re.match(r"(.{11})_SPEAKER_\d+$", str(value))
            if m and m[1] != own:
                out[m[1]] += 1
    return out


def hand_edited(bases):
    """Transcripts the CURRENT automated rules cannot rebuild from .orig.

    Both sides go through the current rules, so a rule added since the file was
    last processed is not mistaken for a hand edit. manual_corrections.json is
    a dated snapshot; this catches edits made after it. Errs toward refusing.
    """
    import fix_common_errors
    here = os.getcwd()
    out = set()
    tmp = tempfile.mkdtemp(prefix="retranscribe_")
    try:
        for side in ("orig", "cur"):
            os.makedirs(os.path.join(tmp, side))
            for base in bases:
                src = os.path.join(base, base + ".srt")
                if side == "orig":
                    src += ".orig"
                if not os.path.exists(src):
                    out.add(base)
                    continue
                os.makedirs(os.path.join(tmp, side, base))
                shutil.copyfile(src, os.path.join(tmp, side, base, base + ".srt"))
            os.chdir(os.path.join(tmp, side))
            try:
                fix_common_errors.fix_common_errors()
            finally:
                os.chdir(here)
        for base in bases:
            if base in out:
                continue
            got = []
            for side in ("orig", "cur"):
                with open(os.path.join(tmp, side, base, base + ".srt"),
                          encoding="utf-8", errors="replace") as fp:
                    got.append(fp.read())
            if got[0] != got[1]:
                out.add(base)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out


def build():
    """(ids to queue newest first, {reason: [ids left out]}, video_data)"""
    with open("manual_corrections.json", encoding="utf-8") as fp:
        manual = set(json.load(fp).get("ids", {}))
    with open("corrections_queue.json", encoding="utf-8") as fp:
        submitted = json.dumps(json.load(fp))
    video_data = utils.get_video_data()
    refs = referenced_ids()
    out = collections.defaultdict(list)
    keep = []
    for yt_id, entry in video_data.items():
        if not entry.get("upload_date"):
            continue
        base = meeting_base(yt_id, entry)
        if (not os.path.exists(os.path.join(base, base + ".srt"))
                or os.path.exists(os.path.join(base, "model.pkl"))):
            continue
        if entry.get("skip"):
            out["skipped"].append(yt_id)
        elif yt_id in manual:
            out["in manual_corrections.json"].append(yt_id)
        elif yt_id in submitted:
            out["has a reader correction"].append(yt_id)
        elif refs.get(yt_id):
            out["other meetings point into it"].append(yt_id)
        elif not utils.get_mp3filename(yt_id, video_data=video_data):
            out["no audio"].append(yt_id)
        else:
            keep.append(yt_id)
    edited = hand_edited([meeting_base(y, video_data[y]) for y in keep])
    out["text the rules cannot explain"] = [
        y for y in keep if meeting_base(y, video_data[y]) in edited]
    keep = [y for y in keep if meeting_base(y, video_data[y]) not in edited]
    keep.sort(key=lambda y: video_data[y].get("date") or "", reverse=True)
    return keep, out, video_data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    keep, out, video_data = build()

    def hours(ids):
        return sum(video_data[y].get("duration") or 0 for y in ids) / 3600.0

    print("queue: %d meetings, %.0f h" % (len(keep), hours(keep)))
    for reason, ids in sorted(out.items()):
        print("left out, %-32s %4d  %5.0f h" % (reason + ":", len(ids), hours(ids)))
    if args.write:
        utils.write_atomic(
            QUEUE,
            "# Published meetings with no model.pkl, to re-transcribe after everything\n"
            "# else. Built by retranscribe.py; delete a line to drop a meeting.\n"
            + "\n".join(keep) + "\n")
        print("wrote", QUEUE)


if __name__ == "__main__":
    main()
