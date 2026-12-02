# DAX Executive Pay

Interdisciplinary project (IDP), Chair of Financial Accounting, TUM. One harmonised panel of
management-board compensation — DAX and MDAX 2006–2021, DAX 40 2022–2024 — with an analytical
dashboard on top: pay trends, company and executive pages, a peer benchmark, pay prediction, red
flags, an LLM assistant and a form for adding data. What is still open: [`ROADMAP.md`](ROADMAP.md). Data and
its issues: [`docs/data.md`](docs/data.md).

## Run

Needs Python ≥ 3.10 with [uv](https://docs.astral.sh/uv/), and Node 20.19+ or 22.12+. The raw
files must be in `data/raw/` (git-ignored; copy them from `../Compensation Data/`).

```bash
cd backend && uv sync && uv run uvicorn app.main:app --reload   # API on :8000
cd frontend && npm install && npm run dev                        # dashboard on :5173
```

The first start builds the panel from the Excel/CSV files (~10 s) and caches it in `data/cache/`;
the peer benchmark (~20 s), the pay prediction (~2 min) and the red flags (seconds) are then
computed in the background and cached next to it. All rebuild whenever a file in `data/` or the backend code changes, and
after every row saved with **+ Add data**.

The assistant needs an LLM: copy `backend/.env.example` to `backend/.env` and add an OpenAI or
Morpheus key, or run a local Ollama model ([`docs/assistant.md`](docs/assistant.md#configuration)).

**Sign-in** is off until `SECRET_KEY` is set: locally every visitor is an admin. With it on (it
also needs `DATABASE_URL` and `ADMIN_USERS`), every page and API route needs a signed-in user, and
only admins can add data, mark feedback as done and manage accounts; users post at most 5 feedback
posts a day. Nobody registers: admins make accounts on the **Accounts** page (username, password,
role) and send the details to the person themselves; the sign-in page tells visitors without an
account to write to Lino or Erin. For a forgotten password an admin sets a new one (the old
sessions end); admins also change roles and remove accounts (signed out within a minute). People
cannot change their own password. The first admins are the usernames in `ADMIN_USERS`, fixed on
the server: each gets an account at startup, and one without a password finds a one-time link in
the server log (`Choose the password of admin …`). Passwords are scrypt hashes in Postgres; the
session is a signed, http-only cookie for 7 days (`backend/app/auth.py`).

**On a phone on the same Wi-Fi:** start the dashboard with `npm run dev -- --host` and open the
Network URL it prints in Safari or Chrome. The Vite dev server forwards `/api` to the backend, so
the backend can stay on `127.0.0.1`. The panel is confidential, so use a network you trust, and
turn sign-in on or start the backend with `READ_ONLY=1` to switch off the write routes of
**+ Add data**.

**Hosted (Railway):** one service built from the `Dockerfile` (settings in `railway.json`) plus a
Postgres with `DATABASE_URL=${{Postgres.DATABASE_URL}}`, and `SECRET_KEY` and `ADMIN_USERS` (the
image refuses to start without sign-in). Deploy from the repo root with `railway up --no-gitignore`
(uploads the git-ignored `data/raw/`). A deploy goes live only once `/api/health` answers, so a
broken build leaves the previous one running. Rows saved with **+ Add data** on the hosted copy
are kept in Postgres and replayed at every start; a local backend with the same `DATABASE_URL`
writes them into your files, ready to commit ([`docs/assistant.md`](docs/assistant.md#data-entry)).

Commands:

- Data report: `cd backend && uv run python -m app.panel` lists every source found and every open issue
- Peer scorecard: `cd backend && uv run python -m app.peers`
- Prediction scorecard: `cd backend && uv run python -m app.forecast`
- Red-flag scorecard: `cd backend && uv run python -m app.redflags`
- Remuneration reports → draft rows: `cd backend && uv run python -m app.reports data/raw/2025/reports --index DAX`
  (prints what would be added and the reading accuracy on the prior year; `--save` saves the reviewed drafts;
  [`docs/assistant.md`](docs/assistant.md#how-a-report-is-read))
- Checks: `cd backend && uv run pytest` · `cd frontend && npx tsc -b && npx oxlint src`

New years, firms and datasets are added as files, not code, or row by row with the **+ Add data**
button. See [`docs/data.md` → Adding data](docs/data.md#adding-data).

## Layout

```
backend/app/sources/     one adapter per file format (legacy CSVs, DSW workbooks, rows added by hand)
backend/app/reference.py curated tables: aliases, KPI categories, overrides, attribute tables
backend/app/panel.py     builds the panel: identity, joins, overrides, totals, validation
backend/app/peers.py     peer benchmark: six peer definitions, statistics, scorecard
backend/app/forecast.py  pay prediction: fourteen models, seven pay items, backtest, what-if
backend/app/redflags.py  red flags: four rules, five detectors, planted-anomaly test
backend/app/entry.py     Add data form: tables, save with rebuild check, plausibility check
backend/app/reports.py   remuneration-report PDFs → draft rows: page choice, LLM reading, k€ mapping
backend/app/assistant.py LLM assistant: providers, tools, loop, number check
backend/app/auth.py      sign in: accounts made by admins, passwords, session cookie, roles
backend/app/main.py      JSON API, one route per dashboard view
backend/app/schemas.py   response models (mirrored in frontend/src/api.ts)
backend/tests/           pytest: panel, peers, forecast, red flags, entry, assistant, sign-in, feedback
frontend/src/views/      one file per dashboard view, the Add data dialog and the assistant
frontend/src/api.ts      response types and data hooks, mirror of schemas.py
frontend/src/charts.ts   shared chart settings (axes, colours, regime-break marker)
data/reference/          curated CSVs (in git), incl. NAICS codes per firm; data/raw/ holds the confidential files
docs/data.md             data study, how the panel is built, how to add data
docs/peers.md            peer benchmark: definitions, tests, results, references
docs/prediction.md       pay prediction: models, evaluation, results
docs/redflags.md         red flags: rules, detectors, planted-anomaly test, results
docs/assistant.md        assistant and data entry: architecture, tools, configuration, demo questions
docs/charts.md           how each dashboard chart is computed
docs/hackathon/          historical, git-ignored: review of the six hackathon projects this builds on
```

## API

Every route needs a signed-in user when sign-in is on, except `/api/auth/*` and `/api/health`.

| Route | Serves |
|---|---|
| `POST /api/auth/signin`, `/api/auth/password`, `/api/auth/logout`, `GET /api/auth/me` | sign in; choose a first admin's password with the server log's link; sign out; who is signed in and whether they are an admin |
| `GET /api/auth/accounts`, `POST /api/auth/accounts`, `PATCH /api/auth/accounts/{username}`, `DELETE /api/auth/accounts/{username}` | every account; make one (username, name, password, role); set a new password or the role; remove one (admins; roles and removal not for `ADMIN_USERS`) |
| `GET /api/summary` | headline numbers, DAX CEO pay quantiles per year |
| `GET /api/trends?scope=dax\|all` | (shown on the Overview) pay level by role, pay mix, CEO premium, opt-out rate |
| `GET /api/firms`, `/api/firms/{id}` | company list; one company's years, executives, plan design |
| `GET /api/executives?year=` | every executive in a year |
| `GET /api/people/{id}` | one executive's career |
| `GET /api/peers` | peer definitions with their scorecard, agreement, convergence |
| `GET /api/peers/verdicts?year=&role=` | every executive of a year and role under each definition |
| `GET /api/peers/compare?year=&role=&firms=&people=` | hand-picked firms and executives: each executive against those of the other chosen firms |
| `GET /api/peers/{definition}?year=&role=` | one definition: results, chosen peers, groups, model details |
| `GET /api/firms/{id}/peers` | the firm's CEOs against peers, every year and definition |
| `GET /api/design` | KPI categories, caps, ESG weights, maximum pay (2022–2024) |
| `GET /api/board` | gender and nationality mix, CEO-to-staff pay ratio, pay vs. TSR |
| `GET /api/quality` | coverage per field and year, universe, data issues |
| `GET /api/prediction` | prediction models with their scorecard per pay item, by horizon, paid-or-not |
| `GET /api/prediction/{model}?target=` | one model: predicted vs. paid, calibration, by role, misses, what it learned |
| `GET /api/people/{id}/prediction?peer_method=` | forecasts of every pay item, board, staff and peer comparison |
| `GET /api/firms/{id}/prediction` | next year's total pay for each board member |
| `GET /api/whatif?person_id=&years=&role=&index=&board=&employees=&growth=` | what-if for an executive |
| `GET /api/flags` | red-flag rules and detectors: flags per year, agreement, planted-anomaly test |
| `GET /api/flags/executives?year=&firm=&person=` | flagged executive-years with the evidence of each flag, and firm-year flags |
| `GET /api/tables`, `DELETE /api/tables/{id}/rows/{i}` | tables of the Add data form; delete a hand-entered row (admins) |
| `POST /api/rows`, `POST /api/rows/check` | save rows to one or more tables in one build (all or nothing; admins; off with `READ_ONLY=1`); check them first |
| `POST /api/extract` | text of an uploaded PDF or text file, for the assistant |
| `POST /api/rows/draft` | a remuneration report (PDF) read into draft rows: firm-year and every executive, converted to k€ and checked; nothing saved |
| `GET /api/feedback`, `POST /api/feedback` | feedback posts and their replies, newest first; post one or a reply under your name, with up to 4 photos (PNG, JPEG, GIF, WebP, 8 MB each) (5 a day, admins unlimited; also with `READ_ONLY=1`; needs `DATABASE_URL`) |
| `POST /api/feedback/{id}/done` | mark a post as done or open again (admins) |
| `GET /api/feedback/photos/{id}` | one attached photo, as the image file |
| `GET /api/chat/models`, `POST /api/chat` | assistant: models and demo questions; streamed answer |

Interactive docs at `http://localhost:8000/docs`.

## Stack

- **FastAPI + pandas**, no database for the panel: it is ~7.5k rows and fits in memory. Only the
  Feedback page's posts and the log of rows saved with Add data live in Postgres (`DATABASE_URL`;
  the tables are created on first use), and the accounts. Sign-in uses only the standard library
  (`hashlib.scrypt`, `hmac`).
  scikit-learn for the peer definitions and the prediction models; the `openai` SDK for the
  assistant (OpenAI, TUM's Morpheus and Ollama all speak its API); SQLite (standard library) as
  the assistant's read-only query copy; `pypdf` (with `cryptography` for the encrypted ones) to read reports and `pypdfium2` to
  render pages whose text garbles digits.
- **React + Vite + [Observable Plot](https://observablehq.com/plot/)**. Plot is a grammar for
  statistical graphics (bands, facets, beeswarms, heatmaps) that renders plain SVG, so charts
  take the page's fonts and colour tokens and follow light/dark mode. No UI kit, no router:
  hash URLs such as `#/companies/sap` keep every view linkable. Navigation is a sidebar on
  desktop and a drawer on phones.
