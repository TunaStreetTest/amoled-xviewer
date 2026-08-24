#!/usr/bin/env bash
# Evaluate the LAN contract against a running backend.
#   ./scripts/run.sh &   then   ./scripts/test.sh
# The like/unlike checks perform REAL actions on X and restore state.
B="${XVIEWER_URL:-http://127.0.0.1:8091}"
PY="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/.venv/bin/python"
P=0; F=0
chk(){ if [ "$2" = "$3" ]; then echo "  PASS  $1 ($2)"; P=$((P+1)); else echo "  FAIL  $1 (got $2, want $3)"; F=$((F+1)); fi }

echo "== AMOLED X viewer — contract evaluation =="
chk "simulator page"       "$(curl -s -o /dev/null -w %{http_code} $B/)" 200
chk "healthz"              "$(curl -s -o /dev/null -w %{http_code} $B/healthz)" 200
chk "creds present"        "$(curl -s $B/healthz | grep -o true | head -1)" true
chk "feed 200"             "$(curl -s -o /dev/null -w %{http_code} $B/xviewer/feed)" 200
chk "feed has posts"       "$(curl -s $B/xviewer/feed | $PY -c 'import json,sys;print(json.load(sys.stdin)["count"]>0)')" True

ID=$(curl -s $B/xviewer/feed | $PY -c 'import json,sys;print(next((p["id"] for p in json.load(sys.stdin)["posts"] if p["img"]),""))')
if [ -n "$ID" ]; then
  chk "image 200"          "$(curl -s -o /tmp/_xv.jpg -w %{http_code} $B/xviewer/img/$ID.jpg)" 200
  chk "image 368x220"      "$($PY -c 'from PIL import Image;print("%dx%d"%Image.open("/tmp/_xv.jpg").size)')" 368x220
  chk "image baseline"     "$($PY -c 'from PIL import Image;im=Image.open("/tmp/_xv.jpg");print("prog" if im.info.get("progressive") else "baseline")')" baseline
  rm -f /tmp/_xv.jpg
else
  echo "  SKIP  image checks (no post with media in the current feed)"
fi

chk "img 404 unknown id"   "$(curl -s -o /dev/null -w %{http_code} $B/xviewer/img/1.jpg)" 404
chk "action rejects bad"   "$(curl -s -o /dev/null -w %{http_code} -X POST $B/xviewer/action -H 'Content-Type: application/json' -d '{"id":"1","action":"x"}')" 400

T=$(curl -s $B/xviewer/feed | $PY -c 'import json,sys;print(json.load(sys.stdin)["posts"][0]["id"])')
chk "action like"          "$(curl -s -X POST $B/xviewer/action -H 'Content-Type: application/json' -d "{\"id\":\"$T\",\"action\":\"like\"}" | grep -o true)" true
sleep 2
chk "action unlike"        "$(curl -s -X POST $B/xviewer/action -H 'Content-Type: application/json' -d "{\"id\":\"$T\",\"action\":\"unlike\"}" | grep -o false)" false

echo; echo "RESULT: $P passed, $F failed"
[ "$F" -eq 0 ]
