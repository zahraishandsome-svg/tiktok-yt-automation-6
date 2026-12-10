#!/usr/bin/env python3
"""
ONE YouTube Short a day for channel_8 (owner 2026-12-10), next to the one merged long video.

  * Days alternate: even day-number = the NEWEST clip, odd = the most-VIEWED clip
    (both TikTok accounts pooled: tiktok_username + tiktok_username_slot2).
  * A clip is skipped only if it already went up as a SHORT. Clips used in long /
    merged videos may be posted as Shorts (owner: "long videos mein use hui videos
    shorts mein upload kar sakte").
  * Only clips of 15-175 s that are vertical (a 3 min+ clip would become a normal
    public long video, which stays unmonetized).
  * Public upload: Shorts monetize on their own. The channel's privacy_status is
    for LONG videos only.
  * At most one Short per UTC day (the retry run stops if today's Short exists).
Shorts posted from 2026-12-10 on do not block clips for merge_upload.py (see last_use there).

Usage: python short_upload.py --channel channel_8 [--dry-run] [--kind latest|popular]
"""
import argparse
import json
import logging
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from src import db  # noqa: E402
from src.config import load_config  # noqa: E402
from src.tiktok_downloader import get_profile_videos, cleanup_download  # noqa: E402
from src import channel_runner as cr  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("short")

MIN_S, MAX_S = 15, 175
MAX_CANDIDATES = 8


def is_ad(caption):
    """Same rule as merge_upload.py: #PR / タイアップ / #AD posts are adverts, never posted."""
    c = (caption or "").upper()
    return bool(re.search(r"(?:^|[\s#＃])PR(?![A-Z])|タイアップ|#AD(?![A-Z])|#SPONSORED|提供でお送り", c))


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height:format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True).stdout
    j = json.loads(out or "{}")
    s = (j.get("streams") or [{}])[0]
    return float((j.get("format") or {}).get("duration") or 0), s.get("width") or 0, s.get("height") or 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kind", choices=["latest", "popular"])
    a = ap.parse_args()

    cfg = load_config()
    channel = next(c for c in cfg["channels"] if c["id"] == a.channel)
    if not channel.get("daily_short"):
        log.info("[%s] daily_short is off in channels.yaml - nothing to do", a.channel)
        return 0
    cid = channel["id"]
    kind = a.kind or ("latest" if date.today().toordinal() % 2 == 0 else "popular")

    con = db.get_connection()
    today = datetime.utcnow().date().isoformat()
    done_today = con.execute(
        "SELECT youtube_video_id FROM posted_videos WHERE channel_id=? AND format_type='short' "
        "AND status='uploaded' AND substr(posted_at,1,10)=?", (cid, today)).fetchone()
    shorted = {r[0] for r in con.execute(
        "SELECT tiktok_video_id FROM posted_videos WHERE channel_id=? AND format_type='short' "
        "AND status IN ('uploaded','failed_permanent','skipped')", (cid,))}
    con.close()
    if done_today:
        log.info("[%s] today's Short is already up (%s) - nothing to do", cid, done_today[0])
        return 0

    sources = [s for s in (channel["tiktok_username"], channel.get("tiktok_username_slot2")) if s]
    clips = {}
    for u in sources:
        vids = get_profile_videos(u, end=None)
        if vids is None:
            log.warning("[%s] @%s unreachable", cid, u)
            continue
        for v in vids:
            d = v.get("duration") or 0
            if v.get("id") and v["id"] not in shorted and MIN_S <= d <= MAX_S and not is_ad(v.get("title")):
                v["url"] = v.get("url") or f"https://www.tiktok.com/@{u}/video/{v['id']}"
                v["source"] = u
                clips[v["id"]] = v
    if not clips:
        log.info("[%s] no clip left for a Short", cid)
        return 0
    key = (lambda v: v.get("timestamp") or 0) if kind == "latest" else (lambda v: v.get("view_count") or 0)
    cands = sorted(clips.values(), key=key, reverse=True)[:MAX_CANDIDATES]
    log.info("[%s] Short of the day = %s; %d eligible clips", cid, kind, len(clips))

    run_id = db.start_run(cid, 3)
    for v in cands:
        log.info("[%s] try %s from @%s | %ss | %s views | '%s'", cid, v["id"], v["source"], v.get("duration"),
                 v.get("view_count"), (v.get("title") or "")[:60])
        if a.dry_run:
            log.info("[DRY RUN] would upload this as today's Short (public)")
            db.finish_run(run_id, "dry_run")
            return 0
        f = cr._download_with_retry(channel, v, False)
        if not f:
            log.warning("[%s] download failed for %s - next clip", cid, v["id"])
            continue
        dur, w, h = probe(f)
        if not (h > w and MIN_S <= dur <= MAX_S):
            log.info("[%s] %s is %dx%d %.0fs - not a Short, next clip", cid, v["id"], w, h, dur)
            cleanup_download(f)
            continue
        yt = cr._upload_video(dict(channel, privacy_status="public"), v, f, True, 3, False)
        cleanup_download(f)
        if yt:
            db.mark_uploaded(cid, v["id"], yt, format_type="short", tiktok_url=v.get("url"),
                             tiktok_title=v.get("title"), tiktok_timestamp=v.get("timestamp"))
            db.finish_run(run_id, "success", videos_uploaded=1)
            log.info("[%s] SHORT UPLOADED (%s) https://www.youtube.com/shorts/%s", cid, kind, yt)
            return 0
        log.warning("[%s] upload returned no id for %s", cid, v["id"])
        db.finish_run(run_id, "failed", error_message="Short upload failed")
        return 1
    db.finish_run(run_id, "failed", error_message="no candidate downloaded")
    return 1


if __name__ == "__main__":
    sys.exit(main())
