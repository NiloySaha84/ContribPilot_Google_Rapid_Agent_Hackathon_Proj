"""Run with `python server.py` — same entrypoint Cloud Run uses."""

from app.main import app, run

__all__ = ["app", "run"]

if __name__ == "__main__":
    run()
