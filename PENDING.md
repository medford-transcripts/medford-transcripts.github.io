# Pending

Open items with the measurement that established them, so none of this is
re-derived. Standing rule: file it here before it is compacted away.

Last updated 2026-10-09.

## Open, blocked on Jason

- **Parcel directory is lossy; re-run it.** `54 Dwyer Cr` is absent from
  `street_list_parcels.json` in both indexes (the street jumps 50 → 57), and
  no Teixeira or Fairchild appears anywhere in it, though both are on the
  address per Jason. `build_parcel_directory.py` silently drops a parcel when
  the use-code is not residential OR the owner parses as an entity
  (`LLC|TRUST|REALTY|…`), so "Teixeira Daniel Trust" would vanish.
  **Blocked:** `download.massgis.digital.mass.gov` resolves (16.15.252.219) but
  resets the connection from this machine, while `medfordma.org` returns 200 —
  so it is that host specifically. Needs the zip fetched by hand:
  `L3_SHP_M176_MEDFORD.zip`. Then re-run with per-address rejection logging.
  **Why it matters:** the parcel file is how a spoken name gets its spelling
  verified. Of 77 clusters that state a name + address, only 25 addresses were
  found and 7 names verified. That 7 is a floor set by this gap, not a measure
  of the method.

## Open, actionable

- **Official city-page links reach only 22 of 88 meeting types.**
  `official_body_url()` IS wired into `make_committee_pages.py:185` and 22
  committee pages carry a link, so this was never dropped — it under-matches.
  `utils._body_key()` is exact-match only, and the city names bodies
  differently from our meeting types. 18 roster bodies match nothing:
  Historic District Commission, License Commission (vs our "Liquor License
  Commission"), Parks Commission (vs "Park Commission"), Small Cell Committee,
  Library Trustees, Cemetery Trustees, Retirement, Airplane Noise Advisory,
  Commission of Trust Funds, Commission on Parking Policy, Community Fund
  Committee, Community Garden Commission, Consumer Advisory Commission, Fire
  Department Facilities Task Force, Keep Medford Beautiful, Neighborhood
  Ambassadors, Promote/Prevent/Support Behavioral Health, Civic Auditorium.
  Fix is an alias map, not fuzzy matching — "Historic District Commission" and
  "Historical Commission" are two REAL and DIFFERENT bodies, so a fuzzy match
  would conflate them.

- **Paragraph breaks land mid-sentence.** `PARA_GAP_SECONDS`/`PARA_MIN_WORDS`
  in `srt_lines.py` fire on a timing gap alone. Require sentence-ending
  punctuation on the preceding block as well.

- **Long monologues are hard to scan** — no visual anchor for who is speaking.
  Indent continuation blocks (n>1), or repeat the byline. Note: continuation
  lines carry NO `data-speaker`, which is correct (nothing for the correction
  form to rewrite) but means a repeated byline must come from the renderer,
  not the attribute.

- **11 corrections sit `accepted` but unapplied**, all from Jason's desktop
  token, 2026-09-27..29: `YV6lriLOtwQ`, `Ewo7VA32tkU` (3), `CAS00002526` (3),
  `CAS00002522`, `CAS00002523`, `MCM00001099` (2). Deliberately not applied —
  he asked only for the phone submissions.

- **40 machine roll-call proposals are `pending`** review in the queue.

## Speaker identification — measured, not yet built

Of the top 400 unidentified cross-matched clusters:

| | |
|---|---|
| thin (matcher artifacts) | 63 |
| substantive | 328 |
| → no name cue in the transcript at all | **232 (71%)** |
| → state name + address | 77 |
| → self-name, no address | 19 |
| address found in parcel file | 25 of 77 |
| owner name agrees | 7 |

- **`toid.py`'s ranking is misleading.** It sorts by how many meetings
  reference a cluster, and the top entries are artifacts:
  `U1EIl_L-LWc_SPEAKER_00` is 1 block / 17 words / 4 seconds matched into 31
  meetings; `o9F0qYH9Geo_SPEAKER_05` is 6 words of "Thank you." across 28.
  Short turns carry almost no speaker information. Rank by meetings × speech
  volume, or apply a floor (>=50 words AND >=20s) as done in the table above.

- **The Zoom overlay works and is the only route to the 71%.** Verified on
  `nqVIJ3wsDWg` t=12677: the frame reads "Talking: BDan Fairchild", matching
  his spoken "B. Daniel Fairchild". 10 s of video is ~244 KB via yt-dlp
  `--download-sections`, one ffmpeg call for the frame. It is also MORE
  reliable than the text: the transcript's own intro cue produced
  "Lessenhaupt", which was the PREVIOUS speaker being thanked.

- **Two overlay formats seen, and one blind spot.**
  - 2020-12-01 City Council: participant name bottom-left ("Breanna
    Lungo-Koehn") on a full-screen speaker view.
  - 2022-06-14: "Talking: Council Chambers" bottom-right — names the ROOM, not
    the person, when the feed is the in-room camera.
  - 2024-12-11: Zoom **screen-share** (a document) — no name anywhere. During
    presentations there is nothing to read.
  - Pre-2020 (e.g. 2019-04-01) is in-person chamber video with no annotation.

- **Jason's steer (2026-10-07):** post-2020 most meetings are hybrid or
  Zoom-only, so one speaker at the podium does not mean the next is also
  in-person. **Subcommittee meetings are more often Zoom — start there**,
  especially for a cluster that appears in both a subcommittee and a main
  meeting.

- Frame grab is ~20-40 s per meeting, dominated by throttled download
  (~20 KB/s). For production, pull ONE frame at a timestamp where the target
  cluster is known to be speaking — one frame per cluster, not per meeting.

## Also noted

- `city_council_president` has only 2 entries in `councilors.json`; the gavel
  is missing from most years.
- Orphan directory `2025-08-28_afnvZAYk2_M`.
- 363 published pages have no `.words.json` because they have no `model.pkl`.
  They never worked; regenerating cannot fix them. See the memory note.


## Face matching — measured 2026-10-07, not built

Jason's framing is wider than identification: use face as a CONFIRMATION
signal for embedding matches, to raise confidence, safely lower the match
threshold, detect blended clusters, and possibly improve diarization.

**Coverage, of 676 substantive unidentified clusters:**

| route | clusters |
|---|---|
| names itself in the transcript | 110 |
| no cue, post-2020, YouTube-hosted | 218 |
| no cue, post-2020, other host (MCM/CAS) | 229 |
| no cue, **pre-2020** | 119 |

The 119 pre-2020 have NO Zoom overlay to read -- video identification there is
face or nothing. The 229 on MCM/CAS need their own slicing path before any
video route works at all. So the Zoom overlay alone reaches at most 218, and
only the remote speakers among them.

**Confirmation opportunity, from 856 scored embedding matches:**

    min 0.701  p10 0.785  median 0.924  p90 0.993
    0.70-0.75:  54      0.85-0.90: 139
    0.75-0.80:  46      0.90-1.00: 547

~100 matches (12%) sit in the weak 0.70-0.80 tail -- exactly the band a second
signal would confirm or reject. The floor at 0.701 is the threshold itself:
nothing below was ever attempted, so a corroborating signal is what would let
it drop safely.

Also: **30,655 labels carry provenance "unknown"** against 856 embedding_match.
The unknown pool dwarfs everything and is its own problem.

**THE DESIGN THAT AVOIDS THE BIOMETRIC DATABASE.** The confirmation use case
needs face COMPARISON, not face IDENTIFICATION: "do these two speaking moments
show the same person?" is a same/different judgement inside our own corpus, and
it never requires a name/face link. If the only thing persisted is the pairwise
verdict -- which is what a speaker_ids cross-reference already is -- and the
templates are discarded, there is no face database at rest to leak, subpoena or
inherit. Naming still comes from the Zoom overlay, the transcript, or Jason.

That converts "I won't abuse this" into "this cannot be abused that way."
Jason's own words: "the only thing preventing me from doing that is my
discretion." A policy; this would be a property.

Open questions before building: scope strictly to speaking moments; decide
whether templates are ever written to disk (recommend no); keep it out of the
public repo either way, as voiceprints already are.


## Biohash the voice embeddings too — filed 2026-10-07, sequencing matters

Jason asked whether the keyed-projection idea applies to `embeddings.pkl` as
well as to any future face templates. It does, and the case is STRONGER there:

- The voiceprints already exist, on disk, today. Face templates are
  hypothetical; this is a live exposure.
- Same mathematics. Speaker embeddings are fixed-length vectors compared by
  cosine similarity, so a secret orthogonal projection preserves the metric
  and `track_speakers.match_embeddings()` works unchanged on transformed
  vectors. The 0.70 threshold keeps its meaning.
- It makes a leak CANCELABLE. Today a voiceprint leak is permanent — you
  cannot reissue someone's voice. Under a keyed projection you re-key and the
  leaked templates are inert.

**DO NOT RUN THIS WHILE THE MATCHER IS IN USE.** Every stored embedding has to
be transformed once, and every later comparison must use the same R. Mixing
transformed and untransformed vectors does not raise an error — it silently
returns wrong similarity scores, which is this project's recurring failure
shape. Requirements before starting:

  1. a version marker inside the pickle, so a mismatch is loud rather than
     silent, and the matcher refuses rather than guesses
  2. a quiet window: the transcription loop and any video sweep stopped, since
     both call the matcher
  3. R stored in `credentials/`, and NOT in the same backup as the templates —
     co-locating them collapses the entire benefit
  4. a before/after check that match scores are preserved on a held-out set;
     an orthogonal projection should reproduce them to float precision

**Consider the cheaper option first.** The durable product of the embeddings
is the `speaker_ids` cross-reference graph, not the vectors. If the vectors
are only needed to match NEW meetings against old ones, the question is
whether all of them must be retained or only a representative set per
identified person. Fewer templates beats better-protected templates, and it
is less work.

Scope note: this protects against LEAK, not against USE. Transformed
embeddings still identify speakers — that is the point, and per PRINCIPLES.md
§4 the capability is wanted. The threat it addresses is templates escaping on
their own: a bad commit, a backup, a stolen drive.

## Video sweep -- RUNNING. Automatic fallback built; 0 wrong names so far

`identify_from_video.py` is now a resumable queue, not a one-shot grab. State
in `video_id_frames/sweep.json` (gitignored with the frames -- they are
photographs of people).

    --sweep     grab one attempt per due cluster, advancing on failure
    --pending   what is awaiting a read, with a per-strip legend
    --record -  take verdicts from stdin
    --retile    rebuild tiles from frames on disk (free)
    --reground  recompute transcript ground truth and re-score
    --status    progress and the error measurement

**The fallback is automatic in the advance, not the verdict.** The reader
answers only "is there a name in this image"; the script owns which meeting
that image came from, when to retry and when to give up. A "room" verdict bars
the WHOLE meeting (the label describes the camera feed); any other failure
bars only that (meeting, speaker key) pair. VERIFIED END TO END: one cluster
read as gallery view in meeting 1 and moved itself to another, where it came
back unanimous.

**Reads are tiled strips.** One band per frame, stacked into one image with
magenta seams -- one read per cluster-attempt instead of one per frame, which
is what makes 277 candidates affordable. A camera-off frame substitutes the
CENTRE band, because Zoom puts the name card there; that one change turned six
black strips into a clean "Michael Downs".

**The legend is what made reads determinate.** Strip k of a slice starting at
t is at t + (k-1)*GRAB_EVERY, so the SRT says who was talking in each strip.
It has self-validated repeatedly: non-target strips name the speaker the SRT
has at that second ("Andre Leroux, Chair" on "this is Andre LaRue, the chair").

**MEASURED SO FAR: 29 named, 14 with transcript ground truth -- 7 exact, 7
spelling variants, 0 disagreements.** Every variant is the overlay CORRECTING
the ASR on an unusual surname (Dubrule/Dubrul, Rettenmeier/Rattenmayer,
Junghans/Anhansen, Caracci/Karachi, Champy/Champey, Zachrison/Zacherson,
Fischer/Fisher). That comparison is two noisy sources, not frame-vs-truth.

### Rules the reads established, each on evidence

- `MIN_TURN_FOR_VIEW = 5.0s`. A 3.9s turn read "Alicia Hunt" while a 15.6s turn
  by the same cluster read "Margaret Moran" on both overlay formats. Zoom
  switches the active-speaker view on SUSTAINED speech, so a short interjection
  shows the PREVIOUS speaker.
- **Live-caption avatar initials are the best signal.** They are Zoom
  attributing the utterance, so no view-switch lag, and they work on turns far
  too short to move the view. CB/EH/DE matched the SRT's three speakers exactly
  on one tile.
- **Never read text inside a screen share.** "10. Nicole Morell" was a bullet
  on a shared slide. Only the chrome Zoom draws counts.
- **Never harvest a gallery frame's roster** -- an attendance record of people
  who never spoke, forbidden by PRINCIPLES.md §2.
- Pronouns come off BEFORE the "/" split, or "Divya Anand she/her" becomes
  "Divya Anand she" -- a plausible-looking wrong name, the worst kind.
- `weak:<name>` holds a candidate seen only on short turns without publishing
  it; a repeat from a different meeting is corroboration rather than a rule
  invented to justify the first read.

### Open

- **The sweep is NOT finished.** ~92 of 277 candidates touched. Resume with
  `--sweep --limit 20` in a loop (bounded runs: one long process was killed for
  memory), then `--pending`, read, `--record -`.
- **Nothing has been written to speaker_ids.json yet.** Naming goes through
  the cluster HOME via apply_corrections so propagate() carries it.
- Coverage ceiling: screen shares and in-room cameras are blind. Of reads so
  far the common failures are screen share, "Council Chambers", and display
  names that are not full names ("Caroline", "PNoone", "Sarah M_TGE",
  "Jack's iPhone" -- rejected by A_DEVICE).
- Self-ID patterns widened from the legends (contraction, role-first, "this is
  X with Y", "for the record, X with Y"); all now pass through
  plausible_name(), which had been letting "City Hall" through as ground truth.

### Two unmeasured signals seen during the sweep, filed not spent

- **The Zoom MUTE ICON is a hard exclusion.** A muted participant produces no
  audio, so a tile showing the mic-slash cannot be the voice at that instant.
  Seen on 3V2QNiwuc-M_SPEAKER_00, where it ruled out one of the two visible
  tiles. That is a fact about the platform rather than a heuristic, and it
  would narrow gallery frames the active-speaker border does not resolve --
  but the band crops, so "the only unmuted tile VISIBLE" is not "the only
  unmuted tile". Worth building with the full frame, not the strip.
- **Physical desk nameplates in chamber video.** 63m6ohF-DtU framed "Kathy
  Kreatz / School Committee" on the dais. If the in-room camera reliably
  frames the person speaking, the nameplate in front of them identifies them
  -- which would reach the in-room speakers the Zoom overlay never can, and
  they are a large share of the failures. Needs the camera-follows-speaker
  assumption measured before it is worth anything.

## The date+duration dedup rule MEASURED 0% PRECISION -- do not ship it

Jason asked why the one-day-offset duplicates were being filed instead of
fixed, so it was built and measured before applying. The result says do not
apply it corpus-wide.

**Rule tested:** same meeting_type, meeting dates within 2 days, durations
within 5%, not already linked. Validated against transcripts (5-gram
containment >= 0.30) on every candidate pair where BOTH copies happen to be
transcribed:

    176 candidate pairs; 24 validatable -> 0 true, 24 FALSE  (0.0%)

The false positives name the reason: `Election` and `Jazz Festival` publish
many similar-length videos on one day -- candidate profiles, festival sets --
so duration agreement there is coincidence. Adding the constraint the metadata
pass already has (DIFFERENT channel) and restricting to public bodies:

    72 candidate pairs; 1 validatable -> 0 true, 1 FALSE  (0.0%)
    the one: TYJHfPvQgEo / MCM00000873, 2 days apart, 2.4% length,
             containment 0.001 -- two genuinely different School Committee
             meetings two days apart

**The absence of evidence is itself the finding.** Only 1 of 72 candidates has
both copies transcribed, because whenever both ARE transcribed the existing
passes already catch them. So the remaining 71 are precisely the population
with no evidence either way, and the single data point available contradicts
the rule. 2 days is too loose for a body that meets often.

**What was done instead:** the Building Committee's 9 were reviewed ONE AT A
TIME and marked `manual_rule` + `manual_correction`, each against a keeper
verified visible, published and summarised:

    +1d  3.0%  CAS00001686 -> A1IveHErhfY     +0d  2.6%  CAS00002130 -> Gg7MfqcnomU
    +1d  3.1%  CAS00001708 -> rzmG_N2g03Y     +0d  1.0%  CAS00002416 -> mtlACKVIlfY
    +1d  1.0%  CAS00001736 -> bv-PbDpiP-8     +1d  1.5%  CAS00002292 -> h56i5SspnTk
    +1d  0.4%  CAS00001754 -> zIDY2XMKUO4     +6d  0.1%  CAS00002415 -> CH7OeH8n9X8
    +1d  0.2%  CAS00002349 -> -ixpTUy1PFo

Building Committee: 66 visible, 65 published, **1 outstanding** (CAS00002457,
left as a separate meeting). Down from 16.

**For the other 71 a different signal is needed, not a looser threshold.**
Candidates: fetch only the audio length and first minute rather than the whole
recording; or transcribe ONE of each pair and let find_duplicate_transcripts
decide, which costs one transcription to clear a pair instead of two.

## Same date, very different lengths: WORD COUNT is the discriminator

Jason's triage, 2026-10-11: same date and vastly different lengths is either
two meetings concatenated (keep the longer), dead air (keep by source
priority), or two same-day meetings (keep both). Applied to the Building
Committee's four unresolved cases, and one measurement makes it mechanical
WHERE EITHER COPY IS TRANSCRIBED:

    MCM00000884 (3831s) vs dFRUMZnF2Cc (6898s) -- 44% apart on duration
      words: 7,961 vs 8,085          -> 1.5% apart on CONTENT
      5-gram Jaccard 0.667, containment 0.807
      dFRUMZnF2Cc opens "yeah it libby can you hear us now... it's really
      funky" -- about 50 minutes of pre-meeting sound check

So **duration is the wrong axis and word count is the right one**:

| branch | signature |
|---|---|
| dead air | word counts ~equal, durations differ |
| concatenated | the shorter ones' words SUM to the longer's; high containment, low Jaccard each way |
| two meetings | word counts differ AND Jaccard is low both ways |

Resolved with it (all five marked `duplicate_method: manual_rule`,
`manual_correction` so no metadata pass reverses a human rule):

- `CAS00001740` -> `dFRUMZnF2Cc` (dead air; official source wins)
- `CAS00002256` -> `T0WlE3L4gXY` (dead air, 6933s vs 8663s, no same-body
  sibling sums to the longer; official Medford Public Schools over Castus)
- `CAS00001863`, `CAS00001864`, `MCM00001454` -> `0u-fMI_TT0Q` (concatenated:
  1257 + 1830 = 3087s, 92% of the merged 3350s; keep the longer)
- `CAS00002457` KEPT: 3038s on 06/11 vs CT9F89z4GEc 4178s on 06/12, nothing
  sums, so two separate meetings. Recorded in `dedup_reviewed` so it is not
  re-litigated.

**The trap this hit, worth keeping:** the first attempt pointed CAS00001740 at
MCM00000884, which is itself skipped -- hiding a meeting behind a hidden copy.
identify_duplicate_videos has an explicit guard for exactly that; a hand edit
does not. Always chain to the VISIBLE keeper.

Not automated: the word-count test needs one copy transcribed, and the
outstanding Castus items are not. Where neither is transcribed, duration plus
the same-body sum test is all there is.

## The one-day offset rule, now specified by measurement -- 2026-10-11

Jason asked how many of the Building Committee's outstanding meetings are
unidentified duplicates. Of the 16 then outstanding, **every one was MCM
Castus** -- not a single MCM Archive item -- and:

| | |
|---|---|
| duplicates of an already-published meeting | 11 |
| two Castus meetings vs one merged YouTube video | 2 |
| genuinely unresolved on length | 3 |

**The 11.** Nine match a published MHSBC meeting; two matched published copies
filed under `MPS School Committee` at 0.0% duration difference
(`CAS00001702`=`MCM00000887`, `CAS00002005`=`MCM00001714`) and are FIXED --
the MCM copies are re-typed into the body, the Castus twins auto-skipped, so
published went 63 -> 65 and outstanding 16 -> 14.

**Why the other nine are invisible to both passes:** eight are +-1 day with
duration within 5%, so `identify_duplicate_videos` cannot group them
(exact-date key) and `find_duplicate_transcripts` cannot compare them (the
Castus copy is untranscribed, so there is nothing to compare). The ninth,
`CAS00002415` vs `CH7OeH8n9X8`, is 5516s against 5513s -- 0.1% -- but SIX days
apart, because the YouTube copy's date is wrong.

So the rule to add: same body, within N days, duration within 5%. Eight of the
nine need N=2; the forum needs N>=7. **The guard it must not break:**
`CAS00002546`/`CAS00002547` are two DIFFERENT advisory-team meetings on the
same date, so duration has to do the separating, and a date-only widening is
unsafe.

**The segmentation case is not a duplicate and should not be treated as one.**
`CAS00001863` (1257s, Comms & Engagement) and `CAS00001864` (1830s, MCHSBC)
are two separate 2024-09-18 subcommittee meetings; the YouTube copy
`0u-fMI_TT0Q` (3350s) is BOTH concatenated -- 3087s of 3350s, 92%. The Castus
pair is the better-segmented record. Hiding them loses the segmentation;
transcribing them duplicates text already published in the merged video.
A judgement, not a rule.

**Still unresolved, same date or +-1 day but lengths disagree:**
`CAS00001740` (3831s vs 6898s, 44%), `CAS00002256` (6933s, 20% same day),
`CAS00002457` (3038s vs 3038/27%).

## 16 duplicate pairs are flagged but NEITHER copy is hidden -- 2026-10-11

Found while reading the first 19 committee overviews. An entry can carry
`duplicate_id` pointing at another published entry with **neither** marked
skip, so both pages are live and both get summarised:

    pairs flagged duplicate, both copies published : 16
    of those, both also summarised                 :  7
      MPS School Committee 3, High School Building Committee 2,
      MPS Rules & Policy 1, MPS Strategic & Capital Planning 1

Effect: those bodies' overviews double-count a meeting. The Building
Committee's 63 is really 61 (`AhbnPsYYkrc`/`MCM00001794`,
`L-37LV9dgxU`/`MCM00001748`).

**Neither existing pass fixes it.** `identify_duplicate_videos` reports 0
pending changes because it groups on (meeting_type, meeting_date) and these
pairs disagree about the date -- the same blindness as the Castus offset.
`find_duplicate_transcripts` counts a pair as "already marked" when
duplicate_id exists, **without checking whether either copy is actually
hidden**, so its 123-of-140 "already marked" includes these. That is the
residue `_dedup_protected`'s own comment describes: pairs whose skip_reason
still reads "transcript similarity 0.98" while skip is False.

**The repair is cheap and needs no new similarity judgement**: for a pair
already asserted to be duplicates, apply the existing keeper rules
(`prefer()` / BEST_CHANNELS / already-transcribed) and skip the loser. It
hides up to 16 published pages, so it wants a decision rather than a quiet
apply. Better still, fix `find_duplicate_transcripts`' "already marked" test
to mean "one of them is hidden", which stops the class recurring.

## Tier 2 search: full transcript text -- not built, 2026-10-09

`search_index.json` covers titles, bodies, dates, 465 names and the summaries
(0.89 MB, shipped whole). It does NOT cover transcript text: 2,376 English
pages hold ~207 MB, about 35M words, and the front page says so rather than
implying coverage it does not have.

The shape is settled -- a term-sharded postings index emitted from the SRTs by
srt2html, fetched a shard at a time, which is Pagefind's trick without
Pagefind's HTML crawl. Expect 50-150 MB on disk. **The browser is not the
constraint** (one or two shards per query); the repo is, since `.git` is
already 8.3 GB and the shards would churn on every publish. So the open
question is WHERE the artifacts live -- same repo, an orphan branch, a second
repo served from Pages -- not which library to use.

Two smaller things fall out of the same work:

- **The sitemap is 7 days stale**: 151 published English pages are not listed
  (`python check_sitemap.py` reports it). Own-search does nothing for
  discoverability -- an in-browser index is invisible to Google -- so the
  crawler side is still worth keeping current.
- **Watch `search_names_include.txt`.** Officials from outside city government
  fail both the roster test and the 5-meeting recurrence test. Pat Jehlen
  (state senator, 4 meetings) is in there; MSBA staff and the federal
  delegation are the likely next ones. A periodic sample of the 3-4 meeting
  band is how they get found.

## Committee overviews -- built 2026-10-09, three gaps it exposed

`summarize_committee.py` writes a body's standing overview from the archive's
own per-meeting summaries (not the transcripts: every earlier attempt from
full transcripts came back weighted on one meeting, which is structural, since
millions of characters means truncation decides the answer). Rendered by
`make_committee_pages.overview_block`. Open items:

- **The two-stage pass for large bodies is NOT built.** One request holds
  400k characters; the Building Committee needs 96k for 58 meetings, so it
  fits. City Council does not -- 504 meetings, 40 summarised so far and
  climbing -- and will need a digest per period, then a digest of the digests.
  `summarize_committee` refuses with a message naming this rather than
  silently truncating. Build it when a body first exceeds the cap; an untested
  path that never runs is how unmeasured passes accumulate here.

- **Duplicate detection misses the ONE-DAY OFFSET, and 17 MHSBC rows show
  it.** Castus dates a meeting the day the city posted it and YouTube the day
  it happened, so `CAS00002553` (10/05/26) and `CP5ho6yZUqo` (10.6) are the
  same meeting with no `duplicate_id` between them. Effect today: the
  committee tables count those meetings twice. Effect if it is ever fixed the
  wrong way: `summarize_committee` would weight a meeting double, which is the
  exact bias it exists to remove -- it warns when two summarised meetings name
  each other, and that check does not fire on an unflagged pair.
  **THIS HAPPENED the same day, 2026-10-09**: `CAS00002553` was transcribed
  and summarised alongside `CP5ho6yZUqo`, so the Building Committee page now
  reads 67 meetings for 66 and the first overview weighted that meeting twice.
  `summarize_committee` now prints POSSIBLE DUPLICATE for a same-length pair a
  day apart (12,701 s vs 12,846 s caught it) and deliberately drops NEITHER,
  because `CAS00002546`/`CAS00002547` prove two real meetings can share a
  date. The durable fix belongs in the dedup, not in the consumer.

- **Two MHSBC subcommittee meetings are typed `MPS School Committee`.**
  `MCM00000887` (2024-05-07 Rules & Onboarding) and `MCM00001714` (2025-01-23
  Communications & Engagement) are the only copies the archive holds of those
  two meetings, and both route to the parent body, so the Building Committee
  page under-counts and its overview cannot cite them. The Castus copies
  (`CAS00001702`, `CAS00002005`) ARE typed correctly but are untranscribed.
  Fix is a keyword or a per-id override, not a retype of the MCM titles --
  those are the city's words (PRINCIPLES #6).

## 40 truncated translation pages, found 2026-10-08

The licence-footer backfill could not touch 40 pages because they have no
`</body>` to insert before -- they are stubs from failed translation runs,
not damage from that pass. `2013-06-05_LlmLze0ItRE.pt-BR.html` is 205 bytes;
the `2016-12-21_JW2qCmyiOow` set is ~2 KB each across ar/es/ht/km/ko/pt/ru.
They are published and indexed in that state. Regenerating the affected
meetings with `srt2html.py -i <id> -f` should rebuild them, but that path has
been killed for memory twice on this machine while the transcription loop is
running, so it wants a quiet window. List them with the backfill's own check:
a page under `20*_*/` with no `rel="license"` is one of these 40.


## Model ladder -- automatic changes (model_ladder.py)

Each line is a change the summary pipeline made to its own model ladder. State: model_ladder.json; undo by editing that file.

- 2026-12-07 gemini-4-hydrogen keeps the top: bakeoff score 2 vs gemini-3.8-flash's 2
- 2026-12-07 gemini-3.7-flash added above the Pro entries (extra free quota)
