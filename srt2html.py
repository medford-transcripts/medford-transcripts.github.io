import datetime, time 
import os, shutil, asyncio
import io
import json, glob
import collections
from xml.etree import cElementTree
import re
import argparse
import pypdf
import dateutil.parser as dparser
from rapidfuzz import fuzz, process

import ipdb

#from wordcloud import WordCloud

# dependency hell... 
#pip install googletrans
#pip install httpx==0.28.1 --ignore-requires-python
#pip install openai
from googletrans import Translator, constants

import yt_dlp

# imports from this repo
import utils, supercut, fix_common_errors, scrape
import titles
import download_castus
import srt_lines
import make_committee_pages
from urllib.parse import quote
from html import escape
from site_url import site_url, SITE_ROOT

# ---------------------------------------------------------------------------
# TRANSLATIONS ARE OFF.
#
# googletrans 3.4.0 is broken: half the target languages raise
# AttributeError("'NoneType' object has no attribute 'send'") and the other
# half silently return the input unchanged. Either way the generator was
# writing ENGLISH into pages served as lang="ar" / "km" / "ru" -- i.e. ~20,000
# near-duplicate pages, the exact pattern Google treats as scaled content
# abuse, on a domain that is already struggling to stay indexed.
#
# The translated pages have also been removed from git tracking. They are NOT
# deleted -- they are still on disk and still in history at
#     01245267f2de2472f2563765052468ad376ca6bc
# See the recovery banner at the top of plan.txt.
#
# Translations DID work roughly a year ago, so older pages are genuinely
# translated and are the ones worth restoring first. The intended path forward
# is to translate the Phase 8 SUMMARIES (short, cheap, spot-checkable) rather
# than raw transcripts.
#
# Set this back to False only after replacing googletrans AND adding a check
# that the returned text actually differs from the input -- the silent failure
# mode raises nothing, so exception logging alone will not catch it.
TRANSLATIONS_DISABLED = True

# file suffixes of the retired translated pages, used to keep them out of the
# sitemap even while they remain on disk
#
# ".en.html" IS ON THIS LIST, and it is the one that was doing damage. English
# briefly had its own language suffix; the canonical English page has always
# been "<base>.html". Exactly one ".en.html" survives that era
# (2023-06-06_CftWif4v9Wc) and it is a 1,428-byte TRUNCATED stub: no transcript
# body, unterminated <a href> tags, language links pointing at ".srt.html"
# names that never existed -- and a self-referential <link rel="canonical">.
# Because it did not match any retired suffix, make_sitemap advertised it to
# crawlers right beside the intact 153 KB page, so a thin duplicate competed
# with the real transcript and claimed to be the original.
#
# Excluded rather than deleted: the URL has been in the sitemap, the real page
# is unaffected, and dropping it from the sitemap stops the harm without
# turning a crawled URL into a 404. See PENDING.md for the 21 truncated pages
# this came from and the non-atomic write that produces them.
TRANSLATED_SUFFIXES = (".en.html", ".es.html", ".pt.html", ".pt-BR.html",
                       ".zh-cn.html", ".ht.html", ".vi.html", ".km.html",
                       ".ru.html", ".ar.html", ".ko.html")


def is_translated_page(path):
    """True for a retired per-language transcript page."""
    return str(path).endswith(TRANSLATED_SUFFIXES)


def page_path(basename, language):
    """The PUBLISHED path of a transcript page -- what a reader fetches.

    Also the canonical URL, so this is the one the markup must name.
    """
    if language == 'en':
        return basename + '.html'
    return basename + '.' + language + '.html'


def render_path(basename, language):
    """Where a page is BUILT, renamed over page_path() once complete.

    WHY PAGES ARE NOT WRITTEN IN PLACE. A transcript page is not written once;
    it is STREAMED, through a handle opened and closed repeatedly -- once to
    start the document, once per speaker turn in finish_speaker(), once for the
    stats table, once for the footer. For a 4-hour meeting that is thousands of
    reopens, and the file sat on its PUBLISHED path for all of it. So the live
    page was incomplete for the whole render, and `open(..., 'w')` destroyed
    the previous good copy before the first byte of the new one was written.

    Kill the process anywhere in that window -- and three long passes were
    OOM-killed on this box in October -- and the published page is a stub. That
    is the measured shape of the damage: 21 truncated pages arriving in
    whole-meeting clusters of 9, one interrupted run per cluster, including a
    1,428-byte stub that the sitemap then advertised beside the real page.

    Building on a `.tmp` and renaming makes the failure mode staleness instead
    of a stub: an interrupted render leaves the PREVIOUS page serving, intact.
    `os.replace` is required rather than `os.rename` -- on Windows, rename onto
    an existing path raises, and replace is what utils.write_atomic already
    uses for the same reason.
    """
    return page_path(basename, language) + '.tmp'


def publish_page(basename, language):
    """Move a finished render onto its published path. Returns True if moved."""
    tmp = render_path(basename, language)
    if not os.path.exists(tmp):
        return False
    os.replace(tmp, page_path(basename, language))
    return True


def clear_stale_renders(basename):
    """Drop .tmp renders left by an earlier interrupted run.

    They are harmless to readers -- nothing globs `*.html.tmp`, so they reach
    neither the sitemap nor the search index -- but `20*` IS a published path,
    so a leftover would otherwise be committed, and a stale one for a language
    this run does not emit would never be overwritten.
    """
    for p in glob.glob(glob.escape(basename) + '*.html.tmp'):
        try:
            os.remove(p)
        except OSError:
            pass


def translate_text(text, dest="en", cachefile=None):

    if cachefile is not None:
        if not os.path.exists(cachefile):
            translations = {}
        else:
            with open(cachefile, 'r') as fp:
                translations = json.load(fp)
                if text in translations.keys():
                    if dest in translations[text].keys():
                        return translations[text][dest]

    translator = Translator()
    try:
        result = asyncio.run(translator.translate(text, dest=dest))

        ## save the data
        if cachefile is not None:
            if text in translations.keys():
                translations[text][dest] = result.text
            else:
                translations[text] = {dest : result.text}
            with open(cachefile, "w") as fp:
                json.dump(translations, fp, indent=4)

        return result.text
    except Exception as e:
        # This used to be a bare `except: return text`, which silently emitted
        # ENGLISH into a page served as lang="ar"/"km"/"ru". A rate-limited or
        # interrupted run therefore produced pages that looked fine but were
        # not translated at all, with no error anywhere. Still degrade rather
        # than crash a long run, but make it visible and countable.
        global _translation_failures
        _translation_failures += 1
        if _translation_failures <= 5 or _translation_failures % 100 == 0:
            print("  translate_text(-> %s) FAILED (%d so far): %s: %s"
                  % (dest, _translation_failures, type(e).__name__, e))
        return text

_translation_failures = 0


def translation_failure_count():
    return _translation_failures


def timestamp_url(yt_id, start, video_data=None):
    """Timestamped deep link into the source media for this yt_id.

    The platform is implied by the id prefix: XXXXXX podcast, MCM000
    archive.org, CAS000 Castus, anything else a YouTube id. Returns None when
    no URL is known.

    finish_speaker() used to hardcode https://youtu.be/<id> for the
    non-English branch, so every translated page of every MCM archive.org
    item carried a dead YouTube link on every timestamp -- 5,517 pages.
    The English branch was correct because it reuses the caller's htmltext.
    """
    entry = (video_data or {}).get(yt_id, {})

    # AN ARCHIVE.ORG COPY WINS OVER THE ID PREFIX. Routing on the prefix
    # alone assumes a video's source never changes, and it does: meetings
    # that lived only on a YouTube channel being retired get uploaded to
    # archive.org and keep their YouTube id, because renaming would move
    # every directory and break every link. See export_to_archive.py.
    archive_url = entry.get("archive_url") or ""
    if "/details/" in archive_url:
        _ident = archive_url.rstrip("/").split("/details/")[-1]
        if _ident:
            return ("archive", _ident)
    
    if yt_id[0:6] == "XXXXXX":            # Medford Bytes podcast
        # Our own player (player.html?video=...&t=...) rather than Spotify.
        # The audio URL comes straight from the RSS <enclosure>, so it is
        # fully programmatic -- see update_podcast_audio.py. Spotify episode
        # ids are NOT derivable from the feed, and this also covers the 12
        # episodes whose Spotify URL was lost entirely (plan.txt A19).
        # entry["url"] is kept as the Spotify page, for "listen/subscribe".
        audio = entry.get("audio_url")
        if audio:
            return (site_url("player.html")
                    + "?video=" + quote(audio, safe="")
                    + "&t=" + str(start))
        url = entry.get("url")
        return url + "?t=" + str(start) if url else None

    if yt_id[0:6] == "MCM000":            # MCM archive -> archive.org
        # "?start=", not "&start=". The youtu.be branch below gets away with a
        # bare "&" because youtu.be treats the whole path as the id and splits
        # it, handing YouTube a real query string -- verified:
        #   youtu.be/<id>&t=181.479s -> youtube.com/watch?v=<id>&t=181.479s
        # and YouTube honours the FRACTIONAL seconds, confirmed in a browser.
        # Both halves of that matter and both look wrong at a glance, so do
        # not "tidy" the & into a ? or round the decimal away.
        # archive.org does no such thing. It resolves the slug and DISCARDS
        # the "&start=31" as path noise, so the link landed on the right item
        # at position zero: the right video, the wrong moment, with a 200 and
        # nothing to indicate the seek had been dropped.
        url = entry.get("url")
        if not url:
            return None
        return url + ("&" if "?" in url else "?") + "start=" + str(start)

    if yt_id[0:6] == "CAS000":            # MCM Castus
        # The Castus web player takes no time parameter, so the link goes to
        # the item and NOT to a fabricated offset -- a ?t= it ignores would
        # look like a seek that silently does nothing. In-page seeking still
        # works: player_source() gives this page a real <video>.
        return entry.get("url")

    return "https://youtu.be/" + yt_id + "&t=" + str(start) + "s"


def _normalised_srt_lines(text):
    """SRT text as lines, with each block's body joined onto one line.

    parse_srt keeps a wrapped body's embedded newline (fidelity is its job),
    so the join happens here: only newlines become spaces, nothing else is
    touched, and an unwrapped block round-trips byte-for-byte.
    """
    blocks = srt_lines.parse_srt(text)
    for b in blocks:
        b["text"] = b["text"].replace("\r\n", " ").replace("\n", " ")
    return [l + "\n" for l in srt_lines.render_srt(blocks).split("\n")]


# web_path lives in utils so make_committee_pages can use it too: srt2html
# imports make_committee_pages, so that module cannot import back.
web_path = utils.web_path


def asset_prefix(page_dir):
    """Relative path from a page's directory back to the site root, e.g. "../".

    Assets are linked RELATIVELY (the canonical URL stays absolute, since it
    must be). Relative means a local checkout previews correctly with no
    rewriting, and nothing breaks if the site moves to a custom domain. The
    depth is computed rather than hardcoded so the Phase 3 restructure to
    t/<yt_id>/ (depth 1 -> 2) needs no change here.
    """
    rel = os.path.relpath(".", page_dir or ".").replace(os.sep, "/")
    return "" if rel == "." else rel + "/"


def hhmmss(t):
    t = int(t or 0)
    h, m, s = t // 3600, (t % 3600) // 60, t % 60
    return ("%d:%02d:%02d" % (h, m, s)) if h else ("%d:%02d" % (m, s))


def load_summary(dir, filebasename):
    """The summary sidecar as a dict, or None. Shared by the head and body."""
    path = os.path.join(dir, filebasename + ".summary.json")
    if not os.path.exists(path):
        return None
    try:
        with io.open(path, encoding="utf-8") as fp:
            return json.load(fp)
    except (OSError, ValueError):
        return None                    # a bad sidecar must not break the page


def meta_description(summary, fallback, limit=160):
    """The overview, trimmed at a word boundary, else the old boilerplate.

    WHY THIS IS THE BIGGEST WIN THE SUMMARIES UNLOCK. Every one of the 2,309
    pages carried the same sentence with only the title swapped -- "AI-
    generated transcript of X, a video relevant to Medford Massachusetts local
    politics." A templated description tells a search engine nothing it cannot
    already read from the title, so it gets discarded and the snippet is
    rewritten from whatever text the crawler happens to like. The overview is
    the first sentence on any of these pages that actually says what the
    meeting DID.
    """
    text = ((summary or {}).get("overview") or "").strip()
    if not text:
        return fallback
    if len(text) > limit:
        cut = text[:limit].rsplit(" ", 1)[0].rstrip(",;:")
        text = cut + "…"
    return text


def _iso_duration(seconds):
    s = int(seconds or 0)
    if s <= 0:
        return None
    return "PT%dH%dM%dS" % (s // 3600, (s % 3600) // 60, s % 60)


def video_jsonld(dir, filebasename, yt_id, summary, video_data=None):
    """schema.org VideoObject, with the agenda items as Clip parts.

    THE CLIPS ARE THE POINT. Clip/startOffset is how a page declares "key
    moments", and it needs timestamps that are both present and TRUSTWORTHY --
    which is exactly what summarize_meeting.verify() guarantees by dropping
    any citation falling outside the meeting. Across the first 36 summaries it
    dropped none, so the offsets here are the model's, checked against the
    real duration.

    Each clip points at the page's own #t= deep link, which transcript-player
    already honours, rather than at YouTube: the claim is that THIS page
    indexes that moment, and it does.

    Emitted with whatever fields are derivable. thumbnailUrl exists only for
    YouTube-hosted meetings; it is not fabricated for the archive.org, Castus
    or podcast sources, so those get a VideoObject without one rather than an
    invented image.
    """
    entry = (video_data or {}).get(yt_id) or {}
    overview = ((summary or {}).get("overview") or "").strip()
    if not overview:
        return ""                      # nothing to say that the title does not

    page = site_url(os.path.join(dir, filebasename + ".html")).replace("\\", "/")
    data = {
        "@context": "https://schema.org",
        "@type": "VideoObject",
        "name": utils.display_title(yt_id, entry) or filebasename,
        "description": overview,
        "url": page,
    }
    if entry.get("upload_date"):
        data["uploadDate"] = entry["upload_date"]
    dur = _iso_duration(entry.get("duration"))
    if dur:
        data["duration"] = dur

    # thumbnailUrl IS REQUIRED BY GOOGLE FOR VideoObject, and emitting the object
    # without it earns a Search Console error while producing no rich result at
    # all -- reported 2026-09-30 against 2026-09-18_CAS00002530. The earlier
    # choice not to fabricate an image was right; the mistake was emitting an
    # invalid object instead of no object. 28 pages were affected: 22 Castus and
    # 6 podcast.
    if yt_id[0:6] == "MCM000":
        # archive.org serves a REAL thumbnail for every item, so this is derived,
        # not invented: /services/img/<identifier> returns image/jpeg. The
        # identifier comes from the item url, the same place timestamp_url reads.
        ident = ""
        m = re.search(r"/details/([^/?#]+)", str(entry.get("url") or ""))
        if m:
            ident = m.group(1)
        if ident:
            data["thumbnailUrl"] = "https://archive.org/services/img/%s" % ident
    elif yt_id[0:6] not in ("XXXXXX", "CAS000"):
        data["thumbnailUrl"] = "https://i.ytimg.com/vi/%s/hqdefault.jpg" % yt_id
        data["embedUrl"] = "https://www.youtube.com/embed/%s" % yt_id

    # Castus exposes no thumbnail endpoint (probed: three candidate paths, all
    # 404) and the podcast entries carry only audio_url. With no honest image
    # available, EMIT NOTHING rather than an invalid VideoObject. The Clip "key
    # moments" are lost for those pages, but they were never being honoured:
    # Google discards the whole object when a required property is missing.
    if "thumbnailUrl" not in data:
        return ""

    items = (summary or {}).get("items") or []
    clips, total = [], entry.get("duration") or 0
    for i, it in enumerate(items):
        t = it.get("t")
        if t is None:
            continue
        nxt = None
        for later in items[i + 1:]:
            if later.get("t") is not None and later["t"] > t:
                nxt = later["t"]
                break
        end = nxt if nxt is not None else (total if total and total > t else None)
        clip = {"@type": "Clip",
                "name": (it.get("title") or "").strip() or "Agenda item",
                "startOffset": int(t),
                "url": page + "#t=" + str(int(t))}
        if end:
            clip["endOffset"] = int(end)
        clips.append(clip)
    if clips:
        data["hasPart"] = clips

    return ('    <script type="application/ld+json">'
            + json.dumps(data, ensure_ascii=False) + '</script>\n')


def page_jsonld(dir, filebasename, yt_id, video_data=None, summary=None):
    """BreadcrumbList + WebPage for a transcript page.

    DELIBERATELY NOT A VideoObject. These pages are read for their text, not
    watched: the asset is thousands of pages of unique long-form transcript
    matching long-tail queries, which is ordinary web indexing. video_jsonld
    still runs where a real thumbnail exists, but it is summary-gated and
    source-gated, so most pages carried NO structured data at all until now.

    The breadcrumb is the only part of this with a visible payoff -- Google
    renders the trail in place of a raw URL -- and it is honest only because
    the page now actually links to its committee. Declaring a hierarchy a page
    does not navigate is the kind of claim that earns a manual action.

    WHAT IS LEFT OUT, and why:

      Event. The meeting IS an event, and "about: {Event}" is the natural
      modelling, but Google requires location on an Event and we do not know
      it. Most of these are hybrid, the physical room is not recorded in
      video_data, and inventing "Medford City Hall" would be the same mistake
      as inventing a video thumbnail -- which is what put a missing-thumbnail
      error in Search Console in the first place. An entity with a required
      field we cannot fill is worse than no entity.

      Person. Naming speakers as Person entities would publish a
      machine-readable claim that a named individual said a specific sentence,
      off ASR plus diarization with the error rates verify.html exists to
      surface. On the page that claim carries visible context; in structured
      data it is stripped of caveat and built for reuse.

      Person, still. about.sameAs names the BODY, which is a public
      institution; naming the individuals who spoke is the line this does not
      cross.

    rosters.json was 76% scraped site navigation when this was first written,
    which is why about carried no url. Fixed in 7489bd24a4, so the official
    body URL is now derived from it via utils.official_body_url.
    """
    entry = (video_data or {}).get(yt_id) or {}
    page = site_url(os.path.join(dir, filebasename + ".html"))
    title = (utils.display_title(yt_id, entry) or filebasename).strip()
    ctte = committee_page(yt_id, video_data)

    crumbs = [{"@type": "ListItem", "position": 1,
               "name": "All transcripts", "item": SITE_ROOT}]
    if ctte:
        crumbs.append({"@type": "ListItem", "position": 2, "name": ctte[1],
                       "item": site_url(utils.committee_page(ctte[1]))})
    crumbs.append({"@type": "ListItem", "position": len(crumbs) + 1,
                   "name": title, "item": page})

    breadcrumb = {"@context": "https://schema.org",
                  "@type": "BreadcrumbList",
                  "itemListElement": crumbs}

    webpage = {"@context": "https://schema.org",
               "@type": "WebPage",
               "name": title,
               "url": page,
               "inLanguage": "en"}

    desc = meta_description(summary, title)
    if desc:
        webpage["description"] = desc

    date = entry.get("date") or entry.get("upload_date")
    if date:
        webpage["datePublished"] = date

    # The recording this transcript was made from. isBasedOn is the honest
    # relation: the page is derived from that source, it does not host it.
    src = source_url(yt_id, video_data)
    if src:
        webpage["isBasedOn"] = src

    if ctte:
        about = {"@type": "GovernmentOrganization", "name": ctte[1]}
        # The city's own page for this body, when it publishes one. sameAs is
        # the right relation: it identifies the same organisation at an
        # authoritative URL, which is what lets a consumer resolve "CC
        # Community Development Board" to a real municipal entity rather than a
        # string we made up. 21 of 71 meeting types have one; the rest are City
        # Council subcommittees with no such page, so a miss is normal.
        official = utils.official_body_url(ctte[1])
        if official:
            about["sameAs"] = official
        webpage["about"] = about
        webpage["isPartOf"] = {"@type": "CollectionPage",
                               "name": ctte[1],
                               "url": site_url(utils.committee_page(ctte[1]))}

    out = []
    for obj in (breadcrumb, webpage):
        out.append('    <script type="application/ld+json">'
                   + json.dumps(obj, ensure_ascii=False) + '</script>')
    return "".join(s + chr(10) for s in out)


def summary_block(dir, filebasename, yt_id, video_data=None):
    """The machine-generated agenda summary, or '' when there is none.

    LABELLED AS MACHINE-WRITTEN, ALWAYS, and this is not decoration. The
    archive's credibility rests on not asserting what it cannot verify, and a
    summary is the one thing on the page that is not a record of what was
    said. Measured across six models on one meeting, only Opus 5.5 got all
    four checkable claims; the Gemini models reported the presenter and the
    ASR's mis-hearing of a student's name faithfully but dropped both
    enrolment figures. So the banner names the model that wrote it and points
    at the transcript, which is directly below and is the actual record.

    NO VOTE TALLIES reach here either -- summarize_meeting forbids them,
    because roll-call turns are short and short-turn speaker attribution
    measured 53-66% against a human reference versus 97% on substantive
    speech.

    Items carry data-t for in-page seeking AND a real href, so the link works
    with JS off exactly like every transcript line does.
    """
    d = load_summary(dir, filebasename)
    if not d:
        return ""

    overview = (d.get("overview") or "").strip()
    items = d.get("items") or []
    if not overview and not items:
        return ""

    model = escape(str(d.get("model") or "an AI model"))
    out = ['  <section class="mt-summary" aria-label="AI-generated summary">\n']
    out.append('    <p class="mt-summary-banner"><strong>AI-generated summary.</strong> '
               'Written by ' + model + ' from the transcript below, which is the '
               'record. It may be incomplete or wrong; it does not report votes. '
               'Every item links to the moment it began.</p>\n')
    if overview:
        out.append('    <p class="mt-summary-overview">' + escape(overview) + '</p>\n')
    if items:
        out.append('    <ol class="mt-summary-items">\n')
        for it in items:
            title = escape((it.get("title") or "").strip())
            body = escape((it.get("summary") or "").strip())
            t = it.get("t")
            if t is None:
                continue
            href = timestamp_url(yt_id, t, video_data) or ""
            out.append('      <li><a href="' + escape(href, quote=True) + '"'
                       ' data-t="' + escape(str(t), quote=True) + '" rel="nofollow">'
                       + hhmmss(t) + '</a> <strong>' + title + '</strong>'
                       + (" &mdash; " + body if body else "") + '</li>\n')
        out.append('    </ol>\n')
    out.append('  </section>\n')
    return "".join(out)


def committee_page(yt_id, video_data=None):
    """(href, display name) of the committee page a meeting belongs to.

    The meeting page had no way UP. Its only navigation was "Back to all
    transcripts", which drops a reader out of the body they were reading and
    into the full 6,000-row index; the committee pages that group meetings by
    body existed but nothing linked to them from a transcript.

    Derived, not stored: the path comes from utils.committee_page, the same
    helper make_committee_pages names its output with, so this link cannot
    drift from the generator. Untyped videos fall to "Other", the bucket
    that generator files them under too.

    Returns None when the page does not exist -- 960 of 6,054 videos have no
    meeting_type and one type ("News") gets no page -- so a missing committee
    costs the reader nothing rather than giving them a dead link.
    """
    entry = (video_data or {}).get(yt_id) or {}
    name = (entry.get("meeting_type") or "").strip() or "Other"
    path = utils.committee_page(name)          # the generator's own naming
    if not os.path.exists(path):
        return None
    return "../" + path, name


def source_url(yt_id, video_data=None):
    """Where the original recording lives, with no timestamp. May be None.

    Distinct from timestamp_url(), which deep-links INTO the video: this is
    the plain "watch the original" address, and the page had none. Every
    video link it carried was a per-sentence timestamp marked rel="nofollow",
    so with JavaScript off there was no route to the source at all -- on an
    archive whose credibility rests on pointing at the record.
    """
    entry = (video_data or {}).get(yt_id) or {}
    if yt_id[0:6] in ("MCM000", "CAS000"):
        return entry.get("url") or None
    if yt_id[0:6] == "XXXXXX":
        return entry.get("url") or entry.get("audio_url") or None
    return "https://www.youtube.com/watch?v=" + yt_id


def player_source(yt_id, video_data=None):
    """(kind, src) for the in-page player, or (None, None) if unavailable.

    kind is one of "youtube" | "audio" | "archive"; transcript-player.js maps
    each to a backend behind a common seek/time interface.
    """
    entry = (video_data or {}).get(yt_id, {})

    if yt_id[0:6] == "XXXXXX":
        audio = entry.get("audio_url")
        return ("audio", audio) if audio else (None, None)

    if yt_id[0:6] == "MCM000":
        # archive.org's embed exposes no reliable seek API, so the player is
        # informational there and line clicks fall back to the <a href>.
        url = entry.get("url") or ""
        ident = url.rstrip("/").split("/details/")[-1] if "/details/" in url else ""
        return ("archive", ident) if ident else (None, None)

    if yt_id[0:6] == "CAS000":
        # WITHOUT THIS a Castus id fell through to the YouTube branch below and
        # the page embedded youtube.com/embed/CAS00000001, which renders as
        # "this video is unavailable" -- a failure that looks like a dead video
        # rather than a bug in this function. The Castus MP4 is a plain
        # unsigned CloudFront object, so it plays in a <video> and seeks
        # natively (better than the archive.org embed it sits beside).
        src = download_castus.mp4_url(entry)
        return ("video", src) if src else (None, None)

    return ("youtube", yt_id)


# PARAGRAPH BREAKS INSIDE A LONG TURN.
#
# A speaker's whole turn renders as ONE <p>, and the median turn is 26 words
# so that is usually right -- but the 90th percentile is 237 words and the
# longest in the corpus is 7,763. Those are unreadable walls.
#
# THE BREAK IS MEASURED, NOT EDITORIAL. SRT blocks carry a start and an end,
# so the silence between two of them is a fact about the recording rather than
# a judgement about the content. A break marks a place the speaker actually
# stopped. Nothing is added to, removed from or reordered in the text -- the
# only change is a </p><p> between two blocks that were already adjacent.
#
# Blocks are SENTENCE-level (see apply_corrections.realign, which preserves
# those boundaries because every timestamp anchor on the page points at one),
# so a break can never land mid-sentence.
#
# Both thresholds measured over 14,113 within-speaker gaps across 12 meetings:
#   gap    p50 0.60s, p90 1.84s, p95 2.60s -- 1.5s is a real pause, not a beat
#   words  below 80 a turn does not need splitting, and requiring it leaves
#          the median 26-word turn untouched
# Together they split 13% of turns; a 927-word turn becomes about 5.7
# paragraphs of ~163 words. At a 3.0s threshold it stays a 400-word wall.
PARA_GAP_SECONDS = 1.5
PARA_MIN_WORDS = 80


def para_break(at):
    """Close a paragraph and open the next AS A LINE.

    A bare <p> was wrong: every rendered line carries class="line" and a
    data-t, which is what transcript-player.js syncs against and what the
    correction form uses to locate the text a reader is editing. Without them
    a continuation paragraph is invisible to both -- the reader sees the
    break, but clicking it offers the whole turn.
    """
    return '</p>' + chr(10) + '    <p class="line" data-t="' + str(at) + '">'


def finish_speaker(basename, speaker_stats, text, speaker, yt_id, start, stop, htmltext=None, languages={"en" : "English"}, video_data=None):

    if text == '': return

    #ipdb.set_trace()

    # THE ROLE IS PRINTED, THE NAME IS WHAT WE COUNT. speaker_stats keys on the
    # bare name below; keying it on the decorated label would split one person
    # into "Councilor X" and "X" wherever a term boundary or a missing roster
    # changed the role, and every per-speaker total and word cloud with it.
    #
    # Resolved per meeting DATE, so a 2015 page says "Councilor Lungo-Koehn"
    # and a 2026 page says "Mayor". Only full names resolve -- see titles.py.
    _entry = (video_data or {}).get(yt_id) or {}
    shown = titles.label_cached(speaker, _entry.get("meeting_type"),
                                (_entry.get("date") or "")[:10])

    for language in languages.keys():
        if language == 'en':
            html = open(render_path(basename, language), 'a', encoding="utf-8")
            # data-t drives the in-page synced player (transcript-player.js).
            # The <a href> inside htmltext is deliberately KEPT: without JS,
            # and for crawlers, the line behaves exactly as it always has.
            # (The old markup also emitted a stray unmatched </a> here.)
            # data-speaker CARRIES THE BARE NAME, and the correction form needs
            # it. prefill() sends the line's whole textContent -- label included
            # and on purpose, so fixing a name and fixing the words are one
            # action -- and that text REPLACES the paragraph in the .srt. With a
            # role printed inside the brackets, a submitted correction would
            # write "[Councilor Anna Callahan]:" back into the transcript and
            # from there into speaker_ids, stats and every candidate set built
            # from them. The attribute lets the form restore the label the SRT
            # actually uses before sending.
            html.write('    <p class="line" data-t="' + str(start)
                       + '" data-speaker="' + escape(speaker, quote=True)
                       + '"><span class="spk">[' + shown + ']:</span> '
                       + htmltext + '</p>\n\n')
            html.close()
        else:
            if text != None:
                text = translate_text(text, dest=language, cachefile=basename + '.cache.json')
            else: text = ""
            html = open(render_path(basename, language), 'a', encoding="utf-8")
            url = timestamp_url(yt_id, start, video_data)
            if url:
                html.write('    <p><a href="' + url + '" rel="nofollow">')
                html.write("[" + shown + "]</a>: " + text + "</p>\n\n")
            else:
                html.write("    <p>[" + shown + "]: " + text + "</p>\n\n")
            html.close()

    # let's do some stats by speaker
    if not speaker in speaker_stats.keys(): speaker_stats[speaker] = {"words": {}, "all_words" : ""}
    
    # time
    added_time = stop-start
    if "total_time" in speaker_stats[speaker].keys(): speaker_stats[speaker]["total_time"] += added_time
    else: speaker_stats[speaker]["total_time"] = added_time

    # all words for word cloud
    speaker_stats[speaker]["all_words"] += text

    added_words = 0
    for word in text.split():
        this_word = word.lower().split(".")[0].split(",")[0]
        added_words += 1
        if this_word in speaker_stats[speaker]["words"].keys(): speaker_stats[speaker]["words"][this_word] += 1
        else: speaker_stats[speaker]["words"][this_word] = 1

    if "total_words" in speaker_stats[speaker].keys(): speaker_stats[speaker]["total_words"] += added_words
    else: speaker_stats[speaker]["total_words"] = added_words

def srt2html(yt_id,skip_translation=False, force=False):

    srtfilename = glob.glob('*'+yt_id+'*/20??-??-??_' + yt_id + '.srt')[0]
    htmlfilename = os.path.splitext(srtfilename)[0] + '.html'
    dir = os.path.dirname(srtfilename)

    last_changed = os.path.getmtime(srtfilename)

    # we will do some analytics on these people
    councilors = utils.get_councilors()

    # read in the speaker mappings
    jsonfile = os.path.join(dir,'speaker_ids.json')
    if os.path.exists(jsonfile):
        with open(jsonfile, 'r') as fp:
            speaker_ids = json.load(fp)
        last_changed = max(os.path.getmtime(jsonfile),last_changed)
    else: speaker_ids = {}

    video_data = utils.get_video_data()

    ### if the speaker IDs or SRT file haven't been updated since we did this last, no need to redo it ###
    last_update = 0.0
    if yt_id in video_data.keys():
        if "last_update" in video_data[yt_id].keys():
            last_update = video_data[yt_id]["last_update"]

    # (A source-flag block stood here -- on_youtube / on_spotify / on_archive,
    # assigned three ways and READ NOWHERE. It was write-only for the whole of
    # its life, and its "else: on_youtube = True" was actively misleading: it
    # made a Castus id look handled by a branch that does nothing. The real
    # dispatch is timestamp_url() and player_source(), both keyed on the id
    # prefix; add new sources there.)

    # redo all videos updated before 2024-11-04 2:35 PM
    #last_update = datetime.datetime(2024,11,4,2,35).timestamp() 
    #last_update = datetime.datetime(2024,12,12,0,0).timestamp() 
    #last_update = 0.0 # uncomment to remake them all (for changes to the template)
    if (not force) and (last_update > last_changed) and os.path.exists(htmlfilename): return
    #######################################################################################################

    basename = os.path.splitext(srtfilename)[0]
    filebasename = os.path.basename(basename)

    # top 10 languages used in MA from
    # https://www.mass.gov/doc/appendix-f-language-audience-guidesdoc/download
    # english, spanish, brazilian portuguese, chinese, haitian creole, vietnamese, khmer, (cape verdean), russian, arabic, korean
    # cape verdean is not supported by googletrans

    #skip_translation = True
    if skip_translation or TRANSLATIONS_DISABLED:
        languages = {'en' : "English" }
    else:
        languages = {
            'en' : "English" , # English
            'es' : "español" , # Spanish
            'pt' : "português" , # Portuguese
            'zh-cn' : "中国人", # Chinese
            'ht' : "kreyol ayisyen" , # Haitian Creole
            'vi' : "tiếng việt" , # Vietnamese
            'km' : "ខ្មែរ", # Khmer
            'ru' : "русский", # Russian
            'ar' : "عربي", # Arabic
            'ko' : "한국인" # Korean
            }

    # generate links to other language pages.
    # With only English there is nothing to switch between, so emit nothing
    # rather than a lone self-link.
    links_to_languages = ""
    if len(languages) > 1:
        for language in languages.keys():
            if language == "en":
                htmlname = filebasename + '.html'
            else:
                htmlname =  filebasename + '.' + language + '.html'
                links_to_languages += ' | '
            links_to_languages += '<a href="' + htmlname + '">' + languages[language] + '</a>'
    #ipdb.set_trace()

    print("Making HTML for " + yt_id)

    clear_stale_renders(basename)

    # THE SUBJECT LEADS WHERE WE HAVE ONE. display_title composes
    # "COW: City Clerk Selection - 2026-06-23" when the summary found a single
    # dominant matter, and otherwise returns the city's own title untouched --
    # including every case where the date is really the upload date. The city's
    # title is never rewritten in video_data; this is a display decision only,
    # so title_stem, meeting_date and dedup are unaffected.
    video_title = utils.display_title(yt_id, video_data=video_data)
    # THE MEETING NAME LEADS. The id was appended to keep titles unique, but
    # nothing searches for "Ewo7VA32tkU" and a raw 11-character token dilutes
    # the strongest relevance signal the page has. Uniqueness comes from the
    # meeting name plus its date, which the titles already carry.
    title = video_title + " — Medford meeting transcript"

    translator = Translator()
    for language in languages.keys():

        # htmlfilename stays the PUBLISHED path: it is the canonical URL below
        # (and the og/meta self-references), which must name the page a reader
        # fetches, never the .tmp it is being built on.
        htmlfilename = page_path(basename, language)

        html = open(render_path(basename, language), 'w', encoding="utf-8")
        html.write('<!DOCTYPE html>\n')
        html.write('<html lang="' + language + '">\n')
        html.write('  <head>\n')
        html.write('    <meta charset="UTF-8">\n')
        html.write('    <meta name="viewport" content="width=device-width, initial-scale=1.0">\n')
        html.write('    <meta http-equiv="X-UA-Compatible" content="ie=edge">\n')
        if "keywords" in video_data[yt_id].keys():
            html.write('    <meta name="keywords" content="' + ','.join(video_data[yt_id]["keywords"]) + '">\n')

        text = 'AI-generated transcript of ' + video_title + ', a video relevant to Medford Massachusetts local politics.'
        if language != 'en':
            text = translate_text(text, dest=language, cachefile=basename + '.cache.json')

        # The summary's overview replaces that boilerplate where one exists.
        # English only: the overview is not translated (see summary_block), so
        # a translated page keeps the translated boilerplate rather than
        # carrying an English description under lang="es".
        _summary = load_summary(dir, filebasename) if language == 'en' else None
        if _summary:
            text = meta_description(_summary, text)

        html.write('    <meta name="description" content="' + escape(text, quote=True) + '">\n')
        # Social cards read og:description, not name=description.
        html.write('    <meta property="og:title" content="'
                   + escape(video_title, quote=True) + '">\n')
        html.write('    <meta property="og:description" content="'
                   + escape(text, quote=True) + '">\n')
        html.write('    <meta property="og:type" content="video.other">\n')

        text = title    
        if language != 'en':
            text = translate_text(text, dest=language, cachefile=basename + '.cache.json')
        html.write('    <title>' + text + '</title>\n')

        # CANONICAL. Self-referencing, EXCEPT on a duplicate recording: that
        # page points at the copy we kept. Meetings are published twice here --
        # an archive holding one session under two ids, a raw stream and its
        # trim -- and two urls carrying the same transcript is duplicate
        # content, which is what earns "crawled, currently not indexed".
        #
        # Dropping them from the sitemap stopped ADVERTISING the duplicates, but
        # a crawler that already knows a url still finds one. A cross-page
        # canonical consolidates the pair into a single ranking signal instead
        # of merely hiding a page, and nothing 404s: the duplicate stays
        # readable and simply declares which copy is authoritative.
        canonical_file = htmlfilename
        _entry = video_data.get(yt_id) or {}
        _dup = _entry.get("duplicate_id")
        if _dup and _entry.get("skip"):
            _keeper = video_data.get(_dup) or {}
            _kbase = (_keeper.get("upload_date") or "") + "_" + _dup
            _kfile = os.path.join(_kbase, _kbase + ".html")
            if os.path.exists(_kfile):
                canonical_file = _kfile
        html.write('    <link rel="canonical" href="' + site_url(canonical_file) + '" />\n')
        html.write('    <link rel="stylesheet" href="' + asset_prefix(dir) + 'transcript-player.css">\n')
        # Structured data only on the copy we keep: a duplicate page whose
        # canonical points elsewhere should not also claim to be the video.
        if _summary and canonical_file == htmlfilename:
            html.write(video_jsonld(dir, filebasename, yt_id, _summary, video_data))
        # Every transcript gets these; video_jsonld above is gated on having
        # a summary AND a real thumbnail, so most pages had nothing at all.
        if canonical_file == htmlfilename:
            html.write(page_jsonld(dir, filebasename, yt_id, video_data, _summary))
        html.write('  </head>\n')
        html.write('  <body>\n')

        # THE DISCLOSURE MOVES TO A BYLINE, IT DOES NOT GO AWAY.
        #
        # The heading used to read "AI-generated transcript of <meeting>",
        # which spent the page's most valuable line on five words nobody
        # searches for and pushed the meeting name after them. The claim that
        # a search engine demotes the phrase itself does not hold up -- there
        # is no label-matching penalty; what gets demoted is mass-produced
        # content with no use, judged on quality signals. Deleting the words
        # would not have changed a single one of those signals, only the
        # page's honesty, which is the whole basis of this archive.
        #
        # So the meeting name leads and the disclosure sits directly beneath
        # it, still the first thing read after the title.
        text = video_title
        byline = 'AI-generated transcript — the recording is the record.'
        if language != 'en':
            text = translate_text(text, dest=language, cachefile=basename + '.cache.json')
            byline = translate_text(byline, dest=language, cachefile=basename + '.cache.json')

        html.write('  <h1>' + text + '</h1>\n')
        html.write('  <p class="mt-byline">' + byline + '</p>\n')

        # In-page synced player. This is an ENHANCEMENT of the existing page,
        # not a new one: same URL, same canonical, all transcript text still in
        # the DOM, so Ctrl+F, selection and indexing are unaffected. If the
        # mount is absent or JS is off, every line's <a href> still works.
        kind, src = player_source(yt_id, video_data)
        if kind:
            # data-words points at the optional per-word timing sidecar
            # (make_word_times.py). Absent -> the player stays at line level.
            words_attr = ''
            if os.path.exists(os.path.join(dir, filebasename + '.words.json')):
                words_attr = ' data-words="' + filebasename + '.words.json"'
            # NOSCRIPT FALLBACK, inside the mount on purpose. The div is empty
            # in the HTML -- transcript-player.js builds the player into it --
            # so with JavaScript off this rendered as a bare 17px bordered
            # strip and the reader had no way to reach the recording: every
            # other video link on the page is a per-sentence timestamp carrying
            # rel="nofollow". A <noscript> child is ignored when scripts run
            # and fills the same box when they do not, so it fixes the empty
            # strip and the missing source link together.
            # WHAT THE READER GETS DIFFERS BY SOURCE, so say which.
            #
            # Castus serves a plain unsigned MP4 (206, video/mp4, ranges), so
            # a <video> element inside the noscript PLAYS with scripts off --
            # a genuinely working fallback.
            #
            # YouTube and archive.org cannot do that. Both are JavaScript
            # applications: with scripts disabled the link lands on a page
            # whose player never initialises, which reads as a broken link
            # rather than as a platform requirement. Our URL is correct --
            # youtu.be/<id>&t=181.479s does redirect to
            # youtube.com/watch?v=<id>&t=181.479s -- so the honest thing is to
            # name the requirement rather than send the reader to a dead end
            # and let them conclude the archive is broken.
            _src_url = source_url(yt_id, video_data)
            _fallback = ''
            if yt_id[0:6] == "CAS000" and kind == "video":
                _fallback = ('<noscript><p class="mt-noscript">'
                             '<video controls preload="metadata" playsinline '
                             'style="width:100%;max-width:880px" src="'
                             + escape(src, quote=True) + '"></video></p></noscript>')
            elif _src_url:
                _fallback = ('<noscript><p class="mt-noscript">'
                             '<a href="' + escape(_src_url, quote=True) + '">'
                             'Watch the original recording</a>'
                             ' &mdash; note that the source player needs '
                             'JavaScript. The transcript below does not, and '
                             'it is the record.</p></noscript>')
            html.write('  <div id="mt-player" data-kind="' + kind
                       + '" data-src="' + escape(src, quote=True) + '"'
                       + ' data-video-id="' + escape(yt_id, quote=True) + '"'
                       + ' data-corrections="' + asset_prefix(dir) + 'corrections-config.json"'
                       + words_attr + '>' + _fallback + '</div>\n')

        # THE DOCUMENTS BELONG ON THE TRANSCRIPT PAGE. They were only ever
        # linked from the index, so a reader who arrived from a search engine --
        # which is most of them -- had no way to reach the agenda for the
        # meeting they were reading.
        docs = []
        for label, kind in (("Agenda", "agendas"), ("Minutes", "minutes")):
            for path in utils.meeting_documents(video_data.get(yt_id, {}), kind)[:1]:
                docs.append('<a href="' + asset_prefix(dir) + web_path(path) + '">'
                            + label + '</a>')
        if docs:
            html.write('    <p class="meeting-docs">' + ' &middot; '.join(docs) + '</p>\n')

        # Above the transcript, below the player: it is an index INTO the
        # record, so it belongs where a reader decides what to watch. English
        # only for now -- translating a machine summary with a machine
        # translator compounds two error rates, and the googletrans breakage
        # (pages served as lang="ar" containing English) is the cautionary
        # tale already in the README.
        if language == "en":
            html.write(summary_block(dir, filebasename, yt_id, video_data))

        if links_to_languages:
            html.write(links_to_languages + '<br><br>\n')

        text = 'Back to all transcripts'
        if language != 'en':
            text = translate_text(text, dest=language, cachefile=basename + '.cache.json')

        html.write('    <a href="../index.html">' + text + '</a><br><br>\n')

        ctte = committee_page(yt_id, video_data)
        if ctte:
            text = 'More from this committee'
            if language != 'en':
                text = translate_text(text, dest=language, cachefile=basename + '.cache.json')

            html.write('    <a href="' + ctte[0] + '">' + text + ': ' + ctte[1] + '</a><br><br>\n')

        html.close()

    speaker_stats = {}

    start = 0.0
    stop = 86400.0
    speaker = ""
    text = ""
    htmltext = ""
    para_words = 0
    # The first block has nothing before it, so no paragraph can start there.
    prev_block_text = ""
    t0 = datetime.datetime(1900,1,1)    
    with open(srtfilename, 'r', encoding="utf-8") as file:

        # Read each line in the file
        # NORMALISED FIRST. This scanner is line-oriented: a block's text is
        # taken from the one physical line carrying "[Speaker]:", and any
        # continuation line of the same block (no "[", no "-->") falls through
        # to `else: continue` and is DROPPED from the page. Two blocks in the
        # archive wrap that way and both published with their second line
        # missing -- 2017-06-21_bBqhZIBc9dw ends a paragraph "...ladies and".
        # Round-tripping through srt_lines joins each block's body onto one
        # line, so the publisher and the correction tooling (which already
        # use srt_lines) agree on what a block says. Each line keeps its
        # trailing newline so the loop sees exactly what file iteration gave.
        for line in _normalised_srt_lines(file.read()):
            line.strip()

            if "-->" in line:
                # timestamp
                start_string = line.split()[0]
                stop_string = line.split()[-1]

                # convert timestamp to seconds elapsed
                this_start = (datetime.datetime.strptime(start_string,'%H:%M:%S,%f')-t0).total_seconds()
                this_stop = (datetime.datetime.strptime(stop_string,'%H:%M:%S,%f')-t0).total_seconds()

            elif "[" in line:
                # text
                # THE WHOLE BRACKETED LABEL, not its first word. This used to be
                #     line.split()[0].split("[")[-1].split("]")[0]
                # which takes the first WHITESPACE token, so "[SPEAKER_07]:"
                # survived and "[Erik Vangsness]:" rendered as "Erik".
                #
                # Latent until a correction put a multi-word name INTO the .srt.
                # That only happens when a split introduces a speaker who has no
                # diarization id of their own -- every other name reaches the
                # page through speaker_ids, where the label is a key and never
                # contains a space. It is the roll-call shape, so the proposal
                # queue would have hit it 40 more times.
                _m = re.match(r"^\s*\[([^\]]*)\]", line)
                this_speaker = (_m.group(1).strip() if _m
                                else line.split()[0].split("[")[-1].split("]")[0])
                this_text = ":".join(line.split(":")[1:])

                this_html_text = this_text
                tmp_text_og = this_html_text.split()

                # if a resolution is mentioned (##-###) and we have a copy of that resolution,
                # link to it (in green to distinguish it from video links)
                resolutions = re.findall(r'\d\d-\d\d\d',this_html_text)+re.findall(r'\d\d\d\d\d',this_html_text)
                resolution_is_first = False
                for resolution in resolutions:
                    if '-' not in resolution:
                        resolution_str = resolution[:2] + '-' + resolution[2:]
                    else:
                        resolution_str = resolution

                    pdf_name = os.path.join('resolutions',resolution_str + '.pdf')
                    if os.path.exists(pdf_name):
                        # replace text
                        link = '<a href="../resolutions/' + resolution_str + '.pdf"><font color="green">' + resolution_str + '</font></a>'
                        this_html_text = this_html_text.replace(resolution,link)

                        if resolution in tmp_text_og[0]:
                            resolution_is_first = True

                # if it's not a resolution, and it's the first word, link to the timestamped video
                tmp_text = this_html_text.split()
                # tmp_text is empty when the segment is blank or whitespace
                # only, which happens in real transcripts -- indexing [0]
                # crashed the whole video (IndexError: list index out of
                # range). There is simply no word to hang the link on, so
                # leave the segment alone.
                if not resolution_is_first and tmp_text:
                    # single source of truth for media links -- the English and
                    # translated paths used to build these separately, drifted
                    # apart, and put dead youtu.be links on 5,669 pages
                    media = timestamp_url(yt_id, this_start, video_data)
                    if media:
                        link = ' <a href="' + media + '" rel="nofollow">' + tmp_text[0] + '</a> '
                    else:
                        link = tmp_text[0]
                    tmp_text[0] = link
                    this_html_text = ' '.join(tmp_text)

                # replace automated speaker tag with speaker ID
                if this_speaker in speaker_ids.keys():
                    this_speaker = speaker_ids[this_speaker]
                else:
                    speaker_ids[this_speaker] = this_speaker

                if this_speaker == speaker:
                    # same speaker; append to previous text
                    text += this_text
                    # ends_sentence comes from srt_lines so the two CANNOT
                    # drift: line_span() mirrors this decision to find the text
                    # a correction refers to, and a renderer that breaks where
                    # line_span does not makes every correction on that
                    # paragraph stale.
                    if ((this_start - stop) > PARA_GAP_SECONDS
                            and para_words >= PARA_MIN_WORDS
                            and srt_lines.ends_sentence(prev_block_text)):
                        htmltext += para_break(this_start)
                        para_words = 0
                    htmltext += this_html_text
                    para_words += len(this_text.split())

                else:
                    finish_speaker(basename, speaker_stats, text, speaker, yt_id, start, stop, htmltext=htmltext, languages=languages, video_data=video_data)

                    # update to new values
                    start = this_start
                    text = this_text
                    htmltext = this_html_text
                    speaker = this_speaker
                    para_words = len(this_text.split())

                stop = this_stop
                # the block the gap is measured FROM; ends_sentence asks
                # whether IT finished a sentence, not whether this one starts
                prev_block_text = this_text

            else: continue

    finish_speaker(basename, speaker_stats, text, speaker, yt_id, start, stop, htmltext=htmltext, languages=languages, video_data=video_data)

    # create speaker_ids.json, sorting by auto-assigned speaker ID (SPEAKER_##)
    with open(os.path.join(dir,"speaker_ids.json"), "w") as fp:
        json.dump(dict(sorted(speaker_ids.items())), fp, indent=4)

    # get speaker stats (total time speaking, number of words), make a word cloud
    for speaker in speaker_stats.keys():
        nprinted = 0
        if speaker != '':
            print(speaker + ': ')
            print("  total time: " + str(round(speaker_stats[speaker]["total_time"]/60.0,2)) + ' minutes')
            print("  total words: " + str(speaker_stats[speaker]["total_words"]))

            ## make a word cloud
            #if speaker in councilors:
            #    try:
            #        # if only words are common/excluded, it'll raise a valueError
            #        wordcloud = WordCloud(max_font_size=40).generate(" ".join(speaker_stats[speaker]["all_words"]))
            #        wordcloud.to_file(os.path.join(dir,speaker + '.wordcloud.png'))
            #    except:
            #        pass

    ncols = 4
    nrows = 4
    idx = 0

    # find the subset of councilors present
    present_councilors = []
    for speaker_id in speaker_stats.keys():
        if speaker_id in councilors: present_councilors.append(speaker_id)

    # make a table with stats (english only)
    html = open(render_path(basename, 'en'), 'a', encoding="utf-8")
    html.write('  <table>\n')
    for i in range(nrows):
        html.write('    <tr>\n')
        for j in range(ncols):
            html.write('      <td>\n')
            idx = i*ncols+j
            if idx < len(present_councilors):
                if present_councilors[idx] in speaker_stats.keys():
                    #imagename = present_councilors[idx] + '.wordcloud.png'
                    html.write('        <center>' + present_councilors[idx] + "</center><br>\n")
                    html.write('        total time: ' + str(round(speaker_stats[present_councilors[idx]]["total_time"]/60.0,2)) + ' minutes<br>\n')
                    html.write('        total words: ' + str(speaker_stats[present_councilors[idx]]["total_words"]) + '<br>\n')
                    #html.write('        <a href="' + imagename + '"><img src="' + imagename + '" alt="word cloud for ' + present_councilors[idx] + '" height=150></img></a><br>\n')
            html.write('      </td>\n')
        html.write('    </tr>\n')
    html.write('  </table>\n')

    for language in languages:

        text = "Back to all transcripts"

        if language != 'en':
            text = translate_text(text, dest=language, cachefile=basename + '.cache.json')

        html = open(render_path(basename, language), 'a', encoding="utf-8")
        html.write('  <br><br><a href="../index.html">' + text + '</a><br><br>\n')

        ctte = committee_page(yt_id, video_data)
        if ctte:
            up = 'More from this committee'
            if language != 'en':
                up = translate_text(up, dest=language, cachefile=basename + '.cache.json')
            html.write('  <a href="' + ctte[0] + '">' + up + ': ' + ctte[1] + '</a><br><br>\n')
        # loaded last and deferred: the transcript renders and is readable
        # (and indexable) whether or not this ever runs
        if language == 'en':
            html.write('  <script src="' + asset_prefix(dir) + 'transcript-player.js" defer></script>\n')
        html.write(utils.site_footer(asset_prefix(dir)))
        html.write('  </body>\n')
        html.write('</html>\n')
        html.close()

        # THE DOCUMENT IS COMPLETE HERE -- `</html>` is written and the handle
        # is closed -- so this is the only correct moment to publish it. Before
        # the rename the reader still gets the previous page; after it, the new
        # one, with no window in between where the page is half-written.
        publish_page(basename, language)

    # update the saved video data, but reload it in case another process updated it in the meantime
    video_data = utils.get_video_data()
    if yt_id not in video_data.keys(): video_data[yt_id] = {}
    video_data[yt_id]["last_update"] = time.time()

    utils.save_video_data(video_data)

def match_files(title, minutes=False):

    if minutes: 
        dir = "minutes"
    else: 
        dir = "agendas"
    files = glob.glob(os.path.join(dir,'*'))

    try:
        ref_date = dparser.parse(title,fuzzy=True)
    except:
        return ""

    matches = []
    for file in files:
        try:
            date = dparser.parse(os.path.splitext(os.path.basename(file))[0][0:12],fuzzy=True)
        except:
            try:
                date = dparser.parse(os.path.splitext(os.path.basename(file))[0],fuzzy=True)
            except:
                date = ''

        if date == ref_date:
            matches.append(file)

    if len(matches) == 0: return ""
    best_match = process.extractOne(title,matches)
    #print(title)
    #print(best_match)
    #print("")

    return best_match[0]

def make_redirect(dir, force=False):
    """Write <dir>/index.html, a redirect to the transcript page.

    Three bugs lived here, and because the function returned early whenever
    the file already existed, none of them were ever repaired in the 2,238
    stubs already on disk:

      1. A line of PYTHON SOURCE leaked into the output. The literal text
         `index_page.write("` appeared in the body of every stub, because it
         was pasted inside the string rather than beside it.
      2. window.location.replace was ASSIGNED rather than called, so the
         JavaScript redirect silently did nothing.
      3. Older stubs quoted the refresh url inside the attribute
         (content="0; url="foo.html"), which breaks the meta refresh.

    So the stubs were malformed, showed source code to anyone who landed on
    one, and in many cases did not actually redirect.
    """
    index_filename = os.path.join(dir,'index.html')

    if os.path.exists(index_filename) and not force: return

    with open(index_filename, "w", encoding="utf-8") as index_page:

        index_page.write('<!DOCTYPE HTML>\n')
        index_page.write('<html lang="en-US">\n')
        index_page.write('  <head>\n')
        index_page.write('    <meta charset="UTF-8">\n')
        index_page.write('    <meta name="robots" content="noindex, follow">\n')
        index_page.write('    <meta http-equiv="refresh" content="0; url=' + dir + '.html">\n')
        index_page.write('    <title>Page Redirection</title>\n')
        index_page.write('    <script type="text/javascript">\n')
        index_page.write('      window.location.replace("' + dir + '.html");\n')
        index_page.write('    </script>\n')
        index_page.write('  </head>\n')
        index_page.write('  <body>\n')
        index_page.write('    If you are not redirected automatically, follow this <a href="' + dir + '.html">link</a>.\n')
        index_page.write('  </body>\n')
        index_page.write('</html>\n')

def make_index():

    video_data = utils.get_video_data()

    htmlfiles = glob.glob('*/20??-??-??_???????????.html')
    lines = []
    for htmlfile in htmlfiles:
        yt_id = '_'.join(htmlfile.split('_')[1:]).split('\\')[0]

        if yt_id not in video_data.keys(): continue

        if 'skip' in video_data[yt_id].keys():
            if video_data[yt_id]["skip"]: continue

        date = video_data[yt_id]["date"]
        title = video_data[yt_id]["title"]
        channel = video_data[yt_id]["channel"]
        duration = video_data[yt_id]["duration"]
        duration_string = time.strftime('%H:%M:%S', time.gmtime(duration))

        dir = os.path.dirname(htmlfile)
        make_redirect(dir)

        if "url" in video_data[yt_id].keys():
            url = video_data[yt_id]["url"]
        else:
            url = "https://youtu.be/" + yt_id

        # EVERY meeting type, not just CC City Council. Matching is on
        # (date, meeting_type) via utils, so a document is never attached to a
        # different committee that met the same evening.
        minutes_line = '<td></td>'
        agenda_line = '<td></td>'
        agenda_files = utils.meeting_documents(video_data[yt_id], "agendas")
        if agenda_files:
            agenda_line = '<td><a href="' + web_path(agenda_files[0]) + '">Agenda</a></td>'
        minutes_files = utils.meeting_documents(video_data[yt_id], "minutes")
        if minutes_files:
            minutes_line = '<td><a href="' + web_path(minutes_files[0]) + '">Minutes</a></td>'

        # one row in the html table. web_path() on every local href: these are
        # built with os.path.join/splitext, which emits BACKSLASHES on Windows,
        # and they went straight into the markup -- 6,493 of 8,632 links on
        # index.html. Browsers normalise a backslash to a slash for http(s)
        # URLs so readers were unaffected, but the same mistake in a canonical
        # tag is what cost ~27,000 pages from the index, and anything that is
        # not a browser (feed readers, scripts, some crawlers) sees a 404.
        lines.append('      <tr>' +\
            '<td>' + date + '</td>' +\
            '<td><a href="' + url + '">[' + duration_string + ']</a></td>'+\
            '<td><a href="' + web_path(htmlfile) +'">' + title + '</a></td>'+\
            agenda_line +\
            minutes_line +\
            '<td>' + channel + '</td>'+\
            '</tr>\n')

    lines.sort(reverse=True)
    # rows are "      <tr><td>YYYY-MM-DD</td>..." and already sorted newest
    # first, so the year is simply the first date on each row
    lines_with_year = []
    for line in lines:
        m = re.search(r"<td>(\d{4})-\d\d-\d\d</td>", line)
        lines_with_year.append(((m.group(1) if m else "other"), line))
    # index.html is the SITE'S FRONT PAGE. This used to copy header.html over
    # it and then append, so the real page was destroyed before any of the work
    # below had run and a failure left the front page as a bare header. Build
    # it in memory and replace in one step -- see utils.write_atomic for the
    # two election pages that shipped blank from this same pattern.
    index_page = io.StringIO()
    # YEAR NAVIGATION. The index carries every meeting ever transcribed --
    # 2,241 links in 625 KB. Google does not reliably follow thousands of links
    # from one page, and PageRank split 2,241 ways gives each transcript almost
    # nothing. With the sitemap unread, crawling this page IS discovery, so its
    # shape matters.
    #
    # Rather than paginate (which would move every transcript one hop further
    # from the root and break existing links to /index.html), the full table
    # stays and gains in-page year anchors plus a jump list. Crawlers get
    # structure and readers get a way to navigate 12 years of meetings without
    # scrolling; no URL changes and nothing moves.
    years = sorted({l[0] for l in lines_with_year}, reverse=True)
    index_page.write('    <p class="years">Jump to year: '
                     + " &middot; ".join('<a href="#y%s">%s</a>' % (y, y) for y in years)
                     + "</p>\n")
    # COMMITTEE SHORTCUTS, under the year jump list. The committees/ pages
    # already group meetings by body, but nothing on the front page pointed
    # at them, so the only route in was the full 2,241-row table.
    #
    # Which bodies appear is DATA, not code: any entry in meeting_types.json
    # carrying "link_on_front_page": true is listed, in file order. A handful
    # and not all 63 -- the reason the year anchors exist at all is that crawl
    # budget and PageRank do not survive being split hundreds of ways from
    # the root.
    # ORDERED BY HOW MUCH EACH BODY MEETS, busiest first. A boolean cannot
    # express order, and meeting_types.json CANNOT be reordered to imply one:
    # get_meeting_type returns the FIRST keyword match, so moving keys would
    # silently re-type meetings. Sorting by volume is data-driven, needs no
    # second config field, and keeps itself right as the archive grows.
    _n = collections.Counter(v.get("meeting_type") for v in video_data.values()
                             if not v.get("skip"))
    front = sorted((c for c in utils.front_page_committees()
                    if os.path.exists(utils.committee_page(c))),
                   key=lambda c: -_n.get(c, 0))
    if front:
        index_page.write('    <p class="committees">Browse by committee: '
                         + " &middot; ".join(
                             '<a href="%s">%s</a>' % (web_path(utils.committee_page(c)), c)
                             for c in front)
                         + ' &middot; <a href="committees/index.html">all committees</a></p>\n')

    index_page.write("    <table border=1>\n")
    index_page.write("      <caption>Meeting transcripts, newest first</caption>\n")
    # table header
    #index_page.write("      <tr><td><center>Date</center></td><td><center>Duration</center></td><td><center>Title (click for transcript)</center></td><td><center>Channel</center></td><td colspan=2><center>Raw files</center></td></tr>\n")
    # "Raw files" (SRT + speaker_ids.json) dropped 2026-09-17. The published
    # .srt carries SPEAKER_nn labels, never names -- the map lives in
    # speaker_ids.json and is resolved only when this HTML is written, so the
    # raw file was strictly LESS useful than the page linked beside it. Both
    # now live in the private provenance repo.
    index_page.write("      <tr><th scope='col'>Date</th><th scope='col'>Duration</th><th scope='col'>Title (click for transcript)</th><th scope='col'>Agenda</th><th scope='col'>Minutes</th><th scope='col'>Channel</th></tr>\n")
    current_year = None
    for year, line in lines_with_year:
        if year != current_year:
            current_year = year
            index_page.write('      <tr id="y%s"><th colspan="6" style="text-align:left">'
                             '%s</th></tr>\n' % (year, year))
        index_page.write(line)
    index_page.write("    </table>\n")
    index_page.write(utils.site_footer())
    index_page.write('  </body>\n')
    index_page.write('</html>\n')
    with open("header.html", encoding="utf-8") as _hdr:
        _header = _hdr.read()
    utils.write_atomic("index.html", _header + index_page.getvalue())

    # THE SEARCH INDEX IS PART OF THE FRONT PAGE, so it is rebuilt with it.
    # The box in header.html searches search_index.json in the reader's
    # browser; if that file is older than the table above it, a meeting is
    # listed and unfindable. 7.3 s for 2,260 meetings.
    #
    # Lazy import and never fatal: a failure here must leave the front page
    # standing with a slightly stale index, not destroy it. Imported inside
    # the function for the same reason summarize_meeting imports srt2html
    # that way -- nothing that merely renders a page should pay for it.
    try:
        import build_search_index
        payload, nbytes = build_search_index.build(video_data=video_data)
        print("search index: %d meetings, %d with a summary, %.2f MB"
              % (payload["n"], payload["with_summary"], nbytes / 1e6))
    except Exception as e:
        print("WARNING: front page written but search index NOT rebuilt: %s"
              % str(e)[:160])

def make_resolution_tracker(do_scrape=True):

    # update meeting files from https://medfordma.civicclerk.com
    if do_scrape: scrape.scrape()

    resolution_dict = {}

    # if a resolution is mentioned (##-###) and we have a copy of that resolution,
    # link to it (in green to distinguish it from video links)
    srtfiles = glob.glob('*/20??-??-??_???????????.srt')


    for srtfile in srtfiles:

        yt_id = '_'.join(srtfile.split('_')[1:]).split('\\')[0]
        htmlfile = os.path.splitext(srtfile)[0] + '.html'

        pattern = r'(?<=\s)(\d{5}|\d{2}-\d{3})(?=[\s.,!?;:\'\"()-])'

        with open(srtfile, 'r', encoding="utf-8") as file:

            # Read each line in the file
            for line in file:
                line.strip()
                resolutions = re.findall(pattern,line)
                for resolution in resolutions:

                    # regularize names as XX-XXX
                    if resolution[2] != "-": 
                        resolution = resolution[:2] + '-' + resolution[2:]

                    # Reject 5-digit numbers that are not resolutions, by
                    # requiring a plausible two-digit YEAR prefix.
                    #
                    # The ceiling WAS the literal 25, which silently stopped
                    # accepting resolutions on 2026-01-01: 80 resolution PDFs
                    # numbered 26-xxx existed on disk and not one reached the
                    # page, which is why it looked like it had not been
                    # updated this year. A hardcoded year is a dated bomb;
                    # derive it instead. +1 tolerates a document filed late in
                    # one year under the next year's series.
                    year = float(resolution[:2])
                    if year < 10 or year > (datetime.datetime.now().year % 100) + 1:
                        continue

                    # is the resolution in my dictionary already?
                    if resolution in resolution_dict.keys():
                        # is that meeting ID in the list already?
                        if yt_id not in resolution_dict[resolution]:
                            resolution_dict[resolution].append(yt_id)
                    else:
                        resolution_dict[resolution] = [yt_id]


    video_data = utils.get_video_data()
    sorted_dict = dict(sorted(resolution_dict.items(), reverse=True))
    # Buffered: every resolution PDF below is parsed with pypdf AFTER this
    # point, so one malformed PDF used to leave resolutions.html truncated.
    html = io.StringIO()



    html.write('<table border=1>\n')
    html.write('<tr><td colspan="2">Resolution</td><td>Sponsor</td><td>Description</td></tr>\n')

    for resolution in sorted_dict.keys():
        nvideos = len(sorted_dict[resolution])

        resolution_pdf = os.path.join("resolutions",resolution + '.pdf')
        sponsor = ''
        description = ''
        resolution_text = resolution
        if os.path.exists(resolution_pdf):
            reader = pypdf.PdfReader(resolution_pdf)
            lines = reader.pages[0].extract_text().split('\n')
            use_next_line = False
            add_to_description = False
    
            for line in lines:

                #if '24-357' in resolution_pdf: 
                #    print(line)
                #    ipdb.set_trace()

                if description == '' and line.startswith(resolution):
                    description = " ".join(line.split()[2:])
                    add_to_description = True
                elif add_to_description:
                    if "FULL TEXT AND DESCRIPTION" in line:
                        add_to_description = False
                    else:
                        description += (' ' + line)
                elif "SPONSORED BY" in line:
                    use_next_line = True
                    trim = True
                elif use_next_line:
                    if "AGENDA ITEM" in line:
                        use_next_line = False
                    else:
                        if trim: 
                            sponsor = " ".join(line.split()[3:])
                            trim = False
                        else: 
                            sponsor += (" " + line)

            # link to the (local) pdf
            resolution_text = '<a href="' + resolution_pdf + '">' + resolution + '</a>' 

        # remove titles, extra spaces
        sponsor = sponsor.replace("  ", " ").strip()
        sponsor = sponsor.replace(", City Councilor","")
        sponsor = sponsor.replace(", Council President","")
        sponsor = sponsor.replace(", Council Vice President","")

        # write the resolution
        #html.write('<tr><td>' + resolution_text + '</td><td width="50">&nbsp;</td><td>' + sponsor + '</td><td>' + description + '</td></tr>\n')
        html.write('<tr><td colspan=2>' + resolution_text + '</td><td>' + sponsor + '</td><td>' + description + '</td></tr>\n')


        for yt_id in sorted_dict[resolution]:

            title = video_data[yt_id]["title"]

            dir = video_data[yt_id]["upload_date"] + '_' + yt_id
            htmlfile = os.path.join(dir,dir+'.html')

            html.write('<tr><td></td><td colspan=3><a href="' + htmlfile + '">' + title + '</a></td></tr>\n')



    html.write('</table>\n')
    utils.write_atomic('resolutions.html', html.getvalue())

def make_sitemap():

    files = glob.glob("*/*.html")

    # The per-language transcript copies are retired (TRANSLATIONS_DISABLED)
    # and no longer tracked by git, so they are not published -- keep them out
    # of the sitemap even though the files are still sitting on disk.
    files = [f for f in files if not is_translated_page(f)]

    # electeds/ pages are 100% DUPLICATE text: every excerpt already appears on
    # the transcript page it links to. Their purpose is as input to an LLM
    # synthesising a candidate profile, not as pages for people or search
    # engines. Asking Google to index 125 pages of duplicated transcript --
    # one of them 13 MB -- would dilute the domain exactly the way the
    # machine-translated copies did. They stay published and linked, just not
    # advertised for indexing; noindex in the page head does the rest.
    files = [f for f in files if not f.replace(os.sep, "/").startswith("electeds/")]

    # The per-directory index.html files are REDIRECT STUBS -- ~2,238 near-empty
    # pages that bounce to the transcript beside them. They already carry
    # noindex, so advertising them in the sitemap was contradictory: it asked
    # Google to crawl 2,238 urls in order to be told not to index them. There
    # is no reason to index anything but the original transcript.
    files = [f for f in files
             if os.path.basename(f) != "index.html"
             or not re.match(r"20\d\d-\d\d-\d\d_", os.path.basename(os.path.dirname(f)))]

    # Per-video heatmaps are not transcripts either, and there is no reason to
    # index anything but the original transcript. They were 1,939 of the
    # sitemap's urls -- nearly a third of the crawl budget spent on folium maps
    # of where speakers live.
    #
    # REMOVED 2026-09-30 (plan.txt A22): the per-meeting map was noise in most
    # meetings, and pinning a named resident's home per meeting is a real
    # deterrent to speaking. The site-wide map keeps the analytic value. This
    # filter stays as a guard against stragglers in unpublished directories.
    files = [f for f in files if os.path.basename(f) != "heatmap.html"]

    # Pages for SKIPPED videos are duplicate recordings of a meeting that is
    # already published under another id. make_index already leaves them out;
    # the sitemap globbed the filesystem and never consulted video_data, so it
    # went on advertising them. Two urls carrying the same transcript is
    # duplicate content, which is precisely what earns "crawled, currently not
    # indexed". The pages stay reachable -- nothing 404s -- they are just no
    # longer submitted for indexing.
    _vd = utils.get_video_data()
    def _is_skipped(path):
        d = os.path.basename(os.path.dirname(path))
        if not re.match(r"20\d\d-\d\d-\d\d_", d):
            return False
        return bool(_vd.get(d.split("_", 1)[1], {}).get("skip"))
    files = [f for f in files if not _is_skipped(f)]

    # THE PAGE'S OWN noindex IS THE LAST WORD, whatever the rules above miss.
    # Each filter above names one family of noindex page; a page that sets
    # noindex for a reason nobody wrote a filter for slipped through. Found
    # 2026-11-20 from a Search Console "Excluded by 'noindex' tag" notice:
    # committees/Campaign.html, the hand-written redirect stub left by the
    # Campaign -> Election rename, was the ONE noindex page in the sitemap --
    # the same contradiction the index.html filter above was written to remove.
    # Reading the head is cheap (2 KB of ~2,500 files) and cannot drift.
    def _says_noindex(path):
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                head = fh.read(2048).lower()
        except OSError:
            return False
        return bool(re.search(r'<meta[^>]+name=["\']robots["\'][^>]*noindex', head))
    files = [f for f in files if not _says_noindex(f)]

    # create root XML node
    sitemap_root = cElementTree.Element('urlset')
    sitemap_root.attrib['xmlns'] = "http://www.sitemaps.org/schemas/sitemap/0.9"

    # add urls
    urls = []
    for file in files:
        timestamp = datetime.datetime.strftime(datetime.datetime.utcfromtimestamp(os.path.getmtime(file)),'%Y-%m-%dT%H:%M:%SZ') 
        url = site_url(file)
        urls.append(url)
        add_url(sitemap_root, url, timestamp)

    # WRITE IT. This line was lost on 2026-10-02 in 7a280f855b, "Retire
    # sitemap.txt": that commit removed `save_sitemap(sitemap_root,
    # "./sitemap")` along with the sitemap.txt write it meant to retire, and
    # save_sitemap was what wrote the XML too. For the seven days after, this
    # function globbed 2,500 files, filtered them five ways, built the whole
    # tree and threw it away -- no exception, no output, and sitemap.xml
    # frozen at its 10-02 mtime while index.html and committees/ (rebuilt in
    # the same do_extras block, immediately before this) stayed current. 151
    # published pages went unadvertised.
    #
    # The failure shape is the one this codebase keeps hitting: work that
    # runs, reports nothing wrong, and changes nothing. Hence the print --
    # a silent generator is indistinguishable from a skipped one in a log.
    #
    # write_atomic, like every other generated file here: a sitemap truncated
    # by an interrupted write is a sitemap that de-lists the whole archive.
    buf = io.BytesIO()
    cElementTree.ElementTree(sitemap_root).write(buf, encoding="utf-8",
                                                 xml_declaration=True)
    utils.write_atomic("sitemap.xml", buf.getvalue().decode("utf-8"))
    print("sitemap: %d urls" % len(urls))

    # ONE SITEMAP, the XML. A sitemap.txt was written here as well, because a
    # 2025 submission of that path predated the file, answered 404 and left an
    # entry reading "Couldn't fetch" that the Search Console UI gives no way to
    # remove. Writing the file from this same url list made that entry valid
    # and kept the two in sync.
    #
    # It also served as a controlled comparison, and that comparison has now
    # returned its answer: BOTH were submitted, both valid, both live, and the
    # API reported lastDownloaded NEVER for each -- so the failure was never the
    # file or the format. The owner has since deleted both entries, which
    # retires the workaround and the experiment together.

def add_url(root_node, url, lastmod):
    doc = cElementTree.SubElement(root_node, "url")
    cElementTree.SubElement(doc, "loc").text = url
    cElementTree.SubElement(doc, "lastmod").text = lastmod

    return doc

def save_sitemap(root_node, save_as, **kwargs):

    sitemap_name = save_as.split("/")[-1]
    dest_path = "/".join(save_as.split("/")[:-1])

    sitemap_name = f"{sitemap_name}.xml"

    save_as = f"{dest_path}/{sitemap_name}"

    # create sitemap path if not existed
    if not os.path.exists(f"{dest_path}/"):
        os.makedirs(f"{dest_path}/")

    tree = cElementTree.ElementTree(root_node)
    tree.write(save_as, encoding='utf-8', xml_declaration=True)

    return sitemap_name

def do_one(yt_id,skip_translation=False, force=False, do_scrape=True, do_extras=True):
    t0 = datetime.datetime.utcnow()
    fix_common_errors.fix_common_errors(yt_id=yt_id)

    srt2html(yt_id, skip_translation=skip_translation, force=force)

    # WORD TIMINGS MUST FOLLOW THE PAGE THEY INDEX.
    #
    # The sidecar is one row per rendered <p class="line">, addressed by
    # POSITION, so it is only valid for the exact HTML it was built from. Until
    # now make_word_times was a manual tool that nothing called, which meant two
    # silent failures: every newly transcribed video shipped with no sidecar at
    # all, and any regeneration that changed the line structure left a stale one
    # behind. The Mike/Chad split made the second visible -- it turned one
    # rendered line into three, so the page had 132 lines against the sidecar's
    # 130 and every line after the split read another line's timings.
    #
    # Rebuilding it here makes staleness impossible: the sidecar cannot outlive
    # the page. make_word_times returns None when there is no model.pkl, which
    # is the normal case for the ~360 v1 transcripts, and the player falls back
    # to sentence-level seeking for those.
    try:
        import make_word_times
        for d in glob.glob("20??-??-??_" + yt_id):
            make_word_times.build(d)
    except Exception as error:
        # never let a timing sidecar break a transcript build
        print("word timings failed for " + yt_id + ": " + str(error))

    # make the top level page with links to all transcripts
    if do_extras:
        make_committee_pages.make()
        make_index()
        # The resolution tracker scrapes CivicClerk over the network. On
        # 2026-12-04 a dropped connection there (RemoteDisconnected) raised out
        # of here, killed finish_async before it pushed, and left the 9/16/25
        # School Committee row in index.html unpublished. A third-party site
        # being flaky must not stop a transcript from reaching the front page.
        try:
            make_resolution_tracker(do_scrape=do_scrape)
        except Exception as e:
            print("resolution tracker FAILED (%s: %s) -- continuing"
                  % (type(e).__name__, str(e)[:120]), flush=True)
        make_sitemap()
    time_elapsed = (datetime.datetime.utcnow()-t0).total_seconds()
    print("Done with " + yt_id + " in " + str(time_elapsed) + " seconds")

def do_all(skip_translation=False, force=False):

    files = glob.glob("*/20??-??-??_???????????.srt")
    # on the first one only, scrape the city website for new resolutions
    do_scrape=True

    for file in files:
        yt_id = '_'.join(file.split('_')[1:]).split('\\')[0]

        # on the last one only, remake the index page, resolution tracker, and sitemap
        do_extras = (file == files[-1])
        try:
            do_one(yt_id, skip_translation=skip_translation, force=force, do_scrape=do_scrape, do_extras=do_extras)
            # on the first one only, scrape the city website for new resolutions
            do_scrape=False
        except Exception as error:
            print("Failed on " + yt_id)
            print(error)

if __name__ == "__main__":

    parser = argparse.ArgumentParser(description='Transcribe YouTube videos')
    parser.add_argument('-i','--yt_id', dest='yt_id', default=None, help="id to just do one")
    parser.add_argument('-s','--skip_translation', dest='skip_translation', action='store_true', default=False, help="Only do english transcript")
    parser.add_argument('-f','--force', dest='force', action='store_true', default=False, help="Force regeneration of html")
    # WHY THIS FLAG EXISTS: `-i <id>` RENDERS ONE PAGE AND REBUILDS THE CORPUS.
    #
    # Measured 2026-10-14, timing a single `-i <id> -f`: the page itself is a
    # small part of a ~30-MINUTE run, 87% CPU-bound the whole way. Everything
    # else is corpus-wide work that does not depend on which id was asked for:
    #
    #   utils.update_all()                 re-reads metadata for all 2,396
    #                                      transcripts AND every channel in
    #                                      channels_to_transcribe.txt over the
    #                                      network -- and WRITES video_data.json
    #   make_committee_pages.make()        every committee page
    #   make_index()                       globs ~2,400 dirs, 706 KB front page
    #   make_resolution_tracker()          scrapes the city website
    #   make_sitemap()                     globs ~2,500 files
    #   supercut.do_all_councilors()       every councilor, every meeting
    #
    # do_all() already knows this and runs the extras only on its LAST file.
    # The per-id path never got the same treatment, so a bulk regeneration --
    # 102 pages after a speaker name propagated -- paid for 102 full corpus
    # rebuilds and 102 metadata refreshes. That is the real reason these runs
    # "keep getting OOM-killed": the cost was never the page.
    #
    # DEFAULT IS UNCHANGED, deliberately. A publish relies on `-i` refreshing
    # the index and sitemap, and an orphaned page nobody links to is the defect
    # that was paid for on 2026-10-08. This flag is opt-in for the bulk case,
    # where the caller runs the extras ONCE at the end instead (regen_stale.py).
    #
    # It also makes a bulk pass SAFE AGAINST THE CLOBBER: skipping update_all
    # means a page rebuild no longer writes video_data.json at all, so it
    # cannot race the live create_subtitles loops (see CLAUDE.md).
    parser.add_argument('--page-only', dest='page_only', action='store_true',
                        default=False,
                        help="render just this page: no metadata refresh, no "
                             "index/committee/sitemap/resolution rebuild, no "
                             "supercut. For bulk regeneration -- run the "
                             "extras once afterwards.")

    opt = parser.parse_args()
    if not opt.page_only:
        utils.update_all()

    if opt.yt_id != None:
        do_one(opt.yt_id, skip_translation=opt.skip_translation, force=opt.force,
               do_scrape=not opt.page_only, do_extras=not opt.page_only)
    else:
        do_all(skip_translation=opt.skip_translation, force=opt.force)

    if not opt.page_only:
        supercut.do_all_councilors(useGPT=False)
