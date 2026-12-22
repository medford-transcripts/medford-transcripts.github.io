"""Is the publish hold-back active RIGHT NOW? -- answered against the loops.

WHY THIS FILE EXISTS, because the obvious one-liner is worse than useless:

    python -c "import create_subtitles as c; print(c.sources_changed())"

**That always prints `[]`.** `create_subtitles._SOURCE_MTIMES_AT_START` is
captured at IMPORT, so a freshly started process compares every watched file
against mtimes it read a millisecond earlier -- nothing can be newer. It
reports on the process asking the question, and the process asking is never the
one holding anything back. The 2026-10-20 session put that command in RESUME.md
as the way to check this and then read `[]` as "the hold-back cleared". The
answer happened to be right; the method could not have told the difference.

The hold-back lives in the LONG-RUNNING LOOPS -- the `create_subtitles.py -t`
and `-d` processes that `transcribe.bat` / `download.bat` restart. Each holds
the mtimes from ITS OWN startup, so the real question is per-process:

    was a WATCHED_SOURCE edited after this loop process started?

That is a comparison between a file's mtime and a process's create_time, and
neither one is visible from inside a new interpreter without going and looking.

A loop that is NOT RUNNING holds nothing back and also publishes nothing, which
is a different problem and reported separately rather than as "clear".
"""
import datetime
import os
import sys

import psutil

import create_subtitles


def loops():
    """Running create_subtitles loop processes, as (pid, args, create_time)."""
    out = []
    for p in psutil.process_iter(["pid", "name", "create_time"]):
        try:
            if "python" not in (p.info["name"] or "").lower():
                continue
            cl = p.cmdline()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if not any("create_subtitles.py" in a for a in cl):
            continue
        args = " ".join(a for a in cl[1:] if not a.endswith(".py")
                        and a != "-u")
        out.append((p.info["pid"], args or "(no args)", p.info["create_time"]))
    return sorted(out, key=lambda r: r[2])


def _stamp(t):
    return datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S")


def main():
    mtimes = {}
    for name in create_subtitles.WATCHED_SOURCES:
        try:
            mtimes[name] = os.path.getmtime(name)
        except OSError:
            pass
    newest = max(mtimes.values())
    newest_name = max(mtimes, key=lambda n: mtimes[n])

    print("WATCHED_SOURCES: %d files, newest %s at %s"
          % (len(mtimes), newest_name, _stamp(newest)))

    procs = loops()
    if not procs:
        print()
        print("NO create_subtitles LOOP IS RUNNING.")
        print("Nothing is held back because nothing is publishing. The")
        print("site-wide files update when a loop runs and pushes.")
        return 2

    held = False
    print()
    for pid, args, started in procs:
        stale = sorted(n for n, m in mtimes.items() if m > started + 1.0)
        print("pid %-7s create_subtitles.py %-4s started %s"
              % (pid, args, _stamp(started)))
        if stale:
            held = True
            print("    HOLDING BACK -- edited after it started: %s"
                  % ", ".join(stale))
            for n in stale:
                print("        %-26s %s" % (n, _stamp(mtimes[n])))
        else:
            print("    clear -- every watched source predates it")

    print()
    if held:
        print("VERDICT: HELD BACK. %s will not publish from the"
              % ", ".join(sorted(create_subtitles.GLOBAL_REGENERATED)))
        print("process(es) marked above. Restart the loops, or hand-commit.")
        return 1

    print("VERDICT: CLEAR. Every running loop started after the last edit to a")
    print("watched source, so GLOBAL_REGENERATED publishes normally.")
    print()
    print("NOTE: clear does not mean PUBLISHED. index.html is only ever staged")
    print("by push_to_git() in these loops, so a rebuild that lands between")
    print("pushes waits for the next one -- hours, if a long meeting is")
    print("transcribing. Check `git status --porcelain index.html` for that.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
