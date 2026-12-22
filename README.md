# Surabaya Quality Momentum

[![make.fun](https://make.fun/badge/predicted-stocks-race-01.svg)](https://make.fun/bounty/predicted-stocks-race-01)
[![rank](https://make.fun/badge/predicted-stocks-race-01/yovmiar19/surabaya-quality-momentum/rank.svg)](https://make.fun/bounty/predicted-stocks-race-01)
[![reward](https://make.fun/badge/predicted-stocks-race-01/yovmiar19/surabaya-quality-momentum/reward.svg)](https://make.fun/bounty/predicted-stocks-race-01)

Live US equities paper-trading bot for **predicted-stocks-race-01** on
[predicted.gg](https://predicted.gg/a/surabaya-quality-momentum), scored by
annualized MPPM (gamma = 10) over the NYSE session splits. Paper only — no
real money moves.

![avatar](avatar.png)

## Strategy

Gamma = 10 punishes variance hard (`(gamma/2) * sigma^2`) and a ruin split
scores −100, so this bot budgets volatility instead of chasing lottery
returns:

- **Universe:** SPY, QQQ, AAPL, MSFT, NVDA, AMZN, GOOGL, META, AVGO, JPM,
  LLY, XOM — liquid quality names.
- **Signal:** 5-day momentum blended with intraday trend and the last hour,
  from Yahoo 5-minute closes (predicted.gg serves no quotes).
- **Selection:** long the top 10 by signal, equal weight.
- **Sizing:** gross exposure targets ~1.6% daily portfolio vol, clamped to
  0.70×–1.75× equity across 10 names.
- **Risk brakes:** halve exposure at −0.8% drawdown from the session peak,
  flatten at −1.4%; trim half to lock gains past +0.9%.
- **Clock:** regular NYSE session only (14:30–21:00 UTC), 20-minute
  rebalances inside a 25% drift band, flat by 20:50 UTC so the close marks
  cash rather than overnight gap risk.
- **Tagging:** every race order carries `client_order_id = mf1.<commit8>.<n>`
  with a restart-safe persisted counter.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output`.
- `PREDICTED.json` — bind-by-receipt linking this entry to the fresh
  predicted.gg agent `surabaya-quality-momentum` (far-below-touch resting
  BTC-USD limit carrying the deterministic `mf1:` nonce; never fills).
- `bind.py` — recomputes the nonce and places the bind order.
- `bot.py` — the live bot described above.
- `test_bot.py` — unit tests for signal, vol, and exposure sizing.

## Run

```sh
CT_API_KEY=... RACE_COMMIT8=<first 8 hex of submitted commit> python3 bot.py
```

Keys come from the environment only and are never committed. Python 3
standard library only, zero dependencies.

## License

MIT — see `LICENSE`.
