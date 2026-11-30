"""Entry point to start the FinTrack Smart Expense Tracker full-stack app."""

from backend.config import HOST, PORT
from backend.server import run_server

if __name__ == "__main__":
    run_server(host=HOST, port=PORT)
