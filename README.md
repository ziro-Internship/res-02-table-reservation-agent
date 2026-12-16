# Table Reservation Agent

> A WhatsApp-first AI agent that helps restaurant and café managers manage table reservations, availability, confirmations, and reminders.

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
python evals/run_evals.py       # writes evals/report.md
```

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
