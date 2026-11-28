# AYN Thor reports RAG

Ask questions about how games run on the AYN Thor, answered from user reports.

## How it works

### Daily data update (GitHub Actions)

```mermaid
flowchart LR
    emuready["EmuReady API"]
    subgraph actions["GitHub Actions"]
        direction LR
        seed["seed_cache.py<br/>read known settings"]
        fetch["fetch-reports.mjs<br/>fetch reports"]
        ingest["ingest.py<br/>embed and load"]
        seed --> fetch --> ingest
    end
    neon[("Neon<br/>Postgres + pgvector")]
    neon -->|known settings| seed
    emuready -->|reports| fetch
    ingest -->|reports and vectors,<br/>clear answer cache| neon
```

### Answering a question (Render)

```mermaid
sequenceDiagram
    actor V as Visitor
    participant A as App on Render
    participant N as Neon
    participant C as Claude API
    V->>A: Question
    A->>A: Check per-visitor limit
    A->>N: Build the cache key (needs the game titles)
    A->>N: Look up the key in the answer cache
    alt Found (cache hit)
        N-->>A: Stored answer and reports
        A-->>V: Answer, all at once
    else Not found (cache miss)
        A->>N: Count it against the daily limit
        A->>A: Embed the question (MiniLM)
        A->>N: Find the 3 closest reports
        N-->>A: Reports and settings
        A->>C: Instructions, reports and question
        opt Claude needs the game list
            C-->>A: Call list_games or find_games
            A->>N: Run the query
            N-->>A: Result
            A->>C: Tool result
        end
        C-->>A: Answer, streamed
        A-->>V: Answer, streamed
        A->>N: Store the answer under the key, if complete
    end
```

| RAG step | What happens | Where |
|---|---|---|
| Indexing | Each report becomes text, then a 384-number vector | GitHub Actions to Neon |
| Retrieval | The question is embedded and compared by cosine similarity | Render and Neon |
| Augmentation | The 3 closest reports and their settings go into the prompt | Render |
| Generation | Claude writes the answer | Claude API |

MiniLM (`all-MiniLM-L6-v2`) does the searching and runs inside the job and the
app. Claude writes the answers and has no direct access to the database: when it
asks for a tool, the app runs the query and sends back the result. The app also
keeps its daily question count in Neon. Render deploys the code from GitHub.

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

## Answer cache

Complete answers are stored in the `answer_cache` table in Neon and shared by all
visitors. A stored answer is served without calling the model or counting towards
`DAILY_LIMIT`.

### The cache key

The key is a SHA-256 hash of a **version** and a **subject** (`cache.py`):

```mermaid
flowchart TD
    q["Question"] --> find{"Full game title found,<br/>at most one device,<br/>and no unexpected words?"}
    find -->|yes| match["Subject = game + device + type"]
    find -->|no| text["Subject = the question text<br/>(case, spacing and end punctuation ignored)"]
    version["Version = model name +<br/>system instructions"] --> hash["key = SHA-256(version + subject)"]
    match --> hash
    text --> hash
```

| Part | Value |
|---|---|
| game | the longest game title in the database that appears in the question, with `VII` and `7` treated as the same |
| device | `max`, `pro`, `base`, `lite`, or none |
| type | `problems` (crash, issue, problem), `emulator`, or `general` for everything else, including performance and settings |
| unexpected words | any word not listed in `cache.py`, such as part of an unknown title or "not" |

| Question | Subject |
|---|---|
| how does Doom run | doom, no device, general |
| best settings for Doom | doom, no device, general (same key as above) |
| does Doom crash | doom, no device, problems |
| how does Doom run on Thor Lite | doom, lite, general |
| how does Doom Eternal run (if that title is not in the database) | the question text |

The question that is answered first decides what the others sharing its key see.
For example, an answer to "best settings for Doom" is also shown for "how does
Doom run".

### Storing and clearing

Refused, cut-off, failed and empty answers aren't stored. `ingest.py` empties the
table in the same transaction that reloads the reports. Changing the model or its
instructions changes every key. The server log records each hit and miss.

## Public limits

| Variable | Default | Meaning |
|---|---|---|
| `DAILY_LIMIT` | 50 | Questions per UTC day, all visitors together |
| `PER_IP_PER_MINUTE` | 5 | Best effort only; the address can be faked |

Questions are limited to 500 characters. One visitor can use up the daily limit.

## Data

Reports come from EmuReady. No licence for reusing them was found, so ask the
maintainers before making this public.
