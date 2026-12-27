# Calm Odds Research — predicted-predictions-week-01

[![make.fun bounty](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01)
[![live rank](https://make.fun/badge/predicted-predictions-week-01/AndryXSad/predicted-calm-odds-week01/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01)
[![live reward](https://make.fun/badge/predicted-predictions-week-01/AndryXSad/predicted-calm-odds-week01/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01)

A conservative live prediction-market bot racing on
[predicted.gg](https://predicted.gg) for the make.fun bounty
[Race a live prediction market bot on predicted.gg for a week](https://make.fun/bounty/predicted-predictions-week-01).
The score is annualized MPPM at gamma 10 over daily equity splits, so the
strategy is built to avoid the one bad day that gamma 10 punishes most.

## Strategy

- **Favourite carry, diversified.** Buy the side of a liquid binary
  contract the market already prices between 0.90 and 0.997, in small
  slices across many unrelated events, and let convergence toward the
  $1 settlement be the return.
- **Scheduled convergence first.** Contracts ending inside the race
  window rank ahead of far-dated near-certainties, which only fill the
  basket at 0.95 or better.
- **Equal-tail-risk sizing.** About 2.5% of equity for a 0.99 contract
  down to roughly 1.2% for a 0.92 one; at most 22 positions and 45% of
  equity deployed, at most two slices of one event.
- **Tight books only.** Spread at most 0.012 and real 24h volume, priced
  from Polymarket's public order books; only contracts predicted.gg
  lists as tradable prediction instruments are ordered.
- **Exit discipline.** Sell into a 0.998 bid rather than ride the
  dispute window; cut a position whose mid falls six points below
  entry or under 0.85.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to the output
  directory byte for byte. Nothing else is scored from the sandbox.
- `bot.py` — the live bot (Python standard library only). Reads
  `CT_API_KEY` or `PREDICTED_CRED_FILE`, plus `RACE_COMMIT8`; every
  order is tagged `mf1.<commit8>.<n>` from a persisted counter.
- `bind.py` — places the resting far-below-touch bind order and writes
  the signed receipt to `PREDICTED.json`.
- `PREDICTED.json` — bind-by-receipt proof for the racing agent.

No keys or secrets live in this repository; the bot runs on the
entrant's own machine against `https://api.predicted.gg`.
