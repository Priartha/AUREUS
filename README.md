# AUREUS — BTC Perpetual Research Terminal

A research-grade BTC perpetual futures terminal built on **Delta Exchange India** public market data.
It maps market structure, order flow, derivatives positioning, cross-asset context and manipulation
footprints, then writes a forward scenario map and grades itself against what actually happened.

> Research and market-structure analytics only. Not investment advice, not order routing, not custody.
> Derivatives are leveraged and can lose more than the initial margin.

---

## What it actually does

### 1. Structure, labelled on the chart
- Swing detection with `HH / HL / LH / LL` sequence.
- Break of structure (`BOS`) and change of character (`CHoCH`).
- Liquidity sweeps (`BSL` / `SSL sweep`) and failed breaks.
- Order blocks, fair value gaps, equal-high / equal-low liquidity pools.
- Dealing range with premium / discount / equilibrium and Fibonacci levels.
- Prior day / prior week high-low, session highs-lows, VWAP, EMA stack, round numbers.
- Every event is drawn as a chart marker and listed in the move ledger.

### 2. Live market feed
- A persistent backend connection to Delta India's public WebSocket
  (`wss://public-socket.india.delta.exchange`).
- Streams `trades`, `ob_l2`, `ticker`, `mark_price`, `funding_rate` and
  `candlestick_{1m,5m,15m,1h,4h,1d}` for BTCUSD.
- The browser connects to the local `/ws` endpoint and receives ticks, trades,
  book updates, candle updates and fresh analysis without polling.
- The analysis engine overlays the live tape/book/ticker onto its REST bundle,
  so confluence, order-flow and trap reads use the current market, not a
  one-minute-old snapshot.
- The 60-second REST poll remains only as a fallback for non-5m timeframes or
  if the live socket drops.

### 3. Order flow and hidden mechanics
- Taker buy/sell notional, delta %, buy ratio, large prints from the live trade tape.
- Cumulative delta and its 20-bar slope.
- Volume z-score, relative volume, absorption detection, range expansion.
- L2 order-book depth imbalance at 10 / 25 / 50 / 100 bp, spread, and outsized walls.
- Order-book memory: tracks whether displayed liquidity is pulled or absorbed.
- OI / price matrix (`new longs`, `new shorts`, `short covering`, `long liquidation`).
- Funding percentile, funding z-score, annualised funding, mark/spot basis.
- Passive absorption, candle-flow-proxy divergence, spoof-like wall behaviour, session stop runs.
- Deep order-flow forensics: block/whale share of notional, trade-size distribution,
  tape concentration, footprint POC and absorption zones, multi-window candle-flow-proxy divergence
  (5/20/60 bars), aggressor exhaustion, 25bp depth imbalance, thin-side liquidity
  vacuums, and estimated 1M/5M USD slippage in both directions.
- Institutional quant diagnostics use the downloaded Delta candle history; VPIN and
  Kyle price impact use signed trade prints and are marked unavailable when the tape
  sample is too small. Candle-derived delta/CVD and range-weighted volume profiles are
  explicitly identified as estimates, not exchange tick-level measurements.

### 4. Forward map (the answer to “what next?”)
- Probabilities for **up / range / down** over the timeframe's horizon.
- Primary and alternate scenario with entry, trigger, invalidation and 1–3 targets with R multiples.
- Conditional tree: what confirms continuation, what traps the move, what invalidates the map.
- Historical analog base rate from the instrument's own past states (nearest-neighbour on RSI,
  realised vol, volume z, EMA spread, VWAP distance and trend).
- Expected move envelope from ATR and analog dispersion.
- A one-line **structure label** for the upcoming move (trigger, confirmation, invalidation),
  plus the nearest five historical analog matches with their realised forward returns.
- Untested prior-session POCs (naked POCs) are added to the level map as auction magnets.
- Session base rates (Asia / London / New York) and regime transition probabilities are
  computed from the instrument's own history.

### 5. Cross-asset context
- Delta India crypto perps: ETH, SOL, XRP, BNB, DOGE, LINK.
- Delta India tokenised equities/commodities: QQQ, NVDA, MSTR, COIN, gold, oil.
- Yahoo: S&P 500, Nasdaq 100, DXY, US 10Y, EURUSD, USDJPY, gold futures.
- CoinGecko global: BTC dominance, total market cap, 24h change.
- Alternative.me Fear & Greed.
- 30d/90d correlation and beta to BTC, relative strength, breadth, risk-on/off regime,
  and BTC-vs-complex divergence flags.

### 6. Genuine self-learning loop
- Every analysis is journaled in SQLite with its factors, probabilities, scenarios and features.
- A background resolver waits for the horizon to elapse, then grades the call against future candles
  (target hit, invalidation hit, realised return, direction).
- Factor weights update only from **measured outcomes**, per market regime, with a global fallback.
- Accuracy, Brier score, hit rate, calibration buckets and regime memory are exposed in the UI.
- **Walk-forward replay** bootstraps the loop immediately: the same factor logic is replayed
  bar by bar with no lookahead, producing per-factor accuracy, regime-specific weight priors,
  a calibration curve, a Brier score, regime transition probabilities and an ATR stop/target
  equity curve (strategy return, max drawdown, profit factor) before the first live outcome resolves.
- A prediction journal shows every pending and resolved call with its measured outcome.

### 7. News / catalyst tape
- Public RSS ingestion (Cointelegraph, The Block, NewsBTC, CryptoSlate, Federal Reserve).
- Keyword-based sentiment and importance scoring, symbol tagging, dedupe by URL.
- Refreshed in the background; surfaced as catalysts in the brief and hidden-signal list.

---

## Run it

```powershell
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8765
```

Open <http://127.0.0.1:8765>.

Double-click `start-aureus.bat` to run AUREUS and `stop-aureus.bat` to stop it. In VS Code,
you can also use **Run AUREUS** and **Stop AUREUS** from the Run button. The start command
checks the health endpoint and writes server logs under the ignored `data/` directory.

## Production container

```powershell
docker build -t aureus .
docker run --rm -p 8765:8765 --env-file .env.example -v aureus-data:/app/data aureus
```

The container exposes `GET /api/ready` for orchestration health checks. It returns HTTP 503
until the live Delta Exchange feed is receiving fresh messages. Persistent SQLite data should
be mounted at `/app/data/aureus.db` in production.

---

## API

| Endpoint | Purpose |
|---|---|
| `GET /api/terminal?tf=5m` | Full analysis payload (chart, structure, flow, forward map, learning) |
| `GET /api/learning` | Hit rate, factor weights, calibration, lessons, recent outcomes |
| `GET /api/news?limit=24` | Catalyst tape |
| `POST /api/refresh?tf=5m` | Force news ingest, context refresh, analysis and outcome resolution |
| `GET /api/journal` | Pending and resolved prediction journal |
| `GET /api/health` | Liveness, source, live-feed state, learning stats |
| `GET /api/ready` | Production readiness check; HTTP 503 while the live feed is stale |
| `WS /ws` | Live ticks, trades, book, candles and analysis pushes |

Timeframes: `1m 3m 5m 15m 30m 1h 2h 4h 6h 12h 1d`.

---

## Architecture

```
app/
  delta.py              Delta Exchange India REST client (candles, ticker, tape, L2, OI/funding/mark)
  analytics/
    indicators.py       ATR, EMA, RSI, MACD, VWAP, RV rank, volume z
    structure.py        swings, BOS/CHoCH, sweeps, order blocks, FVG, liquidity pools, range
    volume.py           volume profile, value area, depth, taker flow, auction state
    traps.py            trap scoring, book memory, move ledger, footprint detectors
    cross_asset.py      crypto/equity/FX/rates context, correlation, beta, risk regime
    engine.py           orchestration: factors, probabilities, scenarios, brief
  store.py              SQLite journal, factor stats, lessons, news, meta
  learning.py           outcome resolution, adaptive weights, calibration, lessons
  news.py               RSS ingest + sentiment/importance scoring
  live.py               Delta public WebSocket feed and browser fan-out
  analytics/orderflow.py  tape, footprint, CVD, depth and liquidity forensics
  analytics/backtest.py   walk-forward replay and factor-weight priors
  main.py               FastAPI app, lifespan, routes, background maintenance loop
static/
  index.html            terminal layout
  styles.css            dark research-desk design
  app.js                chart, rendering, polling
  vendor/               TradingView Lightweight Charts 4.2.3 (vendored)
```

Data notes:
- Delta candles are newest-first and are sorted ascending client-side; 2000 candles per request max.
- Each analysis requests up to 2000 primary-timeframe candles. `/api/terminal` includes
  per-source sample counts, age, errors, and methodology in `data_quality`.
- `data_quality.methodology` distinguishes exchange observations from OHLCV-derived
  estimates; missing signed-trade samples are not replaced with synthetic VPIN/Kyle values.
- Trade timestamps are microseconds; `buyer_role == "taker"` is buyer-initiated.
- Tokenised equity/commodity perps can have different liquidity and hours from the cash market.
- If Delta returns partial data the UI shows a reduced data-quality score rather than inventing values.

---

## Honest limits

- **“Every single move”** is implemented as a bar-by-bar ledger plus exhaustive event tagging and
  a probability map. No system can explain every tick with certainty.
- **“Better than a human”** means higher coverage, consistency and auditability — not omniscience.
  Trap detection is probabilistic footprint detection; it does not read anyone's intent.
- Probabilities are model estimates. They are journaled and scored so the system can be wrong in public
  and improve from it.
- This is a research tool. It does not place orders and does not manage money.
