"""Expense approval API, persistence, and external integrations."""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from fastapi import FastAPI, HTTPException, Request as FastAPIRequest
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, field_validator

try:
    from anthropic import Anthropic
except ImportError:
    Anthropic = None  # type: ignore[assignment,misc]

# app.py lives in expense_service/, while the policy and SQLite file live in
# the assessment project root.
ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.getenv("EXPENSE_DB_PATH", str(ROOT / "expenses.sqlite3")))
POLICY_PATH = ROOT / "expense_policy.md"
ANTHROPIC_BASE_URL = os.getenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:8100")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "mock-key")
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
FINANCE_BASE_URL = os.getenv("FINANCE_BASE_URL", "http://127.0.0.1:8200").rstrip("/")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def db() -> sqlite3.Connection:
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def init_db() -> None:
    with db() as connection:
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS expenses (
                id TEXT PRIMARY KEY, employee_name TEXT NOT NULL, amount TEXT NOT NULL,
                description TEXT NOT NULL, status TEXT NOT NULL,
                policy_status TEXT NOT NULL, policy_reason TEXT,
                finance_status TEXT NOT NULL DEFAULT 'NOT_SENT', created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT, expense_id TEXT NOT NULL REFERENCES expenses(id),
                action TEXT NOT NULL, actor TEXT, role TEXT, comment TEXT, timestamp TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_audit_expense_id ON audit_log(expense_id, id);
        """)


def amount_value(raw: str) -> int | float:
    value = Decimal(raw)
    return int(value) if value == value.to_integral_value() else float(value)


def expense_json(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"], "employee_name": row["employee_name"], "amount": amount_value(row["amount"]),
        "description": row["description"], "status": row["status"], "policy_status": row["policy_status"],
        "policy_reason": row["policy_reason"], "finance_status": row["finance_status"],
        "created_at": row["created_at"],
    }


class ExpenseCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    employee_name: str
    amount: Any
    description: str

    @field_validator("employee_name", "description")
    @classmethod
    def non_empty_text(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("must be a non-empty string")
        return value.strip()

    @field_validator("amount")
    @classmethod
    def positive_amount(cls, value: Any) -> str:
        if isinstance(value, bool) or value is None:
            raise ValueError("must be a positive numeric amount")
        try:
            parsed = Decimal(str(value))
        except (InvalidOperation, ValueError):
            raise ValueError("must be a positive numeric amount")
        if not parsed.is_finite() or parsed <= 0 or parsed.as_tuple().exponent < -2:
            raise ValueError("must be a positive amount with at most two decimal places")
        return format(parsed, "f")


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    actor: str
    role: Literal["employee", "manager", "director"]
    comment: str | None = None

    @field_validator("actor")
    @classmethod
    def valid_actor(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("actor must be a non-empty string")
        return value.strip()

    @field_validator("comment")
    @classmethod
    def normalize_comment(cls, value: str | None) -> str | None:
        return value.strip() if isinstance(value, str) else value


def policy_check(employee: str, amount: str, description: str) -> tuple[str, str | None]:
    if Anthropic is None:
        return "NEEDS_REVIEW", "Anthropic SDK is not installed."
    try:
        client = Anthropic(api_key=ANTHROPIC_API_KEY, base_url=ANTHROPIC_BASE_URL)
        response = client.messages.create(
            model=ANTHROPIC_MODEL, max_tokens=200,
            system=("Evaluate expenses against the policy below. Return ONLY valid JSON with exactly "
                    "these fields: decision (OK or FLAG) and reason (non-empty string).\n\n" +
                    POLICY_PATH.read_text(encoding="utf-8")),
            messages=[{"role": "user", "content": json.dumps({
                "employee_name": employee, "amount": amount, "description": description
            })}],
        )
        text = "\n".join(block.text for block in response.content if getattr(block, "text", None))
        result = json.loads(text)
        if (not isinstance(result, dict) or result.get("decision") not in {"OK", "FLAG"}
                or not isinstance(result.get("reason"), str) or not result["reason"].strip()):
            return "NEEDS_REVIEW", "The policy service returned an unusable response."
        return ("OK" if result["decision"] == "OK" else "FLAGGED"), result["reason"].strip()
    except Exception as exc:
        return "NEEDS_REVIEW", f"Policy check unavailable: {type(exc).__name__}."


def audit(connection: sqlite3.Connection, expense_id: str, action: str,
          actor: str | None = None, role: str | None = None, comment: str | None = None) -> None:
    connection.execute(
        "INSERT INTO audit_log(expense_id, action, actor, role, comment, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
        (expense_id, action, actor, role, comment, now_iso()),
    )


def finance_payment(row: sqlite3.Row) -> bool:
    payload = {"reference": row["id"], "payee": row["employee_name"],
               "amount_minor": int(Decimal(row["amount"]) * 100), "currency": "LKR"}
    for attempt in range(3):
        try:
            request = Request(FINANCE_BASE_URL + "/payments", data=json.dumps(payload).encode(),
                              headers={"Content-Type": "application/json", "Idempotency-Key": row["id"]},
                              method="POST")
            with urlopen(request, timeout=2.5) as response:
                return 200 <= response.status < 300
        except HTTPError as exc:
            if 400 <= exc.code < 500 and exc.code != 429:
                return False
            retry_after = exc.headers.get("Retry-After") if exc.code == 429 else None
            delay = min(float(retry_after), 2.0) if retry_after else 0.25 * (2 ** attempt)
        except (URLError, TimeoutError, OSError):
            delay = 0.25 * (2 ** attempt)
        if attempt < 2:
            time.sleep(delay)
    return False


def get_expense(expense_id: str) -> sqlite3.Row | None:
    with db() as connection:
        return connection.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()


app = FastAPI(title="Expense Approval Service")


@app.on_event("startup")
def startup() -> None:
    init_db()


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: FastAPIRequest, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"error": "Invalid request", "details": exc.errors()})


@app.post("/expenses", status_code=201)
def create_expense(request: ExpenseCreate) -> dict[str, Any]:
    policy_status, policy_reason = policy_check(request.employee_name, request.amount, request.description)
    expense_id, created_at = uuid.uuid4().hex, now_iso()
    with db() as connection:
        connection.execute(
            "INSERT INTO expenses(id, employee_name, amount, description, status, policy_status, policy_reason, created_at) "
            "VALUES (?, ?, ?, ?, 'PENDING', ?, ?, ?)",
            (expense_id, request.employee_name, request.amount, request.description,
             policy_status, policy_reason, created_at),
        )
        audit(connection, expense_id, "CREATED")
        row = connection.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
    return expense_json(row)


@app.get("/expenses/{expense_id}")
def read_expense(expense_id: str) -> dict[str, Any]:
    row = get_expense(expense_id)
    if row is None:
        raise HTTPException(404, "Expense not found")
    return expense_json(row)


@app.post("/expenses/{expense_id}/{decision}")
def decide(expense_id: str, decision: Literal["approve", "reject"], request: DecisionRequest) -> dict[str, Any]:
    with db() as connection:
        row = connection.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Expense not found")
        if row["status"] != "PENDING":
            raise HTTPException(409, "Only PENDING expenses can be changed")
        if request.role == "employee":
            raise HTTPException(403, "Only a manager or director can decide")
        if request.actor.casefold() == row["employee_name"].casefold():
            raise HTTPException(403, "An employee cannot decide their own expense")
        if decision == "approve" and Decimal(row["amount"]) > 100000 and request.role != "director":
            raise HTTPException(403, "Expenses over LKR 100,000 require a director")
        if decision == "approve" and row["policy_status"] in {"FLAGGED", "NEEDS_REVIEW"} and not request.comment:
            raise HTTPException(422, "A comment is required for this policy result")
        new_status = "APPROVED" if decision == "approve" else "REJECTED"
        if connection.execute("UPDATE expenses SET status = ? WHERE id = ? AND status = 'PENDING'",
                              (new_status, expense_id)).rowcount != 1:
            raise HTTPException(409, "Only PENDING expenses can be changed")
        audit(connection, expense_id, new_status, request.actor, request.role, request.comment)
        row = connection.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()

    if decision == "approve":
        sent = finance_payment(row)
        with db() as connection:
            connection.execute("UPDATE expenses SET finance_status = ? WHERE id = ?",
                               ("SENT" if sent else "FAILED", expense_id))
            audit(connection, expense_id, "FINANCE_SENT" if sent else "FINANCE_FAILED")
            row = connection.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
    return expense_json(row)


@app.get("/expenses/{expense_id}/audit")
def read_audit(expense_id: str) -> list[dict[str, Any]]:
    if get_expense(expense_id) is None:
        raise HTTPException(404, "Expense not found")
    with db() as connection:
        rows = connection.execute(
            "SELECT expense_id, action, actor, role, comment, timestamp FROM audit_log WHERE expense_id = ? ORDER BY id",
            (expense_id,),
        ).fetchall()
    return [dict(row) for row in rows]
