#!/usr/bin/env python3
"""Hämtar nya Blocket-annonser enligt bilkriterierna och pushar dem till GitHub.

Samma logik som JS-koden i uppgiften "Blocket bilbevakning", flyttad till containern.
  python3 blocket.py            hämta, skriv, committa och pusha
  python3 blocket.py --dry-run  hämta och skriv, men committa/pusha inte
"""
import datetime as dt
import html
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

REPO = os.path.expanduser("~/extrapriser-data")
BASE = "https://www.blocket.se"
LOOKBACK_H = 76  # uppgiften körs var 3:e dag (72 h) + marginal
QUERIES = ["bmw 520d", "bmw 530d", "bmw x3", "bmw x5", "skoda superb"]
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/124.0 Safari/537.36",
    "Accept-Language": "sv-SE,sv;q=0.9",
}

RE = {
    "ms": r"m[\s\-]?(sport|paket|aerodynamik)|m[\s\-]?sportratt|m[\s\-]?l[äa]derratt",
    "ht": r"[a-zåäö\-]{0,12}v[äa]rmare|w[i]nter ?paket|vinterpaket|webasto|ebersp[a-zä]*",
    "pa": r"panorama[a-zåäö]*|glastak",
    "ca": r"canton",
    "dr": r"xdrive|4x4|fyrhjulsdrift",
    "body": r"touring|kombi|sedan|gran turismo",
    "tow": r"dragkrok",
    "w": r"vinterhjul|vinterd[äa]ck|s&v|sommar.{0,10}vinter",
}
RE = {k: re.compile(v, re.I) for k, v in RE.items()}


def get(url, as_json=True):
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={
                **HEADERS, "Accept": "application/json" if as_json else "text/html"})
            with urllib.request.urlopen(req, timeout=25) as r:
                raw = r.read().decode("utf-8", "replace")
            return json.loads(raw) if as_json else raw
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"{url}: {last}")


def collect(q, cut_ms):
    out = []
    for p in range(1, 26):
        url = (f"{BASE}/mobility/search/api/search/SEARCH_ID_CAR_USED?"
               + urllib.parse.urlencode({"q": q, "fuel": 2, "sort": "PUBLISHED_DESC", "page": p}))
        docs = get(url).get("docs") or []
        out += docs
        organic = [d for d in docs if not any(l.get("id") == "promotion" for l in d.get("labels") or [])]
        if not docs or all(d.get("timestamp", 0) < cut_ms for d in organic):
            break
        time.sleep(0.5)
    return [d for d in out if d.get("timestamp", 0) >= cut_ms]


def classify(x):
    t = f"{x.get('heading', '')} {x.get('model', '')} {x.get('model_specification') or ''}".lower()
    if x.get("make") == "BMW":
        if "520d" in t:
            return "520d", 2021
        if "530d" in t:
            return "530d", 2019
        if "x3" in t:
            return "X3", 2022
        if "x5" in t:
            return "X5", 2019
        return None
    if "superb" in t:
        return "Superb", 2019
    return None


def page_text(raw):
    raw = re.sub(r"(?is)<(script|style|nav|header|footer)\b.*?</\1>", " ", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", html.unescape(raw))


def git_push(msg):
    git = ["git", "-C", REPO]
    subprocess.run(git + ["pull", "--rebase", "--quiet"], check=False)
    subprocess.run(git + ["add", "blocket"], check=True)
    if subprocess.run(git + ["diff", "--cached", "--quiet"]).returncode != 0:
        subprocess.run(git + ["commit", "--quiet", "-m", msg], check=True)
        subprocess.run(git + ["push", "--quiet"], check=True)
        print("pushat")
    else:
        print("ingen ändring")


def notify(msg):
    if NTFY_TOPIC:
        try:
            urllib.request.urlopen(urllib.request.Request(
                f"https://ntfy.sh/{NTFY_TOPIC}", data=msg.encode(), method="POST"), timeout=10)
        except Exception:  # noqa: BLE001
            pass


def main():
    dry = "--dry-run" in sys.argv
    now = dt.datetime.now(dt.timezone.utc)
    cut_ms = (now.timestamp() - LOOKBACK_H * 3600) * 1000
    docs, failed = [], []
    for q in QUERIES:
        try:
            docs += collect(q, cut_ms)
        except Exception as e:  # noqa: BLE001
            failed.append(q)
            print("FEL", e, file=sys.stderr)

    seen, cands = set(), []
    for x in docs:
        if x.get("id") in seen:
            continue
        seen.add(x.get("id"))
        c = classify(x)
        if not c or (x.get("year") or 0) < c[1] or x.get("fuel") != "Diesel":
            continue
        pr = (x.get("price") or {}).get("amount")
        is_bmw = x.get("make") == "BMW"
        if not pr or pr > (400000 if is_bmw else 270000):
            continue
        mil = x.get("mileage") or 0
        over = mil > (15900 if is_bmw else 20400)
        if over and (not is_bmw or mil > 25000):
            continue
        co = x.get("coordinates") or {}
        cands.append({
            "m": c[0], "id": x.get("id"),
            "h": f"{x.get('heading', '')} {x.get('model_specification') or ''}".strip(),
            "y": x.get("year"), "mil": mil, "pr": pr, "loc": x.get("location"),
            "lat": co.get("lat"), "lon": co.get("lon"), "over": over,
            "url": x.get("canonical_url"),
            "publicerad": dt.datetime.fromtimestamp(x.get("timestamp", 0) / 1000, dt.timezone.utc)
                            .isoformat(timespec="minutes"),
        })

    for c in cands:
        try:
            t = page_text(get(f"{BASE}/mobility/item/{c['id']}", as_json=False))
            c["d"] = {k: ",".join(list(dict.fromkeys(m.group(0).lower() for m in r.finditer(t)))[:6])
                      for k, r in RE.items()}
        except Exception as e:  # noqa: BLE001
            c["err"] = str(e)
        time.sleep(0.5)

    status = "ok" if not failed else ("delvis" if len(failed) < len(QUERIES) else "fel")
    out = {
        "meta": {
            "hamtad": now.astimezone().isoformat(timespec="seconds"),
            "status": status,
            "tidsfonster_timmar": LOOKBACK_H,
            "sokningar_fel": failed,
            "annonser_genomsokta": len(seen),
            "kandidater": len(cands),
        },
        "kandidater": cands,
    }
    os.makedirs(os.path.join(REPO, "blocket"), exist_ok=True)
    with open(os.path.join(REPO, "blocket", "latest.json"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    print(f"{out['meta']['hamtad']} status={status} genomsökta={len(seen)} kandidater={len(cands)} fel={failed}")

    if not dry:
        git_push(f"Blocket {now.date()} ({status}, {len(cands)} kandidater)")
    if status != "ok":
        notify(f"Blocket-LXC: status {status}. Fel: {', '.join(failed)}")
    return 0 if status != "fel" else 1


if __name__ == "__main__":
    sys.exit(main())
