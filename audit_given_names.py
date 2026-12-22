"""Audit every name written by a FUZZY transcript match for the defect found
2026-10-20: partial_ratio runs over the whole name, so a surname match alone
could carry a contradicted GIVEN name ("Emily Harwick" -> "Ari Harwick").

The gate is in now; this asks whether it was writing wrong names BEFORE it.
For each provenance entry from a transcript cue, find what that cluster
actually SAID in the meeting it was read from and compare the given names.
Writes nothing.
"""
import collections
import glob
import io
import json
import os

import identify_from_text as ift

CUE_SOURCES = ("transcript_context", "transcript_context_fuzzy")

counts = collections.Counter()
suspect, unchecked = [], 0

for f in sorted(glob.glob(os.path.join("20*_*", "speaker_provenance.json"))):
    md = os.path.dirname(f)
    try:
        prov = json.load(io.open(f, encoding="utf-8"))
    except Exception:
        continue
    cue_keys = {k: e for k, e in prov.items()
                if isinstance(e, dict) and e.get("source") in CUE_SOURCES}
    for k, e in prov.items():
        if isinstance(e, dict):
            counts[e.get("source")] += 1
    if not cue_keys:
        continue
    srt = ift._read_srt(md)
    if not srt:
        unchecked += len(cue_keys)
        continue
    said = {}
    for spk, stated, cue, addr in ift.cues_in(srt):
        if cue.startswith("self_introduction") and spk not in said:
            said[spk] = stated
    for k, e in cue_keys.items():
        written = e.get("value")
        stated = said.get(k)
        if not stated or not written:
            unchecked += 1
            continue
        if ift.given_name_compatible(stated, written):
            counts["CHECKED ok"] += 1
        else:
            counts["CHECKED contradicted"] += 1
            suspect.append((md, k, stated, written, e.get("source"),
                            e.get("from")))

print("provenance entries by source:")
for k, v in counts.most_common():
    print("  %7d  %s" % (v, k))
print()
print("entries from a transcript cue whose stated name could not be found in "
      "the meeting read: %d" % unchecked)
print()
print("GIVEN NAME CONTRADICTED -- a name written over a speaker who said "
      "something else: %d" % len(suspect))
for md, k, stated, written, src, frm in suspect:
    print("  %-30s %-12s said %-26r written %-26r %s (from %s)"
          % (md, k, stated, written, src, frm))
