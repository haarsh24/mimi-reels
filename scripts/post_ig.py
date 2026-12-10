#!/usr/bin/env python3
"""Publish queued reels to Instagram (Instagram API with Instagram Login, Reels).

Queue layout:  post-queue/<reel-id>/{reel.mp4, caption.txt, post.json}
post.json:     {"account": "mimi" | "harsh", "approved": true|false, "publish_at": "2026-12-11T19:00:00+05:30" | null}
After posting: post-queue/<reel-id>/posted.json  (media id + permalink), so it is never posted twice.

Usage:
  python3 scripts/post_ig.py --id reel-019            # post this reel now (ignores approved/publish_at)
  python3 scripts/post_ig.py --due                    # post every approved reel whose publish_at has passed
  python3 scripts/post_ig.py --id reel-019 --dry-run  # checks only, no network call to Instagram

Secrets (env): IG_ID_MIMI, IG_TOKEN_MIMI, IG_ID_HARSH, IG_TOKEN_HARSH
"""
import argparse, json, os, subprocess, sys, time, urllib.parse, urllib.request, urllib.error
from datetime import datetime, timezone
from pathlib import Path

HOST = "https://graph.instagram.com"
VER = os.environ.get("IG_API_VERSION", "v21.0")
QUEUE = Path("post-queue")


def call(method, url, data=None, token=None, headers=None, raw=None):
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {token}"
    body = raw
    if data is not None:
        body = urllib.parse.urlencode(data).encode()
        h.setdefault("Content-Type", "application/x-www-form-urlencoded")
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Instagram API error {e.code} on {method} {url.split('?')[0]}: {e.read().decode()[:600]}")


def check_video(path: Path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height:format=duration,size", "-of", "json", str(path)], capture_output=True, text=True)
    info = json.loads(out.stdout or "{}")
    vs = [s for s in info.get("streams", []) if s.get("width")]
    dur = float(info.get("format", {}).get("duration", 0)); size = int(info.get("format", {}).get("size", 0))
    problems = []
    if not vs or vs[0]["codec_name"] != "h264": problems.append("video must be H.264")
    if vs and vs[0]["height"] <= vs[0]["width"]: problems.append("video should be vertical 9:16")
    if dur > 180: problems.append(f"too long for a reel ({dur:.0f}s)")
    if size > 300 * 1024 * 1024: problems.append("file over 300 MB")
    return dur, size, problems


def creds(account):
    a = account.upper()
    ig, tok = os.environ.get(f"IG_ID_{a}"), os.environ.get(f"IG_TOKEN_{a}")
    if not ig or not tok:
        raise SystemExit(f"Missing secrets IG_ID_{a} / IG_TOKEN_{a} (add them in GitHub: Settings > Secrets and variables > Actions)")
    return ig, tok


def post(reel_id: str, dry: bool):
    d = QUEUE / reel_id
    meta = json.loads((d / "post.json").read_text())
    caption = (d / "caption.txt").read_text().strip()
    video = d / "reel.mp4"
    if (d / "posted.json").exists():
        print(f"{reel_id}: already posted, skipping"); return
    dur, size, problems = check_video(video)
    print(f"{reel_id}: account={meta['account']} {dur:.1f}s {size/1e6:.1f} MB, caption {len(caption)} chars")
    if problems: raise SystemExit(f"{reel_id}: {'; '.join(problems)}")
    if len(caption) > 2200: raise SystemExit("caption over 2200 chars")
    if dry:
        print("dry run OK, nothing sent"); return
    ig, tok = creds(meta["account"])
    repo, sha = os.environ.get("GITHUB_REPOSITORY", "haarsh24/mimi-reels"), os.environ.get("GITHUB_SHA", "main")
    url = f"https://raw.githubusercontent.com/{repo}/{sha}/post-queue/{reel_id}/reel.mp4"
    c = call("POST", f"{HOST}/{VER}/{ig}/media", {"media_type": "REELS", "video_url": url, "caption": caption, "share_to_feed": "true"}, tok)
    cid = c["id"]; print("container", cid)
    for i in range(20):  # Instagram fetches + processes the video; poll up to ~10 min
        time.sleep(30)
        st = call("GET", f"{HOST}/{VER}/{cid}?fields=status_code", token=tok).get("status_code")
        print("status", st)
        if st == "FINISHED": break
        if st in ("ERROR", "EXPIRED"): raise SystemExit(f"container {st}: check that the video URL is reachable ({url})")
    else:
        raise SystemExit("timed out waiting for Instagram to process the video")
    m = call("POST", f"{HOST}/{VER}/{ig}/media_publish", {"creation_id": cid}, tok)["id"]
    link = call("GET", f"{HOST}/{VER}/{m}?fields=permalink", token=tok).get("permalink")
    (d / "posted.json").write_text(json.dumps({"media_id": m, "permalink": link, "posted_at": datetime.now(timezone.utc).isoformat()}, indent=1))
    print("POSTED", link)


def due_ids():
    now = datetime.now(timezone.utc)
    for d in sorted(QUEUE.glob("*/post.json")):
        meta = json.loads(d.read_text())
        if (d.parent / "posted.json").exists() or not meta.get("approved") or not meta.get("publish_at"): continue
        if datetime.fromisoformat(meta["publish_at"]) <= now: yield d.parent.name


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--id"); ap.add_argument("--due", action="store_true"); ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    ids = [a.id] if a.id else list(due_ids()) if a.due else []
    if not ids: print("nothing to post"); sys.exit(0)
    for i in ids: post(i, a.dry_run)
