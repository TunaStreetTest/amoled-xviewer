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
import re
import time
import threading

import requests
import tweepy
from flask import Flask, jsonify, request, send_file, send_from_directory
from PIL import Image, ImageDraw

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

# Real X handles only -- letters, digits, underscore, max 15 (#236).
_MENTION_RE = re.compile(r"@([A-Za-z0-9_]{1,15})")

# Clip posts name the platform before the creator -- "@kick @N3onOnYT",
# "@Twitch @theburntpeanut". The card wants the streamer's face, not the
# platform's logo, so platform handles lose to any other mention in the post.
# They still win over nothing: a post that names only a platform shows it
# rather than falling back to our own avatar.
_PLATFORM_HANDLES = {
    "kick", "kick_clips", "kickstreaming",
    "twitch", "twitchgaming",
    "youtube", "youtubegaming",
    "rumble", "tiktok", "x", "twitter",
}

app = Flask(__name__, static_folder=None)

_lock = threading.Lock()
_cache = {"ts": 0.0, "posts": [], "error": None}
_img_cache = {}          # tweet id -> pre-scaled JPEG bytes
_liked = set()           # tweet ids known liked by us
_me = {"id": None, "username": None, "name": None, "avatar": None}
_avatar_cards = {}       # lowercased handle -> composed 368x220 card, JPEG bytes
_avatar_failed = set()   # lowercased handle -> known-unresolvable/unfetchable (negative cache)
_mention_avatars = {}    # lowercased handle -> profile_image_url, learned from feed includes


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
            expansions=["attachments.media_keys", "entities.mentions.username"],
            media_fields=["url", "preview_image_url", "type"],
            user_fields=["profile_image_url", "username"],
            user_auth=True,
        )

        media = {}
        inc = getattr(r, "includes", None) or {}
        for m in inc.get("media", []) or []:
            url = getattr(m, "url", None) or getattr(m, "preview_image_url", None)
            if url:
                media[m.media_key] = {"url": url, "type": m.type}

        # Mentioned users ride along on this same call (#236) -- no second API
        # call. Defensive: on an API tier that doesn't honour this expansion,
        # `includes` simply has no "users" key and every mention falls through
        # to the own-avatar fallback below, same as pre-#236 behaviour.
        for u in inc.get("users", []) or []:
            avatar = getattr(u, "profile_image_url", None)
            uname = getattr(u, "username", None)
            if avatar and uname:
                _mention_avatars[uname.lower()] = avatar

        posts = []
        for t in (r.data or [])[:FEED_COUNT]:
            tid = str(t.id)
            keys = (t.data.get("attachments") or {}).get("media_keys") or []
            hit = next((media[k] for k in keys if k in media), None)
            pm = t.public_metrics or {}

            # Precedence for the card image: post media wins outright; failing
            # that, a resolvable @mention -- the streamer ahead of the platform
            # they stream on; failing that, the account's own avatar (#236).
            mention_handle = None
            if not hit:
                resolved = [h.lower() for h in _MENTION_RE.findall(t.text or "")
                            if h.lower() in _mention_avatars]
                mention_handle = next(
                    (h for h in resolved if h not in _PLATFORM_HANDLES),
                    resolved[0] if resolved else None,
                )

            if hit:
                img = f"/xviewer/img/{tid}.jpg"
            elif mention_handle:
                img = f"/xviewer/img/avatar/{mention_handle}.jpg"
            elif _me.get("avatar"):
                img = "/xviewer/img/profile.jpg"
            else:
                img = None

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
                "img": img,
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


def _compose_avatar_card(url):
    """Fetch an avatar URL and compose it into a CARD_W x CARD_H card: a dark
    #0e0e10 background with the avatar centred as a circle behind an #F96702
    ring, rather than the avatar cropped edge-to-edge -- at 368x220 a square
    photo stretched across the slot reads as a mistake, a framed portrait
    reads as deliberate. Shared by the own-profile and mention-avatar routes
    (#236); encoding itself is delegated to `_card_bytes` so all three image
    routes hit the panel decoder's baseline-JPEG requirement the same way.
    """
    # X serves a 48px "_normal" crop by default; the original is far larger.
    full = url.replace("_normal.", "_400x400.")

    raw = requests.get(full, timeout=15)
    if raw.status_code != 200:
        raw = requests.get(url, timeout=15)
    raw.raise_for_status()
    avatar = Image.open(io.BytesIO(raw.content)).convert("RGB")

    card = Image.new("RGB", (CARD_W, CARD_H), (14, 14, 16))
    d = CARD_H - 36
    face = avatar.resize((d, d), Image.LANCZOS)
    mask = Image.new("L", (d, d), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, d - 1, d - 1), fill=255)
    ring = Image.new("RGB", (d + 8, d + 8), (249, 103, 2))
    ring_mask = Image.new("L", (d + 8, d + 8), 0)
    ImageDraw.Draw(ring_mask).ellipse((0, 0, d + 7, d + 7), fill=255)
    card.paste(ring, ((CARD_W - d - 8) // 2, 14), ring_mask)
    card.paste(face, ((CARD_W - d) // 2, 18), mask)

    return _card_bytes(card)


def _avatar_card_response(handle, resolve_url):
    """Serve the composed avatar card for `handle`, cached by lowercased
    handle. `resolve_url` is called only on a cache miss to get the avatar
    URL (may return None/falsy to mean "unresolvable"). A handle that fails
    to resolve or whose image fetch fails is remembered in `_avatar_failed`
    so a typo or a suspended account costs work once, not on every request.
    """
    key = handle.lower()
    if key in _avatar_cards:
        return send_file(io.BytesIO(_avatar_cards[key]), mimetype="image/jpeg")
    if key in _avatar_failed:
        return jsonify({"error": "avatar unavailable"}), 404

    url = resolve_url()
    if not url:
        _avatar_failed.add(key)
        return jsonify({"error": "avatar unavailable"}), 404

    try:
        card = _compose_avatar_card(url)
    except Exception as e:
        app.logger.warning("avatar compose failed for @%s (%s)", key, type(e).__name__)
        _avatar_failed.add(key)
        return jsonify({"error": "avatar unavailable"}), 404

    _avatar_cards[key] = card
    return send_file(io.BytesIO(card), mimetype="image/jpeg")


@app.get("/xviewer/img/profile.jpg")
def profile_img():
    """The account's own avatar, composed into a card.

    Most posts carry no media and the card is the biggest thing on the panel;
    the profile picture is the honest thing to put there rather than a generic
    placeholder. Composed once and held in memory -- it changes about never.
    """
    me = whoami(client())
    return _avatar_card_response(me["username"] or "", lambda: me.get("avatar"))


@app.get("/xviewer/img/avatar/<handle>.jpg")
def avatar_img(handle):
    """A mentioned user's avatar, composed the same way as the own-profile
    card. `handle` must have surfaced in a recent feed fetch's
    entities.mentions.username expansion (#236) -- there is no on-demand
    per-handle X API lookup here, by design (one upstream call per FEED_TTL).
    """
    return _avatar_card_response(handle, lambda: _mention_avatars.get(handle.lower()))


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
