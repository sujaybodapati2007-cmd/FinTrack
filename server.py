"""HTTP server and REST API router for FinTrack Smart Expense Tracker."""

from __future__ import annotations

import json
import mimetypes
import re
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

from backend import auth, services
from backend.config import (
    ALLOWED_STATIC_FILES,
    DB_PATH,
    FRONTEND_DIR,
    HOST,
    PORT,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
)
from backend.db import db_session, init_db

MAX_BODY_BYTES = 1_048_576  # 1 MB

TRANSACTION_ID_RE = re.compile(r"^/api/transactions/(\d+)$")
BUDGET_ID_RE = re.compile(r"^/api/budgets/(\d+)$")
RECURRING_ID_RE = re.compile(r"^/api/recurring/(\d+)$")


class FinTrackHandler(BaseHTTPRequestHandler):
    """Serves static frontend assets and /api/* JSON endpoints."""

    server_version = "FinTrack/1.0"
    db_path: Path = DB_PATH
    static_dir: Path = FRONTEND_DIR

    def _get_session_token(self) -> str | None:
        raw_cookie = self.headers.get("Cookie")
        if not raw_cookie:
            return None
        jar = cookies.SimpleCookie()
        try:
            jar.load(raw_cookie)
        except cookies.CookieError:
            return None
        morsel = jar.get(SESSION_COOKIE_NAME)
        return morsel.value if morsel else None

    def _build_session_cookie(self, token: str, max_age: int) -> str:
        return (
            f"{SESSION_COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax; "
            f"Max-Age={max_age}"
        )

    def _cors_headers(self) -> list[tuple[str, str]]:
        origin = self.headers.get("Origin")
        if not origin:
            return []
        if origin == "null" or origin.startswith("http://127.0.0.1:") or origin.startswith("http://localhost:"):
            return [
                ("Access-Control-Allow-Origin", origin),
                ("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS"),
                ("Access-Control-Allow-Headers", "Content-Type"),
                ("Vary", "Origin"),
            ]
        return []

    def _send_json(
        self,
        status_code: int,
        payload: object,
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in self._cors_headers():
            self.send_header(name, value)
        if extra_headers:
            for name, value in extra_headers:
                self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        for name, value in self._cors_headers():
            self.send_header(name, value)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_csv(self, filename: str, csv_content: str) -> None:
        body = csv_content.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header(
            "Content-Disposition", f'attachment; filename="{filename}"'
        )
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict:
        raw_length = self.headers.get("Content-Length")
        if not raw_length:
            return {}
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise services.ValidationError("Invalid Content-Length header.") from exc

        if length < 0 or length > MAX_BODY_BYTES:
            raise services.ValidationError("Request payload is too large.")
        if length == 0:
            return {}

        raw_bytes = self.rfile.read(length)
        try:
            data = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise services.ValidationError("Invalid JSON request body.") from exc

        if not isinstance(data, dict):
            raise services.ValidationError("JSON body must be an object.")
        return data

    def _serve_static(self, path: str) -> None:
        target_name = "index.html" if path in ("", "/") else path.lstrip("/")
        if target_name not in ALLOWED_STATIC_FILES:
            self._send_json(404, {"error": "Not found."})
            return

        file_path = (self.static_dir / target_name).resolve()
        if not file_path.is_file() or file_path.parent != self.static_dir.resolve():
            self._send_json(404, {"error": "Not found."})
            return

        content = file_path.read_bytes()
        mime_type, _ = mimetypes.guess_type(str(file_path))
        content_type = mime_type or "application/octet-stream"
        if content_type.startswith("text/") or content_type == "application/javascript":
            content_type = f"{content_type}; charset=utf-8"

        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(content)

    def _handle_api(self, method: str, parsed_url) -> None:
        path = parsed_url.path
        qs = parse_qs(parsed_url.query)

        def param(name: str, default: str = "") -> str:
            values = qs.get(name)
            return values[0] if values else default

        try:
            if path == "/api/health" and method == "GET":
                with db_session(self.db_path) as conn:
                    conn.execute("SELECT 1").fetchone()
                self._send_json(200, {"status": "ok"})
                return

            if path == "/api/auth/me" and method == "GET":
                with db_session(self.db_path) as conn:
                    user = auth.resolve_user(conn, self._get_session_token())
                self._send_json(200, {"user": user})
                return

            if path == "/api/auth/register" and method == "POST":
                body = self._read_json_body()
                with db_session(self.db_path) as conn:
                    user = auth.register_user(
                        conn,
                        body.get("name", ""),
                        body.get("email", ""),
                        body.get("password", ""),
                    )
                    token, _ = auth.create_session(conn, user["id"])
                cookie_header = self._build_session_cookie(token, SESSION_TTL_SECONDS)
                self._send_json(
                    201,
                    {"user": user},
                    extra_headers=[("Set-Cookie", cookie_header)],
                )
                return

            if path == "/api/auth/login" and method == "POST":
                body = self._read_json_body()
                with db_session(self.db_path) as conn:
                    user = auth.authenticate_user(
                        conn,
                        body.get("email", ""),
                        body.get("password", ""),
                    )
                    token, _ = auth.create_session(conn, user["id"])
                cookie_header = self._build_session_cookie(token, SESSION_TTL_SECONDS)
                self._send_json(
                    200,
                    {"user": user},
                    extra_headers=[("Set-Cookie", cookie_header)],
                )
                return

            if path == "/api/auth/logout" and method == "POST":
                with db_session(self.db_path) as conn:
                    auth.delete_session(conn, self._get_session_token())
                    default_user = auth.resolve_user(conn, None)
                clear_cookie = self._build_session_cookie("", 0)
                self._send_json(
                    200,
                    {"user": default_user},
                    extra_headers=[("Set-Cookie", clear_cookie)],
                )
                return

            if path == "/api/summary" and method == "GET":
                with db_session(self.db_path) as conn:
                    user = auth.resolve_user(conn, self._get_session_token())
                    data = services.get_summary(
                        conn, user["id"], month=param("month") or None
                    )
                self._send_json(200, data)
                return

            if path == "/api/analytics" and method == "GET":
                with db_session(self.db_path) as conn:
                    user = auth.resolve_user(conn, self._get_session_token())
                    data = services.get_monthly_analytics(
                        conn, user["id"], month=param("month") or None
                    )
                self._send_json(200, data)
                return

            if path == "/api/dashboard" and method == "GET":
                month = param("month") or None
                with db_session(self.db_path) as conn:
                    user = auth.resolve_user(conn, self._get_session_token())
                    uid = user["id"]
                    auto_posted = services.process_due_recurring(conn, uid)
                    payload = {
                        "user": user,
                        "autoPostedCount": auto_posted,
                        "summary": services.get_summary(conn, uid, month=month),
                        "analytics": services.get_monthly_analytics(
                            conn, uid, month=month
                        ),
                        "budgets": services.list_budgets(conn, uid),
                        "recurring": services.list_recurring_rules(conn, uid),
                        "categories": services.list_categories(conn, uid),
                        "transactions": services.list_transactions(
                            conn,
                            uid,
                            query=param("q"),
                            tx_type=param("type"),
                            category=param("category"),
                            month=param("txMonth"),
                        ),
                    }
                self._send_json(200, payload)
                return

            if path == "/api/transactions/export" and method == "GET":
                with db_session(self.db_path) as conn:
                    user = auth.resolve_user(conn, self._get_session_token())
                    csv_data = services.export_transactions_csv(
                        conn,
                        user["id"],
                        query=param("q"),
                        tx_type=param("type"),
                        category=param("category"),
                        month=param("month"),
                    )
                self._send_csv("fintrack-transactions.csv", csv_data)
                return

            if path == "/api/transactions":
                if method == "GET":
                    with db_session(self.db_path) as conn:
                        user = auth.resolve_user(conn, self._get_session_token())
                        items = services.list_transactions(
                            conn,
                            user["id"],
                            query=param("q"),
                            tx_type=param("type"),
                            category=param("category"),
                            month=param("month"),
                        )
                    self._send_json(200, {"transactions": items})
                    return

                if method == "POST":
                    body = self._read_json_body()
                    with db_session(self.db_path) as conn:
                        user = auth.resolve_user(conn, self._get_session_token())
                        result = services.create_transaction(conn, user["id"], body)
                    self._send_json(201, result)
                    return

            tx_match = TRANSACTION_ID_RE.match(path)
            if tx_match:
                tx_id = int(tx_match.group(1))
                if method == "PUT":
                    body = self._read_json_body()
                    with db_session(self.db_path) as conn:
                        user = auth.resolve_user(conn, self._get_session_token())
                        result = services.update_transaction(
                            conn, user["id"], tx_id, body
                        )
                    self._send_json(200, result)
                    return
                if method == "DELETE":
                    with db_session(self.db_path) as conn:
                        user = auth.resolve_user(conn, self._get_session_token())
                        services.delete_transaction(conn, user["id"], tx_id)
                    self._send_json(200, {"deleted": True})
                    return

            if path == "/api/budgets":
                if method == "GET":
                    with db_session(self.db_path) as conn:
                        user = auth.resolve_user(conn, self._get_session_token())
                        items = services.list_budgets(
                            conn, user["id"], month=param("month") or None
                        )
                    self._send_json(200, {"budgets": items})
                    return
                if method == "POST":
                    body = self._read_json_body()
                    with db_session(self.db_path) as conn:
                        user = auth.resolve_user(conn, self._get_session_token())
                        budget = services.create_budget(conn, user["id"], body)
                    self._send_json(201, {"budget": budget})
                    return

            budget_match = BUDGET_ID_RE.match(path)
            if budget_match:
                budget_id = int(budget_match.group(1))
                if method == "PUT":
                    body = self._read_json_body()
                    with db_session(self.db_path) as conn:
                        user = auth.resolve_user(conn, self._get_session_token())
                        budget = services.update_budget(
                            conn, user["id"], budget_id, body
                        )
                    self._send_json(200, {"budget": budget})
                    return
                if method == "DELETE":
                    with db_session(self.db_path) as conn:
                        user = auth.resolve_user(conn, self._get_session_token())
                        services.delete_budget(conn, user["id"], budget_id)
                    self._send_json(200, {"deleted": True})
                    return

            if path == "/api/recurring/run" and method == "POST":
                body = self._read_json_body()
                with db_session(self.db_path) as conn:
                    user = auth.resolve_user(conn, self._get_session_token())
                    posted = services.process_due_recurring(
                        conn, user["id"], up_to_date=body.get("upToDate")
                    )
                self._send_json(200, {"postedCount": posted})
                return

            if path == "/api/recurring":
                if method == "GET":
                    with db_session(self.db_path) as conn:
                        user = auth.resolve_user(conn, self._get_session_token())
                        items = services.list_recurring_rules(conn, user["id"])
                    self._send_json(200, {"recurring": items})
                    return
                if method == "POST":
                    body = self._read_json_body()
                    with db_session(self.db_path) as conn:
                        user = auth.resolve_user(conn, self._get_session_token())
                        rule = services.create_recurring_rule(conn, user["id"], body)
                    self._send_json(201, {"rule": rule})
                    return

            recurring_match = RECURRING_ID_RE.match(path)
            if recurring_match:
                rule_id = int(recurring_match.group(1))
                if method == "PUT":
                    body = self._read_json_body()
                    with db_session(self.db_path) as conn:
                        user = auth.resolve_user(conn, self._get_session_token())
                        rule = services.update_recurring_rule(
                            conn, user["id"], rule_id, body
                        )
                    self._send_json(200, {"rule": rule})
                    return
                if method == "DELETE":
                    with db_session(self.db_path) as conn:
                        user = auth.resolve_user(conn, self._get_session_token())
                        services.delete_recurring_rule(conn, user["id"], rule_id)
                    self._send_json(200, {"deleted": True})
                    return

            if path == "/api/import" and method == "POST":
                body = self._read_json_body()
                with db_session(self.db_path) as conn:
                    user = auth.resolve_user(conn, self._get_session_token())
                    result = services.import_workspace_data(conn, user["id"], body)
                self._send_json(200, result)
                return

            self._send_json(404, {"error": "API endpoint not found."})

        except auth.AuthError as exc:
            self._send_json(exc.status_code, {"error": exc.message})
        except services.ServiceError as exc:
            self._send_json(exc.status_code, {"error": exc.message})
        except Exception:
            self._send_json(500, {"error": "Internal server error."})

    def _dispatch(self, method: str) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/"):
            self._handle_api(method, parsed)
            return
        if method == "GET":
            self._serve_static(parsed.path)
            return
        self._send_json(405, {"error": "Method not allowed."})

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")


def create_server(
    host: str = HOST,
    port: int = PORT,
    db_path: Path | None = None,
    static_dir: Path | None = None,
) -> ThreadingHTTPServer:
    """Initialize SQLite database and return a configured ThreadingHTTPServer."""
    target_db = Path(db_path) if db_path is not None else DB_PATH
    target_static = Path(static_dir) if static_dir is not None else FRONTEND_DIR
    init_db(target_db)

    class ConfiguredHandler(FinTrackHandler):
        pass

    ConfiguredHandler.db_path = target_db
    ConfiguredHandler.static_dir = target_static

    return ThreadingHTTPServer((host, port), ConfiguredHandler)


def run_server(host: str = HOST, port: int = PORT) -> None:
    """Start the FinTrack HTTP server and block until interrupted."""
    server = create_server(host=host, port=port)
    actual_host, actual_port = server.server_address[:2]
    print(f"FinTrack server running at http://{actual_host}:{actual_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down FinTrack server...")
    finally:
        server.server_close()
