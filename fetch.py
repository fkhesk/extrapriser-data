#!/usr/bin/env python3
"""Hämtar veckans erbjudanden i Sandviken från Tjek och pushar dem till GitHub.

Körs med cron i LXC-containern "extrapriser" (pve). Bara standardbiblioteket.
  python3 fetch.py            hämta, skriv, committa och pusha
  python3 fetch.py --dry-run  hämta och skriv, men committa/pusha inte
"""
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

REPO = os.path.expanduser("~/extrapriser-data")
LAT, LNG, RADIUS = 60.6166, 16.7755, 10000
API = "https://squid-api.tjek.com/v2/offers/search"
DEALERS = re.compile(r"^(ICA|Willys|Coop)", re.I)
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")  # valfritt: push till mobilen vid fel

BEVAKNING = [
    "creme fraiche", "turkisk yoghurt", "grekisk yoghurt", "läsk", "energidryck",
    "celsius", "nocco", "powerking", "ost", "fahlbygden", "allerum", "skånemejerier",
    "smör", "bacon", "tomat", "frukt", "äpplen", "päron", "bananer", "satsumas",
    "clementiner", "druvor", "apelsiner", "ekologisk", "änglamark", "grädde",
    "vispgrädde", "matlagningsgrädde", "gräddfil", "zeta", "pasta", "majonnäs",
    "hellmann's", "kavli", "fetaost", "feta", "gurka", "lime", "citron", "parmesan",
    "grana padano", "broccoli", "paprika", "sötpotatis", "potatis", "lök", "avokado",
    "morötter", "sallad",
]
PROTEIN = [
    "kycklingfilé", "kyckling", "laxfilé", "lax", "nötfärs", "blandfärs", "högrev",
    "fläskfilé", "fläskkarré", "torsk", "räkor",
]

try:  # bara för datumstämplar; jämförelser görs i UTC
    from zoneinfo import ZoneInfo
    STHLM = ZoneInfo("Europe/Stockholm")
except Exception:  # noqa: BLE001
    STHLM = dt.timezone(dt.timedelta(hours=1))


def parse_ts(s):
    # Tjek skickar t.ex. "2026-11-29T23:00:00+0000"
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z")


def fetch_term(term):
    q = urllib.parse.urlencode({
        "query": term, "r_lat": LAT, "r_lng": LNG, "r_radius": RADIUS, "limit": 100,
    })
    req = urllib.request.Request(f"{API}?{q}", headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) extrapriser-lxc",
        "Accept": "application/json",
    })
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.load(r)
            if not isinstance(data, list):
                raise ValueError(f"oväntat svar: {str(data)[:120]}")
            return data
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{term}: {last}")


def notify(msg):
    if not NTFY_TOPIC:
        return
    try:
        urllib.request.urlopen(urllib.request.Request(
            f"https://ntfy.sh/{NTFY_TOPIC}", data=msg.encode(), method="POST"), timeout=10)
    except Exception:  # noqa: BLE001
        pass


def main():
    dry = "--dry-run" in sys.argv
    now = dt.datetime.now(dt.timezone.utc)
    offers, ok, failed, fingerprints = {}, [], [], {}

    for kategori, terms in (("bevakning", BEVAKNING), ("protein", PROTEIN)):
        for term in terms:
            try:
                raw = fetch_term(term)
            except Exception as e:  # noqa: BLE001
                failed.append(term)
                print("FEL", e, file=sys.stderr)
                continue
            ok.append(term)
            fingerprints[term] = hashlib.sha1(
                ",".join(sorted(o.get("id", "") for o in raw)).encode()).hexdigest()
            for o in raw:
                name = (o.get("dealer") or {}).get("name", "")
                if not DEALERS.match(name):
                    continue
                try:
                    f, t = parse_ts(o["run_from"]), parse_ts(o["run_till"])
                except Exception:  # noqa: BLE001
                    continue
                if not (f <= now <= t):
                    continue
                rec = offers.setdefault(o["id"], {
                    "id": o["id"],
                    "butik": name,
                    "rubrik": (o.get("heading") or "").strip(),
                    "beskrivning": re.sub(r"\s+", " ", o.get("description") or "").strip(),
                    "pris": (o.get("pricing") or {}).get("price"),
                    "ordinarie": (o.get("pricing") or {}).get("pre_price"),
                    "fran": f.astimezone(STHLM).date().isoformat(),
                    "till": t.astimezone(STHLM).date().isoformat(),
                    "kategori": kategori,
                    "sokord": [],
                })
                if term not in rec["sokord"]:
                    rec["sokord"].append(term)
            time.sleep(0.4)

    total = len(BEVAKNING) + len(PROTEIN)
    # Kontroll mot "samma svar för alla sökord": räkna hur många sökord som delar fingeravtryck
    # med minst fem andra (enstaka närliggande sökord som delar svar är normalt).
    counts = {}
    for fp in fingerprints.values():
        counts[fp] = counts.get(fp, 0) + 1
    suspekt = [t for t, fp in fingerprints.items() if counts[fp] >= 6 and fp != hashlib.sha1(b"").hexdigest()]
    share = len(ok) / total
    status = "ok" if share >= 0.9 and not suspekt else ("delvis" if share >= 0.7 else "fel")

    year, week, _ = now.astimezone(STHLM).isocalendar()
    out = {
        "meta": {
            "hamtad": now.astimezone(STHLM).isoformat(timespec="seconds"),
            "vecka": f"{year}-W{week:02d}",
            "status": status,
            "sokord_ok": len(ok),
            "sokord_totalt": total,
            "sokord_fel": failed,
            "sokord_misstankta": suspekt,
            "antal_erbjudanden": len(offers),
            "butiker": "ICA, Willys, Coop (alla format), inom 10 km från Sandviken",
        },
        "erbjudanden": sorted(offers.values(), key=lambda r: (r["kategori"], r["butik"], r["rubrik"])),
    }

    os.makedirs(os.path.join(REPO, "arkiv"), exist_ok=True)
    body = json.dumps(out, ensure_ascii=False, indent=1)
    for path in (os.path.join(REPO, "latest.json"),
                 os.path.join(REPO, "arkiv", f"{year}-W{week:02d}.json")):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body + "\n")

    print(f"{out['meta']['hamtad']} status={status} ok={len(ok)}/{total} "
          f"erbjudanden={len(offers)} fel={failed} misstänkta={suspekt}")

    if not dry:
        git = ["git", "-C", REPO]
        subprocess.run(git + ["pull", "--rebase", "--quiet"], check=False)
        subprocess.run(git + ["add", "latest.json", "arkiv"], check=True)
        if subprocess.run(git + ["diff", "--cached", "--quiet"]).returncode != 0:
            subprocess.run(git + ["commit", "--quiet", "-m",
                                  f"Erbjudanden {out['meta']['vecka']} ({status})"], check=True)
            subprocess.run(git + ["push", "--quiet"], check=True)
            print("pushat")
        else:
            print("ingen ändring")

    if status != "ok":
        notify(f"Extrapriser-LXC: status {status}, {len(ok)}/{total} sökord OK. Fel: {', '.join(failed) or '-'}")
    return 0 if status != "fel" else 1


if __name__ == "__main__":
    sys.exit(main())
