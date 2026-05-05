from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.core import build_config, get_last_transcription_stats, transcribe_recording


DEFAULT_TERMS = ("Open Source", "Repositories", "GitHub")


@dataclass(frozen=True, slots=True)
class BenchmarkCase:
    name: str
    audio: Path
    terms: tuple[str, ...]


def _load_cases(args) -> list[BenchmarkCase]:
    if args.manifest is not None:
        raw_cases = json.loads(args.manifest.read_text(encoding="utf-8"))
        cases: list[BenchmarkCase] = []
        for raw_case in raw_cases:
            cases.append(
                BenchmarkCase(
                    name=str(raw_case.get("name") or Path(raw_case["audio"]).stem),
                    audio=Path(raw_case["audio"]),
                    terms=tuple(raw_case.get("terms") or DEFAULT_TERMS),
                )
            )
        return cases

    terms = tuple(args.term or DEFAULT_TERMS)
    return [
        BenchmarkCase(
            name=args.name or args.audio.stem,
            audio=args.audio,
            terms=terms,
        )
    ]


def _percentile(values: list[int], percentile: float) -> int | None:
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    ordered = sorted(values)
    index = round((len(ordered) - 1) * percentile)
    return ordered[index]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Benchmark the local VOXA transcription path."
    )
    parser.add_argument("--name", default=None)
    parser.add_argument("--audio", type=Path, default=REPO_ROOT / "recording.wav")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--term", action="append", default=None)
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--json-output", type=Path, default=None)
    args = parser.parse_args()

    cases = _load_cases(args)
    missing = [case.audio for case in cases if not case.audio.exists()]
    if missing:
        raise SystemExit(f"Audio file not found: {missing[0]}")

    config = build_config()
    repeat_count = max(1, args.repeat)
    case_results = []

    for case in cases:
        runs = []
        for run_index in range(repeat_count):
            output_path = args.output or (
                config.work_dir / f"benchmark_{case.name}_{run_index + 1}.txt"
            )
            started_at = time.perf_counter()
            text = transcribe_recording(
                config,
                update_clipboard=False,
                audio_path=case.audio,
                transcript_output_path=output_path,
            )
            elapsed_ms = int((time.perf_counter() - started_at) * 1000)
            stats = get_last_transcription_stats()
            hits = {term: term.lower() in text.lower() for term in case.terms}
            runs.append(
                {
                    "run": run_index + 1,
                    "output": str(output_path),
                    "elapsed_ms": elapsed_ms,
                    "backend": stats.backend if stats else config.transcription_backend,
                    "model": stats.model if stats else None,
                    "device": stats.device if stats else None,
                    "compute_type": stats.compute_type if stats else None,
                    "batch_size": stats.batch_size if stats else None,
                    "model_load_ms": stats.model_load_ms if stats else None,
                    "model_warm": stats.model_warm if stats else False,
                    "realtime_factor": stats.realtime_factor if stats else None,
                    "key_terms": hits,
                    "key_term_hit_rate": (
                        sum(1 for hit in hits.values() if hit) / len(hits)
                        if hits
                        else None
                    ),
                    "text": text,
                }
            )
        elapsed_values = [int(run["elapsed_ms"]) for run in runs]
        case_results.append(
            {
                "name": case.name,
                "audio": str(case.audio),
                "runs": runs,
                "summary": {
                    "repeat": repeat_count,
                    "elapsed_ms_p50": int(statistics.median(elapsed_values)),
                    "elapsed_ms_p95": _percentile(elapsed_values, 0.95),
                    "elapsed_ms_min": min(elapsed_values),
                    "elapsed_ms_max": max(elapsed_values),
                },
            }
        )

    all_elapsed = [
        int(run["elapsed_ms"])
        for case_result in case_results
        for run in case_result["runs"]
    ]
    payload = {
        "config": {
            "transcription_backend": config.transcription_backend,
            "transcription_runtime_mode": config.transcription_runtime_mode,
            "faster_whisper_model": config.faster_whisper_model,
            "faster_whisper_device": config.faster_whisper_device,
            "faster_whisper_compute_type": config.faster_whisper_compute_type,
            "media_batch_size": config.media_batch_size,
        },
        "cases": case_results,
        "summary": {
            "runs": len(all_elapsed),
            "elapsed_ms_p50": int(statistics.median(all_elapsed)) if all_elapsed else None,
            "elapsed_ms_p95": _percentile(all_elapsed, 0.95),
        },
    }
    if args.json_output is not None:
        args.json_output.parent.mkdir(parents=True, exist_ok=True)
        args.json_output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
