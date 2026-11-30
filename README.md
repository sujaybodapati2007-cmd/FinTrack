# FinTrack

Personal finance and expense tracker with an HTML/CSS/JS dashboard, Python HTTP backend, and SQLite persistence.

## Running locally

```bash
python3 app.py
```

Open `http://127.0.0.1:8000` in your browser.

To run on another port:

```bash
FINTRACK_PORT=8080 python3 app.py
```

## Project layout

- `frontend/index.html`, `frontend/style.css`, `frontend/action.js` — dashboard UI and API client
- `backend/config.py` — paths, port, and session secret handling
- `backend/db.py` — SQLite schema and connection helpers
- `backend/auth.py` — password hashing and cookie sessions
- `backend/services.py` — transactions, budgets, analytics, recurring rules, and CSV export
- `backend/server.py` — HTTP router and static file handler
- `app.py` — server entrypoint
- `tests/test_api.py` — API and database integration tests

## Running tests

```bash
python3 -m unittest discover -s tests -v
```
