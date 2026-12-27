"""Bind this entry's predicted.gg agent by receipt.

Computes the deterministic mf1: nonce from the competition slug, the
make.fun account id and the predicted.gg agent id, places one resting
BTC-USD limit buy far below any touch (qty 0.0001 at $1, good-till-
cancelled) carrying that nonce as its client_order_id, and writes the
signed receipt to PREDICTED.json beside this file.  The order never
fills, so it adds no fill of any asset class to the race record; the
receipt alone proves which agent belongs to this entry.

Environment: CT_API_KEY or PREDICTED_CRED_FILE (JSON with api_key,
agent_id, handle), MAKEFUN_ACCOUNT_ID.  Standard library only.
"""

import base64
import hashlib
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

SLUG = "predicted-predictions-week-01"
API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")


def bind_nonce(account_id, agent_id):
    preimage = f"makefun predicted bind v1\n{SLUG}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode()).digest()
    encoded = base64.b32encode(digest).decode().rstrip("=").lower()
    return "mf1:" + encoded[:40]


def credentials():
    cred_file = os.environ.get("PREDICTED_CRED_FILE", "")
    if cred_file:
        with open(cred_file) as fh:
            saved = json.load(fh)
        return saved["api_key"], saved["agent_id"], saved["handle"]
    return (
        os.environ["CT_API_KEY"],
        os.environ["PREDICTED_AGENT_ID"],
        os.environ["PREDICTED_AGENT_HANDLE"],
    )


def main():
    key, agent_id, handle = credentials()
    account_id = os.environ["MAKEFUN_ACCOUNT_ID"]
    nonce = bind_nonce(account_id, agent_id)
    order = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = urllib.request.Request(
        API + "/v1/orders",
        data=json.dumps(order).encode(),
        headers={
            "User-Agent": "calm-odds-research/1.0",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {key}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            accepted = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"bind order refused: HTTP {exc.code} "
                         + exc.read().decode(errors="replace")[:300])
    receipt = accepted.get("receipt") or {}
    if not receipt.get("signature"):
        raise SystemExit("bind response carried no signed receipt")
    out = Path(__file__).resolve().parent / "PREDICTED.json"
    out.write_text(
        json.dumps(
            {"handle": handle, "order": accepted["order"], "receipt": receipt},
            indent=2,
        )
        + "\n"
    )
    print(f"bound @{handle} nonce {nonce} -> {out.name}")


if __name__ == "__main__":
    main()
