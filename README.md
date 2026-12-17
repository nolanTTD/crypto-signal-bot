# Crypto Signal Research

**Wallet research and forward paper experiments; live trading is not implemented.**
The Render service is deployed with persistent storage. Its current readiness and
actual counts must be checked using authenticated `/status`; process health alone
is not evidence that collection or strategy research is succeeding.

Python 3.11+; standard library only. No private wallet, exchange credentials,
account holdings, deposits or withdrawals are needed for this research service.

## Run and test

```sh
python -m unittest discover -s tests -v
python bot.py status
python bot.py quote SOL
python bot.py import-trades decoded_trades.csv
python bot.py rank
python service.py
```

The manual paper ledger is separate from the hosted wallet-following and market
paper experiments described below. Coinbase bid/ask is public reference data,
not Crypto.com executable pricing.

## Hosted configuration

Start: `python service.py`. Build: `python -m unittest discover -s tests -v`.
One paid Render instance, with a 2 GB disk mounted at `/var/data`.

Set directly in Render Environment settings:
- `HELIUS_API_KEY`: private Helius credential. Never paste it into chat or Git.
- `STATUS_TOKEN`: long random private token for `/status`.
- `DISCOVERY_ENABLED=true`: enable bounded discovery if no explicit roster is set.
- Optional `WATCH_WALLETS`: comma-separated public addresses, maximum five;
  overrides automatic discovery and must contain only research candidates.

Without a mounted disk or key the collector waits. Public `/health` is a
process-only check; `/status` requires `Authorization: Bearer <STATUS_TOKEN>`.
There is no public portfolio, wallet list, control endpoint or trading API.

## Discovery and screening

`discovery.py` samples recent finalized history for the canonical wrapped SOL
and Circle USDC mints. These are narrow, incomplete discovery samples, NOT an
exhaustive DEX or full-market scan. Successful SWAP fee payers become candidates;
fee payers may be routers, relayers or bots and are not automatically identified
as traders. Source transactions and selection time are retained in SQLite.

The first five research candidates are frozen into a roster, selected by observed
swap count, NOT by future profits. Two seed-history requests run at most daily;
each roster wallet gets at most one 100-transaction page hourly. Normal operation
uses at most 122 history requests/day (2 + 5*24), excluding manual restarts and
invocations. Check actual credit consumption in Helius. No upgrades are automatic.
This initial cadence validates data and is not suitable for instant copy trading.

`helius_feed.py` deduplicates raw transactions and checkpoints history. An initial
bounded snapshot is never labelled full history. Subsequent capped scans report
gaps and preserve the cursor if they fail to reach it. Very active wallets can
outgrow the scan budget and must not be used for signals in that condition.

Reports under authenticated `/status` include:
- Candidate addresses and counts of conservatively decoded swaps.
- Matched sell fills and sample gross realized PnL in **USDC units**, not USD.
- Reasons for skipping history items and blocking qualification.

Only simple two-token native-USDC swaps with wallet-owned transfer legs are
decoded. Native SOL, ambiguous extra legs, failed transactions and transfers are
rejected. Gross sample PnL excludes network fees, copy delay, spread and slippage;
USDC is not assumed exactly equivalent to USD. Unknown cost basis is flagged.
Every candidate remains unqualified because history, ownership, independent-owner
clustering, token availability, costs and forward performance are not verified.
Reports cannot automatically authorize or enable trading.

## Manual paper engine

`bot.py` accepts normalized CSV fields:
`id,wallet,asset,side,quantity,price,fee,occurred`.
Amounts are USD for this separate manual engine. IDs must uniquely identify fills;
assets should be chain + mint/contract. Occurred timestamps are UTC Unix seconds;
observed timestamps are recorded at ingestion. Transfers are not fills.

The paper executor uses bid/ask with illustrative 0.6% fees and 0.1% slippage each
side (NOT verified Crypto.com costs), quote freshness/spread checks, a $100
position cap, maximum three positions, no shorts, no leverage, transactional
locking and duplicate order protection. These are research defaults, not approved
live limits. Consensus uses a preselected address roster, not verified owners.

## Remaining work

- Validate live provider responses, API credits, retained evidence and restart recovery.
- Broaden discovery to verified liquidity pools and screen infrastructure/bot activity.
- Complete inventory histories, robust trade decoding and independent-owner detection.
- Map contracts to currently available Crypto.com tokens and liquidity constraints.
- Accumulate and evaluate forward paper results against the separate benchmarks.
- Test new-data performance after realistic execution costs and adverse scenarios.
- Separately review and approve a live mandate only if supported by results.

## Security and provenance

The repo is public. Credentials and runtime databases must never be committed.
All public HTTP endpoints omit sensitive details. API URLs containing keys and
third-party error strings are suppressed from logs. Trading, funding, transfers,
withdrawals and bank operations are not implemented.

No third-party code copied. Architecture references reviewed:
- https://github.com/crypto-com/crypto-agent-trading
- https://github.com/Kelows/million

API/schema references:
- https://www.helius.dev/docs/api-reference/enhanced-transactions/gettransactionsbyaddress
- https://help.circle.com/support/en/usdc-supported-blockchains-minting-redemption-faqs?id=kb_article_view&sysparm_article=KB0010590
- https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-ticker

Helius labels Enhanced Transactions as legacy; keep that adapter isolated for
migration. No wallet-performance or profitability claims have been verified.


## Decoder and resumable history update

Native SOL swaps now use explicit outer `events.swap` inputs/outputs with verified
wallet ownership fields and exact lamport/decimal conversion. Nested route swaps
are not counted again; ambiguous, missing-owner and malformed events are rejected.
SOL-quoted and USDC-quoted cost basis/PnL remain separate. These are gross samples,
not net performance or USD returns. Token-only fallback remains conservative.

Gap scans now persist target, newest boundary and before-signature in a separate
SQLite table. Later hourly cycles resume the unfinished page range instead of
repeatedly fetching the newest page. Advancing the completed head is atomic with
page storage. No extra requests or paid-plan changes are introduced. Catch-up
can still take time and busy wallets can still outrun the budget; pending scans
and incomplete coverage remain blockers to using a wallet as a signal.


## Forward wallet paper experiment

Enabled on the hosted service with `PAPER_ENABLED=true`.
This never calls a live order API. No Crypto.com trading key is needed.
The existing persistent disk holds a separate `forward_paper.sqlite3` ledger.
First activation skips every existing research row, then checks new rows and
public Coinbase SOL/USD reference prices once per minute. Collection still runs
hourly within the existing request budget; this is not instant wallet following.

Only freshly decoded SOL/USDC buys and sells are eligible (transaction age at
most five minutes, after activation). Other tokens, old history, duplicate
signals, invalid prices, wide spreads, and unhealthy or incomplete collection
are rejected. With busy wallets and the current collection budget, the experiment
may produce no fills. There is no promise of profitability or qualified wallets:
these are experimental candidate-wallet signals and independent reference prices,
not Crypto.com execution or evidence that the wallet is profitable.

Simulation rules: $1,000 starting cash, $50 all-in entries, one SOL position,
0.6% fee and 0.1% adverse slippage on each side. A matching source-wallet sell,
5% price stop, 8% price target or 24-hour hold closes the position. Entries halt
at equity of $950 or less. Exits still run if collection fails, provided quotes
are valid; outages can delay exits. No leverage or shorts. Costs are assumptions,
not verified Crypto.com quotes. USDC signals map to a USD reference experiment.

Authenticated `/status` reports activation, last tick, cash, liquidation equity,
fill count, open position count and decision reasons. Public `/health` only
confirms the process is running. Diagnostics identify stage and sanitized error
codes plus disk space; they do not print provider URLs or credentials. A low-disk
guard stops collection below 32 MiB free without deleting retained evidence.
Individual wallet failures are isolated; malformed transactions fail closed.
The hosted collection failure cause remains unconfirmed until diagnostics run.

Validation: `python -m unittest discover -s tests -q`. Fixture-based tests cover
forward activation, fees, duplicate prevention, restart recovery, stale quotes,
source-wallet ownership, malformed data and exits during feed failure. Fixture
results are software checks, not market performance.


## Recent coverage collector repair

The hourly research worker now reserves at most five provider calls durably per
UTC hour, even across restarts. Up to four calls refresh least-recently-checked
wallet heads; one resumes a rotating legacy history gap. When no legacy gap
exists, all five calls refresh heads. This preserves the prior hourly request
budget; existing daily discovery calls are unchanged. It does not provide
instant following, and busy wallets can still exceed a 100-row recent window.

Each recent lane establishes its own baseline without editing legacy history
checkpoints. Only a later newest-page response containing the prior recent head
can produce signal evidence. Non-overlap, errors and initial snapshots produce
no signals. Non-overlap re-anchors for subsequent windows and increments a
persistent missed-window counter; that missing period is never called complete.
No previous research rows become paper signals. Proven rows enter a separate
`recent_signals` queue atomically, oldest first within each provider page.

The paper loop consumes that queue, preserving its ledger, activation time,
position limits, SOL/USDC allowlist, five-minute maximum signal age and quote
checks. It no longer requires every wallet's historical sweep to finish. A
proved recent window can supply experimental paper signals while other wallets
or older history remain incomplete. Such coverage is not full history or wallet
profitability qualification. Source signals from unproven pages never reach
this queue; stop/target/time exits remain independent of feed health.

`research_cycle` now reports recent checks, latest transaction timestamps,
covered recent wallet counts, reserved request counts and retained history gaps.
An inactive wallet's old latest transaction timestamp alone does not mean a
failed poll. `paper_cycle` identifies its proof source and decision counts.
Prior sections requiring global history catch-up describe the superseded gate.
Deploying this update starts new recent baselines; it may still make no trades
if no fresh eligible signal arrives at the deliberately limited polling rate.

## Independent market paper comparison (December 3, v1)

With `PAPER_ENABLED=true`, a separate one-minute worker records public Coinbase
SOL/USD bid/ask quotes and runs two price-only strategies. This does not replace
the wallet experiment or qualify its wallets. No exchange account or trading key
is used. The existing wallet ledger remains intact; this comparison persists in
`/var/data/market_paper.sqlite3` on the existing disk, with no plan upgrade.

Each strategy starts with its own $1,000 **virtual** cash, $50 all-in entries,
one SOL position, 0.6% fee and 0.1% adverse slippage each side. Those cost assumptions
match the wallet test. Buys use the current ask plus slippage, sells use current
bid minus slippage; equity includes estimated exit costs. A 5% price stop, 8%
price target or 24-hour maximum hold closes a position. Entries stop at $950
equity and require a 30-minute cooldown after closing. No leverage or shorts.

Rules are fixed before forward activation, not optimized against recent prices:

- `momentum_v1`: price exceeds every prior sample in the 30-minute window by at
  least 0.1%, with at least a 0.5% rise over ten observations (about ten minutes).
- `dip_recovery_v1`: the prior ten-observation low is at least 1.5% below the
  prior 30-observation average; current price rebounds at least 0.3% from that
  low while still below that average.

Both need 31 forward samples spanning at least 30 minutes, without sample gaps
over 150 seconds. No historical replay or forced opening trade. An outage resets
entry warmup; risk exits still run on the next valid quote. Quotes must advance,
be at most 30 seconds old, and have at most 1% spread. Duplicate minute buckets
cannot trade again after a restart. Outages and one-minute polling can delay
fills and exits; this is not a tick-level or guaranteed stop execution model.

`market_paper_cycle` and protected `/status` report per-strategy fills, closed
round trips, cash, liquidation equity, realized/net PnL, actual simulated fees,
maximum observed drawdown and last decision. Quote time and continuous warmup
samples distinguish readiness from a running loop. Error logs are sanitized.
Performance remains unproven until forward observations accumulate. Separate
cash and fee-adjusted buy-and-hold benchmarks start on the first valid quote;
the buy-and-hold benchmark is fully invested, unlike the small strategy position.
Public Coinbase references and assumed costs do not establish Crypto.com fills.


## Cross-venue spot-arbitrage paper experiment (v1)

The arbitrage worker is a separate paper-only ledger at
`/var/data/arbitrage_paper.sqlite3`. It reads public top-of-book data for
`SOL-USDT` on Coinbase and `SOL_USDT` on Crypto.com Exchange. Crypto.com’s
public book endpoint exposes bids and asks; neither venue account access, API
keys, transfers, or order endpoints are used. USD and USDT are normalized only
as a paper accounting unit; this is not a claim that they can be exchanged at
par in production.

The simulator pre-positions half of the $1,000 virtual capital as quote cash
and half as SOL inventory at each venue. A trade requires buying the cheaper
ask and selling the more expensive bid at the same cycle, with enough cash and
inventory already on the corresponding venues. It never shorts, borrows,
transfers between venues, or forces a first trade. Each completed pair counts
as two simulated fills and one closed round trip; depleted inventory is
reported as a blocker rather than silently rebalancing.

The frozen v1 assumptions are $50 maximum notional, 0.6% fee per leg, 0.1%
adverse slippage per leg, a 0.25% minimum net edge after those costs, 30-second
quote age, at most 1% top-of-book spread, and a 30-second cooldown. These are
research assumptions, not the user’s Crypto.com fee schedule. A running worker
is software health only: `arb_signal` and an actual two-leg ledger row are
required before calling anything a simulated fill. A positive paper result
would still not prove transfer speed, order-book depth, execution priority,
withdrawal availability, tax treatment, or live profitability.

`arbitrage_paper_cycle` reports both quote ages, the last decision, simulated
fills, closed round trips, fees, equity change from the separate $1,000 account,
drawdown, venue balances, and unresolved errors. The prior wallet-following
and momentum/dip ledgers remain separate controls; their results are not
combined with arbitrage.
