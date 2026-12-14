"""Production entry point for Gunicorn / Render."""
from kakeibo import app, init_db

# Create or upgrade the SQLite database on the persistent data volume.
init_db()
