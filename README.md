# Streamlit scorecard pipeline

[![CI](https://github.com/ItsTheBravo/streamlit-scorecard/actions/workflows/ci.yml/badge.svg)](https://github.com/ItsTheBravo/streamlit-scorecard/actions/workflows/ci.yml) [![Runs from a clean clone](https://github.com/ItsTheBravo/streamlit-scorecard/actions/workflows/run-from-clone.yml/badge.svg)](https://github.com/ItsTheBravo/streamlit-scorecard/actions/workflows/run-from-clone.yml)

Python and Streamlit code that reads KPI data from Power BI semantic models (DAX over the REST API) and SQL Server,
lays it out as a weekly scorecard deck, and exports it to PDF and PowerPoint. This is an anonymised copy of a real work
project: client, retailer, brand and vendor names are placeholders (brands are BRANDA to BRANDD; PFS is the previous
field-visit system), there is no data, and every workspace and dataset ID
has been removed and replaced with environment variables.

![Weekly summary page rendered from synthetic data](docs/img/scorecard-weekly-summary.png)

![Trend page rendered from synthetic data](docs/img/scorecard-trend.png)

*Both pages are produced by the app's own layout and PDF-export code from invented, seeded data (`py scripts/make_demo_screenshots.py`); no figure comes from a client. Chart.js 4.6 (MIT) is vendored in `files/vendor`.*

## Problem

The weekly scorecards for a client were built by hand each Monday and took about 16 hours (timed). I started it on my own initiative to produce the same decks from the source data without changing what any metric means.

## Approach

- `app.py` and `streamlit_app.py`: Streamlit front ends for picking a workspace and semantic model, running the KPI
  queries and previewing the result.
- `data_layer.py`, `sql_source.py`, `legacy_sql.py`, `availability_source.py`: queries against Power BI semantic models
  and SQL Server (any installed ODBC driver, falling back to the Windows built-in one).
- `deck_contracts.py`, `layout_engine.py`, `report_profiles.py`: each deck's pages are declared as contracts and laid
  out by a layout engine, rather than hand-built each week.
- `export_pdf.py`, `export_pptx.py`: the same layout exported to PDF (HTML rendered with Playwright/Chromium) and
  PowerPoint.
- `auth.py`: silent Microsoft sign-in with a per-user token cache (MSAL); no passwords or secrets in code.

## Result

Used in production since October 2026 as the preview and rules layer for the scorecard builder (see the `scorecard-builder` repo): 6 automated weekly cycles to date. Hands-on time fell from about 16 hours a week to about a minute of review. The original suite has 477 passing tests; this copy runs 273 and skips 54 that need private client assets, reference data or real dataset IDs (listed in `tests/needs_private_inputs.txt`).

## How to run it

You need Git and Python 3.12.

**Windows (PowerShell)**
```powershell
git clone https://github.com/ItsTheBravo/streamlit-scorecard.git
cd streamlit-scorecard
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt pytest
python -m playwright install chromium
python -m pytest -q
```
If PowerShell blocks `Activate.ps1`, skip it and type `.venv\Scripts\python` in place of `python`.

**macOS**
```bash
git clone https://github.com/ItsTheBravo/streamlit-scorecard.git
cd streamlit-scorecard
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt pytest
python -m playwright install chromium
python -m pytest -q
```

That runs the test suite (in CI: 273 pass and 54 are skipped because they need client assets that aren't in this copy), including real Playwright renders of the PDF export. The app itself (`streamlit run app.py`, after copying `.env.example` to `.env` and filling in your own workspace and dataset IDs) needs your own Power BI semantic models and SQL source; there is no sample data in this copy. The `run-from-clone` workflow runs these steps on Windows and macOS whenever this section or the requirements change.

## Guardrails

- No credentials or IDs in code: IDs come from environment variables (see `.env.example`); sign-in is interactive and
  cached per Windows user.
- Queries only: its Power BI calls are DAX `executeQueries` reads and its SQL is SELECT-style.
- The weekly SOP, store and rep lists, and the client's slide templates are not included.

## What this proves

- Python data plumbing against two source types: Power BI semantic models (DAX over the REST API) and SQL Server.
- A declarative page layout: each deck's pages are declared once as contracts, and the same layout is exported to both PDF and PowerPoint.
- 273 automated tests, including real browser renders of the PDF export, run in CI on every push to main and every pull request.

Built with GitHub Copilot and Claude Code.
