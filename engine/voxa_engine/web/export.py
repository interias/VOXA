"""Text forms of a Transkript (download, clipboard) and shared formatting."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta, timezone

_UMLAUTE = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"})


def lokale_zeit(timestamp: str) -> datetime:
    """`YYYY-MM-DDTHH:MM:SSZ` in the engine's local time zone."""
    utc = datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return utc.astimezone()


def datum_text(timestamp: str) -> str:
    return lokale_zeit(timestamp).strftime("%d.%m.%Y, %H:%M")


def zeitstempel(seconds: float) -> str:
    """`mm:ss`, from one hour on `h:mm:ss`."""
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def stand_text(timestamp: str, sekunden: float | None) -> str | None:
    """`HH:MM` local time of second `sekunden` of a Besprechung that started at `timestamp`."""
    if sekunden is None:
        return None
    return (lokale_zeit(timestamp) + timedelta(seconds=sekunden)).strftime("%H:%M")


def dauer_text(seconds: float | None) -> str | None:
    return zeitstempel(round(seconds)) if seconds is not None else None


def titel_text(besprechung: dict) -> str:
    if besprechung["titel"] and besprechung["titel"].strip():
        return besprechung["titel"].strip()
    return f"Besprechung vom {lokale_zeit(besprechung['erstellt_am']).strftime('%d.%m.%Y')}"


def _praefix(segment: dict) -> str:
    """`[mm:ss] Ich:`; the Gemischte Spur has no Sprecher."""
    prefix = f"[{zeitstempel(segment['start'])}]"
    return f"{prefix} {segment['sprecher']}:" if segment["sprecher"] else prefix


def sichtbare_segmente(
    transkript: dict, doppelte_zeigen: bool = False, unsichere_zeigen: bool = False
) -> list[dict]:
    """The segments as the page shows them: the unsichere ones and the doppelte Ich segments only when shown."""
    return [
        s
        for s in transkript["segmente"]
        if (unsichere_zeigen or not s["unsicher"]) and (doppelte_zeigen or not s["doppelt"])
    ]


AEUSSERUNG_LUECKE = 1.0  # seconds: segments of one Spur this close (or overlapping) are one Äußerung
AEUSSERUNG_MAX = 45.0  # seconds: an Äußerung does not run longer than this, from first start to last end


def aeusserungen(segmente: list[dict]) -> list[dict]:
    """Joins following segments of one Spur into Äußerungen, as the page shows them.

    `segmente` is the visible sequence, interleaved over the Spuren by start. A segment
    joins the one before it when that is of the same Spur (so no visible segment of the
    other Spur begins in between), the gap is under 1 s and the Äußerung stays within
    45 s. Unsichere and doppelte segments shown are never joined. Segments stay as stored.
    """
    result: list[dict] = []
    for segment in segmente:
        last = result[-1] if result else None
        if (
            last is not None
            and last["spur"] == segment["spur"]
            and not (last["unsicher"] or last["doppelt"] or segment["unsicher"] or segment["doppelt"])
            and segment["start"] - last["end"] < AEUSSERUNG_LUECKE
            and segment["end"] - last["start"] <= AEUSSERUNG_MAX
        ):
            last["end"] = segment["end"]
            last["text"] = f"{last['text']} {segment['text']}"
        else:
            result.append(dict(segment))
    return result


def sichtbare_aeusserungen(
    transkript: dict, doppelte_zeigen: bool = False, unsichere_zeigen: bool = False
) -> list[dict]:
    """The Äußerungen as the page, the copy and the downloads show them."""
    return aeusserungen(sichtbare_segmente(transkript, doppelte_zeigen, unsichere_zeigen))


def transkript_text(
    besprechung: dict,
    transkript: dict,
    doppelte_zeigen: bool = False,
    unsichere_zeigen: bool = False,
    stand: str | None = None,
) -> str:
    """`stand` (`HH:MM`) marks the text of a running Besprechung: it holds what is transcribed so far."""
    lines = [titel_text(besprechung), datum_text(besprechung["erstellt_am"])]
    if stand:
        lines.append(f"Stand: {stand}")
    lines.append("")
    lines += [
        f"{_praefix(segment)} {segment['text']}"
        for segment in sichtbare_aeusserungen(transkript, doppelte_zeigen, unsichere_zeigen)
    ]
    return "\n".join(lines) + "\n"


def transkript_markdown(
    besprechung: dict, transkript: dict, doppelte_zeigen: bool = False, unsichere_zeigen: bool = False
) -> str:
    lines = [f"# {titel_text(besprechung)}", "", datum_text(besprechung["erstellt_am"]), ""]
    for segment in sichtbare_aeusserungen(transkript, doppelte_zeigen, unsichere_zeigen):
        lines += [f"**{_praefix(segment)}** {segment['text']}", ""]
    return "\n".join(lines)


def dateiname(besprechung: dict, endung: str) -> str:
    """ASCII-safe file name from start time and title, e.g. `2026-10-05-1430-abstimmung.md`."""
    datum = lokale_zeit(besprechung["erstellt_am"]).strftime("%Y-%m-%d-%H%M")
    titel = (besprechung["titel"] or "").translate(_UMLAUTE)
    titel = unicodedata.normalize("NFKD", titel).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", titel.lower()).strip("-")[:60].rstrip("-")
    return f"{datum}-{slug or 'besprechung'}.{endung}"
