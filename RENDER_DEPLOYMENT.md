# Render Production Deployment Guide (`RENDER_DEPLOYMENT.md`)

This guide covers deploying **RES-02 Table Reservation Agent** to Render with managed PostgreSQL, Telegram Bot webhook + outbound delivery, standalone public WebChat, and a scheduled reminder Cron Job.

> **Scope Distinction:**
> - **Local Development:** Uses `.env`, `uvicorn app.api:app --reload`, or `docker compose up -d` (port `8000`).
> - **Render Configuration:** Uses `render.yaml` Blueprint (`res-02-web`, `res-02-db`, `res-02-reminders`) with `0.0.0.0:$PORT`.
> - **Telegram Configuration:** Managed via `@BotFather` + `scripts/register_telegram_webhook.py`.
> - **Production Database:** Uses Render managed PostgreSQL with non-destructive startup (`APP_ENV=production`).

---

## 1. Render Account Preparation
1. Create or sign in to your Render account at `https://dashboard.render.com`.
2. Connect your GitHub account under **Account Settings -> GitHub**.

## 2. GitHub Repository Connection
1. Push your latest verified branch (`main`) to `Umesh0303/res-02-table-reservation-agent`.
2. Ensure `.env` is **never** committed (`.gitignore` and `.dockerignore` exclude it).

## 3. PostgreSQL Creation
Using `render.yaml` (recommended), Render automatically creates:
- Database service: `res-02-db` (`databaseName: res_agent`, `user: res_user`).
If creating manually: **New -> PostgreSQL**, copy the **Internal Database URL** for `DATABASE_URL`.

## 4. Render Web Service Creation
If creating manually instead of Blueprint:
- **Runtime:** Docker (`./Dockerfile`)
- **Docker Command:** `uvicorn app.api:app --host 0.0.0.0 --port $PORT`
- **Health Check Path:** `/health`

## 5. Blueprint Deployment Instructions (Recommended)
1. In Render Dashboard, click **New -> Blueprint**.
2. Select the `res-02-table-reservation-agent` repository.
3. Render reads `render.yaml` and provisions:
   - `res-02-db` (Managed PostgreSQL)
   - `res-02-web` (FastAPI + WebChat + Telegram webhook)
   - `res-02-reminders` (Cron Job every 15 minutes running `python -m app.reminders`)
4. Fill in the `sync: false` secrets when prompted, then click **Apply**.

## 6. Environment Variable Configuration
Set these environment variables in Render (**Dashboard -> Service -> Environment**):
- **Auto-wired by Blueprint:** `DATABASE_URL`, `APP_ENV=production`, `LOG_LEVEL=INFO`, `CLIENT_CONFIG_PATH=config/client.yaml`, `LANGFUSE_HOST=https://cloud.langfuse.com`.
- **Obtain from LLM Provider:** `LLM_MODEL` (e.g. `google_genai:gemini-2.5-flash`), `GOOGLE_API_KEY`.
- **Obtain from Render:** `PUBLIC_BASE_URL` (your service's `https://<name>.onrender.com` URL), `CORS_ORIGINS` (same `https://...` URL).
- **Obtain from BotFather / Yourself:** `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET` (generate a random 32+ char string), `TELEGRAM_MANAGER_CHAT_ID` (optional manager Telegram chat ID).
- **Optional Observability:** `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`.

## 7. Database Initialization
On startup (`APP_ENV=production`), `app/api.py` runs `init_schema_and_seed()`:
- Creates `app_metadata`, `langgraph_checkpoints`, `langgraph_writes`, `telegram_updates`, `reservation_reminders`, `tables`, and `reservations`.
- Seeds `tables` from `CLIENT_CONFIG_PATH`'s `tables_csv` **only if `tables` is empty**.
- **Never** deletes production reservations or overwrites existing tables.
To run manually via Render Shell:
```bash
python -m scripts.init_db
```

## 8. Client Configuration Selection
Set `CLIENT_CONFIG_PATH=config/client.yaml` (Trattoria Bella) or `config/client_b.yaml` (Bonsai Sushi). Use **one isolated database per restaurant deployment** in production.

## 9. Telegram BotFather Setup
1. Open `@BotFather` on Telegram and run `/newbot`.
2. Save the **Bot Token** into Render's `TELEGRAM_BOT_TOKEN` environment variable.
3. Generate a random secret string and save it in `TELEGRAM_WEBHOOK_SECRET`.

## 10. Telegram Webhook Registration
Run locally (with `.env` or exported `PUBLIC_BASE_URL`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`) or in Render Shell:
```bash
python scripts/register_telegram_webhook.py --action set
python scripts/register_telegram_webhook.py --action info
```
To remove the webhook:
```bash
python scripts/register_telegram_webhook.py --action delete
```

## 11. WebChat Public URL
Once deployed, open `https://<your-service>.onrender.com/` (or `/webchat`) in any desktop or mobile browser.

## 12. Production Health-Check Verification
```bash
curl -fsS https://<your-service>.onrender.com/health
```
Expected: `{"status":"healthy","application":"RES-02 Table Reservation Agent","database":"connected"}`.

## 13. Manager Approval Verification
1. Request a booking above `large_party_threshold` (e.g., 12 guests for Trattoria Bella).
2. Confirm status is `pending_approval` (and manager receives a Telegram alert if `TELEGRAM_MANAGER_CHAT_ID` is set).
3. Approve or reject via `POST /approve`:
```bash
curl -X POST https://<your-service>.onrender.com/approve \
  -H "Content-Type: application/json" \
  -d '{"thread_id":"<thread_id>","approve":true,"approved_by":"manager","feedback":"Approved"}'
```

## 14. Booking and Cancellation Testing
Use WebChat or Telegram to book a normal table (`<= threshold`), verify confirmation, then ask to cancel using your phone number and confirm cancellation.

## 15. Reminder Verification
`res-02-reminders` runs `python -m app.reminders` every 15 minutes (`*/15 * * * *`), querying confirmed reservations within 3 hours and recording sent IDs in `reservation_reminders` to prevent duplicates.

## 16. Troubleshooting
- **503 on `/health`:** Verify `DATABASE_URL` and that `res-02-db` is healthy.
- **401 on `/webhooks/telegram`:** Ensure `TELEGRAM_WEBHOOK_SECRET` in Render matches the `secret_token` registered via `register_telegram_webhook.py`.
- **WebChat CORS error:** Add your exact `https://<your-service>.onrender.com` origin to `CORS_ORIGINS` / `PUBLIC_BASE_URL`.

## 17. Redeployment Instructions
Push to `main` (auto-deploy) or click **Manual Deploy -> Deploy latest commit** in Render Dashboard. Existing PostgreSQL reservations and LangGraph checkpoints persist across restarts.

## 18. Rollback Procedures
In Render Dashboard -> **Events / Deploys**, select the previous healthy deploy and click **Rollback to this deploy**. Do **not** delete or reset `res-02-db`.
