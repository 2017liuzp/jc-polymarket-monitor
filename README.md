# JC Polymarket Monitor (`绿茵风向标`)

An open-source Python quantitative football market-microstructure & cross-market calibration engine. It aggregates fixed-odds bookmakers (Pinnacle / European consensus), betting-exchange order books (Betfair / BFindex), prediction markets (Polymarket), and fundamental xG/match-history models (Dixon-Coles) into a unified pre-match signal and post-match calibration pipeline.

## Key Capabilities

- **Fundamental Goal Modeling (`modeling/dixon_coles.py`)**: Time-decayed Dixon-Coles bivariate Poisson MLE fitting from historical match data, plus exact market-implied lambda inversion across `1X2 × Asian Handicap × Over/Under` with three-market coherence diagnostics.
- **Devigging & Fair-Odds Pricing (`modeling/devig.py`)**: Shin and Power devigging for 1X2 markets, Kelly sizing, EV calculation, and Closing Line Value (CLV) tracking.
- **Exchange & Prediction-Market Microstructure (`modeling/microstructure_factors.py`)**:
  - Cross-market consensus outlier detection (Kaunitz et al., 2017)
  - Betting-exchange vs. fixed-odds bookmaker price-discovery spread (Franck et al., 2010)
  - Betfair Limit-Order-Book Imbalance (LOB OBI), active big-trade Order Flow Imbalance (OFI), bid-ask liquidity guard, commission-adjusted odds parity, and turnover pattern detection
- **Dynamic Context & Tactical Profiles (`modeling/data_fetchers/`)**: Team npxG/tactical matchup stats, fixture congestion / fatigue multipliers, and kickoff weather adjustments with local SQLite caching (`modeling/cache.py`).
- **Two-Stage Multi-Agent Analysis (`jc_polymarket_monitor.py`)**: Deterministic quantitative baseline + two-stage Gemini adversarial review (Lead Analyst Agent + Red-Team Critic Agent) with automated HTML briefing & static dashboard generation (`web_dashboard.py`).
- **Post-Match Calibration & Review (`daily_review.py`, `modeling/evaluator.py`)**: Automated ESPN / 500 score settlement, multi-class Brier Score, Log-Loss, probability calibration bins, and tag-level ROI attribution.

## Project Structure

```text
.
├── prematch_model_research.py    # Offline pre-match model comparison and walk-forward blend
├── jc_polymarket_monitor.py      # Main pre-match aggregation, signal & multi-agent briefing pipeline
├── daily_review.py               # Automated post-match settlement, calibration & ROI review
├── bfindex_csv_parser.py         # Betfair / BFindex order-book & big-trade CSV parser
├── web_dashboard.py              # Static HTML terminal dashboard generator
├── gsheets_manager.py            # Optional Google Sheets strategy archival & settlement
├── modeling/
│   ├── dixon_coles.py            # Dixon-Coles MLE & market-implied lambda solver
│   ├── devig.py                  # Shin/Power devigging, EV, Kelly & CLV utilities
│   ├── microstructure_factors.py # Kaunitz, Franck, Betfair LOB/OFI, liquidity guard & parity
│   ├── signal_engine.py          # Unified pre-match signal blending & upset alert scoring
│   ├── monitor_adapter.py        # Monitor integration, conflict alerts & HTML rendering
│   ├── evaluator.py              # Brier Score, Log-Loss & calibration-bin evaluator
│   └── data_fetchers/            # Tactical, fatigue/lineup & weather fetchers
└── tests/                        # Unit & integration test suite (29 tests)
```

## Quick Start

### 1. Install Dependencies

```bash
pip install requests gspread google-auth
```

### 2. Run Unit Tests

```bash
python -m unittest discover -s tests -v
```

### 3. Configuration (Environment Variables)

All sensitive credentials are injected via environment variables (or GitHub Actions Secrets):

| Variable | Purpose |
| :--- | :--- |
| `GEMINI_API_KEY` | Gemini API key for two-stage match analysis & daily review |
| `ODDS_API_KEY` | Optional Odds API key for European/Pinnacle odds & Kelly variance |
| `QQ_EMAIL` / `QQ_AUTH_CODE` / `TO_EMAIL` | Optional SMTP email delivery |
| `GOOGLE_SHEETS_CREDENTIALS` / `GOOGLE_SHEET_ID` | Optional Google Sheets strategy tracking |

### 4. Pre-match model research

```bash
python prematch_model_research.py
python prematch_model_research.py --out research/prematch_model_report.json
```

`prematch_model_research.py` compares frozen pre-match probabilities only: Shin-devigged Jingcai HAD, the stored Euro book, the recorded quantitative model, a fixed 25% Jingcai blend, and a walk-forward blend whose weight is chosen from earlier business dates. It also checks whether Jingcai prices the external favorite shorter than the Euro book. That is a descriptive look at the "external flow backs a side, Jingcai flow is defensive" observation. It does not retrain anything, rewrite predictions, send mail, or recommend stakes.

## License

Released under the [MIT License](LICENSE).
