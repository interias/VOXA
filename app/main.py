from __future__ import annotations

import uvicorn

from app.api import create_app
from app.core import get_settings


def _runtime_settings() -> dict[str, str]:
    return get_settings()


def build_app() -> object:
    settings = _runtime_settings()
    return create_app(enable_hotkey=settings.get("VOXA_ENABLE_HOTKEY", "1") != "0")


app = build_app()


def main() -> None:
    settings = _runtime_settings()
    host = settings.get("VOXA_HOST", "127.0.0.1")
    port = int(settings.get("VOXA_PORT", "8000"))
    uvicorn.run(build_app(), host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
