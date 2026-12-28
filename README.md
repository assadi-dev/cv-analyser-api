# Job Optimizer API

AI-powered personal job application tracker — FastAPI backend.

## Stack
- **Python 3.12** + FastAPI
- **SQLAlchemy 2.x** (async) + Alembic + PostgreSQL 16
- **LangGraph** + LangChain for AI agents
- **SSE** for real-time streaming
- **JWT** accounts and sessions of its own, for the web app and a mobile app alike

## Prerequisites

This project requires **Tesseract OCR** for text extraction from images/PDFs. Follow the instructions for your OS:

### Windows
1. Download the installer from [UB Mannheim](https://github.com/UB-Mannheim/tesseract/wiki).
2. Install it (default path is usually `C:\Program Files\Tesseract-OCR`).
3. Add the installation folder to your system **PATH** environment variable.

### Linux
- **Ubuntu/Debian**:
  ```bash
  sudo apt update
  sudo apt install tesseract-ocr libtesseract-dev
  ```
- **Arch Linux**:
  ```bash
  sudo pacman -S tesseract
  ```

### macOS
```bash
brew install tesseract
```

## Setup

```bash
# Install dependencies
pip install -e ".[dev]"

# Copy and configure environment
cp .env.example .env

# Run migrations
alembic upgrade head

# Start server
uvicorn app.main:app --reload --port 8000
```

With the web app next to this repository, `npm run dev:all` run from it applies the migrations of both sides and starts both servers. The API logs a `CRITICAL` line at startup when its database is behind the code.

## Authentication

The API owns the accounts and the sessions. Every client works the same way:

| Route (`/api/v1/auth`) | What it does |
|---|---|
| `POST /register` | Creates an account and signs it in |
| `POST /login` | Signs in with an e-mail and a password |
| `POST /google` | Signs in with the ID token Google gave to the app, and creates the account the first time |
| `POST /refresh` | Trades the refresh token for a new pair |
| `POST /logout` | Signs this device out |
| `POST /logout-all` | Signs every device out |

- Send the access token as `Authorization: Bearer …`. It lasts 15 minutes, and still works until then after a sign-out.
- A refresh token lasts 30 days and works **once**. Sending a used one closes the session, so a client must never renew twice at the same time.
- After 5 failed sign-ins on one account in 15 minutes, the API answers 429 and says how long to wait in `retry_after`. The count is kept in memory: it needs a shared store before running several processes.
- The web app signs its visitors in from its own server. Give both the same `WEB_SERVER_KEY`, so that the API counts the attempts of each visitor (`X-Visitor-Address`) and not those of the whole site. The address is ignored without the right key.

### Google

Set `GOOGLE_CLIENT_ID` to the client id of the web app, the same value as there. When other apps sign in with Google too, add their ids, separated by commas. While it is empty, `POST /google` answers 502.

An account is found by its Google id, never by its e-mail alone. When an account already has the e-mail, it is linked only if all of this is true; otherwise the answer is a 409 `GOOGLE_ACCOUNT_NOT_LINKED`:

- Google runs the mailbox: a `gmail.com` address, or the domain of an organisation;
- the account is not linked to another Google account;
- it has no password, or its e-mail was verified. Someone could otherwise sign up with the address of another person and keep their password on the account.

The web app is a client like any other: better-auth only keeps the session of the browser there, and its server holds the tokens of this API.

`SECRET_KEY` signs the tokens and encrypts the saved AI keys: changing it signs everyone out and makes those keys unreadable.

## AI service

A new account has no AI service: it stays empty until the user chooses one, in development too. Without a service, a model, or the key it needs, an analysis ends with an `error` event and a new conversation is refused with a 409. Both say what is missing: `service_missing`, `model_missing` or `key_missing`.

## Run tests
```bash
pytest tests/unit/ -v
pytest tests/ -v --cov=app
```

## Generate migration
```bash
alembic revision --autogenerate -m "description"
alembic upgrade head
```

## API Docs
Available at `http://localhost:8000/docs` (development only)

## Project Structure

```
job-optimizer-api/
├── app/
│   ├── agents/        # LangGraph pipeline (state, nodes, graph)
│   ├── api/           # FastAPI routers
│   │   └── v1/        # API Version 1 endpoints (auth, candidate, etc.)
│   ├── core/          # Config, DB, security, logging, exceptions
│   ├── factory/       # Service & Agent factories
│   ├── middleware/    # Custom FastAPI middlewares
│   ├── models/        # SQLAlchemy ORM models
│   ├── repositories/  # Data access layer (async repositories)
│   ├── schemas/       # Pydantic request/response schemas
│   ├── services/      # Business logic (analysis, parsing, etc.)
│   └── main.py        # Application entry point
├── migrations/        # Alembic database migrations
├── tests/             # Pytest suite (unit & integration)
├── logs/              # Application log files
├── uploads/           # Temporary folder for uploaded files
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
