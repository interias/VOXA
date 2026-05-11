from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.services.transcript_refine_service import TranscriptRefineService


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Smoke-Test fuer VOXA Ollama-Refine Integration."
    )
    parser.add_argument(
        "--text",
        default="hallo also ich wollte nur kurz sagen dass wir morgen das deployment machen danke",
        help="Rohtext fuer den Refine-Test.",
    )
    args = parser.parse_args()

    service = TranscriptRefineService()
    if not service.enabled:
        print("Refine ist deaktiviert. Setze VOXA_REFINE_ENABLED=1 und VOXA_OLLAMA_MODEL.")
        return 2

    refined, error = service.refine(args.text)
    print("=== INPUT ===")
    print(args.text)
    print()

    if error:
        print("=== ERROR ===")
        print(error)
        return 1

    print("=== OUTPUT ===")
    print(refined or "<leer>")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
