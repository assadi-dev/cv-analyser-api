# MatchCV API

AI-powered personal job application tracker — FastAPI backend.

## Stack
- **Python 3.12** + FastAPI
- **SQLAlchemy 2.x** (async) + Alembic + PostgreSQL 16
- **LangGraph** + LangChain for AI agents
- **SSE** for real-time streaming
- **JWT** accounts and sessions of its own, for the web app and a mobile app alike

## Prerequisites

| Tool | Why |
|---|---|
| Python 3.12 or later, and [uv](https://docs.astral.sh/uv/) | The API and its dependencies |
| PostgreSQL 14 or later | The data |
| Tesseract OCR with the French and English languages | Scanned CVs |
| [Ollama](https://ollama.com) (optional) | An AI service on your own machine, with no key |

Tesseract, languages included:

| System | Command |
|---|---|
| macOS | `brew install tesseract tesseract-lang` |
| Ubuntu, Debian | `sudo apt install tesseract-ocr tesseract-ocr-fra` |
| Arch Linux | `sudo pacman -S tesseract tesseract-data-fra tesseract-data-eng` |
| Windows | [UB Mannheim installer](https://github.com/UB-Mannheim/tesseract/wiki): select French, then add the folder to `PATH` |

`tesseract --list-langs` must show `fra` and `eng`.

For Ollama, install it and download a model, for example `ollama pull gemma4:e4b-mlx` on an Apple Silicon Mac. Any chat model works. Each user chooses the service and the model in the settings of the application; the other services (OpenAI, Anthropic, Mistral, Groq, OpenRouter, custom) need only their key there.

## Setup

```bash
# 1. The database (the web app can use the same one)
createdb cv-analyser

# 2. Dependencies, in .venv
uv sync

# 3. Configuration: set DATABASE_URL and SECRET_KEY at least
cp .env.example .env

# 4. Tables
uv run alembic upgrade head

# 5. Server, on http://localhost:8000
uv run uvicorn app.main:app --reload --port 8000
```

Every setting is described in `.env.example`.

The API serves no page of its own: the web app is [`cv-analyser-app`](https://github.com/assadi-dev/cv-analyser-app). Clone it next to this folder and follow its README. `npm run dev:all`, run from it, then applies the migrations of both sides and starts both servers. The API logs a `CRITICAL` line at startup when its database is behind the code.

## Routes

All under `/api/v1`. `/docs` gives the detail, in development.

| Group | What it holds |
|---|---|
| `/auth` | Sign-up, sign-in, tokens, confirmation and reset by e-mail |
| `/account` | Profile, change of address, account removal |
| `/preferences`, `/models` | AI service and key, the models a service offers |
| `/cvs` | Saved CVs |
| `/analyses`, `/chat` | Analysis of a CV against an offer, then the conversation about it |
| `/candidatures`, `/kanban` | Applications, as a list and as a board |
| `/job-boards` | Job boards of each user |
| `/goal`, `/stats` | Weekly goal and statistics |

## Authentication

The API owns the accounts and the sessions. Every client works the same way:

| Route (`/api/v1/auth`) | What it does |
|---|---|
| `POST /register` | Creates an account and signs it in. An e-mail follows, to confirm the address |
| `POST /login` | Signs in with an e-mail and a password |
| `POST /google` | Signs in with the ID token Google gave to the app, and creates the account the first time |
| `POST /refresh` | Trades the refresh token for a new pair |
| `POST /logout` | Signs this device out |
| `POST /logout-all` | Signs every device out |
| `POST /verify-email` | Confirms the address with the token of that e-mail |
| `POST /resend-verification` | Sends another link to the account signed in |
| `POST /forgot-password` | Sends a link to choose a new password |
| `POST /reset-password` | Sets the new password with the token of that link, and signs every device out |

- Send the access token as `Authorization: Bearer …`. It lasts 15 minutes, and still works until then after a sign-out.
- A refresh token lasts 30 days and works **once**. Sending a used one closes the session, so a client must never renew twice at the same time.
- After 5 failed sign-ins on one account in 15 minutes, the API answers 429 and says how long to wait in `retry_after`. The count is kept in memory: it needs a shared store before running several processes.
- The web app signs its visitors in from its own server. Give both the same `WEB_SERVER_KEY`, so that the API counts the attempts of each visitor (`X-Visitor-Address`) and not those of the whole site. The address is ignored without the right key.

### Changing the address

`POST /api/v1/account/email` takes the password and applies the new address at once. It signs the other devices out, tells the old address, and sends the new one a link to confirm it. It is refused for an account created with Google.

### Confirming the address

- An account made with an e-mail works for 7 days without it. After that, every route answers 403 `EMAIL_NOT_VERIFIED`, except `/auth` and `/account`: the user can still confirm, sign out or delete the account. `confirm_email_by`, in `GET /account/me`, gives the limit.
- A link lasts 24 hours and works once. Asking again replaces it, 3 times in 15 minutes at most. Only its hash is stored, in `email_verifications`.
- A Google account is confirmed from the start. Resetting a password confirms the address too, since that link came by e-mail.
- The access token holds the limit. The database is read again only once it has passed.
- A new router goes in the list of `app/main.py` that waits for the confirmation. A test fails otherwise.

### Forgotten password

- `POST /forgot-password` always answers the same 202, before the account is looked up. The search and the e-mail come after the answer, so neither its text nor its delay tells whether an account exists.
- The link is sent only to an active account created with an e-mail and a password (`users.auth_provider = "email"`). A Google account is ignored.
- A link lasts one hour and works once. Asking again replaces the previous one. Only its hash is stored, in `password_resets`.
- One address can be asked for 3 times in 15 minutes by the same visitor, then the API answers 429.
- After the change, an e-mail tells the owner of the account.
- The links open the web app at `WEB_APP_URL`, `http://localhost:3000` by default. Outside development it must be an `https` address.

### Google

Set `GOOGLE_CLIENT_ID` to the client id of the web app, the same value as there. When other apps sign in with Google too, add their ids, separated by commas. While it is empty, `POST /google` answers 502.

An account is found by its Google id, never by its e-mail alone. When an account already has the e-mail, it is linked only if all of this is true; otherwise the answer is a 409 `GOOGLE_ACCOUNT_NOT_LINKED`:

- Google runs the mailbox: a `gmail.com` address, or the domain of an organisation;
- the account is not linked to another Google account;
- it has no password, or its e-mail was verified. Someone could otherwise sign up with the address of another person and keep their password on the account.

The web app is a client like any other: better-auth only keeps the session of the browser there, and its server holds the tokens of this API.

`SECRET_KEY` signs the tokens and encrypts the saved AI keys: changing it signs everyone out and makes those keys unreadable.

## E-mails

`app/services/mail_service.py` sends them, in French, as HTML and plain text. Their texts are in `app/templates/emails`. A failure is logged and never stops what the user was doing.

An e-mail gets three attempts, after 2 then 10 seconds, except when the server refuses it for good. They run in the API process: an e-mail waiting for its next attempt is lost if the API stops.

- **In development**, leave `SMTP_HOST` empty: nothing is sent. Each e-mail is written to the `mails` folder, and the console gives its path to open in a browser.
- **To send them**, set `SMTP_HOST`, `SMTP_USERNAME`, `SMTP_PASSWORD` and `MAIL_FROM` with the values of any SMTP provider. The connection uses STARTTLS on port 587; set `SMTP_SECURITY=tls` and `SMTP_PORT=465` for a provider that asks for TLS from the start. The domain of `MAIL_FROM` must be allowed by the provider (SPF and DKIM), or the e-mails land in spam.
- **To check the settings**, send yourself one: `uv run python scripts/try_email.py you@example.com`.

Outside development, an empty `SMTP_HOST` logs an error for each e-mail and writes nothing to disk.

## AI service

A new account has no AI service: it stays empty until the user chooses one, in development too. Without a service, a model, or the key it needs, an analysis ends with an `error` event and a new conversation is refused with a 409. Both say what is missing: `service_missing`, `model_missing` or `key_missing`.

## Following the AI calls

Without the two Langfuse keys, nothing is sent and nothing changes. With them, [Langfuse](https://langfuse.com) receives, for each analysis, chat answer and conversation summary: the service, the model, the step, the duration, the tokens when the service reports them, and how it ended (`ok`, `unusable_answer`, `canceled` when the user stopped it, `interrupted` when the connection was lost, or why the service failed). Never the CV, the offer, the questions, the answers, the AI keys, nor who the user is.

- **To set it up**: create a project of its own in the European region of Langfuse Cloud (the API deletes old traces from it), create a key with the **Full access** permissions, the only ones that may delete traces, and give the API `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`. The privacy page of the web app names Langfuse and says what it receives: change both together.
- **To find an analysis**: its trace is named `analyze-cv` and carries its id in the `id` metadata. A chat answer is `answer-question`, a summary `summarize-conversation`; those of a conversation share its id as session. Cached input and thinking tokens are counted apart (`cache_read_input_tokens`, `output_reasoning_tokens`).
- **Development and production** are told apart by the Langfuse environment, which is `ENVIRONMENT`.
- **Retention**: the API deletes once a day the traces older than 28 days. The free plan only lists the last 30: a trace the API missed for two days running has to be deleted by hand.
- **Texts**: `LANGFUSE_CAPTURE_CONTENT=true` sends them too, to try with made-up CVs: what each step reads and gives, the messages sent to the model, its answer, and its thinking when the service returns it. An analysis asks for that thinking only from Ollama models that think anyway. Restart the API after changing it; it refuses to start with it outside development. Keys are never sent.

The code writes each field itself (`app/core/tracing.py`): Langfuse's LangChain callback would copy the API key and the CV into the traces.

## Run tests
```bash
uv run pytest tests/unit/ -v
uv run pytest --cov=app          # the integration tests use a database named <yours>_test
```

## Deploying

`docker/Dockerfile` builds the API, Tesseract included. From the root of the repository:

```bash
docker build -f docker/Dockerfile -t cv-analyser-api .
```

The container applies the migrations, then listens on port 8000. It runs one process: the limits on sign-in attempts are kept in memory.

In Dokploy: branch `main`, build type **Dockerfile**, path `docker/Dockerfile`, context `.`.

| Variable | Value |
|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://…`, the same database as the web app |
| `SECRET_KEY` | 32 characters at least. Changing it signs everyone out and makes the saved AI keys unreadable |
| `WEB_SERVER_KEY` | Same value as in the web app, 32 characters at least |
| `WEB_APP_URL` | The `https` address of the web app: the links of the e-mails lead there |
| `ALLOWED_ORIGINS` | A JSON list, for example `["https://app.example.com"]` |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_SECURITY`, `MAIL_FROM` | The mail server. Without it, no e-mail leaves |
| `GOOGLE_CLIENT_ID` | Same value as in the web app |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | Optional, to follow the AI calls. A key with **Full access** |
| `S3_BUCKET`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_ENDPOINT`, `S3_REGION` | Where the CVs are kept, see [Files](#files). Without them, on the disk |
| `FORWARDED_ALLOW_IPS` | The subnet of the reverse proxy, so that the address of the visitor is read from it: `docker network inspect dokploy-network` gives it |

- **Without a bucket, mount a volume on `/app/uploads`.** The CVs are there, and are lost at each deployment without it. The container runs as user 10001: files copied into the volume by hand must belong to it (`chown -R 10001:10001`).
- `ENVIRONMENT=production` is already set in the image.

## Files

The CVs are kept in `UPLOAD_DIR`, or in an S3-compatible bucket when `S3_BUCKET` is set. Both use the same names, `<user id>/cv/<file>`, defined in `app/core/storage_keys.py`. Each file has its row in `files`, which the table of what it is for, such as `cvs`, points to. Only the API reads them: the bucket stays private, and the server needs no public address.

- Create the bucket first. Leave **versioning off**: with it, a deleted CV stays in the bucket.
- `S3_ENDPOINT` is the address of a self-hosted server, such as [RustFS](https://rustfs.com). Leave it empty for Amazon S3, and set `S3_REGION`.
- The API logs a warning at startup when it cannot use the bucket.
- Back the bucket up: the database keeps the text of the CVs, not the files.

To move the CVs already on disk, set the S3 variables then run, from the root of the API (in the container: `/app`):

```bash
python -m scripts.move_cvs_to_storage   # uv run python -m ... on your machine
```

It checks each copy, removes nothing from the disk and can be run again. It exits with an error when a file is missing or could not be copied.

The files left on disk are no longer read. While `UPLOAD_DIR` is still there, deleting a CV or an account deletes them too. Once the bucket is checked and backed up, delete the folder or its volume: it still holds a copy of every CV.

## Version

The version is declared in `pyproject.toml` only; `/health` and the API docs return it.
It follows [semantic versioning](https://semver.org) and moves independently of the web app's.

With everything committed:

```bash
scripts/release.sh patch   # or minor, major: bumps, commits, tags vX.Y.Z
git push --follow-tags
```

## Generate migration
```bash
uv run alembic revision --autogenerate -m "description"
uv run alembic upgrade head
```

## API Docs
Available at `http://localhost:8000/docs` (development only)

## Project Structure

```
cv-analyser-api/
├── app/
│   ├── agents/        # LangGraph pipeline (state, nodes, graph)
│   ├── api/           # FastAPI routers
│   │   └── v1/        # API Version 1 endpoints (auth, analyses, CVs, candidatures, etc.)
│   ├── core/          # Config, DB, security, logging, tracing, exceptions
│   ├── factory/       # Service & Agent factories
│   ├── middleware/    # Request middleware
│   ├── models/        # SQLAlchemy ORM models
│   ├── repositories/  # Data access layer (async repositories)
│   ├── schemas/       # Pydantic request/response schemas
│   ├── services/      # Business logic (analysis, parsing, etc.)
│   ├── templates/     # E-mails
│   └── main.py        # Application entry point
├── docker/            # Dockerfile
├── migrations/        # Alembic database migrations
├── scripts/           # Release, e-mail and stream trials
├── tests/             # Pytest suite (unit & integration)
├── logs/              # Application log files
├── uploads/           # The CVs of the users (UPLOAD_DIR)
├── pyproject.toml     # Project dependencies & configuration
└── alembic.ini       # Alembic configuration
```

## AI Agents (LangGraph)

Two LangGraph state graphs power the AI features:

### Analysis pipeline (`app/agents/graph.py`) — 4 nodes
Sequential pipeline that scores a CV against a job description:

```
START → parse_documents → compute_ats → compute_score → generate_recommendations → END
```

- `parse_documents` — validates and normalizes the input text
- `compute_ats` — keyword extraction + ATS score
- `compute_score` — LLM semantic scoring
- `generate_recommendations` — LLM recommendation generation

### Chat agent (`app/agents/agent_chat.py`) — 1 node
Answers follow-up questions from the candidate, grounded in the CV, job description, score, and recommendations already computed:

```
START → agent → END
```
