# Washout Rider — Solana 1H paper bot

[![make.fun](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/kongfuchongerhao/sol231-gap/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/kongfuchongerhao/sol231-gap/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)

Causal washout / trend-rider for the make.fun `solana-bars-1h` template.
Capitulation bars that get reclaimed trigger entries; a 12/48 EMA gate
keeps the bot riding recoveries instead of catching knives. Position
size scales inversely with realised hourly volatility, turnover only
fires when the expected edge clears a 0.6% friction hurdle plus pool
impact, and an equity drawdown brake halves exposure past 8% and
flattens past 15% with a 24-bar cooldown. Point-in-time throughout:
bar k decisions use bars up to k, fills land at k+1 open.

Entrypoint: `main.py` (Python, standard library only) on the vendored
`vendor/makefun_bars.py` shim.
