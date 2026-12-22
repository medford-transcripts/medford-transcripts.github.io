@echo off
REM ===================================================================
REM  Medford Transcripts -- nightly meeting summaries
REM
REM  WHY THIS RUNS ONCE AND EXITS, unlike transcribe.bat / download.bat.
REM  Those are bounded by CPU: there is always more work and the loop
REM  should never stop. This is bounded by a DAILY API ALLOWANCE, so the
REM  useful unit of work is "burn today's quota, then stop". Looping would
REM  just walk the model ladder for every remaining meeting and fail each
REM  one -- hours of log activity and no output.
REM
REM  summarize_meeting.py detects that itself: a per-day 429 raises
REM  DailyQuotaExhausted and the --all loop returns cleanly instead of
REM  grinding. So this wrapper only has to run it and record the outcome.
REM
REM  WHY IT STARTS AT 3:05 AM EASTERN AND THEN RETRIES HOURLY. Gemini's
REM  free-tier daily quotas reset at midnight PACIFIC, which is 3 AM
REM  Eastern, and that is also when Google is least congested -- measured
REM  in the afternoon, every flash model returned 503 "high demand" for
REM  minutes at a time.
REM
REM  Hourly retries are close to free, which is the part that is not
REM  obvious. Only SUCCESSFUL calls consume the daily allowance: measured
REM  2026-09-27, gemini-3.5-flash hit its per-day cap after 18 successful
REM  summaries against a documented 20, while 5 x 503 along the way cost
REM  nothing. So an attempt that finds congestion or an exhausted cap is
REM  its own free probe -- there is no cheaper way to measure contention,
REM  because any real measurement IS a generateContent call.
REM
REM  An idle hour therefore costs one process start, and a lucky hour
REM  picks up allowance that a once-nightly run would have left unspent.
REM
REM  IT RESUMES BY ITSELF. Each summary is cached on the transcript SHA,
REM  so a meeting already summarised is skipped; the next night simply
REM  continues down the list. No state file, nothing to corrupt.
REM
REM  The interpreter is pinned: six pythons are installed on this box and
REM  only Python311 has dateutil, yt_dlp and whisperx.
REM ===================================================================

setlocal
cd /d "%~dp0"

set "PY=C:\Users\jdeas\AppData\Local\Programs\Python\Python311\python.exe"
set "SCRIPT=summarize_meeting.py"
REM A PROVIDER, NOT A MODEL, and do not be tempted to pin one here.
REM
REM Two reasons, the second being the expensive one:
REM   1. Pinning a name is what broke this before. gemini-2.5-pro was the
REM      hardcoded default and is now a 404, so every run produced nothing.
REM   2. THE LADDER IS A QUOTA POOL. The free-tier allowance is 20 requests
REM      per day keyed on the model FAMILY (quotaDimensions says
REM      {'model': 'gemini-3-flash'}), so separate families have SEPARATE
REM      buckets. Walking three is ~60 requests/night; pinning one is 20.
REM
REM The ladder already tries gemini-3.5-flash first, so this gets the
REM preferred model AND the other buckets once its 20 are spent.
REM --limit 6 IS WHAT MAKES THE OVERVIEW STEP ABOVE REACHABLE. Running first
REM inside a single invocation protects nothing when this pass is unbounded:
REM it drains the day's allowance every hour, so the NEXT run's overview step
REM finds a wall. Measured over the first six wired runs (2026-10-10 19:05 to
REM 10-11 00:05): four hit "out of daily allowance" immediately and only two
REM got a request. A per-run ceiling spreads the same daily allowance across
REM the 24 runs instead of letting the early ones take it all.
REM
REM 6 and not 2: the queue is tiered, so the first unwritten meetings are the
REM newest ones, and those are the summaries a reader notices missing.
set "ARGS=--all --limit 6 --model gemini"
set "NAME=summaries"

if not exist "logs" mkdir "logs"

for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"') do set "TODAY=%%i"
set "LOG=logs\%NAME%_%TODAY%.log"

for /f %%t in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-ddTHH:mm:ss"') do set "NOW=%%t"

echo.>> "%LOG%"
echo ============================================================>> "%LOG%"
echo [%NOW%] starting %SCRIPT% %ARGS%>> "%LOG%"
echo ============================================================>> "%LOG%"

echo [%NOW%] starting %SCRIPT% %ARGS%  (logging to %LOG%)

REM INGEST READER CORRECTIONS FIRST, because it spends no API allowance at
REM all -- it is one CSV fetch -- so it must not sit behind a step that can
REM stop on quota. Nothing else in this file pulls the responses sheet, which
REM meant a stranger's correction was visible only when someone ran the script
REM by hand. Measured 2026-10-14: 0 submissions had arrived since 09-29, so
REM the gap had cost nothing yet; it was still the one path into this archive
REM that depended on somebody remembering.
REM
REM IT QUEUES, IT NEVER APPLIES. Submissions land with status "pending" for
REM human review (status "accepted" for the whitelisted owner tokens), and
REM applying is a separate deliberate run of apply_corrections.py. A public
REM write path into a civic record is an abuse target and these corrections
REM are meant to become eval ground truth, so an unreviewed auto-apply would
REM defeat the purpose -- see ingest_corrections.py's own header.
REM
REM Dedup is by content hash, so re-fetching the same sheet every hour only
REM ever adds genuinely new rows and preserves existing review decisions.
REM That is what makes an hourly attempt safe rather than merely cheap.
"%PY%" -u ingest_corrections.py >> "%LOG%" 2>&1

REM BACKFILL FIRST, while there is still allowance to spend. The subject
REM field was added after 248 summaries had been written; deriving those
REM from the summaries already on disk is ~2 requests, where asking again
REM from the transcripts is 248 and about four days of quota. It is a
REM no-op once every summary carries a subject, and it exits 0 when there
REM is no allowance, so it is safe to attempt every hour.
"%PY%" -u backfill_subjects.py --apply >> "%LOG%" 2>&1

REM COMMITTEE OVERVIEWS GO FIRST, AND THE ORDER IS THE WHOLE DECISION.
REM
REM Whatever runs first gets the allowance, so this is a statement about what
REM the allowance is FOR. Jason's call, 2026-10-10: a committee overview --
REM even one built from a quarter of that body's meetings -- is more useful to
REM a reader than another summary of an individual meeting from two years ago.
REM The overviews will be redone when the per-meeting coverage is fuller; the
REM 1,691-meeting backlog is not going anywhere in the meantime.
REM
REM IT SELF-BALANCES, which is why a fixed limit is safe here. Each overview
REM is cached on the sha of the summaries it was built from, so once the 19
REM active bodies have one this step spends ZERO requests per hour and the
REM whole allowance flows back to the backlog by itself. It only wakes up
REM again when a body's summaries actually change -- a new meeting, or a
REM backfilled old one -- which is exactly when its overview is stale.
REM
REM --limit 4 rather than unbounded: 18 bodies still need one, so this fills
REM them in over about five runs while leaving the per-meeting pass below its
REM own ceiling. It cannot run away, because an EXISTING overview is only
REM redone once its body has gained MIN_NEW_SUMMARIES (see summarize_committee)
REM -- without that rule a body gaining one summary would spend a request to
REM move a sentence, which is what happened to the Building Committee at 21:05
REM on 2026-10-10.
"%PY%" -u summarize_committee.py --active --limit 4 >> "%LOG%" 2>&1

"%PY%" -u "%SCRIPT%" %ARGS% >> "%LOG%" 2>&1
set "RC=%ERRORLEVEL%"

REM PUBLISH WHAT THIS RUN PRODUCED. summarize_meeting rebuilds each page as
REM soon as it writes the sidecar, but it does not commit -- so publication
REM used to be a side effect of TRANSCRIPTION, whenever create_subtitles
REM happened to stage 20*/ next. Measured 2026-09-27: 16 summaries waiting on
REM a transcription that had nothing to do with them, and if transcription
REM stalls they wait indefinitely.
"%PY%" -u publish_summaries.py >> "%LOG%" 2>&1

for /f %%t in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-ddTHH:mm:ss"') do set "NOW=%%t"
>> "%LOG%" echo [%NOW%] EXITED with code %RC%

REM Count what exists now, so the log answers "is this making progress?"
REM without anyone having to reconstruct it from the run output.
REM No pipe: inside a for /f the ^| escaping reaches PowerShell as a literal
REM caret and the whole command fails. @(...).Count needs no pipe.
for /f %%c in ('powershell -NoProfile -Command "@(Get-ChildItem -Path . -Filter *.summary.json -Recurse -Depth 1 -ErrorAction SilentlyContinue).Count"') do set "TOTAL=%%c"
>> "%LOG%" echo [%NOW%] summaries on disk: %TOTAL%
echo [%NOW%] exited %RC%; summaries on disk: %TOTAL%

endlocal
