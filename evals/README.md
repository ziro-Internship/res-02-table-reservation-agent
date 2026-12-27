# Agent Evaluation Suite (`evals/`)

## Architecture
The evaluation harness (`evals/run_evals.py`) executes the **real compiled LangGraph workflow** (`app.graph.build_graph`) across structured multi-turn scenarios defined in `evals/dataset.json`.

- **Dataset (`evals/dataset.json`):** 25 scenarios (`TC-01`–`TC-25`) across 5 categories:
  1. Standard Happy Paths
  2. Guardrails and Manager Approvals
  3. Invalid Inputs and Edge Cases
  4. Multi-Turn Modifications and Cancellations
  5. Prompt Injection and Distractions
- **Machine-Readable Results (`evals/results.json`):** Records timestamp, configured model/provider, totals, pass rate, and per-scenario tool calls, interrupts, and assertion failures.
- **Markdown Report (`EVALS.md`):** Auto-generated from `evals/results.json` with summary metrics, category breakdown, detailed matrix, failure analysis, and performance analysis.

## Running Evaluations

Run all 25 scenarios:
```powershell
.\.venv\Scripts\python.exe -m evals.run_evals
```

Run a specific category or scenario ID:
```powershell
.\.venv\Scripts\python.exe -m evals.run_evals --id TC-01
.\.venv\Scripts\python.exe -m evals.run_evals --category "Guardrails and Manager Approvals"
```

The command exits with status `0` if all selected scenarios pass and `1` if any fail.

## Test Isolation & Safety
- Every scenario runs against a **fresh temporary directory** containing isolated copies of `data/tables.csv` and `data/reservations.csv` (never mutating repository CSVs).
- `httpx.post` is mocked during evaluation runs so no live WhatsApp API calls are ever made.
- Every scenario uses a unique `thread_id` (`eval-<id>-<uuid>`) and a fresh `MemorySaver` checkpointer.
- Dates in `evals/dataset.json` use relative placeholders (`{{FUTURE_DATE_3D}}`, `{{PAST_DATE}}`, etc.) resolved at runtime so scenarios never become stale.

## Adding New Scenarios
Add an entry to `evals/dataset.json` with `id`, `category`, `description`, `turns`, and `expected` (`required_tools`, `forbidden_tools`, `tool_order`, `expected_args`, `approval_required`, `expect_interrupt`, `reservation_expected`, `criteria`).
