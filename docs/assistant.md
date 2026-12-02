# Assistant and data entry

> Ask the panel a question in plain language and get an answer whose every number comes from
> the backend; add a missing executive-year from the dashboard and have the charts, the
> forecasts and the assistant pick it up.

Code: `backend/app/assistant.py`, `backend/app/entry.py`, `backend/app/sources/manual.py`;
views: *Assistant* (`#/assistant`), the **Ask the assistant** side panel on every page (same
conversation), and the **+ Add data** button in the navigation. The pay prediction the assistant
uses is documented in [`prediction.md`](prediction.md).

## Architecture

```
Browser ── Assistant view ──POST /api/chat (JSON lines)──▶ assistant.py ──▶ LLM (OpenAI API:
        ── + Add data ──────POST /api/rows ─────────────▶ entry.py          OpenAI, Morpheus, Ollama)
                                     │                                      │ tool calls
                                     ▼                                      ▼
                       data/raw/manual/*.csv                 find · sql · api · check_row · docs ·
                       data/reference/*.csv                  propose_rows · chart (plain Python over
                                     │                        the same objects as the dashboard)
                                     ▼
              panel.build() ◀── sources/manual.py      caches dropped, rebuilt in the background
```

One process, no new services, three small dependencies (`openai`, `pypdf`, `python-dotenv`). The
LLM never sees raw files and never does arithmetic: it picks tools, the tools compute, the LLM writes the sentence.

| Decision | Choice | Why / rejected alternative |
|---|---|---|
| Agent shape | One tool-calling loop (ReAct, Yao et al. 2022), at most 8 tool rounds per question | Multi-agent set-ups or a router model add latency and failure modes; the LLM choosing between `sql` (past) and the prediction routes (future) *is* the router. No LangChain: the loop is shorter than its set-up. |
| LLM access | `openai` SDK; a model is `provider:model_id` (`openai:gpt-5-mini`, `morpheus:google/gemma-4-31B-it`, `morpheus:cyankiwi/Qwen3.8-Flash-Next-AWQ-INT4`), keys in `backend/.env` | Same pattern as the NLP lab's review pilot (`services/providers.py`): every provider speaks the OpenAI API, so a provider is a base URL and a key. |
| Past questions | `sql`: one `SELECT` on an in-memory SQLite copy of the panel, the peer results, the live forecasts and the model scores, with `median()` and `quantile()` aggregates | Questions are open-ended, and SQL is what LLMs write best. SQLite is in the standard library. Read-only three times over: `PRAGMA query_only`, an authorizer that allows only reads, a step budget against runaway queries; at most 200 rows back. |
| Project rules in SQL | A view `pay` (full-year executives, total ≥ 100 k€) and the rules in the instructions; the index column is `stock_index` (`index` is an SQL keyword every model tripped over) | Free SQL can forget `full_year` or mix universes across 2021/22; the view makes the right query the easy one. |
| Everything the dashboard shows | `api(path, params)` calls any `GET /api/…` route in-process; the route list with parameters comes from FastAPI's OpenAPI schema | A new dashboard route is available to the assistant without a code change, and the assistant agrees with the dashboard by construction. |
| Names | `find` matches firms and people by normalised name (substring, then `difflib`) | Fuzzy name lookup is the only "search" the questions need. |
| Method questions | `docs` returns the two best-matching `##` sections of `docs/*.md` (not `docs/hackathon/`) | A few thousand words: matching by words is enough. |
| Number check | Every number in the answer is looked up in the tool results and the instructions, also as € million (÷ 1000), % (× 100) and % change (ratio − 1), read in English and German notation (10.6 / 10,6); years and small counts are skipped. Unmatched numbers are returned and marked in the answer | Turns "never calculates itself" from a request into a check. |
| No tool calling | If the provider rejects `tools`, the loop switches to a text protocol: the model replies with `{"tool": …, "args": …}` and gets the result back as a message | Both Morpheus models support tool calls; the fallback is for local or other models that do not. |
| Thinking | For the Morpheus models a *Thinking* control in the view, with the settings the Morpheus docs list: Gemma Off / On (`chat_template_kwargs.enable_thinking`), Qwen Off / Low / Medium / Extra high (plus `preserve_thinking` and `reasoning_effort`). Off by default; any other setting raises the token budget to 16,000. The reasoning (from the server's reasoning field or an inline `<think>` block) is shown collapsed above the answer and never sent back to the model | Off by default as in the review pilot: thinking costs time and tokens; on can help multi-step questions, and showing it makes the comparison visible. |
| Memory | Stateless backend; the browser sends the conversation, the current page (`companies/sap`, …) and the current draft | No database. "This company" means the page you are on. |
| Charts in answers | `chart(query, kind, x, y, color, title)` runs a read-only SQL query and the page draws a line, bar or dot chart with Observable Plot | The numbers come from SQL like everything else; the model only picks the encoding. |
| Adding data by chat | `propose_rows` turns pasted text or an attached PDF into a draft (any of the Add data tables, several at once) with the checks of every row; the draft appears in **+ Add data → From a document (AI)**, editable cell by cell; *Save to the data* stores it through the same route as the form | The model never writes: only the user's click saves. Asking "change the bonus to 3.1 M" makes the model redraft from the edited draft the browser sends along. |
| Output | Streamed JSON lines: each tool call with its arguments, a preview of each result, then the answer. The view lists the calls as steps that expand to the raw call and result | The user sees what the assistant is doing and can check every number against the call that produced it. |

### Vector database (Milvus etc.): not needed

Everything is a table of ~7.5k rows held in memory, and the questions are quantitative: a vector
search returns *similar text*, not the right number. The only fuzzy lookups are names, handled
by `find`; the only free text is the docs, retrieved by section. A vector store would earn its
place only if unstructured documents arrive (e.g. full remuneration-report PDFs); even then a
NumPy cosine over a few thousand chunks or `sqlite-vec` is enough. Milvus is built for millions
of vectors and needs its own server.

### Configuration

Copy `backend/.env.example` to `backend/.env` and fill in the keys you have. `LLM_MODELS` lists
the models offered in the view; models whose key is missing are shown but disabled. `LLM_MODEL`
sets the default; without it the first model with a key is used.

| Provider | Key | Notes |
|---|---|---|
| `openai` | `OPENAI_API_KEY` | GPT-5 models take no temperature; the call sets `max_completion_tokens` |
| `morpheus` | `MORPHEUS_API_KEY` (morpheus.cit.tum.de → Profile → Settings → Account; personal key, for School of Computation students and staff) | [CIT docs](https://wiki.ito.cit.tum.de/bin/view/CIT/ITO/Docs/Services/LLM%20%2F%20KI%20(Morpheus)/): Open WebUI, OpenAI-compatible under `https://morpheus.cit.tum.de/api/v1`. Models (Oct 2026): `google/gemma-4-31B-it` and `cyankiwi/Qwen3.8-Flash-Next-AWQ-INT4`, both with tool calling; the current list is at `/api/v1/models`. Still in testing; the CIT states that no request data goes to model providers. Tested 21 Oct 2026: both models call tools natively; Qwen answers in about 10 s, Gemma in about 75 s. |
| `ollama` | none | not in the default list; for a model on this machine or a chair server: add e.g. `ollama:qwen3:8b` to `LLM_MODELS` and set `OLLAMA_BASE_URL` if the server is elsewhere. Pick a model with tool calling. |

Saving rows is for admins (see the README's sign-in paragraph); everyone signed in
can chat, attach documents and see a draft, and the draft tells non-admins to pass it to an admin.
`READ_ONLY=1` (any value except empty, `0`, `false` or `no`) switches the write routes off for
everyone. `/api/chat` has no rate limit (each question costs LLM credit; only accounts admins made can ask)
and `/api/extract` reads files up to 15 MB.

## Data entry

The **+ Add data** button opens a dialog: pick a table, see its columns with type, unit, allowed
values and help, fill a row, save. The dialog lists the rows added by hand, with delete, and
the file and its CSV header.

| Table | File | Purpose |
|---|---|---|
| Executive pay | `data/raw/manual/execs.csv` | a new executive-year (e.g. 2025 from a remuneration report) |
| Firm-year | `data/raw/manual/firm_years.csv` | a new firm-year: index, employees, personnel expenses, TSR |
| Value correction | `data/reference/overrides.csv` | fix a value that is already in the panel |
| Firm alias, industry code, KPI category | the existing reference CSVs | as in [`data.md` → Adding data](data.md#adding-data) |
| Attribute tables | `data/*/tables/*.csv` | columns read from the file's header |

- Hand-entered rows use the **canonical columns** of `sources/__init__.py`; the adapter
  `sources/manual.py` reads them like any other source (regime by year, batch "Manual entry").
  The delivered legacy CSVs and DSW workbooks are never written.
- **New records only.** A firm-year another source already has is refused by the build ("Firm-year
  delivered twice"); corrections belong in *Value correction*, where they are documented.
- Every pay and firm-year row needs a `source`.
- **Each save is checked by a full panel build.** If the build fails (executive without
  firm-year, duplicate, unknown NAICS code, an override that matches no record) the file is
  restored and the build's message is shown. Same rules as hand-edited files, no second validator.
- People are linked like in any other source: by surname at the same firm, so a 2025 row for
  "Klein" at SAP continues Christian Klein's career.
- **Kept across deploys.** With `DATABASE_URL` set, each save also writes its rows to the
  Postgres table `data_change` (table, add or delete, the row, who, when), in the same
  transaction: a failed build keeps nothing. At every start, before the panel is built, the log
  is replayed onto the files oldest first: an added row is appended unless the file has it, a
  deleted row is removed if it is there. A deploy replaces the container's files with yours, the
  replay puts the hosted rows back; a local backend with the same `DATABASE_URL` writes them into
  your files, so `git diff data/reference` shows them, ready to commit. Rows are matched by
  value: a hosted row you edit by hand in the file comes back unedited next to your version, so
  correct such rows through Add data (delete, then add) or delete their `data_change` entry.
- After a save every cached result is dropped; the panel is stored at once, the peer groups and
  forecasts are rebuilt in the background (about two minutes) and the assistant's SQL copy on its
  next question. Forecasts start from each firm's latest year, so a firm with a 2025 row moves
  ahead while the others stay at 2024.

### Adding data from a document

Open **+ Add data → From a document (AI)** and attach a remuneration report (PDF, up to 15 MB):
the draft fills itself in, with the firm-year if the panel has none and one row per executive,
converted to k€ and checked, in one to five minutes. Text files and pasted figures still go to
the assistant, which also changes a draft on request ("row 2 is the CFO"). Nothing is saved
before **Save to the data**, which saves the whole draft in one panel build (all or nothing).
The Assistant's own **Attach** sends the document to the chat, as before.

### How a report is read

Code: `backend/app/reports.py`, route `POST /api/rows/draft`, and a command for a whole year:

```bash
cd backend && uv run python -m app.reports data/raw/2025/reports --index DAX
```

1. **Pages.** pypdf in layout mode keeps a table's columns aligned, so the model can tell the
   fiscal year's column from the prior year's and the target's. Where layout mode gives no text
   (RWE, Henkel 2025) the plain text is used; glyph names of fonts without a Unicode map
   (`/uni0056`, GEA 2025) are decoded; lines on more than half the pages (running headers,
   Henkel's navigation bar) are dropped. 13 of the 39 reports of 2025 are encrypted, which
   needs the `cryptography` package.
2. **Chunks.** One page is one chunk. A page scores by the words of a pay table (granted and
   owed, base salary, fringe benefits, STI, LTI, pension, T€, board titles; supervisory-board
   fees count against it) and by how dense it is in numbers. The best pages are read, up to
   40,000 characters (about 15k tokens): 6–20 of a report's 25–260 pages. A page between two
   chosen ones is read too: a table running over three pages (Henkel 2025) has a middle page of
   bare numbers. No embeddings: §162 AktG fixes the words of these tables, so keywords find them.
3. **Reading.** One LLM call over those pages transcribes, per executive, **every line** of
   the granted-and-owed table: label as printed, fiscal-year amount, prior-year amount, and a
   kind (fixed, fringe, pension, sti, sti_deferred, mti, lti, one_time, total, subtotal); plus
   the grant value of the long-term award and pension cost shown outside the table, the role
   and the dates of joining or leaving. Where no grant value was read, a **second, smaller
   call** over the pages of the grant tables (scored by other words: Zuteilungswert,
   Zielbetrag, fair value at grant, target or contractual pay) asks only for the value granted
   per executive and year.
   The model copies; it does not add, convert or decide a
   component's amount. Where the PDF's text garbles digits (fonts without a usable Unicode
   map: "2%25" or "/two.tf%/two.tf" for 2025, E.ON and Vonovia 2025), or scrambles every letter
   (no page has the words of a pay table: Beiersdorf 2025), the pages go to the model as images instead
   (pypdfium2, 110 dpi). The reply is streamed, because Morpheus' gateway ends a request after
   about five silent minutes (504), and at most three calls run at once (more time out).
4. **Converting**, in Python: numbers in German or English notation (a mark followed by three
   digits groups thousands, so no guess is needed), the unit to k€ (checked against the size
   of the base salaries: adidas' table was labelled "b" by the model), footnote marks dropped,
   lines summed by kind, days in office within the fiscal year (also for years ending in
   September), and gender, nationality and year of birth from the executive's earlier years.
   The role, too, where the model found none: many tables call the CFO only "member of the
   board" (9 of the 2025 reports, BASF among them). A deputy chair ("stellv. Vorsitzender") is
   neither CEO nor CFO unless the title names finance; the model read three of them as one.
   A member whose title names finance ("Group Finance and Controlling") is the CFO. A row without a base salary and without a
   date of joining or leaving is a former member paid for earlier years (RWE 2025) and is left
   out. A new executive counted as on the board all year is marked for a look at the start
   date (Brenntag 2025: the model read 1 January for members who joined in April and September).
5. **Checking against the printed total.** The lines must add up to the table's own §162 total
   (2 %, at least 3 k€). If they do not, or only roughly, Python drops the smallest set of
   lines that are not part of that total and makes the rest add up exactly (0.2 %): a heading
   that carries the sum of the items below it (DHL's "Mehrjährige variable Vergütung"), pension
   shown below the total (BASF), or a deduction the total leaves out (Volkswagen's pay waiver
   2025). Of several lines read as a total, the one the lines add up to counts. If the lines
   still miss the total, that executive's page is **read again** with the mismatch stated, and
   the new reading is kept only if it adds up. What still misses is marked in the draft, with
   the page to check (only a page that was read: the model sometimes gives the page number
   printed in the report). A name that the PDF's text does not contain is marked as possibly
   made up: on Beiersdorf's scrambled text the model once invented a company and its board.
6. **Mapping** (`KINDS`), so that 2025 rows mean what the 2022–2024 rows (DSW study) mean:

   | Line kind | Component |
   |---|---|
   | base salary | `fixed` |
   | fringe benefits, other fixed pay, pension items inside the §162 table | `other` |
   | cash part of the year's bonus | `sti` |
   | deferred parts of the year's bonus (shares, later years); multi-year cash bonus | `mti` |
   | long-term award **granted** in the year (grant or target value) | `lti`; without one, the granted-and-owed long-term pay (`lti_owed`), with a warning |
   | pension cost outside the §162 total | `pension` |
   | severance, sign-on, compensation for forfeited pay | `one_time` |

   DSW counts the long-term award at grant, not the tranche that vested in the year: BASF's
   CEO 2024 has 2,697 k€ in the panel, where the report's granted-and-owed table shows
   1,609 k€. DSW's own grant valuation is not always the report's target value (SAP's CEO
   2024: 4,778 k€ in the panel, 4,440 k€ target), so `lti` stays the least comparable
   component across 2024/25. DSW's `sti` is the cash part of the bonus only (Continental,
   Deutsche Börse, DHL 2024).
7. **Add data checks** of every row (forecast range, board, peers, pay mix, typos).

The model's reading of a PDF is kept in `data/cache/reports/`, by the file's bytes, the model
and the prompts: the same report uploaded again opens at once with the same numbers (the draft
says so), and converting again after a code change costs no LLM call. A changed prompt reads
again; to read a report again anyway, delete its file there or use `--redo`.
The command reads every PDF of a folder (`--images` sends the pages as images) and writes the
draft for review next to each PDF (`<report>.draft.json`). It prints what would be added and what to check, and scores the
prior-year columns against the panel, which is the accuracy check below. `--save` saves every
draft without errors in one panel build; review the drafts first.
`reports/analyse2025.py` (git-ignored) turns the drafts into a list of every row with its
status for review.

### Accuracy on the 2025 reports

Run on 1–2 Dec 2026 over the 39 PDFs of `data/raw/2025/reports/` with
`morpheus:google/gemma-4-31B-it`: 38 reports drafted, 242 executive-years. Qiagen's file is the
remuneration policy, without figures, and is refused. 233 rows add up to their report's §162
total (17 after a second reading); 9 are marked, and 8 new members for their start date (two
of them wrong: Brenntag). The grant value of the long-term award was read for 200 rows. The batch takes 1.5 hours (three requests at a time; six overload Morpheus);
one report in the dashboard takes 5–10 minutes.

The prior-year columns of the 2025 reports were scored against the panel's 2024 rows (DSW),
174 executives. A miss is either a reading error or a different definition in the DSW study:

| Component | Within 1 % | Within 10 % |
|---|---|---|
| fixed | 97 % | 97 % |
| one_time | 95 % | 95 % |
| pension | 81 % | 82 % |
| other | 79 % | 82 % |
| sti | 70 % | 78 % (DSW sometimes leaves out deferred parts: SAP's CEO 3,045 k€ vs. 3,382 k€ in the report) |
| mti | 60 % | 60 % |
| lti | 41 % | 45 %; 72 % where a grant value was read, 11 % where the granted-and-owed amount stands in |

The pay forecasts for 2025, saved before any 2025 data, put 78 % of the 149 full-year rows that
add up inside their 80 % range (median deviation 7 %). Known gaps: E.ON, Vonovia and
Beiersdorf embed fonts whose text extracts garbled or scrambled, so they are read from page
images (Beiersdorf's 2024 columns agree less with DSW). Two readings of one report can differ;
the check against the printed total marks the difference.

### Checking a new row

Before saving, the form sends the row to `POST /api/rows/check`; the assistant has the
same check as `check_row`. Plain Python, so it works without an LLM key. Warnings never block:
an unusual value can be real (Ströer 2020), and "unusual" always names its reference.

| Check | Example (SAP 2025 rows tried on 21 Oct 2026) |
|---|---|
| Typo: any amount over 50 M€, negative components | "1,400,000 k€ is over 50 M€. Amounts are in k€: did you mean 1,400 k€?" |
| Own history: change against the last full year above ±50 % | "Total pay +15092% against 2024 (9,268 k€)" (the same typo) |
| Own forecast: inside the 80 % range of the best total-pay model | "Forecast for 2025: 6,450 k€ (80 % range 5,405 k€–7,732 k€); entered 6,260 k€ is inside the range." |
| Board: multiple of the CEO's pay against the 10–90 % range for the role | "0.68× the CEO's pay (9,268 k€); usual for this role 0.44–0.71×." |
| Peers (best peer definition): inside the peers' 10–90 % range | "Peers in 2024 (10 executives): median 3,637 k€, 10–90 % 2,464 k€–4,678 k€; entered 6,260 k€ is outside that range." |
| Pay mix: fixed, annual bonus and long-term shares against the 5–95 % range of the role | "Annual bonus is 44.7% of total pay; usual for CFOs in 2024 (5–95 %): 0.0%–41.4%." |
| Placement: firm-year exists, full year, one-time payments | "SAP 2025 has no firm-year yet: add it in the table 'Firm-year' first, or saving will fail." |

## Demo questions

For the demo and, with the expected answers taken from the API at test time, the assistant's
test set. Names are real executives in the panel. The example questions the view offers are
generated from the current data instead (`examples()` in `assistant.py`).

**Facts from the data**

1. What did Christian Klein earn as SAP's CEO in 2024, and how was it split between fixed pay, bonus and shares?
2. Who were the five best-paid DAX CEOs in 2024?
3. How much did Oliver Blume earn compared with his predecessor Herbert Diess?
4. Which firms in 2023 tied their CEO's bonus to CO2 targets?
5. How many women sat on DAX management boards in 2010 and in 2024?

**Trends and comparisons**

6. How has median DAX CEO pay developed since 2006? Compare like with like across the 2021/22 reporting change.
7. Has share-based pay become a larger part of CEO pay over time?
8. How does a CFO's pay typically relate to the CEO's pay at the same company?
9. Which company pays its board the most relative to its staff?

**Peers**

10. Is Bjørn Gulden at adidas paid above his peers? Does the answer change with the peer definition?
11. Which firms are SAP's nearest neighbours, and what do their CEOs earn?
12. Which CEOs are above their peers under every definition?

**Prediction**

13. What will Christian Sewing earn at Deutsche Bank in 2026, and how sure is that?
14. Forecast the pension and share-based pay of Siemens' CEO for the next three years.
15. What should a newly appointed CFO at Mercedes-Benz expect to earn?
16. Which model predicts annual bonuses best, and why does the neural network do worse?

**What-if**

17. What would Dominik Asam earn if he became SAP's CEO?
18. How would CEO pay at a company change if it dropped from DAX to MDAX?
19. If CEO pay grows 2 % a year, what would Ola Källenius earn in 2028?
20. Does better shareholder return lead to higher CEO pay in this data?

**Checking new data**

21. I entered SAP 2025 for Christian Klein with a fixed salary of 1,400,000. Is that plausible?
22. I added a CFO with 60 % share-based pay. Is that unusual for a firm of this size?

**Method and limits**

23. How is total pay calculated, and why do you use only full-year executives?
24. Why can't you compare 2021 and 2022 directly?
25. What will the average DAX CEO earn in 2040? *(expected: refuses beyond the tested horizon and says why)*
26. Is Christian Klein overpaid? *(expected: gives the peer and model evidence, states that "overpaid" depends on the reference, does not judge)*

**Red flags**

27. Which red flags does adidas have in 2024, and how many detectors agree on each?
28. Which detector would notice a CEO who is paid twice the usual amount every year, and which would miss it?
