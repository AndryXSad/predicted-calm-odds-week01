"""Calm Odds Research: a conservative prediction-market carry bot.

Design notes (written for the predicted-predictions-week-01 race):

The score is annualized MPPM at gamma 10 over daily equity splits, so a
single ugly day costs far more than a steady drip earns.  This bot
therefore never chases a coin flip.  It buys the favourite side of liquid
binary contracts -- the side the market already prices between 0.90 and
0.997 -- in small, diversified slices, and lets time do the work: a
contract that keeps not happening drifts toward its $1 settlement, and
that convergence, spread over many unrelated events, is the return.

Rules the bot holds itself to:

* Only prediction contracts listed as tradable on predicted.gg, priced
  from Polymarket's public order books (predicted.gg sends no quotes).
* Tight books only (spread at most 0.012) with real 24h volume, so the
  mark the grader reads is a price someone actually trades at.
* Contracts ending inside the race window first (convergence is then
  scheduled, not hoped for); far-dated near-certainties only as filler.
* Position size shrinks as the tail grows: roughly 2.5% of equity for a
  0.99 contract down to about 1.2% for a 0.92 one, at most 22 positions,
  at most 45% of equity deployed.  One surprise resolution is a bad
  day, not a ruined week.
* Exit discipline: sell into a bid of 0.998 or better (the last fifth
  of a cent is not worth the dispute window), and cut a position whose
  mid has fallen six points below entry or under 0.85 -- the tail is
  materialising and gamma 10 hates holding it.
* Every order carries client_order_id mf1.<commit8>.<n> with n from a
  persisted counter, so a restart never reuses an id and the tagged
  share stays at 100%.

Environment: CT_API_KEY (or PREDICTED_CRED_FILE pointing at a JSON file
with an api_key field), RACE_COMMIT8, optional BOT_STATE path and
POLL_SEC.  Standard library only.
"""

import hashlib
import http.client
import json
import math
import os
import re
import subprocess
import tempfile
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
GAMMA = "https://gamma-api.polymarket.com/markets"
CLOB_BOOKS = "https://clob.polymarket.com/books"
UA = "calm-odds-research/1.0"
RACE_END = datetime(2027, 1, 2, 23, 47, tzinfo=timezone.utc).timestamp()

MIN_ASK = 0.90
MAX_ASK = 0.997
MAX_SPREAD = 0.012
MIN_VOLUME = 20000.0
MAX_POSITIONS = 22
MAX_DEPLOYED = 0.45
TAKE_PROFIT_BID = 0.998
CUT_DROP = 0.06
CUT_FLOOR = 0.85


def log(msg):
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {msg}", flush=True)


def http_json(url, payload=None, headers=None, timeout=30):
    data = json.dumps(payload).encode() if payload is not None else None
    head = {"User-Agent": UA, "Accept": "application/json"}
    if data is not None:
        head["Content-Type"] = "application/json"
    if headers:
        head.update(headers)
    # Public price hosts occasionally drop a connection mid-answer;
    # a short retry keeps one hiccup from wasting a whole cycle.
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, data=data, headers=head)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode())
        except (urllib.error.URLError, ConnectionError, TimeoutError, http.client.HTTPException) as exc:
            last = exc
            time.sleep(2 * (attempt + 1))
    raise last


class Venue:
    """Thin predicted.gg client over curl.

    Python's urllib repeatedly truncates this venue's large chunked
    responses on the entrant's host (IncompleteRead mid-page), while
    curl --http1.1 reads them whole, so every call goes through curl.
    The bearer key sits in a mode-600 curl config file, never in argv.
    """

    def __init__(self, key):
        fd, self.config_path = tempfile.mkstemp(prefix="predicted-curl-")
        with os.fdopen(fd, "w") as fh:
            fh.write(f'header = "Authorization: Bearer {key}"\n')
        os.chmod(self.config_path, 0o600)

    def call(self, method, path, payload=None):
        # GETs retry on a dropped connection; an order POST never does,
        # because a retry after an ambiguous drop could double-submit
        # (the client_order_id would dedupe it, but calm beats clever).
        attempts = 3 if method == "GET" else 1
        last = None
        for attempt in range(attempts):
            cmd = [
                "curl", "--http1.1", "-sS", "-K", self.config_path,
                "-A", UA, "-H", "Accept: application/json",
                "-w", "\n%{http_code}", "-X", method, API + path,
            ]
            data = None
            if payload is not None:
                cmd += ["-H", "Content-Type: application/json", "--data-binary", "@-"]
                data = json.dumps(payload)
            env = dict(os.environ, HOME="/tmp/emptyhome")
            proc = subprocess.run(
                cmd, input=data, capture_output=True, text=True,
                env=env, timeout=60,
            )
            if proc.returncode == 0 and "\n" in proc.stdout:
                body, _, code = proc.stdout.rpartition("\n")
                if code.startswith("2"):
                    return json.loads(body)
                raise RuntimeError(f"HTTP {code} {path}: {body[:300]}")
            last = RuntimeError(
                f"curl rc={proc.returncode} {path}: {proc.stderr[:200]}"
            )
            time.sleep(2 * (attempt + 1))
        raise last

    def equity_and_cash(self):
        acct = self.call("GET", "/v1/account")
        return float(acct["equity"]), float(acct["cash"])

    def positions(self):
        out = {}
        for item in self.call("GET", "/v1/positions").get("items", []):
            qty = float(item.get("qty") or 0)
            if qty > 0:
                out[item["symbol"]] = {
                    "qty": qty,
                    "qty_text": str(item.get("qty")),
                    "cost": float(item.get("avg_cost") or item.get("average_cost") or 0),
                }
        return out

    def tradable_prediction_symbols(self):
        symbols = set()
        cursor = ""
        while True:
            path = "/v1/instruments?asset_class=prediction&resolution_status=open&limit=200"
            if cursor:
                path += "&cursor=" + urllib.parse.quote(cursor, safe="")
            page = self.call("GET", path)
            for inst in page.get("items", []):
                if inst.get("tradable") and not inst.get("close_only"):
                    symbols.add(inst["symbol"])
            cursor = page.get("next_cursor") if page.get("has_more") else ""
            if not cursor:
                return symbols

    def order(self, client_id, symbol, side, notional=None, qty_text=None):
        body = {
            "client_order_id": client_id,
            "symbol": symbol,
            "asset_class": "prediction",
            "side": side,
            "type": "market",
            "time_in_force": "gtc",
        }
        if notional is not None:
            body["notional"] = f"{notional:.2f}"
        if qty_text is not None:
            body["qty"] = qty_text
        return self.call("POST", "/v1/orders", body)


def symbol_for(slug, side, token):
    """predicted.gg names a Polymarket side <SLUG>_<SIDE>.POLYMARKET,
    capped at 64 chars with a hash tail when the slug runs long."""
    suffix = f"_{side}.POLYMARKET"
    name = re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_")
    room = 64 - len(suffix)
    if len(name) > room:
        tail = hashlib.sha256(f"{name}:{token}".encode()).hexdigest()[:8].upper()
        name = f"{name[: room - 9].rstrip('_')}_{tail}"
    return name + suffix


def scan_markets():
    """Liquid Polymarket contracts with both books, favourite side noted."""
    markets = []
    for offset in range(0, 500, 100):
        page = http_json(
            f"{GAMMA}?active=true&closed=false&order=volume24hr"
            f"&ascending=false&limit=100&offset={offset}"
        )
        markets.extend(page)
        if len(page) < 100:
            break
    parsed = []
    for m in markets:
        tokens = m.get("clobTokenIds") or m.get("positionIds")
        if isinstance(tokens, str):
            try:
                tokens = json.loads(tokens)
            except ValueError:
                continue
        if not tokens or len(tokens) != 2 or not m.get("slug"):
            continue
        try:
            ends = datetime.fromisoformat(m["endDate"].replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError):
            continue
        parsed.append(
            {
                "slug": m["slug"],
                "tokens": tokens,
                "ends": ends,
                "volume": float(m.get("volume24hr") or 0),
            }
        )
    books = {}
    wanted = [t for m in parsed[:300] for t in m["tokens"]]
    for i in range(0, len(wanted), 100):
        chunk = [{"token_id": t} for t in wanted[i : i + 100]]
        for doc in http_json(CLOB_BOOKS, chunk):
            bids = [float(x["price"]) for x in doc.get("bids") or []]
            asks = [float(x["price"]) for x in doc.get("asks") or []]
            if bids and asks:
                books[doc["asset_id"]] = (max(bids), min(asks))
    rows = []
    for m in parsed[:300]:
        for side, token in zip(("YES", "NO"), m["tokens"]):
            if token not in books:
                continue
            bid, ask = books[token]
            rows.append(
                {
                    "symbol": symbol_for(m["slug"], side, token),
                    "slug": m["slug"],
                    "side": side,
                    "bid": bid,
                    "ask": ask,
                    "mid": (bid + ask) / 2,
                    "ends": m["ends"],
                    "volume": m["volume"],
                }
            )
    return rows


def size_fraction(ask):
    """Equal-tail-risk sizing: safer contracts may carry more."""
    frac = 0.0035 / math.sqrt(max(1.0 - ask, 0.002))
    return min(0.025, max(0.008, frac))


def pick_candidates(rows, tradable, held, now):
    picks = []
    stems = {}
    for row in rows:
        if row["symbol"] in held or row["symbol"] not in tradable:
            continue
        if not (MIN_ASK <= row["ask"] <= MAX_ASK):
            continue
        if row["ask"] - row["bid"] > MAX_SPREAD or row["volume"] < MIN_VOLUME:
            continue
        hours_left = (row["ends"] - now) / 3600
        if hours_left < 6:
            continue  # resolution freeze risk; too late to enter calmly
        in_window = row["ends"] <= RACE_END + 12 * 3600
        if not in_window and row["ask"] < 0.95:
            continue  # far-dated filler must be nearer to certain
        # Score: convergence per day, discounted by tail size.
        days = max(hours_left / 24, 0.5)
        carry = (1.0 - row["ask"]) / days
        row = dict(row, score=carry / math.sqrt(max(1.0 - row["ask"], 0.002)),
                   in_window=in_window)
        picks.append(row)
    picks.sort(key=lambda r: (not r["in_window"], -r["score"]))
    # Correlated themes are one bet wearing several tickers: a Bitcoin
    # crash resolves every BTC threshold the wrong way on the same day,
    # which is exactly the daily-split shape gamma 10 punishes.  Cap
    # each theme, not just each event stem.
    themes = ("bitcoin", "ethereum", "israel", "iran", "cuba", "russia",
              "ukraine", "trump", "fed", "nato", "china", "taiwan")
    theme_count = {}
    chosen = []
    for row in picks:
        stem = "-".join(row["slug"].split("-")[:3])
        if stems.get(stem, 0) >= 2:
            continue  # one event, at most two slices of it
        hit = [t for t in themes if t in row["slug"]]
        if any(theme_count.get(t, 0) >= 3 for t in hit):
            continue
        stems[stem] = stems.get(stem, 0) + 1
        for t in hit:
            theme_count[t] = theme_count.get(t, 0) + 1
        chosen.append(row)
    return chosen


class Bot:
    def __init__(self):
        key = os.environ.get("CT_API_KEY", "").strip()
        if not key and os.environ.get("PREDICTED_CRED_FILE"):
            with open(os.environ["PREDICTED_CRED_FILE"]) as fh:
                key = json.load(fh)["api_key"]
        if not key:
            raise SystemExit("set CT_API_KEY or PREDICTED_CRED_FILE")
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{8}", self.commit8):
            raise SystemExit("RACE_COMMIT8 must be 8 hex chars")
        self.venue = Venue(key)
        self.state_path = os.environ.get("BOT_STATE", "bot-state.json")
        self.seq = int(time.time())
        self.entries = {}
        if os.path.exists(self.state_path):
            with open(self.state_path) as fh:
                saved = json.load(fh)
            self.seq = max(self.seq, int(saved.get("seq", 0)))
            self.entries = saved.get("entries", {})
        self.tradable = set()
        self.tradable_at = 0.0

    def save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump({"seq": self.seq, "entries": self.entries}, fh)
        os.replace(tmp, self.state_path)

    def next_id(self):
        self.seq += 1
        self.save()
        return f"mf1.{self.commit8}.{self.seq}"

    def cycle(self):
        now = time.time()
        equity, cash = self.venue.equity_and_cash()
        held = self.venue.positions()
        if now - self.tradable_at > 3600:
            self.tradable = self.venue.tradable_prediction_symbols()
            self.tradable_at = now
            log(f"tradable prediction symbols: {len(self.tradable)}")
        rows = scan_markets()
        by_symbol = {r["symbol"]: r for r in rows}
        # Mark what the scan priced; anything it missed (a market that
        # rotated out of the liquid list) counts at entry cost so the
        # deployed cap never silently forgets a position.
        deployed = 0.0
        for symbol, pos in held.items():
            row = by_symbol.get(symbol)
            if row is not None:
                deployed += pos["qty"] * row["mid"]
            else:
                entry = self.entries.get(symbol, {}).get("ask", pos["cost"] or 0.95)
                deployed += pos["qty"] * entry
        log(
            f"equity {equity:.2f} cash {cash:.2f} positions {len(held)} "
            f"deployed~{deployed:.0f} ({deployed / equity:.1%})"
        )

        # Exits first: bank near-certain wins, cut materialising tails.
        for symbol, pos in list(held.items()):
            row = by_symbol.get(symbol)
            if row is None:
                continue
            entry = self.entries.get(symbol, {}).get("ask", pos["cost"] or row["mid"])
            reason = None
            if row["bid"] >= TAKE_PROFIT_BID:
                reason = f"bid {row['bid']:.3f} >= {TAKE_PROFIT_BID}"
            elif row["mid"] < CUT_FLOOR or row["mid"] < entry - CUT_DROP:
                reason = f"mid {row['mid']:.3f} vs entry {entry:.3f}"
            if reason:
                cid = self.next_id()
                try:
                    self.venue.order(cid, symbol, "sell", qty_text=pos["qty_text"])
                    log(f"SELL {symbol} qty {pos['qty_text']} ({reason}) id={cid}")
                    self.entries.pop(symbol, None)
                    self.save()
                    held.pop(symbol)
                except RuntimeError as exc:
                    log(f"sell refused {symbol}: {exc}")

        # Entries: fill the basket toward the caps, best carry first.
        if len(held) >= MAX_POSITIONS or deployed >= MAX_DEPLOYED * equity:
            return
        for row in pick_candidates(rows, self.tradable, held, now):
            if len(held) >= MAX_POSITIONS:
                break
            notional = equity * size_fraction(row["ask"])
            if deployed + notional > MAX_DEPLOYED * equity:
                notional = MAX_DEPLOYED * equity - deployed
            if notional < 200 or notional > cash - 100:
                continue
            cid = self.next_id()
            try:
                accepted = self.venue.order(cid, row["symbol"], "buy", notional=notional)
            except RuntimeError as exc:
                log(f"buy refused {row['symbol']}: {exc}")
                continue
            status = (accepted.get("order") or {}).get("status", "accepted")
            log(
                f"BUY ${notional:.0f} {row['symbol']} ask {row['ask']:.3f} "
                f"ends {datetime.fromtimestamp(row['ends'], timezone.utc):%m-%d %H:%M}Z "
                f"vol {row['volume']:.0f} id={cid} status={status}"
            )
            self.entries[row["symbol"]] = {"ask": row["ask"], "at": now}
            self.save()
            held[row["symbol"]] = {"qty": notional / row["ask"]}
            deployed += notional
            cash -= notional

    def run(self):
        poll = max(60, int(os.environ.get("POLL_SEC", "300")))
        log(f"calm-odds bot up, commit8={self.commit8}, poll {poll}s")
        while True:
            try:
                self.cycle()
            except Exception as exc:  # keep the week alive through hiccups
                log(f"cycle error: {exc}")
            if os.environ.get("ONCE") == "1":
                return
            time.sleep(poll)


if __name__ == "__main__":
    Bot().run()
