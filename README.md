# Table Reservation Agent

> A conversational AI agent that helps restaurant and café managers manage table reservations, availability, confirmations, and reminders via **WebChat** and **Telegram**.

Built in the **Ziro.digital 20-Day Agent Internship**.

## Who uses it
Restaurant and café managers who currently manage customer reservations manually through phone calls, WhatsApp messages, or notebooks. They need a reliable way to check table availability, create and manage reservations, and communicate with customers while reducing booking conflicts and no-shows.

Full details in `PROBLEM.md`.

## What it does
- Checks table availability based on reservation details.
- Creates, updates, and cancels table reservations.
- Sends WhatsApp reservation confirmations and reminders.
- Requests manager approval before sensitive actions, including bookings for groups above 10, private-area bookings, and deposit requests.

## How it works
<Short explanation + the graph diagram from DESIGN.md.>

```
START -> agent -> (tool call?) -> approval -> tools -> agent -> END
```

## Run it
```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env            # add your model + key (optional: works offline without)
python scripts/generate_data.py --rows 200
python -m app.graph             # chat in the terminal
uvicorn app.api:app --reload    # or run the API on http://localhost:8000
```

## Tests and evals
```bash
pytest -q
python evals/run_evals.py       # writes EVALS.md and evals/results.json
```

## Day 12: Channel Integration (WebChat & Telegram)

The agent is exposed asynchronously through FastAPI in `app/api.py`, backed by modular channel adapters in `app/channels/` (`webchat.py` and `telegram.py`) and the shared compiled LangGraph workflow (`MemorySaver` checkpointer). **Approved channels:** WebChat and Telegram (WhatsApp is out of scope).

### Start the FastAPI server
```powershell
.\.venv\Scripts\Activate.ps1
uvicorn app.api:app --reload
```

### API Endpoints
- `GET /health` — Health check (`{"ok": true}` locally, or PostgreSQL-backed health when `DATABASE_URL` is configured).
- `POST /chat` — WebChat endpoint invoking the LangGraph agent asynchronously.
- `POST /approve` — Resumes paused HITL manager-approval workflows (`Command(resume=...)` or `pending_action`).
- `POST /webhooks/telegram` — Telegram Bot webhook ingestion using `TELEGRAM_BOT_TOKEN` and `extract_telegram_message()`.
- Interactive API docs (Swagger UI): `http://localhost:8000/docs`

### Example `/chat` Request & Response
**Request:**
```json
{
  "sender_id": "guest_98765",
  "message": "I want to reserve a table for 4 people tomorrow at 7 PM."
}
```
**Response:**
```json
{
  "sender_id": "guest_98765",
  "thread_id": "guest_98765",
  "response": "...",
  "reply": "...",
  "status": "success",
  "pending_action": null
}
```

### Session & Thread Isolation
- Each guest's `sender_id` is validated (`normalize_sender_id`) and mapped directly to LangGraph's `thread_id` (`{"configurable": {"thread_id": sender_id}}`).
- Different guests never share conversation history, while follow-up messages with the same `sender_id` resume the existing thread.
- Sensitive requests paused via LangGraph `interrupt()` return `"status": "pending_approval"` without auto-approving or leaking internal state.

### Channel Configuration Notes
- **WebChat:** Enabled out of the box via `POST /chat`.
- **Telegram:** Configure `TELEGRAM_BOT_TOKEN` in `.env` and point your Telegram bot webhook to `POST /webhooks/telegram`.

## Deploy
```bash
docker compose up --build
```
Live demo: <link> · Demo video: <link>

## Repo map
| Path | What | Day |
|---|---|---|
| `PROBLEM.md` | Users, pain, user stories | 2 |
| `DATA_SCHEMA.md` | Tables, fields, sample rows | 3 |
| `scripts/generate_data.py`, `data/`, `DATA_CARD.md` | Synthetic data | 4 |
| `DESIGN.md` | Graph diagram, state, tools, approvals | 5 |
| `app/tools/` + `tests/` | Tools with tests | 6-7 |
| `app/prompts/`, `app/llm.py` | Prompts and model | 8 |
| `app/graph.py`, `app/state.py` | The agent graph | 9-11 |
| `app/api.py` | Channel / API | 12 |
| `EVALS.md`, `evals/` | Test conversations and pass rate | 14-15 |
| `Dockerfile`, `docker-compose.yml` | Deploy | 16 |
| `ADOPTION.md`, `config/client.yaml` | Adoption kit | 17 |

## Rules
- Never commit `.env`, API keys or real people's data.
- Risky actions (messages, payments) wait for a human "yes".
