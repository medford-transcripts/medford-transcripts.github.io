# pip install git+https://github.com/m-bain/whisperx.git
# note: I've manally updated to PR 952 to return speaker embeddings
# https://github.com/m-bain/whisperX/pull/952/files

# STDOUT MUST BE UTF-8, AND MUST NEVER RAISE. The loops redirect stdout to a log
# file, and a redirected stdout on Windows gets the locale codec, cp1252. When
# whisperx.align cannot align a segment it PRINTS the segment text, and music
# transcribes as "♪", which cp1252 cannot encode -- so the print raised, the
# whole meeting failed, and it was retried on the next pass. Through 2026-11-18
# that re-transcribed 6ELF0_YKQcs (a jazz set) 121 times and CAS00002476 (a
# chorale concert) 72 times: ~160 CPU-hours, a week of the transcriber.
# Done here, before any import that prints, rather than in the .bat wrappers,
# because cmd re-reads a running batch file and editing one mid-run is unsafe.
import sys
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import whisperx

# pip install yt_dlp
import yt_dlp 
# yt_dlp requires ffmpeg (stand alone executable) to be in your path (https://www.ffmpeg.org/download.html)

# pip install internetarchive (for MCM pages)
from internetarchive import Search, ArchiveSession, get_item
import requests

import numpy as np
from scipy.spatial.distance import cosine

# separately, pip install ffmpeg-python (the python package)
import ffmpeg

# whisperx dependency, pip will grab this
import torch 

# pip install ipdb
import ipdb
# not strictly required, but I'm leaving this here for debugging

import threading

# standard libraries 
import datetime, os, glob, argparse, math, sys, subprocess, time, traceback, shutil
import json, pickle
import dateutil.parser as dparser
from pathlib import Path

# imports from this repo
import srt2html, supercut, generate_reference_voices, utils, track_speakers
# make_committee_pages for the startup site-wide rebuild below. Safe to import
# here: srt2html imports it too, and it imports neither of them back (see the
# note in utils.web_path about why that direction is one-way).
import make_committee_pages
import identify_from_text
import speaker_provenance
import retranscribe
import download_mcm
import download_castus

# A live YouTube session. credentials/ is gitignored; nothing here is
# ever safe to commit.
COOKIES = os.path.join("credentials", "cookies.txt")
import backup_sync

# requires a "hugging face" token called "hf_token.txt" 
# in the top level directory with permissions for 
# a couple libraries. See requirements here:
# https://huggingface.co/pyannote/speaker-diarization-3.1 
#
##### to test your hugging face token, uncomment here #####
#from pyannote.audio import Pipeline
#with open('hf_token.txt') as f: token = f.readline()
#pipeline = Pipeline.from_pretrained("pyannote/speaker-diarization-3.1", use_auth_token=token)
#ipdb.set_trace()
###########################################################

# prevent thread clashing for git push
_git_lock = threading.Lock()
_git_pending = False
_git_pending_lock = threading.Lock()

audio_path_backup = "D:/medford-transcripts.github.io/audio/"
audio_path = "audio/"

last_update = datetime.datetime(2000,1,1)

# Once a transcript exists, the audio no longer needs to be on the system
# drive. This function was written for exactly that and was never called from
# anywhere, so 225 GB accumulated in audio/ and C: reached 2% free.
#
# COPY-VERIFY-DELETE rather than shutil.move: across drives a move is a copy
# plus an unlink, and a failure partway leaves a TRUNCATED file on D: with the
# source gone. Nothing would report that -- the pipeline would find the short
# file, transcribe it, and publish a short transcript. Same silent-failure
# shape as the rest of this codebase, so verify the size before deleting.
def move_audio(verbose=True):
    video_data = utils.get_video_data()
    moved = freed = failed = 0
    now = time.time()
    for yt_id in video_data.keys():
        base = (video_data[yt_id].get("upload_date") or "") + "_" + yt_id
        mp3_local = audio_path + base + ".mp3"
        mp3_external = audio_path_backup + base + ".mp3"
        srtfile = os.path.join(base, base + ".srt")
        if not (os.path.exists(srtfile) and os.path.exists(mp3_local)):
            continue
        # never touch a file the downloader may still be writing
        if now - os.path.getmtime(mp3_local) < 900:
            continue
        try:
            size = os.path.getsize(mp3_local)
            if os.path.exists(mp3_external) and os.path.getsize(mp3_external) == size:
                os.remove(mp3_local)
                moved += 1
                freed += size
                continue
            # ONLY A COMPLETE RECORDING MAY GO TO THE ARCHIVE. A size check
            # after the copy proves the copy, not the source: a truncated mp3
            # (a download killed mid-ffmpeg) copied faithfully is still
            # truncated, and when D: already held the good copy this
            # overwrote it.
            want = video_data[yt_id].get("duration")
            local_s = download_mcm.media_seconds(mp3_local)
            if local_s is None or not audio_is_complete(local_s, want, yt_id):
                if verbose:
                    print("  move_audio: %s local mp3 is incomplete or unreadable "
                          "(%s s); not copying it" % (base, local_s))
                failed += 1
                continue
            if os.path.exists(mp3_external):
                ext_s = download_mcm.media_seconds(mp3_external)
                if (ext_s is not None and ext_s >= local_s - 1.0
                        and audio_is_complete(ext_s, want, yt_id)):
                    # Both complete (a re-encode differs by a few bytes):
                    # the archived copy stays, the local one goes.
                    os.remove(mp3_local)
                    moved += 1
                    freed += size
                    continue
            # copy to a temp name on D: and rename, so a failed copy can
            # never leave a short file under the real name
            os.makedirs(os.path.dirname(mp3_external), exist_ok=True)
            tmp = mp3_external + ".part"
            shutil.copy2(mp3_local, tmp)
            if os.path.getsize(tmp) != size:
                os.remove(tmp)
                failed += 1
                continue
            os.replace(tmp, mp3_external)
            os.remove(mp3_local)
            moved += 1
            freed += size
        except Exception as e:
            failed += 1
            if verbose:
                print("  move_audio failed on %s: %s" % (base, str(e)[:80]))
    if verbose and (moved or failed):
        print("move_audio: relocated %d transcribed files (%.1f GB freed), %d failed"
              % (moved, freed / 1024.0 ** 3, failed))
    return moved


def get_audio_absolute_path(base, allow_nonexist=False):

    external_name = audio_path_backup + base + '.mp3'
    local_name = audio_path + base + '.mp3'

    if os.path.exists(local_name): return local_name
    if os.path.exists(external_name): return external_name

    if allow_nonexist: return local_name
    return None

# How many times to tolerate a short download before marking an item skip.
MAX_TRUNCATED_ATTEMPTS = 3


def salvage_truncated_mp3(yt_id, video_data, mp3file, duration):
    """Look for a complete copy of an mp3 that came back short, and record the
    miss so a permanently broken item cannot loop forever.

    WHY THIS EXISTS: MCM00000656 sat in an infinite retry for an unknown
    period. Its audio/ copy was 10,223s against a true 16,135s, so mp3_is_good
    returned False every pass, the downloader re-fetched, got the same short
    file, and the cycle repeated -- burning a download slot each time and never
    converging. The complete 16,135s audio was ALREADY ON DISK in the
    transcript directory the whole time; nothing looked there.

    Two guards, in order:

      1. SALVAGE. The same audio often exists in the per-meeting directory as
         well as audio/. If one of them matches the expected duration, copy it
         into place rather than re-downloading gigabytes.

      2. GIVE UP VISIBLY. Count consecutive failures in video_data. After
         MAX_TRUNCATED_ATTEMPTS the item is marked skip with a reason, so it
         stops consuming a slot on every pass and shows up in a report instead
         of being silently retried forever. Skipping is recorded, never
         inferred -- the owner's existing skip flags are intentional dedups and
         must stay distinguishable from this.
    """
    want = video_data[yt_id].get("duration") or 0
    base = video_data[yt_id]["upload_date"] + "_" + yt_id

    # 1. is a complete copy already sitting somewhere?
    for cand in (os.path.join(base, base + ".mp3"),
                 os.path.join(audio_path, base + ".mp3"),
                 os.path.join(audio_path_backup, base + ".mp3")):
        try:
            if not os.path.exists(cand) or os.path.samefile(cand, mp3file):
                continue
            d = float(ffmpeg.probe(cand)['format']['duration'])
        except Exception:
            continue
        if abs(d - want) <= 15.0:
            print("  salvaged a complete copy of %s from %s (%.1fs)" % (yt_id, cand, d))
            try:
                shutil.copyfile(cand, mp3file)
                return True
            except OSError as err:
                print("  could not copy it into place: %s" % err)

    # 2. count the miss; stop retrying a hopeless item
    #
    # MUTATE THE CALLER'S DICT TOO, not just the file. download_audio reads
    # video_data ONCE at its top, calls mp3_is_good (which lands here), and
    # then -- on the re-download path -- saves ITS OWN snapshot back. A counter
    # written only to disk is silently discarded by that save, which defeats
    # exactly the infinite-retry bug this function exists to stop: the item
    # would loop forever with the count reset to 1 every pass.
    #
    # Updating the caller's in-memory dict as well means the value survives
    # whichever copy gets written last.
    try:
        vd = utils.get_video_data()
        for target in (vd, video_data):
            entry = target.setdefault(yt_id, {})
            n = int(entry.get("truncated_attempts") or 0) + 1
            entry["truncated_attempts"] = n
            if n >= MAX_TRUNCATED_ATTEMPTS and not entry.get("skip"):
                entry["skip"] = True
                entry["skip_reason"] = ("audio truncated: %.0fs of an expected "
                                        "%.0fs after %d attempts"
                                        % (duration, want, n))
        n = int((video_data.get(yt_id) or {}).get("truncated_attempts") or 0)
        if n >= MAX_TRUNCATED_ATTEMPTS:
            print("  SKIPPING %s after %d truncated downloads -- %s"
                  % (yt_id, n, video_data[yt_id].get("skip_reason", "")))
        utils.save_video_data(vd)
    except Exception as err:
        print("  could not record the truncated attempt: %s" % err)
    return False


# A download is short by a FRACTION, not by a fixed number of seconds. The old
# rule was abs(got - want) > 15, with a comment admitting the number was a
# guess, and measuring what it had actually rejected showed two faults.
#
# TOO STRICT ON LONG MEETINGS. Four items were skipped at 0.15-0.39% short --
# 18s, 19s, 19s and 24s, all of them on recordings over 80 minutes, all from
# YouTube sources whose own metadata is approximate. One of them, qrkId2z2FiU,
# was the only sliceable copy of the 2026-10-05 School Committee meeting, so
# rejecting it handed the meeting to a Castus copy that no video tooling can
# read. The three genuinely broken files missed 35%, 28% and 81%, so a
# proportional floor separates them with enormous room to spare.
#
# AND "LONGER THAN EXPECTED" IS NOT TRUNCATION AT ALL. abs() punished four
# Castus items whose audio ran 4% to 32% LONGER than the duration scraped for
# them. Longer audio cannot be missing content; it means the metadata is wrong,
# which is routine for Castus. Transcribing them loses nothing. Only an absurd
# overshoot suggests the wrong file entirely, so that is where the bound goes.
SHORT_TOLERANCE_FRACTION = 0.01     # 1% of the meeting
SHORT_TOLERANCE_FLOOR = 15.0        # ...but never stricter than the old rule
LONG_TOLERANCE_FRACTION = 0.60      # longer is fine; wildly longer is a wrong file


def audio_is_complete(got, want, yt_id=""):
    """Is this mp3 the whole meeting? Short and long are not symmetric."""
    want = float(want or 0)
    if want <= 0:
        return True                 # nothing to compare against
    if got >= want:
        if got - want > want * LONG_TOLERANCE_FRACTION:
            print("%s mp3 is %.0fs against an expected %.0fs -- too long to be "
                  "the same recording" % (yt_id, got, want))
            return False
        return True                 # metadata understates it; not truncation
    missing = want - got
    allowed = max(SHORT_TOLERANCE_FLOOR, want * SHORT_TOLERANCE_FRACTION)
    if missing > allowed:
        print("%s mp3 is short by %.0fs of %.0fs (%.2f%%, allowed %.0fs)"
              % (yt_id, missing, want, 100.0 * missing / want, allowed))
        return False
    return True


def mp3_is_good(yt_id, video_data):

    # if video_data doesn't have all the required info, it's bad
    if yt_id not in video_data.keys(): return False
    required_keys = ["upload_date","channel","title","duration"]
    if all(key not in video_data[yt_id].keys() for key in required_keys): return False

    # if the mp3 file doesn't exist, it's bad
    base = video_data[yt_id]["upload_date"] + "_" + yt_id 
    mp3file = utils.get_mp3filename(yt_id)
    if mp3file is None: return False

    # if the mp3 duration doesn't match the video duration, it's bad
    try:
        duration = float(ffmpeg.probe(mp3file)['format']['duration'])
        want = video_data[yt_id]["duration"]
        if not audio_is_complete(duration, want, yt_id):
            salvage_truncated_mp3(yt_id, video_data, mp3file, duration)
            return False
    except:
        return False

    # otherwise, it's good
    return True

def download_all_channel_videos(channel="@masstraction-us-medford-1-22"):
    url = "https://www.youtube.com/" + channel 
    info = yt_dlp.YoutubeDL({'extract_flat':'in_playlist'}).extract_info(url, download=False) 

    # all we're trying to do is loop through a list of all YouTube IDs in this channel
    # there must be a better way, but the structure of info is a mystery to me
    # beware: info changes between channels with only one video type vs multiple video types

    for playlist in info["entries"]:
        if "entries" in playlist.keys():
            for entry in playlist["entries"]:
                #if entry["id"] not in video_data.keys():
                    try:
                        download_video(entry["id"])
                    except Exception as error:
                        print("Failed on " + entry["id"])
                        print(error)
                        print(traceback.format_exc())
        else:
            # this captures channels with only one video type (?)
            # I think "playlist" is actually a video
            try:
                download_video(playlist["id"])
            except Exception as error:
                print("Failed on " + playlist["id"])
                print(error)
                print(traceback.format_exc())

def download_video(yt_id):
    
    # this only gets audio (but way faster than my audio-only download)
    #yt-dlp https://www.youtube.com/watch?v=NDgiDfoPie4 -x --audio-format mp3 --audio-quality 5

    # getting cookies from chrome in windows is broken
    # generate the cookies if we haven't already:
    # yt-dlp --cookies-from-browser firefox --cookies credentials/cookies.txt
    if not os.path.exists(COOKIES):
        command = [
            "yt-dlp",
            "--cookies-from-browser","firefox",
            "--cookies",COOKIES
            ]
        subprocess.run(command)

    print("Downloading " + yt_id + ", but with a workaround for issue #14157")
    # now download the video
    command = [
        "yt-dlp",
        "--cookies-from-browser", "firefox",
        "--cookies",COOKIES,
        "--extractor-args", "youtube:player_client=default,web_safari;player_js_version=actual", # workaround as seen in #14680 (lower quality!) to address pending merge of #14157 
        "https://www.youtube.com/watch?v=" + yt_id
        ]

    subprocess.run(command)

'''
 download the Youtube audio at highest quality as an mp3
 yt_id   - youtube ID
''' 
# Non-YouTube id prefixes. MCM000* are Medford Community Media items on
# archive.org, fetched by download_mcm.py; XXXXXX* are podcast episodes from an
# RSS feed. Neither is reachable through yt-dlp, and neither ever was.
NON_YOUTUBE_PREFIXES = ("MCM000", "XXXXXX")


def source_of(yt_id):
    """Which downloader owns this id."""
    if yt_id.startswith("MCM000"):
        return "archive.org"
    if yt_id.startswith("CAS000"):
        return "castus"
    if yt_id.startswith("XXXXXX"):
        return "podcast RSS"
    return "youtube"


def download_audio(yt_id, video=False):

    # not a youtube video, can't download in this function
    if source_of(yt_id) != "youtube":
        return

    # read info
    video_data = utils.get_video_data()

    if yt_id not in video_data.keys(): video_data[yt_id] = {}

    base = video_data[yt_id]["upload_date"] + "_" + yt_id 
    if mp3_is_good(yt_id, video_data):
        mp3file = utils.get_mp3filename(yt_id, video_data=video_data)
        return mp3file, video_data[yt_id]["duration"]

    # i think these stubs (with no extension) get left behind when it partially downloads while live streaming
    # there must be a way to salvage these parts, but we'll just start over
    corrupt_filename = os.path.join(audio_path,base)
    if os.path.exists(corrupt_filename):
        os.remove(corrupt_filename)

    url = "https://youtu.be/" + yt_id
    with yt_dlp.YoutubeDL() as ydl:
        info = ydl.extract_info(url, download=False)

    audio_url = ''
    for format in info["formats"][::-1]:
        if format["resolution"] == "audio only" and format["ext"] == "m4a":
            # this is a temporary, IP-locked URL, storing it doesn't do any good
            audio_url = format["url"]
            
            # store these for later
            video_data[yt_id]["title"] = info["title"]
            video_data[yt_id]["channel"] = info["channel"]
            video_data[yt_id]["duration"] = info["duration"]

            # links and a bunch of stuff are built around the upload date, 
            # and it sometimes changes (I think livestreams update when finished). 
            # Don't update it or things break!
            if "upload_date" not in video_data[yt_id].keys():
                video_data[yt_id]["upload_date"] = datetime.datetime.fromtimestamp(info["timestamp"]).strftime("%Y-%m-%d")

            # update video_data
            utils.save_video_data(video_data)
            break

    base = video_data[yt_id]["upload_date"] + "_" + yt_id 
    mp3file = utils.get_mp3filename(yt_id, video_data=video_data)

    if audio_url == '': 
        print("Could not find audio url for " + yt_id + ", attempting direct download of mp3")
        subprocess.run(['yt-dlp', 'https://www.youtube.com/watch?v=' + yt_id,'-x', '--audio-format', 'mp3', '--audio-quality', '5'])

        # yt-dlp names the file after the video title, so it has to be moved
        # into audio/ under our <date>_<yt_id> convention.
        #
        # This previously read:
        #     mp3path = glob.glob(...)[0]     # <- already a string
        #     if len(mp3path) == 1:           # <- tests the FILENAME's length
        # which is never true, so the move never ran. The download was left in
        # the repo root, and because there was also no early return, execution
        # fell straight through to the video-download branch below and fetched
        # the SAME video a second time. Every video taking this path was
        # downloaded twice; 49 stranded mp3s / 1.9 GB had accumulated.
        # See plan.txt A14.
        candidates = glob.glob('*' + yt_id + '*.mp3')
        if not candidates:
            print("yt-dlp produced no mp3 for " + yt_id)
        else:
            dest = utils.get_mp3filename(yt_id, video_data=video_data, local=True)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(candidates[0], dest)
            print("moved " + candidates[0] + " -> " + dest)

            # the fallback succeeded; do NOT also download the full video below
            if mp3_is_good(yt_id, video_data):
                return utils.get_mp3filename(yt_id, video_data=video_data), video_data[yt_id]["duration"]
            print("direct mp3 download failed validation; falling back to video download")

    if False:
        ydl_opts = {
            'format': 'bestaudio/best',
            'outtmpl': os.path.join(audio_path,base),
            'skip_unavailable_fragments': False,
            'postprocessors': [{
                'key': 'FFmpegExtractAudio',
                'preferredcodec': 'mp3',
                'preferredquality': '320',
            }],
        }
        # download the audio file
        with yt_dlp.YoutubeDL(ydl_opts) as ydl: 
            ydl.download(audio_url)
            return mp3file, video_data[yt_id]["duration"]
    else: 
        print("working around audio only download! check on yt-dlp #14157 to see if it's merged")
        download_video(yt_id)
        exts = ['mp4', 'webm', 'mkv']
        input_file = [f for ext in exts for f in glob.glob(f'*{yt_id}*.{ext}')]
        if len(input_file) == 0:
            return
        else:
            input_file = input_file[0]

        
        output_file = os.path.join(audio_path,base) + '.mp3'
        subprocess.run(["ffmpeg", "-y", "-i", input_file, "-vn", "-ab", "320k", output_file])
        os.remove(input_file)

    if mp3_is_good(yt_id, video_data):
        # recompute: mp3file was resolved BEFORE the download, so on a fresh
        # download it is still None. Harmless today only because -d and -t run
        # as separate processes and nothing consumes this return value on the
        # download path; it would crash transcribe() in combined mode.
        return utils.get_mp3filename(yt_id, video_data=video_data), video_data[yt_id]["duration"]

# default is Medford Bytes apple podcast  
def download_rss_feed(rss_feed="https://anchor.fm/s/6f6f95b8/podcast/rss"):

    video_data = utils.get_video_data()

    ydl_extract_opts = {"quiet": True, "dump_single_json": True}
    with yt_dlp.YoutubeDL(ydl_extract_opts) as ydl:
        playlist_dict = ydl.extract_info(rss_feed, download=False)

    entries = playlist_dict["entries"]
    for entry in entries:
        date_raw = entry["upload_date"]
        date_fmt = f"{date_raw[0:4]}-{date_raw[4:6]}-{date_raw[6:8]}"
        ep_num = entry["playlist_count"] - entry["playlist_index"] + 1
        yt_id = "XXXXXX" + str(ep_num).zfill(5)

        # already downloaded, skip
        if mp3_is_good(yt_id, video_data): continue

        if not yt_id in video_data.keys(): video_data[yt_id] = {}

        # update video_data and download
        video_data[yt_id]["title"] = entry["title"]  
        video_data[yt_id]["channel"] = entry["playlist"]    
        video_data[yt_id]["duration"] = entry["duration"]
        video_data[yt_id]["upload_date"] = date_fmt
        video_data[yt_id]["view_count"] = 100 # this is only used for prioritization
        video_data[yt_id]["date"] = date_fmt
        video_data[yt_id]["url"] = "" # this is used for timestamped links, but we can't do that with apple. TODO: find the URL on spotify (or an RSS feed for spotify)

        utils.save_video_data(video_data)

        base = video_data[yt_id]["upload_date"] + "_" + yt_id 
        mp3file = utils.get_mp3filename(yt_id, video_data=video_data)
        
        # yt-dlp options for this episode
        ydl_opts = {
            "format": "bestaudio/best",
            "extractaudio": True,
            "audioformat": "mp3",
            "outtmpl": os.path.join(audio_path,base),
            "writethumbnail": False,
            "writeinfojson": False,
            "embedmetadata": True,
            "postprocessors": [
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "0"},
                {"key": "FFmpegMetadata"},
            ],
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([entry["url"]])


'''
translates the model file to human-readable outputs (SRT file)
'''
def generate_output(result, mp3file):
    #subdir = "_".join(Path(mp3file).stem.split("_")[0:-1])
    subdir = Path(mp3file).stem
    if "_basic" in subdir or "_aligned" in subdir:
        subdir = "_".join(Path(mp3file).stem.split("_")[0:-1])

    result["language"] = "en"
    output_writer = whisperx.utils.get_writer("srt", subdir)
    output_writer(result, mp3file, {'max_line_width': None,'max_line_count': None,'highlight_words': False})
    return

_manual_corrections = None


def is_manually_corrected(yt_id):
    """True if this transcript carries hand corrections we must not clobber.

    The list is produced by find_manual_edits.py, which compares the current
    .srt against fix_common_errors rules re-applied to the .srt.orig snapshot.
    Anything the automated rules cannot account for is a human edit.
    """
    global _manual_corrections
    if _manual_corrections is None:
        try:
            with open("manual_corrections.json", "r", encoding="utf-8") as fp:
                _manual_corrections = set(json.load(fp).get("ids", {}))
        except (OSError, ValueError):
            _manual_corrections = set()
    return yt_id in _manual_corrections



# ---------------------------------------------------------------------------
# MODEL CACHE -- load each model ONCE per process, not once per video.
#
# These three were being constructed inside transcribe(), which the main loop
# calls once per video, so every single meeting paid a full load of the ASR
# model, the alignment model and the diarization pipeline, then dropped them.
#
# That was costing minutes per video, but the bigger problem was memory. Torch
# does not return freed arena back to the OS, so repeatedly allocating and
# discarding GB-sized models grows the process's COMMITTED memory even while
# resident size stays modest. Measured on this machine mid-run: RSS 1.4 GB but
# 11.5 GB committed, with the system at 27.7 GB of a 31.5 GB commit limit --
# which is why unrelated processes kept being evicted, and matches the 89
# Resource-Exhaustion events in the event log.
#
# Holding one copy costs steady-state memory but removes the churn and the
# repeated arena growth, which is the thing actually exhausting commit.
#
# BATCH_SIZE is also lowered from 16: it is the main knob on peak allocation
# during transcription, and this machine has 16 GB shared with everything else.
BATCH_SIZE = 8

_asr_model = None
_align_models = {}
_diarize_model = None


def get_asr_model(device, compute_type):
    global _asr_model
    if _asr_model is None:
        print("loading whisper model (once per process)...")
        # specifying english here will automatically translate other languages
        # to english! but often it gets the language wrong when auto-detecting
        #
        # the few videos done with large-v3 seemed to be the worst
        # transcriptions seen, though that could be coincidence
        _asr_model = whisperx.load_model("large-v2", device,
                                         compute_type=compute_type,
                                         download_root="./", language="en")
    return _asr_model


def get_align_model(language_code, device):
    """Alignment model, cached per language (in practice only 'en')."""
    if language_code not in _align_models:
        print("loading alignment model for " + str(language_code) + " (once)...")
        _align_models[language_code] = whisperx.load_align_model(
            language_code=language_code, device=device)
    return _align_models[language_code]


def get_diarize_model(device):
    global _diarize_model
    if _diarize_model is None:
        print("loading diarization pipeline (once per process)...")
        token = utils.read_credential('hf_token.txt')
        # model_name PINNED ON PURPOSE. This is the fork's current default, so
        # nothing changes today -- but current whisperx main defaults to
        # pyannote/speaker-diarization-community-1, a different clustering and
        # embedding checkpoint. Inheriting that default on upgrade would put
        # every NEW meeting in a different vector space from the 1,910
        # existing embeddings.pkl files, and cross-video speaker matching
        # would silently stop working. See plan 12.1.
        _diarize_model = whisperx.DiarizationPipeline(
                                        model_name="pyannote/speaker-diarization-3.1",
                                        use_auth_token=token,
                                                      device=device)
    return _diarize_model


'''
uses whisperx to transcribe a video specified by YouTube ID (yt_id)
'''
def transcribe(yt_id, min_speakers=None, max_speakers=None, redo=False, download_only=False, transcribe_only=False, retranscribing=False):

    t0 = datetime.datetime.utcnow()
    print("\n" + datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S") + ": Transcribing " + yt_id)

    video_data = utils.get_video_data()
    base = video_data[yt_id]["upload_date"] + "_" + yt_id
    subdir = base

    if "skip" in video_data[yt_id].keys():
        if video_data[yt_id]["skip"]:
            print("Skip flag set for " + yt_id + "; skipping")
            return False

    # make the subdirectory if it doesn't already exist
    path = Path(subdir)
    path.mkdir(parents=True, exist_ok=True)

    srtfile = os.path.join(subdir,base) +'.srt'
    # retranscribing: an entry from retranscribe_ids.txt, already checked by
    # retranscribe.eligible(). Like redo, but the old files are backed up and
    # speaker names are carried across by time, because diarization renumbers.
    if os.path.exists(srtfile) and not (redo or retranscribing):
        print("Already done with " + yt_id + " (" + srtfile + "). Set redo=True to redo transcription")
        return False

    # Never silently destroy hand corrections. 81 transcripts contain manual
    # edits -- corrected words, reassigned speakers, roll-call votes split into
    # individual turns. They are ground truth for the eval set and the
    # roll-call extractor, and 67 of them have no model.pkl, so redoing them
    # means RE-TRANSCRIBING from audio and the corrections are simply gone.
    # See find_manual_edits.py / manual_corrections.json.
    if (redo or retranscribing) and os.path.exists(srtfile) and is_manually_corrected(yt_id):
        print("REFUSING to redo " + yt_id + ": it contains manual corrections "
              "(manual_corrections.json). Back up " + srtfile + " and remove "
              "the id from that file if you really mean to overwrite it.")
        return False

    if transcribe_only:
        #print("starting: " + str((datetime.datetime.utcnow()-t0).total_seconds()))
        #print("read json video metadata: " + str((datetime.datetime.utcnow()-t0).total_seconds()))
        if not mp3_is_good(yt_id, video_data):
            #print("checking mp3: " + str((datetime.datetime.utcnow()-t0).total_seconds()))
            print("mp3 file not ready and download not requested; skipping " + yt_id)
            return False
        else: 
            print("Duration of " + yt_id + " is " + str(video_data[yt_id]["duration"]/60) + " minutes")         
            mp3file = utils.get_mp3filename(yt_id,video_data=video_data) 
    elif source_of(yt_id) != "youtube":
        # DO NOT ENTER THE YOUTUBE PATH AT ALL for an id no YouTube downloader
        # can serve. This used to call download_audio(), which returned None on
        # a prefix check, and the caller reported "Cannot download <id>" --
        # indistinguishable in the log from a real download failure, once per
        # id per pass. 675 MCM ids produced that line every cycle, which is how
        # a genuinely broken yt-dlp stayed invisible for 200 days: real
        # breakage looked exactly like routine noise.
        #
        # These ids are fetched by download_mcm.py (archive.org) or the RSS
        # path. If the mp3 is not here yet, that is a WAIT, not a failure.
        if not mp3_is_good(yt_id, video_data):
            print("waiting on %s audio for %s (fetched separately, not by yt-dlp)"
                  % (source_of(yt_id), yt_id))
            return False
        mp3file = utils.get_mp3filename(yt_id, video_data=video_data)
        duration = video_data[yt_id]["duration"]
        print("Duration of " + yt_id + " is " + str(duration/60) + " minutes")

    else:
        result = download_audio(yt_id)
        if result is None:
            print("YouTube download FAILED for " + yt_id + "; skipping "
                  "(check yt-dlp is current -- a stale client 403s)")
            return False

        mp3file, duration = result
        print("Duration of " + yt_id + " is " + str(duration/60) + " minutes")

    print(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S") + ": Download of " + yt_id + " complete in " + str((datetime.datetime.utcnow()-t0).total_seconds()) + " seconds")
    if download_only: return False

    if retranscribing: retranscribe.begin(base)

    # whisperX options
    if torch.cuda.is_available():
        device = "cuda"
        compute_type = "float16" # change to "int8" if low on GPU mem (may reduce accuracy)
    else:
        device = "cpu"
        compute_type = "int8"

    # CHECKPOINT. Transcription + alignment is the overwhelming majority of the
    # work -- roughly 3.3 hours of wall time per hour of audio, so a 5 hour
    # meeting is most of a day. Diarization runs after it, and until this
    # existed a crash, a reboot, a battery blip or an operator restarting the
    # service during diarization threw ALL of it away and started from zero.
    #
    # That happened for real: MCM00000556 lost 3.9 hours of completed
    # transcription and alignment to a restart, even though _basic.srt and
    # _aligned.srt were sitting on disk -- those are text renderings and do
    # not carry the word-level structure assign_word_speakers needs, so they
    # could not be resumed from.
    #
    # The checkpoint is deleted once model.pkl is written, so it costs nothing
    # steady-state; it only exists during the window where a restart is
    # expensive.
    ckpt = os.path.join(subdir, "aligned.checkpoint.pkl")
    aligned_result = None
    if os.path.exists(ckpt):
        try:
            with open(ckpt, "rb") as fp:
                aligned_result = pickle.load(fp)
            print("resuming " + yt_id + " from alignment checkpoint "
                  "(skipping transcription + alignment)")
        except Exception:
            print("alignment checkpoint unreadable; redoing from scratch")
            print(traceback.format_exc())
            aligned_result = None

    audio = whisperx.load_audio(mp3file)

    if aligned_result is None:
        # basic transcription
        model = get_asr_model(device, compute_type)
        result = model.transcribe(audio, batch_size=BATCH_SIZE)
        generate_output(result, base + '_basic.mp3')
        print(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S") + ": Transcription of " + yt_id + " complete in " + str((datetime.datetime.utcnow()-t0).total_seconds()) + " seconds")

        # align whisper output (generate accurate word-level timestamps)
        model_a, metadata = get_align_model(result["language"], device)
        aligned_result = whisperx.align(result["segments"], model_a, metadata, audio, device, return_char_alignments=False)
        generate_output(aligned_result, base + '_aligned.mp3')
        print(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S") + ": Alignment of " + yt_id + " complete in " + str((datetime.datetime.utcnow()-t0).total_seconds()) + " seconds")

        # write the checkpoint atomically so a crash mid-write cannot leave a
        # truncated pickle that looks resumable
        try:
            tmp = ckpt + ".tmp"
            with open(tmp, "wb") as fp:
                pickle.dump(aligned_result, fp)
            os.replace(tmp, ckpt)
        except Exception:
            print("could not write alignment checkpoint (continuing anyway)")
            print(traceback.format_exc())

    # delete model if low on GPU resources
    # import gc; gc.collect(); torch.cuda.empty_cache(); del model_a

    # Assign speaker labels ("diarization")
    diarize_model = get_diarize_model(device)

    # returning embeddings require custom modifications to whisperx (see PR997). 
    # use commented line for stock whisperx (and lose the ability to match speakers across videos)
    diarize_segments, embeddings = diarize_model(audio, min_speakers=min_speakers, max_speakers=max_speakers, return_embeddings=True)
    #diarize_segments = diarize_model(audio, min_speakers=min_speakers, max_speakers=max_speakers) 
    print(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S") + ": Diarization of " + yt_id + " complete in " + str((datetime.datetime.utcnow()-t0).total_seconds()) + " seconds")

    # assign generic speaker IDs (e.g., SPEAKER_01) to segments
    diarize_result = whisperx.assign_word_speakers(diarize_segments, aligned_result)

    # save result for later (word level timestamps, speaker re-identification)
    with open(os.path.join(subdir,"embeddings.pkl"),'wb') as fp: pickle.dump(embeddings, fp)

    # ON A RE-RUN, names and .srt go first and model.pkl LAST: having a
    # model.pkl is what takes a meeting out of the retranscribe queue, so
    # writing it earlier would let a crash strand the old transcript's speaker
    # numbers against the new clusters with nothing left to retry.
    if retranscribing:
        retranscribe.install_names(base, diarize_result)
        generate_output(diarize_result, base + '.mp3')

    with open(os.path.join(subdir,"model.pkl"),'wb') as fp: pickle.dump(diarize_result, fp)

    # the expensive work is now durably captured in model.pkl, so the resume
    # checkpoint has done its job and would only waste disk from here
    if os.path.exists(ckpt):
        try:
            os.remove(ckpt)
        except OSError:
            pass

    # convert to SRT file
    generate_output(diarize_result, base + '.mp3')

    print(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S") + ": Output of " + yt_id + " complete in " + str((datetime.datetime.utcnow()-t0).total_seconds()) + " seconds")
    return True

'''
update the repo with new results
'''
def request_git_push():
    global _git_pending

    # If we can run now, run now.
    if _git_lock.acquire(blocking=False):
        try:
            push_to_git()
        finally:
            _git_lock.release()

        # After finishing, check if anything came in while we ran.
        while True:
            with _git_pending_lock:
                if not _git_pending:
                    break
                _git_pending = False
            _git_lock.acquire()
            try:
                push_to_git()
            finally:
                _git_lock.release()
        return

    # Otherwise, mark a single pending push and return immediately.
    with _git_pending_lock:
        _git_pending = True


# Paths holding AUTOMATICALLY GENERATED content. Only these are auto-committed.
#
# Anything not listed here -- source code, .bat files, .gitignore, CLAUDE.md,
# hand-maintained pages like about.html and header.html -- is left alone for a
# human to commit deliberately.
#
# These are directory/file PATHSPECS, not a list of "what we just made":
# `git add <path>` stages every change under that path no matter when it
# happened, so work left behind by a previous failed push, or edited by hand
# afterwards, still gets picked up on the next run.
# ---------------------------------------------------------------------------
# STALE-SOURCE DETECTION
#
# A long-running pipeline pins its imports. Every module below is loaded once
# at startup, so editing one is BOTH inert and actively harmful until this
# process restarts: the new code never runs, and the old code keeps
# regenerating the site over it.
#
# That is not hypothetical. On 2026-09-19 a process started the previous
# evening rewrote index.html with a generator that predated six commits --
# dropping the year anchors and reverting agenda links from 227 to 63 -- and
# was about to push it. It was caught by hand with minutes to spare.
#
# WHY NOT importlib.reload: this pipeline publishes from a BACKGROUND THREAD
# (finish_async). Reloading a module while another thread is executing its
# functions leaves that thread holding old function objects against new module
# globals. Reload also does not rebind `from x import y` names, resets module
# state we rely on (the diarization model cache, the reference-embedding
# cache), and would happily load a half-written file mid-save. Restarting the
# process is the only clean way to pick up new code, and the .bat wrapper
# already loops -- so the right move is to notice, finish the work in hand,
# and exit.
# A MODULE THE WATCHED SET IMPORTS IS NOT AUTOMATICALLY WATCHED, and the two
# additions below were found missing on 2026-09-29 by listing the imports of
# everything here:
#
#   speaker_provenance.py defines is_protected() and PROTECTED_SOURCES, the
#   guard track_speakers.propagate() consults before overwriting a label. Widen
#   what counts as protected and a running loop goes on enforcing the OLD rules
#   indefinitely -- it would keep overwriting the very labels the change was
#   made to shield, which is exactly the failure this restart guard exists to
#   prevent, one import away from being covered.
#
#   site_url.py builds every absolute URL on the site. It is the module whose
#   backslash bug put ~27,000 pages out of Google's index, and that failure is
#   invisible from inside the process, so a fix that does not reach a running
#   loop keeps emitting bad canonicals for as long as the loop lives.
#
# download_castus.py, download_mcm.py, make_word_times.py and backup_sync.py
# are also imported and deliberately NOT here: they change far more often and a
# stale copy costs a re-fetch, not a silently wrong published page. Every entry
# added makes restarts more frequent, and a restart mid-transcription throws
# away the current meeting's work.
WATCHED_SOURCES = ["srt2html.py", "utils.py", "track_speakers.py",
                   "create_subtitles.py", "fix_common_errors.py",
                   "srt_lines.py", "make_committee_pages.py",
                   "speaker_provenance.py", "site_url.py",
                   "retranscribe.py",
                   "identify_from_text.py",
                   # scrape.py feeds the agenda/minutes links on published
                   # pages. A stale copy whose download path broke (streamUrl
                   # went null, 2026-10) kept every new agenda off the site for
                   # six weeks while the fixed file sat on disk.
                   "scrape.py"]


def _source_mtimes():
    out = {}
    for name in WATCHED_SOURCES:
        try:
            out[name] = os.path.getmtime(name)
        except OSError:
            pass
    return out


_SOURCE_MTIMES_AT_START = _source_mtimes()


def sources_changed():
    """Modules edited since this process imported them."""
    now = _source_mtimes()
    return sorted(name for name, mtime in now.items()
                  if name in _SOURCE_MTIMES_AT_START
                  and mtime > _SOURCE_MTIMES_AT_START[name] + 1.0)


# Paths regenerated WHOLESALE from the entire corpus. Publishing these from a
# stale process overwrites whatever the newer code produced, so they are held
# back until a restart. The rest of GENERATED_PATHS is additive -- a new
# transcript directory is new content, not a rewrite of someone else's work --
# and is safe to publish either way.
GLOBAL_REGENERATED = {"index.html", "sitemap.xml", "search_index.json",
                      "resolutions.html", "heatmap.html", "committees",
                      "committees.html", "electeds", "election"}


GENERATED_PATHS = [
    "20*",              # transcript directories, <date>_<yt_id>/
    "t",                # restructured transcripts (Phase 3), if present
    "resolutions",
    "agendas",
    "minutes",
    "other_files",
    "committees",
    "election",
    "electeds",
    "index.html",
    "resolutions.html",
    "heatmap.html",
    "sitemap.xml",
    # Written beside index.html by make_index; the front page's search box is
    # dead without it, and a meeting published but missing from it is listed
    # and unfindable.
    "search_index.json",
    "video_data.json",
    "medford_index.json",
    "castus_index.json",
]


def push_to_git():
    """Commit and push generated content only.

    This used to end in `git commit -a`, which stages EVERY modified tracked
    file -- so a background push would sweep up whatever source edits happened
    to be in the working tree and commit them, mid-edit, as "add video". It did
    exactly that during the 2026-09-15 refactor, committing a half-finished
    srt2html.py without the new module it imported. See plan.txt.

    The git mechanics now live in utils.git_publish, shared with the summary
    publisher. This function keeps only the part that is genuinely the
    transcriber's: deciding WHICH paths are safe to stage when its own modules
    have been edited since startup.
    """
    stale = sources_changed()
    if stale:
        print("SOURCE CHANGED SINCE STARTUP (%s) -- holding back the "
              "site-wide files. This process would regenerate them with the "
              "code it loaded at startup and overwrite the newer version. "
              "New transcripts still publish; the rest waits for a restart."
              % ", ".join(stale))

    paths = [p for p in GENERATED_PATHS
             if not (stale and p in GLOBAL_REGENERATED)]
    utils.git_publish(paths, "add video")


# this mostly waits on google translate; do it in the background
def finish_async(yt_id):
    # do_extras rebuilds the index, committee pages, resolution tracker and
    # sitemap from the WHOLE corpus. Doing that from stale code is what
    # overwrites newer output, so when the sources have moved we publish this
    # transcript alone and leave the site-wide files to the restarted process.
    stale = sources_changed()
    if stale:
        print("SOURCE CHANGED (%s) -- publishing %s only, skipping the "
              "site-wide rebuild until restart." % (", ".join(stale), yt_id))
    # finally: whatever do_one managed to write must still be pushed -- an
    # exception anywhere in it used to skip the push entirely (2026-12-04).
    try:
        srt2html.do_one(yt_id=yt_id, do_extras=not stale)
    finally:
        request_git_push()

def identify_speakers(yt_id):
    """Everything that puts names on a freshly written transcript, in order."""
    track_speakers.match_embeddings(yt_id)
    track_speakers.match_to_reference2(yt_id=yt_id)
    track_speakers.propagate()

    # NAME WHAT IS LEFT FROM THE WORDS SPOKEN IN THE MEETING. Runs AFTER the
    # embedding machinery deliberately: match_embeddings, match_to_reference2
    # and propagate get first claim on every cluster, and this only fills what
    # they left blank -- it cannot overwrite a human, a reference voice, an
    # embedding match or a propagation. Before do_one so the names reach the
    # page in the same pass.
    #
    # EVERY ROUTE COMES THROUGH HERE. This used to live in rebuild_from_model
    # alone, so no newly transcribed meeting was ever named from its own words.
    #
    # NEVER FATAL. A failure here must not cost a finished transcription, the
    # same rule as the startup site-wide rebuild.
    try:
        _dir = speaker_provenance.find_meeting_dir(yt_id)
        if _dir:
            _got = identify_from_text.apply_to_meeting(
                _dir, utils.get_video_data().get(yt_id) or {}, apply=True)
            if _got:
                print('identify_from_text: named %d speaker(s) in %s: %s'
                      % (len(_got), yt_id,
                         ', '.join(sorted(v[0] for v in _got.values()))),
                      flush=True)
                # a name written at a cluster's home still has to come back here
                track_speakers.propagate()
    except Exception as _e:
        print('identify_from_text FAILED for %s (%s: %s) -- continuing'
              % (yt_id, type(_e).__name__, str(_e)[:120]), flush=True)


def rebuild_from_model(yt_id):
    
    video_data = utils.get_video_data()

    subdir = video_data[yt_id]["upload_date"] + "_" + yt_id 
    base = video_data[yt_id]["upload_date"] + "_" + yt_id 
    pklfile = subdir + "/model.pkl"
    if not os.path.exists(pklfile):
        print("No model file")
        return

    with open(pklfile, 'rb') as file:
        diarize_result = pickle.load(file)

    mp3file = audio_path + '/' + base + '.mp3'
    generate_output(diarize_result,mp3file)

    identify_speakers(yt_id)

    srt2html.do_one(yt_id=yt_id)
    request_git_push()

# allow us to pre-empt with ids in a file
def transcribe_with_preempt(download_only=False, id_file="ids_to_transcribe.txt", redo=False, transcribe_only=False):

    if os.path.exists(id_file):
        with open(id_file) as f:
            yt_ids = f.read().splitlines()

        for priority_yt_id in yt_ids:
            # only do it if the mp3 file already exists
            # assumes we have a parallel download script running
            mp3files = glob.glob("*/*" + priority_yt_id + '.mp3')
            if (download_only != (len(mp3files) == 1)): # xor
                try:
                    utils.update_video_data_one(priority_yt_id)
                    if transcribe(priority_yt_id, download_only=download_only, redo=redo, transcribe_only=transcribe_only):
                        identify_speakers(priority_yt_id)

                        thread = threading.Thread(target=finish_async, args=(priority_yt_id,))
                        thread.start()

                        #srt2html.do_one(yt_id=priority_yt_id)
                        #push_to_git()
                except Exception as error:
                    print("Failed on " + priority_yt_id)
                    print(error)
                    print(traceback.format_exc())

    # check for new videos
    utils.update_all()

    # do the highest priority video not already done
    video_data = utils.get_video_data()
    for yt_id in video_data.keys():
        # wrap in try so don't halt progress
        try: 
            if transcribe(yt_id, download_only=download_only, redo=redo, transcribe_only=transcribe_only):
                identify_speakers(yt_id)

                thread = threading.Thread(target=finish_async, args=(yt_id,))
                thread.start()

                #srt2html.do_one(yt_id)
                #push_to_git()
                # after every successful transcription, 
                # we'll restart this loop to check for higher priority videos 
                return True
        except KeyboardInterrupt:
            print('Interrupted')
            sys.exit()
        except Exception as error:
            print("Failed on " + yt_id)
            print(error)
            print(traceback.format_exc())

    # THE BACK OF THE LINE. Reached only when nothing above could be
    # transcribed. One per pass, then return, so a new meeting always goes first.
    if not download_only:
        queue = retranscribe.queued_ids()
        refs = retranscribe.referenced_ids() if queue else {}
        for yt_id in queue:
            try:
                why_not = retranscribe.eligible(yt_id, video_data,
                                                is_manually_corrected, refs)
                if why_not is not None:
                    continue
                if transcribe(yt_id, transcribe_only=transcribe_only, retranscribing=True):
                    identify_speakers(yt_id)
                    thread = threading.Thread(target=finish_async, args=(yt_id,))
                    thread.start()
                    return True
            except KeyboardInterrupt:
                print('Interrupted')
                sys.exit()
            except Exception as error:
                print("Failed on " + yt_id)
                print(error)
                print(traceback.format_exc())

    return False

'''
 transcribe a youtube video, list of videos, channel, or list of channels.
'''
if __name__ == "__main__":

    # example usage:
    # python create_subtitles.py -c channels_to_transcribe.txt -i ids_to_transcribe.txt

    parser = argparse.ArgumentParser(description='Transcribe YouTube videos')
    parser.add_argument('-d','--download-only', dest='download_only', action='store_true', default=False, help="just download audio; don't transcribe")
    parser.add_argument('-t','--transcribe-only', dest='transcribe_only', action='store_true', default=False, help="just transcribe audio; don't download")
    parser.add_argument('-r','--redo', dest='redo', action='store_true', default=False, help="redo transcription")
    parser.add_argument('-u','--update', dest='update', action='store_true', default=False, help="update only")
    parser.add_argument('-c','--channel-file', dest='channel_file', default="channels_to_transcribe.txt", help='filename containing a list of channels, transcribe all videos. This file will be checked for updates after each file to prioritize videos.')
    parser.add_argument('-i','--youtube-id-file', dest='id_file', default="ids_to_transcribe.txt", help='filename containing a list of YouTube IDs to transcribe')
 
    opt = parser.parse_args()

    if opt.update:
        utils.update_all()
        sys.exit()

    # REBUILD THE SITE-WIDE FILES ONCE, BEFORE TOUCHING THE QUEUE.
    #
    # When a watched source changes, a running process publishes the meeting it
    # just finished and then REFUSES to regenerate index.html / committees/ /
    # sitemap, because it would overwrite newer code's output with output from the
    # code it loaded at startup (see sources_changed(), finish_async and
    # push_to_git). That guard is right. What was missing is anyone to do the
    # deferred work: the restarted process only rebuilt those files when it next
    # happened to finish a pass with do_extras=True.
    #
    # Measured cost of that gap on 2026-09-29: the 9/28 School Committee meeting
    # was transcribed and its own page published, then sat absent from index.html
    # and its committee page -- reachable only by direct URL. For an archive whose
    # transcript is the only public record of a meeting, unreachable is close to
    # unpublished.
    #
    # A FRESHLY STARTED PROCESS HAS CURRENT CODE BY DEFINITION, so rebuilding here
    # cannot overwrite anything newer, and it closes the window deterministically
    # rather than depending on when a pass finishes. Costs a couple of minutes
    # against the ~7 this loop already spends loading models. Never fatal: a
    # failure here must not stop transcription, which is the actual job.
    if not opt.update:
        try:
            t_rebuild = datetime.datetime.now()
            print("startup: rebuilding the site-wide files "
                  "(deferred by any source change while the last process ran)",
                  flush=True)
            make_committee_pages.make()
            srt2html.make_index()
            print("startup: site-wide rebuild done in %.0fs"
                  % (datetime.datetime.now() - t_rebuild).total_seconds(), flush=True)
            # AND PUBLISH IT. Rebuilding without pushing only moved the gap:
            # on 2026-12-01 the 11/30 joint meeting's page went live at 15:14,
            # index.html was rebuilt with it at 15:16, and the live front page
            # still lacked it hours later -- the file waited on disk for the
            # NEXT finished meeting (a 3-4 hour transcription away), and
            # publish_summaries does not stage index.html. This process just
            # started, so sources_changed() is empty and nothing is held back.
            push_to_git()
        except Exception as _e:
            print("startup: site-wide rebuild FAILED (%s: %s) -- continuing; the "
                  "queue matters more than the index" % (type(_e).__name__, str(_e)[:120]),
                  flush=True)

    # read info
    jsonfile = 'video_data.json'
    if not os.path.exists(jsonfile):
        print("video_data.json not found; updating")
        utils.update_all()

    if os.path.exists(jsonfile):

        # Exponential backoff on repeated failure.
        #
        # This loop used to be `except: more_to_do = True`, which set
        # time_to_sleep = 0. Any PERSISTENT failure (external drive unplugged,
        # network down, expired cookies) therefore span at full speed --
        # pegging a core and hammering YouTube until we got rate-limited,
        # which made downloads slower still. It looked like a hang rather than
        # a crash. See plan.txt A5.
        BACKOFF_START = 60.0      # 1 minute
        BACKOFF_CAP = 1800.0      # 30 minutes
        consecutive_failures = 0

        while True:
            t0 = datetime.datetime.now()
            failed = False
            try:
                more_to_do = transcribe_with_preempt(download_only=opt.download_only, id_file=opt.id_file, redo=opt.redo, transcribe_only=opt.transcribe_only)
            except (KeyboardInterrupt, SystemExit):
                # a bare `except:` swallowed these; Ctrl-C could not stop the loop
                print("\nInterrupted; exiting.")
                raise
            except Exception:
                failed = True
                more_to_do = True
                consecutive_failures += 1
                print(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S") +
                      ": pass failed (" + str(consecutive_failures) + " in a row)")
                print(traceback.format_exc())

            if not failed:
                consecutive_failures = 0

            # SELF-HEAL AT THE SEAM BETWEEN VIDEOS, not only when the queue
            # empties. The identical check below has been in the idle branch
            # for as long as the guard has existed and has fired EXACTLY ZERO
            # times in every log, because that branch needs "Done with all
            # videos" and the backlog is 2,200 meetings deep. So a process
            # whose modules had been edited kept running for days: publishing
            # each transcript but declining the site-wide rebuild "until
            # restart", which left index.html a day stale with a transcribed
            # Ward 1 meeting sitting unlinked, and three directories with no
            # redirect stub.
            #
            # WHY EXIT RATHER THAN importlib.reload. create_subtitles owns
            # _git_lock and _git_pending_lock; reloading it would build NEW
            # Lock objects while a publish thread still holds the old one, so
            # two threads could push at once -- the exact thing those locks
            # prevent, failing silently. Add the from-imports reload cannot
            # rebind, the whisperx models cached in _align_models, and the
            # fact that __main__ cannot meaningfully reload itself, and a
            # reloaded process is a half-new one that merely looks right.
            # A restart costs ~7 minutes of model loading and is exact.
            if not failed:
                _stale = sources_changed()
                if _stale:
                    # Publish threads own the git push, and request_git_push
                    # drains the pending flag before returning, so once they
                    # are done nothing is queued.
                    others = [t for t in threading.enumerate()
                              if t is not threading.current_thread() and not t.daemon]
                    if others:
                        print("waiting for %d publish thread(s) before restart" % len(others))
                        for t in others:
                            t.join()
                    print("SOURCE CHANGED (%s) -- exiting so the wrapper restarts "
                          "on the new code." % ", ".join(_stale))
                    sys.exit(0)

            if failed:
                # back off: 60s, 120s, 240s ... capped at 30 min
                time_to_sleep = min(BACKOFF_START * (2 ** (consecutive_failures - 1)),
                                    BACKOFF_CAP)
                print("Backing off for " + str(int(time_to_sleep)) + "s before retrying")
            elif more_to_do:
                # healthy and there is work left: straight on to the next one
                time_to_sleep = 0
            else:
                try:
                    download_rss_feed()
                    # REGISTER new archive.org items BEFORE fetching audio.
                    #
                    # download_mcm has two halves. add_metadata() finds
                    # identifiers the index has never seen, assigns the next
                    # MCM id and writes the video_data entry. main() then
                    # downloads audio -- but only for ids ALREADY in
                    # video_data, because a new id cannot be there yet:
                    #
                    #     enum_id = enum_string(get_enum_number(identifier, index))
                    #     if enum_id not in video_data.keys():
                    #         print(enum_id + ' not found in video_data.json; skipping')
                    #
                    # Only main() was wired up; add_metadata() sat commented
                    # out at download_mcm.py:463. So every genuinely new MCM
                    # item was assigned an id, reported as 'not found', and
                    # dropped -- and the index was never saved, so the next
                    # run repeated it. No MCM video had been added since
                    # 2025-10-14 while archive.org held three newer ones.
                    download_mcm.add_metadata()
                    download_mcm.main()

                    # CASTUS is MCM's PRIMARY site; archive.org gets periodic
                    # bulk dumps from it. Nothing here knew Castus existed, so
                    # 22 boards and commissions -- Zoning Board of Appeals,
                    # Conservation, Historical, Board of Health, Community
                    # Preservation, Traffic -- looked like they had stopped
                    # being recorded in late 2025. They had moved.
                    #
                    # Register before downloading, for the same reason as MCM.
                    download_castus.add_metadata()
                    # Unbounded in the DOWNLOADER (-d), whose whole job this
                    # is; a few per pass in the transcriber, so fetching never
                    # competes with the GPU-bound work for wall-clock.
                    download_castus.main(limit=0 if opt.download_only else 4)

                    # RELOCATE TRANSCRIBED AUDIO. Once a transcript exists the
                    # mp3 does not need to be on the system drive, and
                    # get_mp3filename already prefers the external copy. This
                    # was written as move_audio() and never called, so 225 GB
                    # accumulated and C: reached 2% free.
                    #
                    # Here, in the idle branch, is the right moment: nothing
                    # is being transcribed, and the 15-minute guard inside
                    # keeps it off anything the downloader is still writing.
                    move_audio()

                    # REPORT BACKUP DRIFT. The private transcript_backup repo
                    # holds the only copies of what cannot be regenerated:
                    # model.pkl and embeddings.pkl, and speaker_ids.json,
                    # which is pure human judgement -- nothing rebuilds a
                    # voice-cluster-to-real-name map from anything.
                    #
                    # It was filled by hand on 2026-09-17/18 and then nothing
                    # kept it current. Five days later it was missing 2,847
                    # files, 443 of them irrecoverable. A backup nobody
                    # measures is a belief, not a backup -- so measure it
                    # here, where the pipeline is already idle, and say so.
                    # Reporting only: syncing pushes to a private remote and
                    # is a decision for a person, not a background loop.
                    try:
                        n = backup_sync.drift()
                        if n > 0:
                            print('BACKUP IS %d FILES BEHIND -- run: '
                                  'python backup_sync.py --apply --commit' % n)
                    except Exception as e:
                        print('backup drift check failed: ' + str(e))
                except (KeyboardInterrupt, SystemExit):
                    raise
                except Exception:
                    print("feed/archive refresh failed:")
                    print(traceback.format_exc())
                tf = datetime.datetime.now()
                time_to_sleep = 3600.0 - (tf-t0).total_seconds()

            if time_to_sleep > 0.0:
                later = (datetime.datetime.now() + datetime.timedelta(seconds=time_to_sleep)).strftime("%Y-%m-%d %H:%M:%S")
                if not failed:
                    print("Done with all videos; checking again at " + later)
                # SELF-HEAL ON A CODE CHANGE. Restarting is the only clean way to
                # pick up edited modules (see WATCHED_SOURCES), and transcribe.bat
                # already loops -- so exit here, at the one moment nothing is in
                # flight: the queue is empty, finish_async has drained, and the last
                # push is done. The wrapper brings the process straight back on the
                # new code, and the site-wide files it declined to publish while
                # stale are rebuilt correctly by the fresh one.
                _stale = sources_changed()
                if _stale:
                    print("SOURCE CHANGED (%s) -- exiting so the wrapper restarts on the new code." % ", ".join(_stale))
                    sys.exit(0)
                
                time.sleep(time_to_sleep)

    else: 
        print("No video data file found after updating. Add channels to channels_to_transcribe.txt or ids to ids_to_transcribe.txt")
        sys.exit()

    # command to trim an audio file (0 to 300 seconds)
    # ffmpeg -i original.mp3 -ss 0 -to 300 trimmed.mp3