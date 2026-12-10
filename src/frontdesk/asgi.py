"""The app object for hosts that import one (`fastapi run`, FastAPI Cloud, `uvicorn frontdesk.asgi:app`).

Importing this module reads settings and connects to the database.
"""

from frontdesk.api.main import create_default_app

app = create_default_app()
