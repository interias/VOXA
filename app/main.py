from __future__ import annotations

import os

import uvicorn

from app.api import create_app


app = create_app(enable_hotkey=os.environ.get("VOXA_ENABLE_HOTKEY", "1") != "0")


def main() -> None:
    host = os.environ.get("VOXA_HOST", "127.0.0.1")
    port = int(os.environ.get("VOXA_PORT", "8000"))
    uvicorn.run("app.main:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
