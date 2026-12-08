# Pump.fun 6H Paper Bot Sprint — Launch Sniper

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/competitions/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/janiyabautista613/pump-fun-6h-paper-bot-sprint/rank.svg)](https://make.fun/competitions/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/janiyabautista613/pump-fun-6h-paper-bot-sprint/reward.svg)](https://make.fun/competitions/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

A deterministic paper-trading bot for make.fun's `pumpfun-replay` template
(`pumpfun-forward-6h`, ranked by `net_pnl`). Paper money only — no real funds
are traded. Entry for the competition
[Pump.fun 6H Paper Bot Sprint: Free Entry, Top 3 Win](https://make.fun/competitions/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8).

## Strategy

Measured on the kit's 24h dev window (1,222 coins) instead of assumed:

- **After the replay's 2-slot fill lag, momentum entries lose.** Buying a coin
  that already ran 20% means buying the crowd's exit; dip-buying loses too.
  The only entries near breakeven are *launch* entries: buying in a coin's
  first 3 slots, once its real reserves reach 0.3 SOL, so the 1%-of-reserves
  size cap still allows a counting (≥ 0.01 SOL) buy.
- **The core is cheap and fast.** One 0.10 SOL buy per coin, sell everything
  at +15%, cut at −12%, never hold past 10 slots, and leave at once when the
  creator sells (a creator dump is the classic rug tell). The buy takes
  whatever fill the launch gives it — refusing a fill that jumped in the
  latency only rejects the hottest coins, which are the trade.
- **Anti-rug filters:** skip a launch whose creator already sold, skip one
  bundled by more than 5 distinct non-creator buyers in its first slots, and
  never chase a coin already 10% off its young peak.
- **Bookkeeping that matters:** a sell already in flight is never doubled,
  and only a fill may shrink a tracked position — adjusting on send and again
  on fill double-counts and re-fires the exit logic on a fresh book.

## Local backtest (dev window, `grade-local --driver process`)

| version | net PnL | round trips | notes |
| --- | --- | --- | --- |
| momentum v1–v3 | −0.36 / −0.07 / −0.64 SOL | 39 / 13 / 108 | momentum entries bleed after fill lag |
| sniper v4 (ride) | −0.47 SOL | 251 | launch entries + 30% rider |
| sniper v5 (ride, age ≤3) | −0.53 SOL | 281 | earlier entry, wide slippage |
| sniper v6 (sell-all at TP) | **−0.45 SOL** | 342 | best: gap-ups still captured, one less order per trade |
| v7 (TP+12/SL−10 + creator-buy filter) | −0.65 SOL | 343 | tighter exits + filter both hurt in reality |
| v8 (TP+12/SL−10) | −0.51 SOL | 342 | confirms TP+15/SL−12% is better |

The dev window is a hard regime — even the kit's own pilot baselines lose
(momentum −9.6 SOL, reversion −3.9 SOL, sniper −0.49 SOL, equal-weight
−0.02 SOL on 5 coins). This entry is built to lose the least per trade
(−1.33 mSOL) while keeping the guardrails (342 counting round trips on dev,
max drawdown 6.1%) and to catch gap-up runners when the final 6h window
turns kinder.

## Layout

- `main.py` — the bot (Python 3.13, standard library only). Run by the
  grader as `python3 -P -s /bot/main.py` with `PYTHONHASHSEED=0`.
- `vendor/makefun_bot.py` — the kit's `agent-fun/replay/v2` protocol shim
  (copied from the kit's SDK, unchanged).
- `LICENSE` — MIT.

## License

MIT — see [LICENSE](LICENSE).
