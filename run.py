"""Application entry point required by the assessment."""

import uvicorn

from expense_service.app import app, init_db


if __name__ == "__main__":
    init_db()
    uvicorn.run(app, host="127.0.0.1", port=8000)
