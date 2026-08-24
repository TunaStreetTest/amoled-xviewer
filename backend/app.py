"""AMOLED X viewer — backend leg.

Serves the LAN contract the device app consumes. The panel never talks to
api.x.com; everything OAuth, TLS, and rate-limit shaped happens here.

    GET  /xviewer/feed              newest N posts as device-sized JSON
    GET  /xviewer/img/<id>.jpg      post media, pre-scaled to CARD_W x CARD_H
    POST /xviewer/action            {id, action: like|unlike} -> new state

Also serves the pixel-true simulator at / so the UI can be driven without
hardware (same origin, so no CORS in the way).

Credentials come from the environment only -- never a file in this repo.
scripts/run.sh sources them from the live cso-operator-app pod.
"""

import io
import os
import time
import threading

import requests
import tweepy
from flask import Flask, jsonify, request, send_file, send_from_directory
from PIL import Image

# Panel geometry -- Waveshare ESP32-S3-Touch-AMOLED-1.8 V2, CO5300.
PANEL_W, PANEL_H = 368, 448
# Card image slot: full panel width, leaving room for text + metrics + heart.
CARD_W, CARD_H = 368, 220

# 25, not 10: ten cards is a couple of swipes and you are at the end of the
# feed. X's timeline read allows 5-100 per call and this backend makes exactly
# one call per FEED_TTL either way, so a deeper feed costs no extra API budget
# -- only a slightly larger JSON for the panel to parse.
FEED_COUNT = int(os.environ.get("XVIEWER_FEED_COUNT", "25"))
# X read limits are tight; never hit the API twice for the same view.
FEED_TTL = int(os.environ.get("XVIEWER_FEED_TTL", "120"))

SIM_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "simulator")

app = Flask(__name__, static_folder=None)

_lock = threading.Lock()
_cache = {"ts": 0.0, "posts": [], "error": None}
_img_cache = {}          # tweet id -> pre-scaled JPEG bytes
_liked = set()           # tweet ids known liked by us
_me = {"id": None, "username": None, "name": None, "avatar": None}
_profile_card = None     # composed 368x220 profile tile, JPEG bytes


def client():
    missing = [k for k in ("X_API_KEY", "X_API_SECRET",
                           "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET")
               if not os.environ.get(k)]
    if missing:
        raise RuntimeError("missing credentials in environment: " + ", ".join(missing))
    return tweepy.Client(
        consumer_key=os.environ["X_API_KEY"],
        consumer_secret=os.environ["X_API_SECRET"],
        access_token=os.environ["X_ACCESS_TOKEN"],
        access_token_secret=os.environ["X_ACCESS_TOKEN_SECRET"],
    )


def whoami(c):
    if _me["id"] is None:
        me = c.get_me(user_auth=True,
                      user_fields=["profile_image_url"]).data
        _me.update(id=me.id, username=me.username, name=me.name,
                   avatar=getattr(me, "profile_image_url", None))
    return _me


def prime_liked(c, uid):
    """Best-effort: learn which posts we've already liked.

    This endpoint is the first thing a tight read tier drops, so a failure
    here degrades the heart to 'unknown -> not liked' rather than breaking
    the feed.
    """
    try:
        r = c.get_liked_tweets(id=uid, max_results=100, user_auth=True)
        for t in (r.data or []):
            _liked.add(str(t.id))
    except Exception as e:
        app.logger.warning("liked_tweets unavailable (%s) -- hearts start empty", type(e).__name__)


def fetch_feed(force=False):
    with _lock:
        fresh = (time.time() - _cache["ts"]) < FEED_TTL
        if _cache["posts"] and fresh and not force:
            return _cache["posts"], True

        c = client()
        me = whoami(c)
        if not _liked:
            prime_liked(c, me["id"])

        r = c.get_users_tweets(
            id=me["id"],
            max_results=max(5, FEED_COUNT),
            tweet_fields=["created_at", "public_metrics", "attachments"],
            expansions=["attachments.media_keys"],
            media_fields=["url", "preview_image_url", "type"],
            user_auth=True,
        )

        media = {}
        inc = getattr(r, "includes", None) or {}
        for m in inc.get("media", []) or []:
            url = getattr(m, "url", None) or getattr(m, "preview_image_url", None)
            if url:
                media[m.media_key] = {"url": url, "type": m.type}

        posts = []
        for t in (r.data or [])[:FEED_COUNT]:
            tid = str(t.id)
            keys = (t.data.get("attachments") or {}).get("media_keys") or []
            hit = next((media[k] for k in keys if k in media), None)
            pm = t.public_metrics or {}
            posts.append({
                "id": tid,
                "text": t.text,
                "ts": t.created_at.isoformat() if t.created_at else None,
                "author": "@" + (me["username"] or ""),
                "metrics": {
                    "likes": pm.get("like_count", 0),
                    "reposts": pm.get("retweet_count", 0),
                    "views": pm.get("impression_count", 0),
                    # public_metrics already carries reply_count -- the panel's
                    # tool bar shows it as the comments count (#198).
                    "replies": pm.get("reply_count", 0),
                },
                # A post with no media still gets a card: the account's own
                # avatar, handed over as an ordinary `img` rather than as a
                # separate profile fetch the device has to special-case. The
                # device's plain image path is the one proven to work on the
                # glass (2026-08-21: it downloaded a post photo happily while
                # never once requesting the profile card), so the avatar rides
                # that path instead of its own.
                "img": (f"/xviewer/img/{tid}.jpg" if hit
                        else ("/xviewer/img/profile.jpg" if _me.get("avatar") else None)),
                "media_type": hit["type"] if hit else None,
                "liked": tid in _liked,
                "_src": hit["url"] if hit else None,
            })

        _cache.update(ts=time.time(), posts=posts, error=None)
        return posts, False


@app.get("/xviewer/feed")
def feed():
    try:
        posts, cached = fetch_feed(force=request.args.get("refresh") == "1")
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 502
    # Strip the internal source URL -- the device gets our own image route only.
    out = [{k: v for k, v in p.items() if not k.startswith("_")} for p in posts]
    return jsonify({
        "account": _me["username"],
        "count": len(out),
        "cached": cached,
        "panel": {"w": PANEL_W, "h": PANEL_H, "card": [CARD_W, CARD_H]},
        # Stand-in card for posts with no media (#198): the account's own
        # avatar, composed host-side to the card slot.
        "profile_img": "/xviewer/img/profile.jpg" if _me.get("avatar") else None,
        "posts": out,
    })


def _card_bytes(im):
    """Cover-fit an image to the card slot and encode it the way the panel's
    decoder wants: baseline JPEG, no progressive scan (tjpgd can't read one)."""
    scale = max(CARD_W / im.width, CARD_H / im.height)
    im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))),
                   Image.LANCZOS)
    left, top = (im.width - CARD_W) // 2, (im.height - CARD_H) // 2
    im = im.crop((left, top, left + CARD_W, top + CARD_H))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82, optimize=True, progressive=False)
    return buf.getvalue()


@app.get("/xviewer/img/profile.jpg")
def profile_img():
    """The account's own avatar, composed into a card.

    Most posts carry no media and the card is the biggest thing on the panel;
    the profile picture is the honest thing to put there rather than a generic
    placeholder. Composed once and held in memory -- it changes about never.
    """
    global _profile_card
    if _profile_card is not None:
        return send_file(io.BytesIO(_profile_card), mimetype="image/jpeg")

    me = whoami(client())
    url = me.get("avatar")
    if not url:
        return jsonify({"error": "no profile image for this account"}), 404
    # X serves a 48px "_normal" crop by default; the original is far larger.
    full = url.replace("_normal.", "_400x400.")

    raw = requests.get(full, timeout=15)
    if raw.status_code != 200:
        raw = requests.get(url, timeout=15)
    raw.raise_for_status()
    avatar = Image.open(io.BytesIO(raw.content)).convert("RGB")

    # A dark card with the avatar centred as a circle, rather than the avatar
    # cropped edge-to-edge -- at 368x220 a square photo stretched across the
    # slot reads as a mistake, a framed portrait reads as deliberate.
    card = Image.new("RGB", (CARD_W, CARD_H), (14, 14, 16))
    d = CARD_H - 36
    face = avatar.resize((d, d), Image.LANCZOS)
    mask = Image.new("L", (d, d), 0)
    from PIL import ImageDraw
    ImageDraw.Draw(mask).ellipse((0, 0, d - 1, d - 1), fill=255)
    ring = Image.new("RGB", (d + 8, d + 8), (249, 103, 2))
    ring_mask = Image.new("L", (d + 8, d + 8), 0)
    ImageDraw.Draw(ring_mask).ellipse((0, 0, d + 7, d + 7), fill=255)
    card.paste(ring, ((CARD_W - d - 8) // 2, 14), ring_mask)
    card.paste(face, ((CARD_W - d) // 2, 18), mask)

    buf = io.BytesIO()
    card.save(buf, "JPEG", quality=88, optimize=True, progressive=False)
    _profile_card = buf.getvalue()
    return send_file(io.BytesIO(_profile_card), mimetype="image/jpeg")


@app.get("/xviewer/img/<tid>.jpg")
def img(tid):
    """Media pre-scaled to the card slot. Resizing never happens on-device."""
    if tid in _img_cache:
        return send_file(io.BytesIO(_img_cache[tid]), mimetype="image/jpeg")

    posts, _ = fetch_feed()
    src = next((p["_src"] for p in posts if p["id"] == tid), None)
    if not src:
        return jsonify({"error": "no media for that post"}), 404

    raw = requests.get(src, timeout=15)
    raw.raise_for_status()
    im = Image.open(io.BytesIO(raw.content)).convert("RGB")

    # Cover-fit the card slot: scale to fill, centre-crop the overflow.
    scale = max(CARD_W / im.width, CARD_H / im.height)
    im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))),
                   Image.LANCZOS)
    left, top = (im.width - CARD_W) // 2, (im.height - CARD_H) // 2
    im = im.crop((left, top, left + CARD_W, top + CARD_H))

    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82, optimize=True, progressive=False)  # baseline for tjpgd
    _img_cache[tid] = buf.getvalue()
    return send_file(io.BytesIO(_img_cache[tid]), mimetype="image/jpeg")


@app.post("/xviewer/action")
def action():
    body = request.get_json(force=True, silent=True) or {}
    tid, act = str(body.get("id", "")), body.get("action")
    if not tid or act not in ("like", "unlike"):
        return jsonify({"error": "want {id, action: like|unlike}"}), 400

    try:
        c = client()
        if act == "like":
            c.like(tweet_id=tid, user_auth=True)
            _liked.add(tid)
        else:
            c.unlike(tweet_id=tid, user_auth=True)
            _liked.discard(tid)
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 502

    liked = tid in _liked
    for p in _cache["posts"]:
        if p["id"] == tid:
            # Reflect the change locally; X's own counter is eventually consistent.
            p["metrics"]["likes"] = max(0, p["metrics"]["likes"] + (1 if liked else -1))
            p["liked"] = liked
            break
    return jsonify({"id": tid, "liked": liked})


@app.get("/healthz")
def healthz():
    have = all(os.environ.get(k) for k in
               ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET"))
    return jsonify({"ok": True, "creds_present": have, "account": _me["username"]})


@app.get("/")
def sim():
    return send_from_directory(SIM_DIR, "index.html")


if __name__ == "__main__":
    port = int(os.environ.get("XVIEWER_PORT", "8091"))
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
