"""Regenerate transcript pages whose HTML is older than their speaker_ids.json.

WHY THIS EXISTS. When the video sweep names a cluster, `--apply` writes the
name at the cluster HOME and `propagate()` pushes it to every meeting that
cross-references it -- so one name can leave a hundred pages stale. The names
are then correct on disk and absent from the site, which is the worst of both:
the archive asserts nothing, and nothing says it is behind.

Staleness is COMPUTED, never read from a list, so this is restartable and
cannot drift: a page is stale when its .html is older than its
speaker_ids.json. Re-running after an interrupted pass finds exactly what is
left. That is why there is no progress file to keep in sync -- the filesystem
is the progress file.

ONE PAGE PER SUBPROCESS, deliberately. Three long-running passes were
OOM-killed on this box (see RESUME.md). A fresh process per page returns its
memory to the OS between pages, so a 102-page run costs the same peak as a
1-page run. It is slower per page and it finishes, which the long version did
not.

`--page-only` IS WHAT MAKES THIS FINISH AT ALL, and it is the whole reason this
script is not just a shell loop over `srt2html.py -i`. That invocation renders
one page and then rebuilds the ENTIRE corpus -- a full metadata refresh over
2,396 transcripts and every YouTube channel, the committee pages, the front
index, a city-website scrape, the sitemap, and a supercut pass over every
councilor. Measured 2026-10-14: ~30 minutes per page, 87% CPU-bound, with the
page a small fraction of it. Over 102 pages that is ~50 hours of rebuilding the
same corpus 102 times, which is why these passes kept dying rather than ending.

So the extras run ONCE, after the pages, exactly as `srt2html.do_all` already
does for its last file. Skipping the metadata refresh has a second payoff: a
page rebuild then never writes video_data.json, so this cannot race the live
create_subtitles loops (CLAUDE.md).

    python regen_stale.py --plan            # what is stale, spends nothing
    python regen_stale.py                   # regenerate all of it, then extras
    python regen_stale.py --limit 10        # bounded batch
    python regen_stale.py --no-extras       # pages only, skip the final rebuild

The interpreter is pinned for the same reason download.bat pins it: six
pythons are installed here and only Python311 has the dependencies.
"""

import argparse
import datetime
import glob
import io
import json
import os
import subprocess
import sys
import time

PY = r"C:\Users\jdeas\AppData\Local\Programs\Python\Python311\python.exe"

# Placeholder labels are not names and never render as a byline, so they must
# not count as "a name that failed to reach the page" -- that read 353 pages as
# broken when 78 were.
NOT_A_NAME = {"Unidentified", "Unknown", "Multiple Speakers", "Speaker"}


def page_of(d):
    return os.path.join(d, os.path.basename(d) + ".html")


def stale_dirs():
    """Directories whose rendered page predates their speaker labels."""
    out = []
    for sid in glob.glob("20*/speaker_ids.json"):
        d = os.path.dirname(sid)
        page = page_of(d)
        if not os.path.exists(page):
            continue
        if os.path.getmtime(page) < os.path.getmtime(sid):
            out.append(d)
    return sorted(out)


def missing_names(d):
    """Names assigned in speaker_ids.json that do not appear on the page.

    THREE THINGS LOOK LIKE A MISSING NAME AND ARE NOT. Each was measured as a
    false positive on the 2026-10-14 pass, and a checker that reports them is
    one nobody will read:

      * a placeholder (`Unidentified`) never renders as a byline;
      * a key that is not a diarization label at all -- `_COMMENT` holds a
        human note ("the remaining hour+ is dead air") and belongs in no page;
      * a label with NO TURNS IN THE SRT. `SPEAKER_00` of MCM00001157 and
        `SPEAKER_09` of mpbwoC2lyF4 carry real names that cannot possibly
        appear, because the label does not occur in the transcript the page is
        rendered from -- left behind by an earlier diarization or arriving
        through a cross-video reference. There is nothing to attribute.

    So the test is "this label speaks here AND its name did not reach the
    page", which is the only form of it that implies a defect.
    """
    try:
        ids = json.load(io.open(os.path.join(d, "speaker_ids.json"),
                                encoding="utf-8"))
        html = io.open(page_of(d), encoding="utf-8", errors="replace").read()
    except (ValueError, IOError):
        return []
    srt_path = os.path.join(d, os.path.basename(d) + ".srt")
    try:
        srt = io.open(srt_path, encoding="utf-8", errors="replace").read()
    except IOError:
        srt = ""
    out = []
    for label, v in ids.items():
        if not isinstance(v, str):
            continue
        name = v.strip()
        if not name or name in NOT_A_NAME:
            continue
        # A cross-video reference is a pointer, not a name.
        if "_SPEAKER_" in name or name.startswith("SPEAKER_"):
            continue
        if not label.startswith("SPEAKER_"):
            continue              # _COMMENT and friends are not speakers
        if srt and label not in srt:
            continue              # this label says nothing on this page
        if name not in html:
            out.append(name)
    return sorted(set(out))


def yt_id(d):
    return os.path.basename(d).split("_", 1)[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true",
                    help="list what is stale and exit")
    ap.add_argument("--limit", type=int, default=0,
                    help="regenerate at most N pages")
    ap.add_argument("--no-extras", action="store_true",
                    help="skip the single index/committee/sitemap rebuild at "
                         "the end (use when another pass will do it)")
    ap.add_argument("--names-only", action="store_true",
                    help="regenerate only the pages a name is actually MISSING "
                         "from, not every page whose speaker_ids is newer")
    args = ap.parse_args()

    dirs = stale_dirs()
    withnames = [(d, missing_names(d)) for d in dirs]
    genuine = [d for d, m in withnames if m]

    print("stale pages          : %d" % len(dirs))
    print("of those, a name is  : missing on %d, already present on %d"
          % (len(genuine), len(dirs) - len(genuine)))
    sys.stdout.flush()

    if args.plan:
        for d, m in withnames:
            print("  %-34s %s" % (yt_id(d), ", ".join(m) if m else "(mtime only)"))
        return 0

    # MOST OF "STALE" IS NOT BROKEN. propagate() rewrites speaker_ids.json at
    # every referring meeting whenever one name lands, so a single
    # identification can make a thousand pages newer-than-their-HTML while
    # changing nothing a reader would see. On 2026-10-20: 1,859 stale, 108
    # actually missing a name. Regenerating the other 1,751 costs ~15 hours of
    # CPU to produce byte-identical pages.
    #
    # THE LIMIT OF THIS FLAG, because it matters: missing_names() can only see
    # a name that is in speaker_ids and NOT in the HTML. A name REMOVED or
    # CORRECTED in speaker_ids still appears in the stale HTML and is invisible
    # to it, so --names-only will skip that page. Use it for a pass that only
    # ADDED names -- which is what an identification pass does -- and a full
    # run after anything that renamed or un-named a cluster.
    pool = genuine if args.names_only else dirs
    todo = pool[:args.limit] if args.limit else pool
    print("regenerating %d, one subprocess each\n" % len(todo))
    sys.stdout.flush()

    ok = fail = 0
    for i, d in enumerate(todo, 1):
        vid = yt_id(d)
        t0 = time.time()
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        print("[%s] %3d/%d %s ... " % (stamp, i, len(todo), vid), end="")
        sys.stdout.flush()
        try:
            p = subprocess.run([PY, "srt2html.py", "-i", vid, "-f", "--page-only"],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except OSError as e:
            print("LAUNCH FAILED %s" % e)
            fail += 1
            continue
        dt = time.time() - t0
        # Trust the filesystem, not the exit code: the page is the deliverable.
        fresh = (os.path.exists(page_of(d))
                 and os.path.getmtime(page_of(d))
                 >= os.path.getmtime(os.path.join(d, "speaker_ids.json")))
        if p.returncode == 0 and fresh:
            ok += 1
            print("ok %.0fs" % dt)
        else:
            fail += 1
            print("FAILED rc=%s fresh=%s %.0fs" % (p.returncode, fresh, dt))
            tail = (p.stdout or b"").decode("utf-8", "replace").strip().splitlines()
            for line in tail[-4:]:
                print("        | %s" % line)
        sys.stdout.flush()

    print("\npages: %d ok, %d failed, %d still stale"
          % (ok, fail, len(stale_dirs())))
    sys.stdout.flush()

    # THE EXTRAS, ONCE. A regenerated page that nothing links to is invisible
    # to readers and to search -- the defect paid for on 2026-10-08, when a
    # meeting published while index.html was four hours stale and was reachable
    # only by guessing its URL. So this is not optional cleanup; it is the step
    # that makes the pages above reachable.
    if args.no_extras or not ok:
        if args.no_extras:
            print("skipping the extras rebuild (--no-extras)")
        return 0 if not fail else 1

    print("\nrebuilding committee pages, index, sitemap (once) ...")
    sys.stdout.flush()
    t0 = time.time()
    code = (
        "import srt2html, make_committee_pages;"
        "make_committee_pages.make();"
        "srt2html.make_index();"
        "srt2html.make_sitemap()"
    )
    # make_resolution_tracker is left out on purpose: it scrapes the city
    # website, which has nothing to do with a speaker name reaching a page,
    # and the hourly pipeline runs it anyway.
    p = subprocess.run([PY, "-c", code],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = (p.stdout or b"").decode("utf-8", "replace").strip().splitlines()
    for line in out[-8:]:
        print("   | %s" % line)
    print("extras rc=%s in %.0fs" % (p.returncode, time.time() - t0))
    return 0 if not fail and p.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
