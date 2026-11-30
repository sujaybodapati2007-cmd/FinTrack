"""Core business logic and validation for FinTrack transactions, budgets, and analytics."""

from __future__ import annotations

import calendar
import csv
import io
import math
import sqlite3
from datetime import date, datetime, timedelta


class ServiceError(Exception):
    """Domain error mapped cleanly to an HTTP status code."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class ValidationError(ServiceError):
    def __init__(self, message: str) -> None:
        super().__init__(message, 400)


class NotFoundError(ServiceError):
    def __init__(self, message: str) -> None:
        super().__init__(message, 404)


class ConflictError(ServiceError):
    def __init__(self, message: str) -> None:
        super().__init__(message, 409)


def current_month_str() -> str:
    return date.today().strftime("%Y-%m")


def normalize_text(value: str) -> str:
    return " ".join(str(value or "").strip().split())


def normalize_category(category: str) -> tuple[str, str]:
    display = normalize_text(category)
    return display, display.lower()


def validate_amount(value: object, label: str = "Amount") -> float:
    """Validate a positive finite currency amount rounded to 2 decimal places."""
    if isinstance(value, bool):
        raise ValidationError(f"{label} must be a positive number.")
    try:
        numeric = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{label} must be a valid number.") from exc

    if not math.isfinite(numeric) or numeric <= 0:
        raise ValidationError(f"{label} must be greater than zero.")
    if numeric > 1_000_000_000:
        raise ValidationError(f"{label} exceeds the maximum allowed limit.")
    return round(numeric, 2)


def validate_date(value: object) -> str:
    """Validate YYYY-MM-DD date string."""
    raw = str(value or "").strip()
    try:
        parsed = date.fromisoformat(raw)
    except ValueError as exc:
        raise ValidationError("Date must be in YYYY-MM-DD format.") from exc
    return parsed.isoformat()


def validate_month(value: object | None) -> str:
    """Validate YYYY-MM month string, defaulting to the current month."""
    if value is None or str(value).strip() == "":
        return current_month_str()
    raw = str(value).strip()
    try:
        datetime.strptime(raw, "%Y-%m")
    except ValueError as exc:
        raise ValidationError("Month must be in YYYY-MM format.") from exc
    return raw


def _serialize_transaction(row: sqlite3.Row) -> dict:
    return {
        "id": int(row["id"]),
        "description": row["description"],
        "amount": float(row["amount"]),
        "category": row["category"],
        "type": row["type"],
        "date": row["date"],
        "notes": row["notes"] or "",
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def get_category_spending(
    conn: sqlite3.Connection,
    user_id: int,
    category_key: str,
    month: str | None = None,
) -> float:
    """Return total expense spending for a category key in the given month."""
    target_month = validate_month(month)
    row = conn.execute(
        """
        SELECT COALESCE(SUM(amount), 0) AS total
        FROM transactions
        WHERE user_id = ?
          AND type = 'expense'
          AND category_key = ?
          AND substr(date, 1, 7) = ?
        """,
        (user_id, category_key, target_month),
    ).fetchone()
    return round(float(row["total"] or 0.0), 2)


def evaluate_budget_alert(
    conn: sqlite3.Connection,
    user_id: int,
    category_key: str,
    category_display: str,
    tx_month: str,
    previous_spending: float,
) -> dict | None:
    """Evaluate threshold crossing for a category budget in the current month."""
    if tx_month != current_month_str():
        return None

    budget = conn.execute(
        """
        SELECT category, amount
        FROM budgets
        WHERE user_id = ? AND category_key = ?
        """,
        (user_id, category_key),
    ).fetchone()
    if budget is None:
        return None

    limit = float(budget["amount"])
    current_spending = get_category_spending(conn, user_id, category_key, tx_month)
    old_percent = (previous_spending / limit) * 100.0
    new_percent = (current_spending / limit) * 100.0

    level: str | None = None
    if old_percent <= 100.0 < new_percent:
        level = "exceeded"
    elif old_percent < 100.0 <= new_percent:
        level = "limit"
    elif old_percent < 80.0 <= new_percent:
        level = "warning"

    if level is None:
        return None

    return {
        "level": level,
        "category": budget["category"] or category_display,
        "limit": round(limit, 2),
        "spent": round(current_spending, 2),
        "percent": round(new_percent, 1),
        "remaining": round(limit - current_spending, 2),
        "exceededBy": round(max(0.0, current_spending - limit), 2),
    }


def get_summary(
    conn: sqlite3.Connection, user_id: int, month: str | None = None
) -> dict:
    """Compute top-level dashboard metrics for a user."""
    target_month = validate_month(month)

    totals = conn.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN type = 'income' THEN amount ELSE 0 END), 0) AS total_income,
            COALESCE(SUM(CASE WHEN type = 'expense' THEN amount ELSE 0 END), 0) AS total_expenses,
            COALESCE(SUM(CASE WHEN type = 'expense' AND substr(date, 1, 7) = ? THEN amount ELSE 0 END), 0) AS monthly_spent,
            COALESCE(SUM(CASE WHEN type = 'income' AND substr(date, 1, 7) = ? THEN amount ELSE 0 END), 0) AS monthly_income,
            COUNT(*) AS tx_count
        FROM transactions
        WHERE user_id = ?
        """,
        (target_month, target_month, user_id),
    ).fetchone()

    budget_row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM budgets WHERE user_id = ?", (user_id,)
    ).fetchone()

    total_income = round(float(totals["total_income"] or 0.0), 2)
    total_expenses = round(float(totals["total_expenses"] or 0.0), 2)
    monthly_spent = round(float(totals["monthly_spent"] or 0.0), 2)
    monthly_income = round(float(totals["monthly_income"] or 0.0), 2)

    return {
        "month": target_month,
        "balance": round(total_income - total_expenses, 2),
        "totalIncome": total_income,
        "totalExpenses": total_expenses,
        "monthlySpent": monthly_spent,
        "monthlyIncome": monthly_income,
        "transactionCount": int(totals["tx_count"] or 0),
        "budgetCount": int(budget_row["cnt"] or 0),
    }


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta
    return total // 12, (total % 12) + 1


def _next_recurring_date(current: date, frequency: str) -> date:
    if frequency == "weekly":
        return current + timedelta(days=7)
    next_year, next_month = _shift_month(current.year, current.month, 1)
    max_day = calendar.monthrange(next_year, next_month)[1]
    return date(next_year, next_month, min(current.day, max_day))


def get_monthly_analytics(
    conn: sqlite3.Connection, user_id: int, month: str | None = None
) -> dict:
    """Return category breakdown, monthly cashflow summary, MoM comparison, and 6-month trend."""
    target_month = validate_month(month)
    year, mon = map(int, target_month.split("-"))

    prev_year, prev_mon = _shift_month(year, mon, -1)
    previous_month = f"{prev_year:04d}-{prev_mon:02d}"

    start_year, start_mon = _shift_month(year, mon, -5)
    start_month = f"{start_year:04d}-{start_mon:02d}"

    rows = conn.execute(
        """
        SELECT
            MIN(category) AS category,
            category_key,
            SUM(amount) AS total_amount,
            COUNT(*) AS tx_count
        FROM transactions
        WHERE user_id = ?
          AND type = 'expense'
          AND substr(date, 1, 7) = ?
        GROUP BY category_key
        ORDER BY total_amount DESC, category ASC
        """,
        (user_id, target_month),
    ).fetchall()

    total_spending = round(sum(float(r["total_amount"]) for r in rows), 2)
    categories = []
    for row in rows:
        amount = round(float(row["total_amount"]), 2)
        pct = round((amount / total_spending) * 100.0, 2) if total_spending > 0 else 0.0
        categories.append(
            {
                "name": row["category"],
                "amount": amount,
                "percentage": pct,
                "transactionCount": int(row["tx_count"]),
            }
        )

    cashflow = conn.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN type = 'income' AND substr(date, 1, 7) = ? THEN amount ELSE 0 END), 0) AS monthly_income,
            COALESCE(SUM(CASE WHEN type = 'expense' AND substr(date, 1, 7) = ? THEN amount ELSE 0 END), 0) AS prev_spending
        FROM transactions
        WHERE user_id = ?
        """,
        (target_month, previous_month, user_id),
    ).fetchone()

    monthly_income = round(float(cashflow["monthly_income"] or 0.0), 2)
    prev_spending = round(float(cashflow["prev_spending"] or 0.0), 2)
    net_savings = round(monthly_income - total_spending, 2)
    savings_rate = (
        round((net_savings / monthly_income) * 100.0, 1)
        if monthly_income > 0
        else None
    )
    change_percent = (
        round(((total_spending - prev_spending) / prev_spending) * 100.0, 1)
        if prev_spending > 0
        else None
    )

    trend_rows = conn.execute(
        """
        SELECT
            substr(date, 1, 7) AS ym,
            COALESCE(SUM(CASE WHEN type = 'income' THEN amount ELSE 0 END), 0) AS income,
            COALESCE(SUM(CASE WHEN type = 'expense' THEN amount ELSE 0 END), 0) AS expenses
        FROM transactions
        WHERE user_id = ?
          AND substr(date, 1, 7) BETWEEN ? AND ?
        GROUP BY ym
        """,
        (user_id, start_month, target_month),
    ).fetchall()
    trend_map = {r["ym"]: r for r in trend_rows}

    trend = []
    for offset in range(-5, 1):
        ty, tm = _shift_month(year, mon, offset)
        ym = f"{ty:04d}-{tm:02d}"
        row = trend_map.get(ym)
        trend.append(
            {
                "month": ym,
                "label": date(ty, tm, 1).strftime("%b"),
                "income": round(float(row["income"]) if row else 0.0, 2),
                "expenses": round(float(row["expenses"]) if row else 0.0, 2),
            }
        )

    return {
        "month": target_month,
        "totalSpending": total_spending,
        "monthlyIncome": monthly_income,
        "netSavings": net_savings,
        "savingsRate": savings_rate,
        "previousMonth": previous_month,
        "previousMonthSpending": prev_spending,
        "changePercent": change_percent,
        "categories": categories,
        "trend": trend,
    }


def list_categories(conn: sqlite3.Connection, user_id: int) -> list[str]:
    """Return distinct category names from user's transactions and budgets."""
    rows = conn.execute(
        """
        SELECT MIN(category) AS category, category_key
        FROM (
            SELECT category, category_key FROM transactions WHERE user_id = ?
            UNION ALL
            SELECT category, category_key FROM budgets WHERE user_id = ?
            UNION ALL
            SELECT category, category_key FROM recurring_rules WHERE user_id = ?
        )
        GROUP BY category_key
        ORDER BY category ASC
        """,
        (user_id, user_id, user_id),
    ).fetchall()
    return [r["category"] for r in rows]


def list_transactions(
    conn: sqlite3.Connection,
    user_id: int,
    query: str = "",
    tx_type: str = "",
    category: str = "",
    month: str = "",
) -> list[dict]:
    """List user transactions matching optional search and filter criteria."""
    sql = [
        "SELECT id, description, amount, category, type, date, notes, created_at, updated_at",
        "FROM transactions",
        "WHERE user_id = ?",
    ]
    params: list[object] = [user_id]

    clean_type = str(tx_type or "").strip().lower()
    if clean_type:
        if clean_type not in ("income", "expense"):
            raise ValidationError("Type filter must be 'income' or 'expense'.")
        sql.append("AND type = ?")
        params.append(clean_type)

    clean_category = normalize_text(category).lower()
    if clean_category:
        sql.append("AND category_key = ?")
        params.append(clean_category)

    clean_month = str(month or "").strip()
    if clean_month:
        validate_month(clean_month)
        sql.append("AND substr(date, 1, 7) = ?")
        params.append(clean_month)

    clean_query = str(query or "").strip().lower()
    if clean_query:
        sql.append(
            "AND (LOWER(description) LIKE ? ESCAPE '\\' "
            "OR LOWER(category) LIKE ? ESCAPE '\\' "
            "OR LOWER(type) LIKE ? ESCAPE '\\' "
            "OR LOWER(notes) LIKE ? ESCAPE '\\')"
        )
        escaped = (
            clean_query.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        pattern = f"%{escaped}%"
        params.extend([pattern, pattern, pattern, pattern])

    sql.append("ORDER BY date DESC, id DESC")
    rows = conn.execute(" ".join(sql), params).fetchall()
    return [_serialize_transaction(r) for r in rows]


def _validate_transaction_payload(payload: dict) -> tuple[str, float, str, str, str, str, str]:
    if not isinstance(payload, dict):
        raise ValidationError("Request body must be a JSON object.")

    description = normalize_text(payload.get("description", ""))
    if not description or len(description) > 160:
        raise ValidationError(
            "Description is required and must be 160 characters or fewer."
        )

    amount = validate_amount(payload.get("amount"), "Amount")

    cat_display, cat_key = normalize_category(payload.get("category", ""))
    if not cat_display or len(cat_display) > 60:
        raise ValidationError("Category is required and must be 60 characters or fewer.")

    tx_type = str(payload.get("type", "")).strip().lower()
    if tx_type not in ("income", "expense"):
        raise ValidationError("Transaction type must be 'income' or 'expense'.")

    tx_date = validate_date(payload.get("date"))
    notes = normalize_text(payload.get("notes", ""))[:300]

    return description, amount, cat_display, cat_key, tx_type, tx_date, notes


def create_transaction(conn: sqlite3.Connection, user_id: int, payload: dict) -> dict:
    """Create a new transaction and evaluate any budget threshold alerts."""
    description, amount, cat_display, cat_key, tx_type, tx_date, notes = (
        _validate_transaction_payload(payload)
    )

    tx_month = tx_date[:7]
    previous_spending = 0.0
    if tx_type == "expense" and tx_month == current_month_str():
        previous_spending = get_category_spending(conn, user_id, cat_key, tx_month)

    cursor = conn.execute(
        """
        INSERT INTO transactions (user_id, description, amount, category, category_key, type, date, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, description, amount, cat_display, cat_key, tx_type, tx_date, notes),
    )

    row = conn.execute(
        """
        SELECT id, description, amount, category, type, date, notes, created_at, updated_at
        FROM transactions
        WHERE id = ?
        """,
        (cursor.lastrowid,),
    ).fetchone()

    alert = None
    if tx_type == "expense":
        alert = evaluate_budget_alert(
            conn, user_id, cat_key, cat_display, tx_month, previous_spending
        )

    return {
        "transaction": _serialize_transaction(row),
        "budgetAlert": alert,
    }


def update_transaction(
    conn: sqlite3.Connection, user_id: int, tx_id: int, payload: dict
) -> dict:
    """Update an existing user transaction and evaluate any budget alert."""
    existing = conn.execute(
        """
        SELECT id, description, amount, category, category_key, type, date, notes
        FROM transactions
        WHERE id = ? AND user_id = ?
        """,
        (tx_id, user_id),
    ).fetchone()
    if existing is None:
        raise NotFoundError("Transaction not found.")

    description, amount, cat_display, cat_key, tx_type, tx_date, notes = (
        _validate_transaction_payload(payload)
    )

    tx_month = tx_date[:7]
    previous_spending = 0.0
    if tx_type == "expense" and tx_month == current_month_str():
        previous_spending = get_category_spending(conn, user_id, cat_key, tx_month)

    conn.execute(
        """
        UPDATE transactions
        SET description = ?,
            amount = ?,
            category = ?,
            category_key = ?,
            type = ?,
            date = ?,
            notes = ?,
            updated_at = datetime('now')
        WHERE id = ? AND user_id = ?
        """,
        (
            description,
            amount,
            cat_display,
            cat_key,
            tx_type,
            tx_date,
            notes,
            tx_id,
            user_id,
        ),
    )

    row = conn.execute(
        """
        SELECT id, description, amount, category, type, date, notes, created_at, updated_at
        FROM transactions
        WHERE id = ?
        """,
        (tx_id,),
    ).fetchone()

    alert = None
    if tx_type == "expense":
        alert = evaluate_budget_alert(
            conn, user_id, cat_key, cat_display, tx_month, previous_spending
        )

    return {
        "transaction": _serialize_transaction(row),
        "budgetAlert": alert,
    }


def delete_transaction(conn: sqlite3.Connection, user_id: int, tx_id: int) -> None:
    """Delete a user transaction by id."""
    cursor = conn.execute(
        "DELETE FROM transactions WHERE id = ? AND user_id = ?", (tx_id, user_id)
    )
    if cursor.rowcount == 0:
        raise NotFoundError("Transaction not found.")


def export_transactions_csv(
    conn: sqlite3.Connection,
    user_id: int,
    query: str = "",
    tx_type: str = "",
    category: str = "",
    month: str = "",
) -> str:
    """Generate a UTF-8 BOM CSV string of filtered transactions."""
    items = list_transactions(
        conn, user_id, query=query, tx_type=tx_type, category=category, month=month
    )
    buffer = io.StringIO()
    buffer.write("\ufeff")
    writer = csv.writer(buffer)
    writer.writerow(["Description", "Amount", "Category", "Type", "Date", "Notes"])
    for item in items:
        writer.writerow(
            [
                item["description"],
                item["amount"],
                item["category"],
                item["type"],
                item["date"],
                item["notes"],
            ]
        )
    return buffer.getvalue()


def _serialize_budget(
    conn: sqlite3.Connection, user_id: int, row: sqlite3.Row, month: str
) -> dict:
    limit = round(float(row["amount"]), 2)
    spent = get_category_spending(conn, user_id, row["category_key"], month)
    percent = (spent / limit) * 100.0 if limit > 0 else 0.0
    remaining = round(limit - spent, 2)

    if percent >= 100.0:
        status = "danger"
        status_label = "Budget exceeded"
    elif percent >= 80.0:
        status = "warning"
        status_label = "Approaching limit"
    else:
        status = "safe"
        status_label = "Within budget"

    return {
        "id": int(row["id"]),
        "category": row["category"],
        "amount": limit,
        "spent": spent,
        "percent": round(percent, 1),
        "remaining": remaining,
        "status": status,
        "statusLabel": status_label,
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def list_budgets(
    conn: sqlite3.Connection, user_id: int, month: str | None = None
) -> list[dict]:
    """List all category budgets enriched with monthly spending status."""
    target_month = validate_month(month)
    rows = conn.execute(
        """
        SELECT id, category, category_key, amount, created_at, updated_at
        FROM budgets
        WHERE user_id = ?
        ORDER BY category ASC
        """,
        (user_id,),
    ).fetchall()
    return [_serialize_budget(conn, user_id, row, target_month) for row in rows]


def _validate_budget_payload(payload: dict) -> tuple[str, str, float]:
    if not isinstance(payload, dict):
        raise ValidationError("Request body must be a JSON object.")
    cat_display, cat_key = normalize_category(payload.get("category", ""))
    if not cat_display or len(cat_display) > 60:
        raise ValidationError("Category is required and must be 60 characters or fewer.")
    amount = validate_amount(payload.get("amount"), "Budget amount")
    return cat_display, cat_key, amount


def create_budget(conn: sqlite3.Connection, user_id: int, payload: dict) -> dict:
    """Create a new category budget."""
    cat_display, cat_key, amount = _validate_budget_payload(payload)

    duplicate = conn.execute(
        "SELECT id FROM budgets WHERE user_id = ? AND category_key = ?",
        (user_id, cat_key),
    ).fetchone()
    if duplicate is not None:
        raise ConflictError(
            "A budget already exists for this category. Edit it instead."
        )

    cursor = conn.execute(
        """
        INSERT INTO budgets (user_id, category, category_key, amount)
        VALUES (?, ?, ?, ?)
        """,
        (user_id, cat_display, cat_key, amount),
    )
    row = conn.execute(
        """
        SELECT id, category, category_key, amount, created_at, updated_at
        FROM budgets
        WHERE id = ?
        """,
        (cursor.lastrowid,),
    ).fetchone()
    return _serialize_budget(conn, user_id, row, current_month_str())


def update_budget(
    conn: sqlite3.Connection, user_id: int, budget_id: int, payload: dict
) -> dict:
    """Update an existing category budget."""
    existing = conn.execute(
        "SELECT id FROM budgets WHERE id = ? AND user_id = ?",
        (budget_id, user_id),
    ).fetchone()
    if existing is None:
        raise NotFoundError("Budget not found.")

    cat_display, cat_key, amount = _validate_budget_payload(payload)

    duplicate = conn.execute(
        """
        SELECT id FROM budgets
        WHERE user_id = ? AND category_key = ? AND id != ?
        """,
        (user_id, cat_key, budget_id),
    ).fetchone()
    if duplicate is not None:
        raise ConflictError(
            "A budget already exists for this category. Edit it instead."
        )

    conn.execute(
        """
        UPDATE budgets
        SET category = ?,
            category_key = ?,
            amount = ?,
            updated_at = datetime('now')
        WHERE id = ? AND user_id = ?
        """,
        (cat_display, cat_key, amount, budget_id, user_id),
    )

    row = conn.execute(
        """
        SELECT id, category, category_key, amount, created_at, updated_at
        FROM budgets
        WHERE id = ?
        """,
        (budget_id,),
    ).fetchone()
    return _serialize_budget(conn, user_id, row, current_month_str())


def delete_budget(conn: sqlite3.Connection, user_id: int, budget_id: int) -> None:
    """Delete a category budget by id."""
    cursor = conn.execute(
        "DELETE FROM budgets WHERE id = ? AND user_id = ?", (budget_id, user_id)
    )
    if cursor.rowcount == 0:
        raise NotFoundError("Budget not found.")


def import_workspace_data(conn: sqlite3.Connection, user_id: int, payload: dict) -> dict:
    """Import legacy localStorage transactions and budgets into SQLite."""
    if not isinstance(payload, dict):
        raise ValidationError("Import payload must be a JSON object.")

    raw_transactions = payload.get("transactions") or []
    raw_budgets = payload.get("budgets") or []

    if not isinstance(raw_transactions, list) or not isinstance(raw_budgets, list):
        raise ValidationError("transactions and budgets must be lists.")

    imported_transactions = 0
    imported_budgets = 0

    for item in raw_transactions:
        if not isinstance(item, dict):
            continue
        try:
            description, amount, cat_display, cat_key, tx_type, tx_date, notes = (
                _validate_transaction_payload(item)
            )
        except ValidationError:
            continue
        conn.execute(
            """
            INSERT INTO transactions (user_id, description, amount, category, category_key, type, date, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, description, amount, cat_display, cat_key, tx_type, tx_date, notes),
        )
        imported_transactions += 1

    for item in raw_budgets:
        if not isinstance(item, dict):
            continue
        try:
            cat_display, cat_key, amount = _validate_budget_payload(item)
        except ValidationError:
            continue
        existing = conn.execute(
            "SELECT id FROM budgets WHERE user_id = ? AND category_key = ?",
            (user_id, cat_key),
        ).fetchone()
        if existing is not None:
            continue
        conn.execute(
            """
            INSERT INTO budgets (user_id, category, category_key, amount)
            VALUES (?, ?, ?, ?)
            """,
            (user_id, cat_display, cat_key, amount),
        )
        imported_budgets += 1

    return {
        "importedTransactions": imported_transactions,
        "importedBudgets": imported_budgets,
    }


def _serialize_recurring(row: sqlite3.Row) -> dict:
    return {
        "id": int(row["id"]),
        "description": row["description"],
        "amount": float(row["amount"]),
        "category": row["category"],
        "type": row["type"],
        "frequency": row["frequency"],
        "nextDate": row["next_date"],
        "active": bool(row["active"]),
        "lastRunDate": row["last_run_date"],
        "createdAt": row["created_at"],
    }


def _validate_recurring_payload(payload: dict) -> tuple[str, float, str, str, str, str, str]:
    if not isinstance(payload, dict):
        raise ValidationError("Request body must be a JSON object.")

    description = normalize_text(payload.get("description", ""))
    if not description or len(description) > 160:
        raise ValidationError("Description is required and must be 160 characters or fewer.")

    amount = validate_amount(payload.get("amount"), "Amount")
    cat_display, cat_key = normalize_category(payload.get("category", ""))
    if not cat_display or len(cat_display) > 60:
        raise ValidationError("Category is required and must be 60 characters or fewer.")

    tx_type = str(payload.get("type", "")).strip().lower()
    if tx_type not in ("income", "expense"):
        raise ValidationError("Type must be 'income' or 'expense'.")

    frequency = str(payload.get("frequency", "")).strip().lower()
    if frequency not in ("weekly", "monthly"):
        raise ValidationError("Frequency must be 'weekly' or 'monthly'.")

    next_date = validate_date(payload.get("nextDate"))
    return description, amount, cat_display, cat_key, tx_type, frequency, next_date


def list_recurring_rules(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, description, amount, category, type, frequency, next_date, active, last_run_date, created_at
        FROM recurring_rules
        WHERE user_id = ?
        ORDER BY active DESC, next_date ASC, id DESC
        """,
        (user_id,),
    ).fetchall()
    return [_serialize_recurring(r) for r in rows]


def create_recurring_rule(conn: sqlite3.Connection, user_id: int, payload: dict) -> dict:
    description, amount, cat_display, cat_key, tx_type, frequency, next_date = (
        _validate_recurring_payload(payload)
    )
    cursor = conn.execute(
        """
        INSERT INTO recurring_rules (user_id, description, amount, category, category_key, type, frequency, next_date, active)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
        """,
        (user_id, description, amount, cat_display, cat_key, tx_type, frequency, next_date),
    )
    row = conn.execute(
        """
        SELECT id, description, amount, category, type, frequency, next_date, active, last_run_date, created_at
        FROM recurring_rules
        WHERE id = ?
        """,
        (cursor.lastrowid,),
    ).fetchone()
    return _serialize_recurring(row)


def update_recurring_rule(
    conn: sqlite3.Connection, user_id: int, rule_id: int, payload: dict
) -> dict:
    existing = conn.execute(
        """
        SELECT id, description, amount, category, category_key, type, frequency, next_date, active, last_run_date, created_at
        FROM recurring_rules
        WHERE id = ? AND user_id = ?
        """,
        (rule_id, user_id),
    ).fetchone()
    if existing is None:
        raise NotFoundError("Recurring rule not found.")

    if isinstance(payload, dict) and set(payload.keys()) == {"active"}:
        active = 1 if bool(payload["active"]) else 0
        conn.execute(
            "UPDATE recurring_rules SET active = ? WHERE id = ? AND user_id = ?",
            (active, rule_id, user_id),
        )
    else:
        description, amount, cat_display, cat_key, tx_type, frequency, next_date = (
            _validate_recurring_payload(payload)
        )
        active = 1 if bool(payload.get("active", existing["active"])) else 0
        conn.execute(
            """
            UPDATE recurring_rules
            SET description = ?,
                amount = ?,
                category = ?,
                category_key = ?,
                type = ?,
                frequency = ?,
                next_date = ?,
                active = ?
            WHERE id = ? AND user_id = ?
            """,
            (
                description,
                amount,
                cat_display,
                cat_key,
                tx_type,
                frequency,
                next_date,
                active,
                rule_id,
                user_id,
            ),
        )

    row = conn.execute(
        """
        SELECT id, description, amount, category, type, frequency, next_date, active, last_run_date, created_at
        FROM recurring_rules
        WHERE id = ?
        """,
        (rule_id,),
    ).fetchone()
    return _serialize_recurring(row)


def delete_recurring_rule(conn: sqlite3.Connection, user_id: int, rule_id: int) -> None:
    cursor = conn.execute(
        "DELETE FROM recurring_rules WHERE id = ? AND user_id = ?", (rule_id, user_id)
    )
    if cursor.rowcount == 0:
        raise NotFoundError("Recurring rule not found.")


def process_due_recurring(
    conn: sqlite3.Connection, user_id: int, up_to_date: str | None = None
) -> int:
    """Post transactions for active recurring rules whose next_date is due."""
    cutoff = date.fromisoformat(validate_date(up_to_date)) if up_to_date else date.today()
    rows = conn.execute(
        """
        SELECT id, description, amount, category, category_key, type, frequency, next_date
        FROM recurring_rules
        WHERE user_id = ? AND active = 1 AND next_date <= ?
        ORDER BY next_date ASC, id ASC
        """,
        (user_id, cutoff.isoformat()),
    ).fetchall()

    posted = 0
    for row in rows:
        due = date.fromisoformat(row["next_date"])
        last_posted: str | None = None
        iterations = 0
        while due <= cutoff and iterations < 24:
            due_str = due.isoformat()
            conn.execute(
                """
                INSERT INTO transactions (user_id, description, amount, category, category_key, type, date, notes)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    row["description"],
                    float(row["amount"]),
                    row["category"],
                    row["category_key"],
                    row["type"],
                    due_str,
                    f"Recurring ({row['frequency']})",
                ),
            )
            last_posted = due_str
            posted += 1
            due = _next_recurring_date(due, row["frequency"])
            iterations += 1

        if last_posted is not None:
            conn.execute(
                """
                UPDATE recurring_rules
                SET next_date = ?, last_run_date = ?
                WHERE id = ?
                """,
                (due.isoformat(), last_posted, row["id"]),
            )

    return posted
