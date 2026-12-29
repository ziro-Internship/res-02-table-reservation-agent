# Setup Guide — Table Reservation Agent

## 1. Project Overview

**res-02-table-reservation-agent** is a WhatsApp-first AI Table Reservation Agent for restaurant and café managers, built as part of the **Ziro.digital 20-Day Agent Internship**.

The project is built with **LangGraph** and **FastAPI** and includes a human-in-the-loop approval gate before executing sensitive actions (such as group bookings above 10 people, private-area bookings, and deposit requests). Without a configured LLM API key, the agent runs in an offline rule-based mode (`OfflineLLM`) so local development and automated tests work out of the box.

---

## 2. Prerequisites

- **Python** (see [Required Python Version](#3-required-python-version))
- **pip** (included with Python)
- **Git**
- *(Optional)* **Docker & Docker Compose** for containerized deployment (`Dockerfile` / `docker-compose.yml`)
- *(Optional)* An API key for Google Gemini, OpenAI, or Groq if running with a live LLM

---

## 3. Required Python Version

- **Target version:** Python **3.12** (configured in `.github/workflows/tests.yml` and `Dockerfile`).
- **Local compatibility:** Python **3.13.14** is also compatible with the project dependencies.

Verify your Python installation in PowerShell:

```powershell
python --version
```

---

## 4. Virtual Environment Creation

From the repository root (`res-02-table-reservation-agent`), create an isolated virtual environment in `.venv`:

```powershell
python -m venv .venv
```

---

## 5. Virtual Environment Activation (Windows PowerShell)

Activate `.venv` in Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

Once activated, your terminal prompt will show `(.venv)`. You can confirm the active interpreter with:

```powershell
python --version
```

> **Note:** On macOS/Linux (or Git Bash), activate with `source .venv/bin/activate`.

---

## 6. Dependency Installation

Upgrade `pip` and install the dependencies declared in `requirements.txt`:

```powershell
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### Optional: Live LLM Provider Packages
`requirements.txt` keeps the LLM provider packages commented out by default so you only install what you need:
- `langchain-google-genai>=2.1` (for Google Gemini)
- `langchain-openai>=0.3` (for OpenAI)
- `langchain-groq>=0.3` (for Groq)

If you plan to use a live LLM, uncomment your chosen provider in `requirements.txt` and re-run `pip install -r requirements.txt`.

---

## 7. Environment Variable Configuration

Copy the example environment file to `.env`:

```powershell
Copy-Item .env.example .env
```

Edit `.env` as needed:
- **Offline mode (default):** Leave `LLM_MODEL=` empty. The agent uses `OfflineLLM` in `app/llm.py` and requires no API keys.
- **Live LLM mode:** Set `LLM_MODEL` using `"<provider>:<model name>"` and provide the matching API key:
  - `LLM_MODEL=google_genai:gemini-2.5-flash` with `GOOGLE_API_KEY=...`
  - `LLM_MODEL=openai:gpt-4o-mini` with `OPENAI_API_KEY=...`
  - `LLM_MODEL=groq:llama-3.3-70b-versatile` with `GROQ_API_KEY=...`
- **Optional tracing:** `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and `LANGFUSE_HOST`.

> **Security:** Never commit `.env` or any real API keys, tokens, or customer data. `.gitignore` excludes `.env`, `*.env`, and `.env.*` while preserving `.env.example`.

---

## 8. Running the Project

Ensure `.venv` is activated before running any of the commands below.

### Generate Synthetic Sample Data (Optional)
Generates synthetic records into `data/sample.json`:

```powershell
python scripts/generate_data.py --rows 200
```

### Run the Terminal CLI Agent
Starts an interactive chat loop in the terminal (`app/graph.py`):

```powershell
python -m app.graph
```

### Run the FastAPI Server
Starts the HTTP API (`app/api.py`) on `http://localhost:8000`:

```powershell
uvicorn app.api:app --reload
```

Available endpoints:
- `GET /health` — health check
- `POST /chat` — send a message (`thread_id`, `message`)
- `POST /approve` — approve or reject a `pending_action` (`thread_id`, `approve`)

---

## 9. Running Tests and Evaluations

### Run Automated Tests
Runs the `pytest` suite (`tests/test_api.py`, `tests/test_graph.py`, `tests/test_tools.py`):

```powershell
pytest -q
```

### Run Scripted Evaluations
Runs the evaluation suite (`evals/dataset.json`) and writes `EVALS.md` and `evals/results.json`:

```powershell
python evals/run_evals.py
```

---

## 10. Common Setup Issues & Solutions

### 1. PowerShell blocks `.venv\Scripts\Activate.ps1`
**Symptom:** `cannot be loaded because running scripts is disabled on this system.`  
**Solution:** Allow local scripts for your current user and retry activation:
```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
.\.venv\Scripts\Activate.ps1
```

### 2. `py --version` says `No installed Python found!`
**Symptom:** The Windows `py` launcher is not installed or registered, even though `python` works.  
**Solution:** Use `python` directly (`python --version`, `python -m venv .venv`).

### 3. `pip install` fails with network or SSL errors
**Symptom:** `pip` cannot reach PyPI.  
**Solution:** Ensure you have an active internet connection (and are not blocked by a proxy/firewall) before running `pip install -r requirements.txt`.

### 4. Error when `LLM_MODEL` is set in `.env`
**Symptom:** `ImportError` or authentication error when calling `init_chat_model(...)`.  
**Solution:** Confirm the matching provider package is uncommented and installed from `requirements.txt`, and that the corresponding API key (`GOOGLE_API_KEY`, `OPENAI_API_KEY`, or `GROQ_API_KEY`) is set in `.env`. To test without an API key, clear `LLM_MODEL=` in `.env`.
