# Expense Approval Service

## Run

Use Python 3.10+:

```text
python -m venv .venv
.venv\\Scripts\\activate
pip install -r requirements.txt
python mocks/start_mocks.py
python run.py
```

The API listens on `http://127.0.0.1:8000`. Configuration is read from the
environment variables shown in `.env.example`. SQLite is created automatically
as `expenses.sqlite3`.

## Structure

- `run.py` is the small required entry point.
- `expense_service/` contains the API routes, SQLite access, policy integration, finance
  integration, and audit logic in one easy-to-follow service module.

## Design decisions

- SQLite is used through the standard library and initialized at startup.
- Amounts are stored as decimal strings to avoid floating-point rounding; finance
  receives integer minor units.
- Claude output is requested as JSON and validated strictly. Any SDK failure,
  malformed response, or unexpected value produces `NEEDS_REVIEW` while the
  expense is still created.
- Approval changes are conditional on `status = 'PENDING'`, preventing a second
  decision from succeeding. Finance calls use the expense ID as the idempotency
  key, retrying bounded temporary failures and rate limits.
- Finance is called synchronously because background queues are explicitly out
  of scope. The approval remains successful when finance ultimately fails.

## Trade-offs and improvements

For production, I would move finance delivery to a durable outbox/worker with
reconciliation, add authentication and authorization, add structured logging,
and expose metrics and health checks. A persistent outbox would also recover a
process crash occurring between approval and finance delivery.
