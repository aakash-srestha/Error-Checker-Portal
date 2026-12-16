"""
run.py
======

Entry point.

Development:
    python run.py
    flask --app run create-admin <username>

Production (Windows):  waitress-serve --listen=0.0.0.0:8000 run:app
Production (Linux):    gunicorn -w 4 -b 0.0.0.0:8000 run:app
"""

from app import create_app

app = create_app()

if __name__ == "__main__":
    # Bind to localhost only in dev; use a real WSGI server for production.
    app.run(host="127.0.0.1", port=5000)
