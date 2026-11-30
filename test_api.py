"""End-to-end API and security tests for FinTrack Smart Expense Tracker."""

from __future__ import annotations

import http.cookiejar
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

from backend.server import create_server


class FinTrackApiTests(unittest.TestCase):
    """Spins up a real ThreadingHTTPServer against a temporary SQLite DB."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test_fintrack.db"
        self.server = create_server(host="127.0.0.1", port=0, db_path=self.db_path)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        self.cookie_jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookie_jar)
        )

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp_dir.cleanup()

    def request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        opener: urllib.request.OpenerDirector | None = None,
    ) -> tuple[int, object, dict[str, str]]:
        client = opener or self.opener
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=headers, method=method
        )
        try:
            with client.open(req) as resp:
                raw = resp.read().decode("utf-8")
                ctype = resp.headers.get("Content-Type", "")
                parsed = json.loads(raw) if "application/json" in ctype else raw
                return resp.status, parsed, dict(resp.headers)
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8")
            ctype = err.headers.get("Content-Type", "")
            parsed = json.loads(raw) if "application/json" in ctype else raw
            return err.code, parsed, dict(err.headers)

    def test_health_and_static_security(self) -> None:
        status, data, _ = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(data["status"], "ok")

        status, html, _ = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("FinTrack", html)

        for forbidden in ("/app.py", "/backend/db.py", "/data/fintrack.db", "/../etc/passwd"):
            status, _, _ = self.request("GET", forbidden)
            self.assertEqual(status, 404, f"Expected 404 for {forbidden}")

    def test_transactions_crud_summary_analytics_and_csv(self) -> None:
        today = date.today().isoformat()
        month = today[:7]

        # Create income
        status, res, _ = self.request(
            "POST",
            "/api/transactions",
            {
                "description": "Monthly Salary",
                "amount": 50000,
                "category": "Salary",
                "type": "income",
                "date": today,
                "notes": "Direct deposit",
            },
        )
        self.assertEqual(status, 201)
        income_tx = res["transaction"]
        self.assertEqual(income_tx["amount"], 50000.0)

        # Create expense
        status, res, _ = self.request(
            "POST",
            "/api/transactions",
            {
                "description": "Grocery Run",
                "amount": 1500,
                "category": "Food",
                "type": "expense",
                "date": today,
            },
        )
        self.assertEqual(status, 201)
        expense_tx = res["transaction"]

        # Update expense
        status, res, _ = self.request(
            "PUT",
            f"/api/transactions/{expense_tx['id']}",
            {
                "description": "Supermarket",
                "amount": 2000,
                "category": "Food",
                "type": "expense",
                "date": today,
                "notes": "Weekly groceries",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(res["transaction"]["amount"], 2000.0)
        self.assertEqual(res["transaction"]["description"], "Supermarket")

        # Dashboard summary
        status, summary, _ = self.request("GET", f"/api/summary?month={month}")
        self.assertEqual(status, 200)
        self.assertEqual(summary["totalIncome"], 50000.0)
        self.assertEqual(summary["totalExpenses"], 2000.0)
        self.assertEqual(summary["balance"], 48000.0)
        self.assertEqual(summary["monthlySpent"], 2000.0)

        # Analytics
        status, analytics, _ = self.request("GET", f"/api/analytics?month={month}")
        self.assertEqual(status, 200)
        self.assertEqual(analytics["totalSpending"], 2000.0)
        self.assertEqual(analytics["categories"][0]["name"], "Food")
        self.assertEqual(analytics["categories"][0]["percentage"], 100.0)

        # Search and type filter
        status, filtered, _ = self.request("GET", "/api/transactions?q=super&type=expense")
        self.assertEqual(status, 200)
        self.assertEqual(len(filtered["transactions"]), 1)

        # CSV export
        status, csv_text, headers = self.request("GET", "/api/transactions/export")
        self.assertEqual(status, 200)
        self.assertIn("text/csv", headers.get("Content-Type", ""))
        self.assertIn("Supermarket", csv_text)
        self.assertIn("Monthly Salary", csv_text)

        # Delete
        status, _, _ = self.request("DELETE", f"/api/transactions/{expense_tx['id']}")
        self.assertEqual(status, 200)

        status, _, _ = self.request("DELETE", f"/api/transactions/{expense_tx['id']}")
        self.assertEqual(status, 404)

    def test_validation_errors(self) -> None:
        today = date.today().isoformat()
        status, _, _ = self.request(
            "POST",
            "/api/transactions",
            {
                "description": "Invalid",
                "amount": -50,
                "category": "Food",
                "type": "expense",
                "date": today,
            },
        )
        self.assertEqual(status, 400)

        status, _, _ = self.request(
            "POST",
            "/api/transactions",
            {
                "description": "Bad date",
                "amount": 100,
                "category": "Food",
                "type": "expense",
                "date": "2026-99-99",
            },
        )
        self.assertEqual(status, 400)

    def test_budgets_and_threshold_alerts(self) -> None:
        today = date.today().isoformat()

        # Create Food budget of 1000
        status, res, _ = self.request(
            "POST", "/api/budgets", {"category": "Food", "amount": 1000}
        )
        self.assertEqual(status, 201)
        budget_id = res["budget"]["id"]

        # Duplicate budget conflict
        status, _, _ = self.request(
            "POST", "/api/budgets", {"category": "food", "amount": 2000}
        )
        self.assertEqual(status, 409)

        # Spend 850 -> warning (>= 80%)
        status, res, _ = self.request(
            "POST",
            "/api/transactions",
            {
                "description": "Dinner",
                "amount": 850,
                "category": "Food",
                "type": "expense",
                "date": today,
            },
        )
        self.assertEqual(status, 201)
        self.assertIsNotNone(res["budgetAlert"])
        self.assertEqual(res["budgetAlert"]["level"], "warning")

        # Spend 150 -> limit (100%)
        status, res, _ = self.request(
            "POST",
            "/api/transactions",
            {
                "description": "Coffee",
                "amount": 150,
                "category": "Food",
                "type": "expense",
                "date": today,
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(res["budgetAlert"]["level"], "limit")

        # Spend 100 -> exceeded (> 100%)
        status, res, _ = self.request(
            "POST",
            "/api/transactions",
            {
                "description": "Snacks",
                "amount": 100,
                "category": "Food",
                "type": "expense",
                "date": today,
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(res["budgetAlert"]["level"], "exceeded")
        self.assertEqual(res["budgetAlert"]["exceededBy"], 100.0)

        # Update budget to 1500
        status, res, _ = self.request(
            "PUT", f"/api/budgets/{budget_id}", {"category": "Food", "amount": 1500}
        )
        self.assertEqual(status, 200)
        self.assertEqual(res["budget"]["spent"], 1100.0)
        self.assertEqual(res["budget"]["status"], "safe")

        # Delete budget
        status, _, _ = self.request("DELETE", f"/api/budgets/{budget_id}")
        self.assertEqual(status, 200)

    def test_auth_and_user_isolation(self) -> None:
        today = date.today().isoformat()

        # Default workspace creates a transaction
        status, _, _ = self.request(
            "POST",
            "/api/transactions",
            {
                "description": "Default Workspace Item",
                "amount": 250,
                "category": "Other",
                "type": "expense",
                "date": today,
            },
        )
        self.assertEqual(status, 201)

        # Register new user
        status, res, _ = self.request(
            "POST",
            "/api/auth/register",
            {
                "name": "Alice",
                "email": "alice@example.com",
                "password": "secret123",
            },
        )
        self.assertEqual(status, 201)
        self.assertFalse(res["user"]["isDefaultWorkspace"])

        # Alice should see 0 transactions initially
        status, data, _ = self.request("GET", "/api/transactions")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["transactions"]), 0)

        # Alice adds her own transaction
        status, _, _ = self.request(
            "POST",
            "/api/transactions",
            {
                "description": "Alice Rent",
                "amount": 12000,
                "category": "Bills",
                "type": "expense",
                "date": today,
            },
        )
        self.assertEqual(status, 201)

        # Logout returns to default workspace
        status, res, _ = self.request("POST", "/api/auth/logout")
        self.assertEqual(status, 200)
        self.assertTrue(res["user"]["isDefaultWorkspace"])

        status, data, _ = self.request("GET", "/api/transactions")
        self.assertEqual(len(data["transactions"]), 1)
        self.assertEqual(data["transactions"][0]["description"], "Default Workspace Item")

        # Invalid login fails
        status, _, _ = self.request(
            "POST",
            "/api/auth/login",
            {"email": "alice@example.com", "password": "wrongpassword"},
        )
        self.assertEqual(status, 401)

        # Valid login restores Alice's data
        status, _, _ = self.request(
            "POST",
            "/api/auth/login",
            {"email": "alice@example.com", "password": "secret123"},
        )
        self.assertEqual(status, 200)
        status, data, _ = self.request("GET", "/api/transactions")
        self.assertEqual(len(data["transactions"]), 1)
        self.assertEqual(data["transactions"][0]["description"], "Alice Rent")

    def test_import_legacy_localstorage(self) -> None:
        today = date.today().isoformat()
        status, res, _ = self.request(
            "POST",
            "/api/import",
            {
                "transactions": [
                    {
                        "description": "Migrated Coffee",
                        "amount": 120,
                        "category": "Food",
                        "type": "expense",
                        "date": today,
                    }
                ],
                "budgets": [{"category": "Food", "amount": 3000}],
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(res["importedTransactions"], 1)
        self.assertEqual(res["importedBudgets"], 1)

    def test_analytics_trend_and_recurring_rules(self) -> None:
        # Add transactions across two months for MoM comparison and 6-month trend
        self.request(
            "POST",
            "/api/transactions",
            {
                "description": "Jan Salary",
                "amount": 10000,
                "category": "Salary",
                "type": "income",
                "date": "2026-01-05",
            },
        )
        self.request(
            "POST",
            "/api/transactions",
            {
                "description": "Jan Groceries",
                "amount": 2000,
                "category": "Food",
                "type": "expense",
                "date": "2026-01-12",
            },
        )
        self.request(
            "POST",
            "/api/transactions",
            {
                "description": "Feb Rent",
                "amount": 3000,
                "category": "Bills",
                "type": "expense",
                "date": "2026-02-10",
            },
        )

        status, analytics, _ = self.request("GET", "/api/analytics?month=2026-02")
        self.assertEqual(status, 200)
        self.assertEqual(analytics["totalSpending"], 3000.0)
        self.assertEqual(analytics["previousMonthSpending"], 2000.0)
        self.assertEqual(analytics["changePercent"], 50.0)
        self.assertEqual(len(analytics["trend"]), 6)
        self.assertEqual(analytics["trend"][-1]["month"], "2026-02")

        # Recurring rule with month-end clamping (2026-01-31 -> 2026-02-28)
        status, res, _ = self.request(
            "POST",
            "/api/recurring",
            {
                "description": "Cloud Storage",
                "amount": 199,
                "category": "Bills",
                "type": "expense",
                "frequency": "monthly",
                "nextDate": "2026-01-31",
            },
        )
        self.assertEqual(status, 201)
        rule_id = res["rule"]["id"]

        status, run_res, _ = self.request(
            "POST", "/api/recurring/run", {"upToDate": "2026-02-15"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(run_res["postedCount"], 1)

        status, rules_res, _ = self.request("GET", "/api/recurring")
        self.assertEqual(status, 200)
        self.assertEqual(rules_res["recurring"][0]["nextDate"], "2026-02-28")

        # Pause rule
        status, toggle_res, _ = self.request(
            "PUT", f"/api/recurring/{rule_id}", {"active": False}
        )
        self.assertEqual(status, 200)
        self.assertFalse(toggle_res["rule"]["active"])

        # Paused rule does not post
        status, run_res, _ = self.request(
            "POST", "/api/recurring/run", {"upToDate": "2026-03-05"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(run_res["postedCount"], 0)

        # Delete rule
        status, _, _ = self.request("DELETE", f"/api/recurring/{rule_id}")
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
