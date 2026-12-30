# Client Onboarding & Adoption Guide (`ADOPTION.md`)

Onboard a new restaurant onto the **RES-02 Table Reservation Agent** in under 15 minutes (excluding initial infrastructure provisioning) by adding a YAML configuration file and a floor-plan CSV—without modifying Python tools, LangGraph nodes, or routing code.

---

## 1. Introduction
RES-02 is a configuration-driven AI table reservation agent supporting **WebChat** and **Telegram** (WhatsApp is not supported). All restaurant-specific rules—name, timezone, manager contact, slot duration, turnaround buffer, large-party approval threshold, seating sections, weekday operating hours, and table layout—live in a single client YAML profile selected via `CLIENT_CONFIG_PATH`.

---

## 2. System Architecture
```text
Client YAML (config/client*.yaml) ──▶ app/config.py (validated, cached ClientConfig)
                                         │
       ┌─────────────────────────────────┼─────────────────────────────────┐
       ▼                                 ▼                                 ▼
app/prompts/system.py            app/guardrails.py &               app/tools/ & app/db.py
(dynamic restaurant name,        app/graph.py                      (slot duration, buffer,
 hours, sections, threshold)     (HITL threshold routing)          weekday hours, table CSV/PG)
```
- **API & Channels:** FastAPI (`app/api.py`) serving `GET /health`, `POST /chat` (WebChat), `POST /approve` (Manager HITL), and `POST /webhooks/telegram` (Telegram).
- **Orchestration:** LangGraph `StateGraph` with `MemorySaver` checkpointer and `interrupt()` / `Command(resume=...)` for manager approval.
- **Storage:** PostgreSQL when `DATABASE_URL` is configured; local CSV fallback when `DATABASE_URL` is unset.

---

## 3. Prerequisites
- **Python:** `3.12` (Docker/CI) or `3.13` (local `.venv`) with dependencies from `requirements.txt` (`PyYAML`, `psycopg[binary]`, `langgraph`, `fastapi`, etc.).
- **PostgreSQL:** PostgreSQL 15+ (automatically provisioned via `docker-compose.yml`).
- **Docker:** Docker Engine & Docker Compose v2 for containerized deployment.
- **Required Environment Variables (`.env`):**
  - `LLM_MODEL` and provider key (e.g. `GOOGLE_API_KEY`) — leave `LLM_MODEL` blank for offline rule-based mode.
  - `CLIENT_CONFIG_PATH` — defaults to `config/client.yaml`.
  - `DATABASE_URL`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` (for PostgreSQL).
  - Optional: `EMBEDDING_MODEL`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`, `TELEGRAM_BOT_TOKEN`.

---

## 4. Secrets vs. Client Configuration
| Where | What Belongs Here | Never Put Here |
|---|---|---|
| **`.env` (or secret manager)** | `GOOGLE_API_KEY`, `OPENAI_API_KEY`, `GROQ_API_KEY`, `POSTGRES_PASSWORD`, `DATABASE_URL`, `TELEGRAM_BOT_TOKEN`, `LANGFUSE_*`, `CLIENT_CONFIG_PATH` | Restaurant floor plans or booking rules |
| **`config/client*.yaml`** | Restaurant name, timezone, synthetic/business manager contact, slot duration, buffer minutes, approval threshold, sections, weekday opening hours, `data.tables_csv` | **Never** place API keys, passwords, or bot tokens in YAML files |

---

## 5. Restaurant Information Collection
Before configuring a new client, collect:
1. **Restaurant name**, cuisine, and IANA timezone (e.g. `Asia/Kolkata`, `America/New_York`).
2. **Manager contact** phone (E.164, e.g. `+919000000001`) and email.
3. **Slot duration** (minutes per booking, e.g. `90` or `60`).
4. **Buffer time** (turnaround minutes after each booking, e.g. `15` or `10`).
5. **Large-party approval threshold** (parties strictly greater than this require manager approval, e.g. `10` or `6`).
6. **Seating sections** (e.g. `AC`, `outdoor`, `family`, `private_dining` or `bar`, `indoor`).
7. **Opening hours** per weekday (`monday`–`sunday`, 24-hour `HH:MM` or `null` if closed).
8. **Table list** (`table_id`, `capacity`, `section`).

---

## 6. Client Configuration Setup
Copy `config/client.yaml.example` to a new file (for example, `config/client_new.yaml`):

```yaml
restaurant:
  name: "Bonsai Sushi"
  cuisine: "Japanese"
  timezone: "Asia/Kolkata"
  language: "en"
  currency: "INR"
  manager_contact:
    phone: "+919000000002"
    email: "manager@bonsaisushi.example"

booking_rules:
  slot_duration_minutes: 60
  buffer_minutes: 10
  large_party_threshold: 6
  sections:
    - bar
    - indoor

opening_hours:
  monday:
    open: "11:00"
    close: "22:00"
  # ... repeat tuesday through sunday (set a day to null if closed)

data:
  tables_csv: "data/tables_b.csv"
```
- **Modify slot duration & buffer:** Edit `booking_rules.slot_duration_minutes` and `booking_rules.buffer_minutes`.
- **Change approval threshold:** Edit `booking_rules.large_party_threshold`.
- **Add/remove sections:** Edit `booking_rules.sections` (must match the `section` column in the client's table CSV).
- **Configure opening hours:** Edit `opening_hours.<weekday>.open` and `.close` in `HH:MM` 24-hour format. Overnight shifts (e.g. `18:00` to `02:00`) are supported automatically.

---

## 7. Floor Plan CSV Preparation
Create a CSV file (e.g. `data/tables_new.csv`) with the standard headers:
```csv
table_id,capacity,section
B1,2,bar
B2,4,bar
B5,2,indoor
```
Rules enforced automatically by the loader:
- `table_id` values must be non-empty and unique.
- `capacity` must be a positive integer (`>= 1`).
- `section` must match one of the configured `booking_rules.sections` (case-insensitive).
- Optional `is_active` column (`true`/`false`) defaults to `true` if omitted.

---

## 8. Database Migration and Table Seeding
When `DATABASE_URL` is set, FastAPI automatically initializes tables (`app_metadata`, `tables`, `reservations`) and seeds the active client's table CSV at startup via `app.db.init_schema_and_seed()`.

To run schema initialization and seeding manually from the repository root:
```powershell
.\.venv\Scripts\python.exe -c "from app.db import init_schema_and_seed; print(init_schema_and_seed())"
```
When switching to a different client profile (`CLIENT_CONFIG_PATH`), `init_schema_and_seed()` detects the client change in `app_metadata` and safely resets and reseeds `tables` and `reservations` so Client A and Client B data never mix.

---

## 9. Running the Application
Local development (PowerShell):
```powershell
.\.venv\Scripts\python.exe -m uvicorn app.api:app --host 0.0.0.0 --port 8000
```
Verify health:
```powershell
Invoke-RestMethod http://localhost:8000/health
```

---

## 10. Docker Deployment
1. Set variables in `.env` (including `CLIENT_CONFIG_PATH=config/client.yaml`).
2. Validate, build, and start:
```powershell
docker compose config
docker compose build
docker compose up -d
docker compose ps
```
`docker-compose.yml` mounts `./config:/app/config:ro` and `./data:/app/data:ro` and passes `CLIENT_CONFIG_PATH` to the `web` service.

---

## 11. Client Switching
Switch the active restaurant by changing one environment variable and restarting the service:
```powershell
$env:CLIENT_CONFIG_PATH = "config/client_b.yaml"
.\.venv\Scripts\python.exe -m uvicorn app.api:app --host 0.0.0.0 --port 8000
```
Or with Docker Compose:
```powershell
# Update CLIENT_CONFIG_PATH=config/client_b.yaml in .env, then:
docker compose up -d --force-recreate web
```
Configuration is cached in memory per resolved path so an in-flight reservation turn is never disrupted mid-execution.

---

## 12. Testing and Verification
Run the multi-client Swap Tests:
```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_swap.py -v
```
Run the full regression suite:
```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

---

## 13. Troubleshooting
- **`ClientConfigurationError: Unable to read client configuration`**: Verify `CLIENT_CONFIG_PATH` is relative to the repository root (e.g., `config/client_b.yaml`) or a valid absolute path.
- **`Unsupported section '...'`**: Ensure every `section` in `tables.csv` and in user queries is listed under `booking_rules.sections`.
- **`Reservations must start at or after ...`**: Check `opening_hours` for that weekday and remember `start_time + slot_duration_minutes` must fit before `close`.

---

## 14. Security Considerations
- Keep `.env` out of Git and Docker build contexts (`.gitignore`, `.dockerignore`).
- Never store credentials in `config/*.yaml`.
- Keep `./config` and `./data` mounted read-only (`:ro`) in `docker-compose.yml`.
- Never bypass `human_approval` / `trusted_manager_approval` for parties above `large_party_threshold`, private-area requests, or deposit requests.

---

## 15. New Client Onboarding Checklist
- [ ] Collect restaurant details, operating hours, slot/buffer rules, approval threshold, and table list.
- [ ] Copy `config/client.yaml.example` to `config/<client>.yaml` (no secrets).
- [ ] Create `data/<tables_client>.csv` (`table_id,capacity,section`) and reference it in `data.tables_csv`.
- [ ] Set `CLIENT_CONFIG_PATH=config/<client>.yaml` in `.env`.
- [ ] Run `.\.venv\Scripts\python.exe -m pytest tests/test_swap.py -v` and `GET /health`.
- [ ] Verify a normal booking and a `party_size > large_party_threshold` manager-approval booking.
