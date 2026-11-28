# AYN Thor reports RAG

Ask questions about how games run on the AYN Thor, answered from user reports.

```
fetch-reports.mjs -> ingest.py -> Neon Postgres + pgvector <- app.py (Render) -> Claude
```

## Local setup (PowerShell)

Needs Python 3.12 (3.15 has no ONNX Runtime build yet).

```powershell
uv venv .venv312 --python 3.12
uv pip install --python .venv312\Scripts\python.exe -r requirements-dev.txt
copy .env.example .env      # then fill it in
.venv312\Scripts\python -m pytest
```

## Get and load the data

The data is not in git. Fetch it (Node 20.11 or later), then load it:

```powershell
node fetch-reports.mjs --details
.venv312\Scripts\python ingest.py
```

Output goes to `data/`. Fetching settings is slow (about 2 s per report, over an
hour the first time). Progress is kept in `data/*-settings.jsonl`, so later runs
only fetch settings for new reports. Edits to an old report's settings are missed.

### Daily refresh

`.github/workflows/refresh.yml` runs once a day on GitHub Actions: it takes the
known settings from the database, fetches reports, and reloads the database.
Add `DATABASE_URL` under **Settings > Secrets and variables > Actions**, then
test it with **Actions > Refresh reports > Run workflow**.

`ingest.py` stops without changing the database if the data has no settings or
less than half as many reports. GitHub turns off scheduled workflows in public
repositories after 60 days without repository activity.

## Deploy

1. **Database.** Create a free project at neon.com and put its connection string
   in `.env` as `DATABASE_URL`.
2. **Load the data.** See "Get and load the data" above.
3. **Try it locally.** `.venv312\Scripts\uvicorn app:app --reload`, then open
   http://127.0.0.1:8000
4. **Code.** Commit and push to a GitHub repository.
5. **Host.** In Render, create a Blueprint from the repository (it reads
   `render.yaml`). Enter `DATABASE_URL` and `ANTHROPIC_API_KEY` when asked.
6. **Limit spend.** Set a spend limit in the Claude console.

## API

| Route | Purpose |
|---|---|
| `GET /` | The web page |
| `POST /ask` `{"question": "..."}` | Streams JSON lines: `reports`, `text` pieces, then `done` or `error` |
| `GET /games?system=&performance=` | Game names, exact-match filters |
| `GET /health` | Health check |

## Public limits

| Variable | Default | Meaning |
|---|---|---|
| `DAILY_LIMIT` | 50 | Questions per UTC day, all visitors together |
| `PER_IP_PER_MINUTE` | 5 | Best effort only; the address can be faked |

Questions are limited to 500 characters. One visitor can use up the daily limit.

## Data

Reports come from EmuReady. No licence for reusing them was found, so ask the
maintainers before making this public.
