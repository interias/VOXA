"""HTML of the engine Web-UI (DESIGN.md), rendered from API data.

Plain functions returning strings; every value from the database goes
through `e()`. Static CSS/JS live in `static/`.
"""

from __future__ import annotations

import hashlib
import math
import re
from html import escape
from pathlib import Path
from urllib.parse import urlencode

from ..besprechung import TITEL_MAX
from .export import (
    dauer_text,
    datum_text,
    lokale_zeit,
    sichtbare_aeusserungen,
    sichtbare_segmente,
    stand_text,
    titel_text,
    transkript_text,
    zeitstempel,
)

# Main navigation: (key, label, href); pages pass their key as `aktiv`.
NAVIGATION: list[tuple[str, str, str]] = [
    ("besprechungen", "Besprechungen", "/besprechungen"),
    ("hochladen", "Hochladen", "/hochladen"),
    ("fachbegriffe", "Fachbegriffe", "/fachbegriffe"),
    ("diagnose", "Diagnose", "/diagnose"),
]

STATUS_TEXT = {
    "laeuft": "Wird aufgenommen",
    "wird_transkribiert": "Wird transkribiert",
    "fertig": "Fertig",
    "fehler": "Fehler",
    "abgebrochen": "Abgebrochen",
}
LIVE_STATUS = ("laeuft", "wird_transkribiert")

# Query of the /static links: changes with the file, so the browser never keeps an old copy.
STAND = {
    pfad.name: hashlib.sha256(pfad.read_bytes()).hexdigest()[:12]
    for pfad in (Path(__file__).parent / "static").iterdir()
    if pfad.is_file()
}
ERLAUBTE_DATEIEN = ".mp4,.wav,.m4a,.ogg,video/mp4,audio/mp4,audio/wav,audio/ogg"

SPUR_LEGENDE = {
    "eigene": "Ich · Mikrofon",
    "gegenueber": "Gegenüber · Systemaudio",
    "gemischt": "Gemischte Spur",
}
SPUR_KOPF = {"eigene": "ICH", "gegenueber": "GEGENÜBER"}
SPUR_NAME = {"eigene": "Eigene Spur", "gegenueber": "Gegenüber-Spur"}
# A Spur with this many transcribed Abschnitte and no visible segment is worth a hint.
SPUR_OHNE_TEXT_AB = 5

WELLEN_BALKEN_MAX = 480

_AKTUELL = ' aria-current="page"'

# Stroke icons after lucide (24 x 24, stroke = currentColor).
_ICONS = {
    "suchen": '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
    "herunterladen": (
        '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>'
        '<path d="m7 10 5 5 5-5"/><path d="M12 15V3"/>'
    ),
    "kopieren": (
        '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/>'
        '<path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>'
    ),
    "haken": '<path d="M20 6 9 17l-5-5"/>',
    "menue": '<path d="M4 6h16"/><path d="M4 12h16"/><path d="M4 18h16"/>',
    "hochladen": (
        '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>'
        '<path d="m17 8-5-5-5 5"/><path d="M12 3v12"/>'
    ),
    "schliessen": '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    "loeschen": (
        '<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/>'
        '<path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/>'
    ),
    "wiederholen": '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>',
    "umbenennen": (
        '<path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352'
        'a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"/><path d="m15 5 4 4"/>'
    ),
    "beenden": '<rect width="14" height="14" x="5" y="5" rx="2"/>',
}


def e(value: object) -> str:
    return escape(str(value), quote=True)


def icon(name: str, klasse: str = "icon") -> str:
    return (
        f'<svg class="{klasse}" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
        f"{_ICONS[name]}</svg>"
    )


def _zeit(timestamp: str) -> str:
    """Server-side local time; the browser rewrites it to its own time zone."""
    return f'<time datetime="{e(timestamp)}" data-lokal>{e(datum_text(timestamp))}</time>'


def _hervorheben(text: str, suche: str) -> str:
    """Escape `text` and wrap case-insensitive matches of `suche` in <mark>."""
    if not suche:
        return e(text)
    parts, last = [], 0
    for match in re.finditer(re.escape(suche), text, re.IGNORECASE):
        parts.append(e(text[last : match.start()]))
        parts.append(f"<mark>{e(match.group())}</mark>")
        last = match.end()
    parts.append(e(text[last:]))
    return "".join(parts)


# -- frame -------------------------------------------------------------------


def seite(
    titel: str,
    aktiv: str,
    inhalt: str,
    *,
    seitenleiste: str | None = None,
    index: bool = False,
) -> str:
    links = "".join(
        f'<a href="{href}"{_AKTUELL if key == aktiv else ""}>{e(label)}</a>'
        for key, label, href in NAVIGATION
    )
    menue = ""
    rahmen = "rahmen"
    if seitenleiste is not None:
        rahmen += " rahmen--leiste" + (" rahmen--index" if index else "")
        if not index:
            menue = (
                '<button class="symbolknopf menue-knopf" type="button" aria-controls="seitenleiste"'
                ' aria-expanded="false" aria-label="Besprechungen zeigen" title="Besprechungen zeigen">'
                f'{icon("menue")}</button>'
            )
    return f"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>{e(titel)} · VOXA</title>
<link rel="icon" href="/static/logo.svg?v={STAND["logo.svg"]}" type="image/svg+xml">
<link rel="stylesheet" href="/static/voxa.css?v={STAND["voxa.css"]}">
<script src="/static/voxa.js?v={STAND["voxa.js"]}" defer></script>
</head>
<body>
<header class="navleiste">
{menue}<a class="marke" href="/besprechungen" aria-label="VOXA, Besprechungen">
<span class="logo" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></span>
<span class="wortmarke"><b>VOXA</b><small>DIKTAT · TRANSKRIPT</small></span>
</a>
<nav class="hauptnavigation" aria-label="Hauptnavigation">{links}</nav>
<div class="status-pille" id="status-pille" role="status" data-zustand="pruefen">
<span class="punkt" aria-hidden="true"></span><span class="status-text">Engine wird geprüft</span><span class="status-detail"></span>
</div>
</header>
<div class="{rahmen}">
{seitenleiste or ""}<div class="abdeckung" data-leiste-schliessen hidden></div>
<main id="inhalt" class="inhalt">
{inhalt}
</main>
</div>
</body>
</html>
"""


# -- Besprechungen -----------------------------------------------------------


def _prozent(besprechung: dict) -> int:
    eingegangen = besprechung["abschnitte_eingegangen"]
    if not eingegangen:
        return 0
    return round(100 * besprechung["abschnitte_transkribiert"] / eingegangen)


def _fortschritt(besprechung: dict, klasse: str = "fortschritt") -> str:
    prozent = _prozent(besprechung)
    return (
        f'<span class="{klasse}" role="progressbar" aria-label="Fortschritt" aria-valuemin="0"'
        f' aria-valuemax="100" aria-valuenow="{prozent}"><span style="width:{prozent}%"></span></span>'
        f' <span class="mono prozent">{prozent}&#8239;%</span>'
    )


def _status_text(besprechung: dict) -> str:
    """An uploaded Besprechung is not recorded: no "Wird aufgenommen", no Rec."""
    if besprechung["status"] == "laeuft" and _ist_gemischt(besprechung):
        umwandlung = besprechung.get("umwandlung") or {}
        return "Wird umgewandelt" if umwandlung.get("status") == "laeuft" else "Wird hochgeladen"
    return STATUS_TEXT[besprechung["status"]]


def status_html(besprechung: dict) -> str:
    status = besprechung["status"]
    live = (
        f' data-live="{e(besprechung["id"])}" data-status="{e(status)}"'
        if status in LIVE_STATUS
        else ""
    )
    inhalt = f'<span class="status__text">{e(_status_text(besprechung))}</span>'
    if status == "laeuft" and not _ist_gemischt(besprechung):
        inhalt = f'<span class="punkt punkt--rec" aria-hidden="true"></span>{inhalt}'
    elif status == "wird_transkribiert":
        inhalt += _fortschritt(besprechung)
    return f'<span class="status status--{e(status)}"{live}>{inhalt}</span>'


def _audio_stand(audio_bis: str | None) -> str:
    """What is left of the audio of a `fertig` Besprechung: `audio_bis` is None once it is gone."""
    if audio_bis is None:
        return "Audio gelöscht"
    return f"Audio bis {lokale_zeit(audio_bis).strftime('%d.%m.')} aufbewahrt"


def _ist_gemischt(besprechung: dict) -> bool:
    return [spur["spur"] for spur in besprechung["spuren"]] == ["gemischt"]


def _meta(besprechung: dict) -> str:
    teile = [_zeit(besprechung["erstellt_am"])]
    dauer = dauer_text(besprechung.get("dauer_sekunden"))
    if dauer:
        teile.append(f'<span class="mono" title="Dauer">{dauer}</span>')
    # one flex item, so the gap of .kopf .meta does not widen the " · "
    return f'<span>{" · ".join(teile)}</span>'


def liste_block(besprechungen: list[dict], ausgewaehlt: str | None, suche: str) -> str:
    """The list of the Seitenleiste (or its empty message), marked with a signature of its content.

    voxa.js fetches it again (`/besprechungen/liste`) and swaps it in only when the signature changed.
    """
    eintraege = []
    for besprechung in besprechungen:
        titel = titel_text(besprechung)
        aktuell = besprechung["id"] == ausgewaehlt
        chip = '<span class="chip">Gemischte Spur</span>' if _ist_gemischt(besprechung) else ""
        eintraege.append(
            f'<li data-id="{e(besprechung["id"])}" data-titel="{e(titel.lower())}"><a class="eintrag{" eintrag--ausgewaehlt" if aktuell else ""}"'
            f' href="/besprechungen/{e(besprechung["id"])}"{_AKTUELL if aktuell else ""}>'
            f'<span class="eintrag__titel">{e(titel)}</span>'
            f'<span class="eintrag__meta">{_meta(besprechung)}</span>'
            f'<span class="eintrag__fuss">{chip}{status_html(besprechung)}</span>'
            "</a></li>"
        )
    if eintraege:
        wurzel, inhalt = '<ul class="liste"', f'>{"".join(eintraege)}</ul>'
    elif suche:
        wurzel, inhalt = '<p class="leer"', f'>Keine Besprechung passt zu „{e(suche)}“.</p>'
    else:
        wurzel, inhalt = '<p class="leer"', ">Noch keine Besprechungen.</p>"
    signatur = hashlib.sha1(inhalt.encode("utf-8")).hexdigest()[:16]
    return f'{wurzel} data-liste-signatur="{signatur}"{inhalt}'


def seitenleiste(besprechungen: list[dict], ausgewaehlt: str | None, suche: str) -> str:
    liste = liste_block(besprechungen, ausgewaehlt, suche)
    return f"""<aside class="seitenleiste" id="seitenleiste" aria-label="Besprechungen">
<h2 class="versal">Besprechungen</h2>
<form class="listensuche" role="search" action="/besprechungen" method="get">
<label class="sr-only" for="listensuche">Besprechungen nach Titel oder Transkript suchen</label>
{icon("suchen")}<input id="listensuche" type="search" name="q" value="{e(suche)}" placeholder="Titel oder Transkript suchen" autocomplete="off">
</form>
{liste}
<p class="leer" data-liste-leer hidden>Keine Besprechung passt.</p>
</aside>
"""


def besprechungen_index(besprechungen: list[dict]) -> str:
    if besprechungen:
        text = "Wähle links eine Besprechung, um ihr Transkript zu sehen."
    else:
        text = "Noch keine Besprechungen. Starte eine Besprechung im VOXA-Client."
    return f'<div class="leerzustand"><p>{e(text)}</p></div>'


def _wellenform(wellenform: dict) -> str:
    if not wellenform["dauer_sekunden"]:
        return ""
    zeilen = []
    for spur in wellenform["spuren"]:
        werte = spur["werte"]
        gruppe = max(1, math.ceil(len(werte) / WELLEN_BALKEN_MAX))
        balken = [max(werte[i : i + gruppe]) for i in range(0, len(werte), gruppe)]
        pfad = "".join(
            f"M{index * 3} {12 - hoehe / 2:.1f}h2v{hoehe:.1f}h-2z"
            for index, hoehe in ((i, max(1.0, wert * 24)) for i, wert in enumerate(balken))
        )
        name = spur["sprecher"] or "Gemischte Spur"
        zeilen.append(
            f'<div class="wellen__zeile wellen__zeile--{e(spur["spur"])}">'
            f'<span class="wellen__name"><span class="punkt punkt--{e(spur["spur"])}" aria-hidden="true"></span>{e(name)}</span>'
            f'<svg viewBox="0 0 {max(1, len(balken) * 3 - 1)} 24" preserveAspectRatio="none"'
            f' role="img" aria-label="Wellenform {e(name)}"><path d="{pfad}"/></svg></div>'
        )
    return f'<section class="wellen" aria-label="Wellenform">{"".join(zeilen)}</section>'


def _transkript_raster(
    besprechung: dict,
    transkript: dict,
    suche: str,
    doppelte_zeigen: bool,
    unsichere_zeigen: bool = False,
) -> str:
    gemischt = _ist_gemischt(besprechung)
    arten = [spur["spur"] for spur in besprechung["spuren"]]
    zeilen = []
    for segment in sichtbare_aeusserungen(transkript, doppelte_zeigen, unsichere_zeigen):
        treffer = not suche or suche.lower() in segment["text"].lower()
        text = f'<p class="zelle__text">{_hervorheben(segment["text"], suche)}</p>'
        if segment["doppelt"]:
            text += '<span class="meta">Doppelt, steht auch beim Gegenüber</span>'
        if segment["unsicher"]:
            text += '<span class="meta">Unsicher erkannt</span>'
        if gemischt:
            zellen = f'<div class="zelle zelle--gemischt">{text}</div>'
        else:
            zellen = "".join(
                (
                    f'<div class="zelle zelle--{art}"><span class="chip sprecher-chip">'
                    f'{e(segment["sprecher"])}</span>{text}</div>'
                )
                if art == segment["spur"]
                else '<div class="zelle-leer"></div>'
                for art in arten
            )
        zeile_klasse = "zeile"
        if segment["doppelt"]:
            zeile_klasse += " zeile--doppelt"
        if segment["unsicher"]:
            zeile_klasse += " zeile--unsicher"
        zeilen.append(
            f'<div class="{zeile_klasse}"{"" if treffer else " hidden"}>'
            f'<span class="zeit mono">{zeitstempel(segment["start"])}</span>{zellen}</div>'
        )
    if not zeilen:
        return '<p class="leer">Im Transkript steht kein Text.</p>'
    if gemischt:
        kopf = ""
        klasse = "transkript transkript--eine"
    else:
        kopf = (
            '<div class="zeile zeile--kopf" aria-hidden="true"><span></span>'
            + "".join(f'<span class="versal spur--{art}">{SPUR_KOPF[art]}</span>' for art in arten)
            + "</div>"
        )
        klasse = "transkript transkript--zwei"
    return f'<section class="{klasse}" aria-label="Transkript">{kopf}{"".join(zeilen)}</section>'


def _umschalter_hinweis(
    besprechung: dict,
    anzahl: int,
    menge: tuple[str, str],
    klasse: str,
    parameter: str,
    suche: str,
    doppelte_zeigen: bool,
    unsichere_zeigen: bool,
) -> str:
    """Count of the hidden or shown segments of one kind with a link that shows or hides them.

    A plain link with `?{parameter}=zeigen`, so it works without JavaScript; hidden
    segments are not rendered, the live search must not reveal them. The link keeps
    the other switch and the search; the live search keeps `q` of the link up to date.
    """
    if not anzahl:
        return ""
    zeigen = doppelte_zeigen if parameter == "doppelte" else unsichere_zeigen
    gesetzt = {"doppelte": doppelte_zeigen, "unsichere": unsichere_zeigen}
    gesetzt[parameter] = not zeigen
    query = {name: "zeigen" for name, an in gesetzt.items() if an}
    if suche:
        query["q"] = suche
    href = f'/besprechungen/{besprechung["id"]}' + (f"?{urlencode(query)}" if query else "")
    name = menge[0] if anzahl == 1 else menge[1]
    if zeigen:
        text, link = f"{anzahl} {name} eingeblendet", "Ausblenden"
    else:
        text, link = f"{anzahl} {name} ausgeblendet", "Anzeigen"
    return f'<p class="{klasse}">{e(text)} · <a href="{e(href)}">{link}</a></p>'


def _umschalter_hinweise(
    besprechung: dict, transkript: dict, suche: str, doppelte_zeigen: bool, unsichere_zeigen: bool
) -> str:
    """The hints of both switches, the doppelte Ich segments first."""
    segmente = transkript["segmente"]
    hinweise = (
        _umschalter_hinweis(
            besprechung,
            sum(1 for s in segmente if s["doppelt"]),
            ("doppeltes Ich-Segment", "doppelte Ich-Segmente"),
            "hinweis-doppelt",
            "doppelte",
            suche,
            doppelte_zeigen,
            unsichere_zeigen,
        ),
        _umschalter_hinweis(
            besprechung,
            sum(1 for s in segmente if s["unsicher"]),
            ("unsicheres Segment", "unsichere Segmente"),
            "hinweis-unsicher",
            "unsichere",
            suche,
            doppelte_zeigen,
            unsichere_zeigen,
        ),
    )
    return "\n".join(hinweis for hinweis in hinweise if hinweis)


def _spur_ohne_text_hinweis(besprechung: dict, transkript: dict) -> str:
    """Hint for a Spur of a recorded Besprechung that has no visible segment.

    Refers to the default view: unsichere and doppelte segments count as hidden even
    when the switches show them, since the Spur is the thing to check. The Gemischte
    Spur has none: its only Spur without text is the empty Transkript, which the page says.
    """
    if _ist_gemischt(besprechung):
        return ""
    sichtbar = {s["spur"] for s in sichtbare_segmente(transkript)}
    hinweise = [
        f'<p class="hinweis-spur">{e(SPUR_NAME[spur["spur"]])} ohne Text</p>'
        for spur in besprechung["spuren"]
        if spur["abschnitte_transkribiert"] >= SPUR_OHNE_TEXT_AB and spur["spur"] not in sichtbar
    ]
    return "\n".join(hinweise)


def _suchleiste(
    suche: str, treffer: int, doppelte_zeigen: bool, unsichere_zeigen: bool = False
) -> str:
    """The search field above a Transkript; it keeps `doppelte` and `unsichere` when they are shown."""
    felder = "".join(
        f'\n<input type="hidden" name="{name}" value="zeigen">'
        for name, zeigen in (("doppelte", doppelte_zeigen), ("unsichere", unsichere_zeigen))
        if zeigen
    )
    return f"""<form id="suche" class="suchleiste" role="search" method="get"{"" if suche else " hidden"}>
<label class="sr-only" for="suchfeld">Im Transkript suchen</label>
{icon("suchen")}<input id="suchfeld" type="search" name="q" value="{e(suche)}" placeholder="Im Transkript suchen" autocomplete="off">
<span class="treffer" aria-live="polite">{f"{treffer} Treffer" if suche else ""}</span>{felder}
</form>"""


def zeigt_live(besprechung: dict) -> bool:
    """A recorded Besprechung shows its Transkript so far until it is `fertig`."""
    return besprechung["status"] in LIVE_STATUS and not _ist_gemischt(besprechung)


def _live_kopieren(
    besprechung: dict, live: dict, doppelte_zeigen: bool, unsichere_zeigen: bool
) -> tuple[str, str | None, bool]:
    """Button text, `Stand` (HH:MM) and whether there is nothing to copy yet (nothing visible)."""
    stand = stand_text(besprechung["erstellt_am"], live["stand_sekunden"])
    text = f"Stand bis {stand} kopieren" if stand else "Bisherigen Stand kopieren"
    return text, stand, not sichtbare_segmente(live, doppelte_zeigen, unsichere_zeigen)


def live_bereich(
    besprechung: dict,
    live: dict,
    suche: str = "",
    doppelte_zeigen: bool = False,
    unsichere_zeigen: bool = False,
) -> str:
    """The part of the page that grows while Abschnitte are transcribed.

    Rendered with the page and fetched again by voxa.js (`/besprechungen/{id}/live`).
    The data attributes tell voxa.js how many Abschnitte it shows and what the copy
    button says; the text to copy holds the same `Stand` as the button.
    """
    text, stand, leer = _live_kopieren(besprechung, live, doppelte_zeigen, unsichere_zeigen)
    laeuft = besprechung["status"] == "laeuft"
    hinweis = (
        "Live – wird während der Aufnahme ergänzt"
        if laeuft
        else "Live – wird beim Transkribieren ergänzt"
    )
    if stand:
        hinweis += f" · Stand bis {stand}"
    if sichtbare_segmente(live, doppelte_zeigen, unsichere_zeigen):
        raster = _transkript_raster(besprechung, live, suche, doppelte_zeigen, unsichere_zeigen)
    elif live["abschnitte_transkribiert"]:
        raster = '<p class="leer">Bisher wurde kein Text erkannt.</p>'
    else:
        raster = (
            '<p class="leer">Noch kein Text. '
            "Der erste Abschnitt erscheint nach etwa ein bis zwei Minuten.</p>"
        )
    kopiertext = transkript_text(besprechung, live, doppelte_zeigen, unsichere_zeigen, stand)
    return f"""<div class="live" data-live-bereich="{e(besprechung["id"])}" data-transkribiert="{live["abschnitte_transkribiert"]}" data-kopier-text="{e(text)}"{" data-kopier-leer" if leer else ""}>
<p class="hinweis-live">{e(hinweis)}</p>
{_spur_ohne_text_hinweis(besprechung, live)}
{_umschalter_hinweise(besprechung, live, suche, doppelte_zeigen, unsichere_zeigen)}
{raster}
<label class="sr-only" for="kopiertext">Bisheriger Stand als Text</label>
<textarea id="kopiertext" class="kopiertext" readonly hidden>{e(kopiertext)}</textarea>
</div>"""


def _legende(besprechung: dict) -> str:
    if _ist_gemischt(besprechung):
        return '<span class="chip">Gemischte Spur</span>'
    return "".join(
        f'<span class="legende"><span class="punkt punkt--{e(spur["spur"])}" aria-hidden="true"></span>'
        f'{e(SPUR_LEGENDE[spur["spur"]])}</span>'
        for spur in besprechung["spuren"]
    )


def _laufend_aktionen(besprechung: dict, basis: str) -> str:
    """Beenden and Verwerfen of a `laeuft` Besprechung, e.g. one whose client is gone."""
    titel = titel_text(besprechung)
    if _ist_gemischt(besprechung):
        warnung = "Läuft das Hochladen noch, lehnt die Engine die Datei danach ab."
    else:
        warnung = (
            "Nimmt der VOXA-Client diese Besprechung noch auf, "
            "lehnt die Engine seine weiteren Abschnitte danach ab."
        )
    beenden = f"„{titel}“ beenden und transkribieren?\n{warnung}"
    verwerfen = f"„{titel}“ verwerfen?\nEs entsteht kein Transkript, das Audio wird gelöscht. {warnung}"
    return f"""<div class="formular__fuss">
<span class="rueckmeldung" role="status" data-rueckmeldung></span>
<button class="knopf knopf--sekundaer" type="button" data-aktion="{basis}/abbrechen" data-frage="{e(verwerfen)}">{icon("schliessen")}<span>Verwerfen</span></button>
<button class="knopf knopf--primaer" type="button" data-aktion="{basis}/beenden" data-frage="{e(beenden)}">{icon("beenden")}<span>Beenden</span></button>
</div>"""


def _titelzeile(besprechung: dict, basis: str) -> str:
    """H1 with a button that swaps it for a field; voxa.js saves it via PATCH."""
    titel = titel_text(besprechung)
    return f"""<div class="titelzeile">
<h1>{e(titel)}</h1>
<button class="symbolknopf" type="button" data-umbenennen aria-controls="umbenennen" aria-expanded="false" aria-label="Titel ändern" title="Titel ändern">{icon("umbenennen")}</button>
</div>
<form id="umbenennen" class="umbenennen" data-umbenennen-formular="{basis}" hidden>
<label class="sr-only" for="titelfeld">Titel der Besprechung</label>
<input id="titelfeld" class="feld" type="text" name="titel" value="{e(titel)}" maxlength="{TITEL_MAX}" required autocomplete="off">
<span class="meta">Enter speichert, Esc bricht ab</span>
<span class="rueckmeldung" role="status" data-rueckmeldung></span>
</form>"""


def besprechung_detail(
    besprechung: dict,
    transkript: dict | None,
    wellenform: dict,
    suche: str,
    erneut_transkribierbar: bool,
    doppelte_zeigen: bool = False,
    unsichere_zeigen: bool = False,
    live: dict | None = None,
    audio_bis: str | None = None,
) -> str:
    status = besprechung["status"]
    basis = f'/api/besprechungen/{e(besprechung["id"])}'
    loeschen = (
        f'<button class="symbolknopf" type="button" data-loeschen="{basis}"'
        f' data-titel="{e(titel_text(besprechung))}" aria-label="Besprechung löschen"'
        f' title="Besprechung löschen">{icon("loeschen")}</button>'
    )
    aktionen = f'<div class="kopf__aktionen">\n{loeschen}\n</div>'
    hauptteil = ""
    if status == "fertig" and transkript is not None:
        # Copy and download follow the page: doppelte Ich and unsichere segments only when shown.
        export = urlencode(
            {
                name: "zeigen"
                for name, zeigen in (("doppelte", doppelte_zeigen), ("unsichere", unsichere_zeigen))
                if zeigen
            }
        )
        export = f"?{export}" if export else ""
        neu = ""
        if audio_bis is not None:
            frage = (
                f"„{titel_text(besprechung)}“ neu transkribieren?\n"
                "Das Transkript entsteht noch einmal aus dem aufbewahrten Audio, mit den aktuellen "
                "Fachbegriffen. Es ersetzt das bisherige, sobald es fertig ist."
            )
            neu = (
                f'\n<button class="symbolknopf" type="button" data-aktion="{basis}/neu-transkribieren"'
                f' data-frage="{e(frage)}" aria-label="Neu transkribieren"'
                f' title="Neu transkribieren">{icon("wiederholen")}</button>'
            )
        aktionen = f"""<div class="kopf__aktionen">
{loeschen}{neu}
<button class="symbolknopf" type="button" data-suche-umschalten aria-controls="suche" aria-expanded="{"true" if suche else "false"}" aria-label="Im Transkript suchen" title="Im Transkript suchen">{icon("suchen")}</button>
<div class="download">
<button class="symbolknopf" type="button" data-download aria-haspopup="true" aria-expanded="false" aria-controls="download-menue" aria-label="Transkript herunterladen" title="Transkript herunterladen">{icon("herunterladen")}</button>
<div class="menue" id="download-menue" hidden>
<a href="{basis}/transkript.md{export}" download>Markdown (.md)</a>
<a href="{basis}/transkript.txt{export}" download>Text (.txt)</a>
</div>
<noscript><a href="{basis}/transkript.md{export}" download>.md</a> <a href="{basis}/transkript.txt{export}" download>.txt</a></noscript>
</div>
<button class="knopf knopf--primaer" type="button" data-kopieren>{icon("kopieren", "icon icon--kopieren")}{icon("haken", "icon icon--kopiert")}<span class="knopf__text">Transkript kopieren</span></button>
</div>"""
        treffer = sum(
            1
            for s in sichtbare_aeusserungen(transkript, doppelte_zeigen, unsichere_zeigen)
            if suche and suche.lower() in s["text"].lower()
        )
        fehlschlag = ""
        if besprechung["fehlergrund"]:  # only a failed Neu transkribieren leaves one on `fertig`
            fehlschlag = (
                '<p class="hinweis-fehler">Neu transkribieren fehlgeschlagen, das bisherige '
                f'Transkript bleibt. {e(besprechung["fehlergrund"])}</p>\n'
            )
        hauptteil = f"""{fehlschlag}<p class="hinweis-ok">{icon("haken")}{e(_audio_stand(audio_bis))}</p>
{_suchleiste(suche, treffer, doppelte_zeigen, unsichere_zeigen)}
{_wellenform(wellenform)}
{_spur_ohne_text_hinweis(besprechung, transkript)}
{_umschalter_hinweise(besprechung, transkript, suche, doppelte_zeigen, unsichere_zeigen)}
{_transkript_raster(besprechung, transkript, suche, doppelte_zeigen, unsichere_zeigen)}
<label class="sr-only" for="kopiertext">Transkript als Text</label>
<textarea id="kopiertext" class="kopiertext" readonly hidden>{e(transkript_text(besprechung, transkript, doppelte_zeigen, unsichere_zeigen))}</textarea>"""
    elif status == "laeuft" and _ist_gemischt(besprechung):
        hauptteil = f"""<div class="karte zustand">
<p>{status_html(besprechung)}</p>
<p>Die Aufnahme wird hochgeladen und in Abschnitte umgewandelt. Danach wird sie transkribiert.</p>
{_laufend_aktionen(besprechung, basis)}
</div>"""
    elif status == "laeuft":
        hauptteil = f"""<div class="karte zustand">
<p>{status_html(besprechung)}</p>
<p>Die Besprechung läuft. Eingegangen: <span data-live-zahl="abschnitte_eingegangen">{besprechung["abschnitte_eingegangen"]}</span> Abschnitte, transkribiert: <span data-live-zahl="abschnitte_transkribiert">{besprechung["abschnitte_transkribiert"]}</span>.</p>
<p class="meta">Läuft im VOXA-Client keine Aufnahme mehr, beende die Besprechung hier oder verwirf sie.</p>
{_laufend_aktionen(besprechung, basis)}
</div>"""
    elif status == "wird_transkribiert":
        if besprechung["transkript_fertig_am"]:  # transcribed again
            erscheint = "Das neue Transkript ersetzt das bisherige, sobald es fertig ist."
        else:
            erscheint = "Das Transkript erscheint hier, sobald es fertig ist."
        hauptteil = f"""<div class="karte zustand">
<p class="status" data-live="{e(besprechung["id"])}" data-status="wird_transkribiert"><span class="status__text">Wird transkribiert</span>{_fortschritt(besprechung, "fortschritt fortschritt--gross")}</p>
<p>{erscheint}</p>
</div>
{_wellenform(wellenform)}"""
    elif status == "fehler":
        erneut = ""
        if erneut_transkribierbar:
            audio_hinweis = "Das Audio bleibt erhalten, bis das Transkript fertig ist."
            erneut = f"""<div class="formular__fuss">
<span class="rueckmeldung" role="status" data-rueckmeldung></span>
<button class="knopf knopf--primaer" type="button" data-erneut="{basis}/beenden">{icon("wiederholen")}<span>Erneut transkribieren</span></button>
</div>"""
        elif _ist_gemischt(besprechung):
            audio_hinweis = "Die hochgeladene Datei ist gelöscht. Lade sie erneut hoch."
        else:
            audio_hinweis = "Das Audio ist gelöscht."
        hauptteil = f"""<div class="karte zustand">
<p><strong>Das Transkript konnte nicht erstellt werden.</strong></p>
<p>{e(besprechung["fehlergrund"] or "Unbekannter Fehler.")}</p>
<p class="meta">{e(audio_hinweis)}</p>
{erneut}</div>"""
    else:
        hauptteil = """<div class="karte zustand">
<p>Die Besprechung wurde abgebrochen. Es gibt kein Transkript, das Audio ist gelöscht.</p>
</div>"""
    if live is not None and zeigt_live(besprechung):
        # No download: it would hand out an unfinished Transkript under a file name.
        text, _, leer = _live_kopieren(besprechung, live, doppelte_zeigen, unsichere_zeigen)
        treffer = sum(
            1
            for s in sichtbare_aeusserungen(live, doppelte_zeigen, unsichere_zeigen)
            if suche and suche.lower() in s["text"].lower()
        )
        aktionen = f"""<div class="kopf__aktionen">
{loeschen}
<button class="symbolknopf" type="button" data-suche-umschalten aria-controls="suche" aria-expanded="{"true" if suche else "false"}" aria-label="Im Transkript suchen" title="Im Transkript suchen">{icon("suchen")}</button>
<button class="knopf knopf--primaer" type="button" data-kopieren{" disabled" if leer else ""}>{icon("kopieren", "icon icon--kopieren")}{icon("haken", "icon icon--kopiert")}<span class="knopf__text">{e(text)}</span></button>
</div>"""
        hauptteil += f"""
{_suchleiste(suche, treffer, doppelte_zeigen, unsichere_zeigen)}
{live_bereich(besprechung, live, suche, doppelte_zeigen, unsichere_zeigen)}"""
    return f"""<article class="ansicht">
<header class="kopf">
<div class="kopf__text">
{_titelzeile(besprechung, basis)}
<p class="meta">{_meta(besprechung)}<span class="legenden">{_legende(besprechung)}</span></p>
</div>
{aktionen}
</header>
{hauptteil}
</article>"""


def nicht_gefunden(text: str = "Diese Besprechung gibt es nicht.") -> str:
    return (
        f'<div class="leerzustand"><h1>Nicht gefunden</h1>'
        f'<p>{e(text)} <a href="/besprechungen">Zu den Besprechungen</a></p></div>'
    )


# -- Hochladen ---------------------------------------------------------------


def _aufbewahrung_text(tage: int) -> str:
    if tage == 0:
        return "Das Audio wird gelöscht, sobald das Transkript fertig ist."
    return (
        f"Die hochgeladene Datei wird nach dem Umwandeln gelöscht, ihr Audio bleibt nach dem Transkript "
        f"{tage} {'Tag' if tage == 1 else 'Tage'} erhalten."
    )


def hochladen(aufbewahrung_tage: int = 0) -> str:
    """Upload form; voxa.js drives upload, Umwandlung and Transkript progress."""
    schritte = "".join(
        f"""<li class="schritt" data-schritt="{key}" data-zustand="wartet">
<span class="schritt__name">{e(name)}</span>
<span class="fortschritt fortschritt--gross" role="progressbar" aria-label="{e(name)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><span style="width:0%"></span></span>
<span class="mono prozent">0&#8239;%</span>
</li>"""
        for key, name in (
            ("hochladen", "Hochladen"),
            ("umwandeln", "Umwandeln"),
            ("transkribieren", "Transkribieren"),
        )
    )
    return f"""<section class="karte schmal hochladen" data-hochladen>
<h1>Aufnahme hochladen</h1>
<p class="meta">Eine MP4-, WAV-, M4A- oder OGG-Datei, zum Beispiel aus Teams oder eine WhatsApp-Sprachnachricht, wird zu einer Besprechung mit Gemischter Spur: ein Transkript in einer Spalte, ohne Zuordnung zu Sprechern. {e(_aufbewahrung_text(aufbewahrung_tage))}</p>
<form class="formular" data-hochladen-formular>
<input id="datei" class="datei sr-only" type="file" name="datei" accept="{ERLAUBTE_DATEIEN}">
<label class="ablage" for="datei" data-ablage>
{icon("hochladen")}<span><strong>Datei wählen</strong> oder hierher ziehen</span>
<span class="meta" data-dateiname>MP4, WAV, M4A oder OGG</span>
</label>
<label class="feldname" for="titel">Titel (optional, sonst der Dateiname)</label>
<input id="titel" class="feld" type="text" name="titel" maxlength="{TITEL_MAX}" autocomplete="off">
<div class="formular__fuss">
<span class="rueckmeldung" role="status" data-rueckmeldung></span>
<button class="knopf knopf--primaer" type="submit">{icon("hochladen")}<span>Hochladen</span></button>
</div>
</form>
<div class="verlauf" data-verlauf hidden>
<ol class="schritte">{schritte}</ol>
<p class="rueckmeldung" role="status" aria-live="polite" data-meldung></p>
<p class="meta" data-schliessen-hinweis hidden>Die Datei ist übertragen. Du kannst diese Seite schließen, das Transkript entsteht in der Engine weiter und steht danach unter Besprechungen.</p>
<div class="formular__fuss">
<button class="knopf knopf--sekundaer" type="button" data-abbrechen>{icon("schliessen")}<span>Abbrechen</span></button>
<a class="knopf knopf--primaer" href="/besprechungen" data-zum-transkript hidden><span>Zum Transkript</span></a>
</div>
</div>
</section>"""


# -- Fachbegriffe ------------------------------------------------------------


def fachbegriffe(begriffe: list[str]) -> str:
    return f"""<section class="karte schmal">
<h1>Fachbegriffe</h1>
<p class="meta">Die Spracherkennung bekommt diese Begriffe als Hinweis mit, bei jedem Diktat und jeder Besprechung.</p>
<form class="formular" data-fachbegriffe>
<label class="feldname" for="fachbegriffe">Ein Begriff pro Zeile</label>
<textarea id="fachbegriffe" name="fachbegriffe" rows="12" spellcheck="false">{e(chr(10).join(begriffe))}</textarea>
<div class="formular__fuss">
<span class="meta" data-anzahl>{len(begriffe)} {"Fachbegriff" if len(begriffe) == 1 else "Fachbegriffe"}</span>
<span class="rueckmeldung" role="status" data-rueckmeldung></span>
<button class="knopf knopf--primaer" type="submit">{icon("haken")}<span>Speichern</span></button>
</div>
</form>
</section>"""


# -- Diagnose ----------------------------------------------------------------


def _ja_nein(wert: bool) -> str:
    return "Ja" if wert else "Nein"


def diagnose(
    *,
    version: str,
    speaches_url: str,
    health: dict,
    database_path: str,
    audio_dir: str,
    anzahl: dict[str, int],
) -> str:
    speaches = health["speaches"]
    geraet = speaches["device"]
    if geraet == "cuda":
        gpu = (
            "Laut Konfiguration rechnet speaches auf der GPU. Ob die GPU tatsächlich genutzt wird, "
            "meldet speaches nicht. Voraussetzung: compose.gpu.yml und das NVIDIA Container Toolkit (ADR 0002)."
        )
    else:
        gpu = (
            "Laut Konfiguration rechnet speaches auf der CPU. Für die GPU die Engine mit "
            "compose.gpu.yml starten (ADR 0002)."
        )
    zeilen_status = "".join(
        f"<dt>{e(text)}</dt><dd>{anzahl.get(key, 0)}</dd>" for key, text in STATUS_TEXT.items()
    )
    meldung = (
        f"<dt>Meldung</dt><dd>{e(speaches['detail'])}</dd>" if speaches.get("detail") else ""
    )
    if speaches["reachable"] and not speaches["model_available"]:
        meldung += (
            '<dt>Was tun</dt><dd>Beim ersten Start lädt der Dienst model-init das Modell '
            "(ca. 1,6 GB). Fortschritt und Fehler: <code>docker compose logs model-init</code>. "
            "Ist model-init mit Fehler beendet, die Engine erneut starten "
            "(<code>docker compose up -d</code>, mit GPU zusätzlich "
            "<code>-f compose.yml -f compose.gpu.yml</code>).</dd>"
        )
    return f"""<h1>Diagnose</h1>
<div class="karten">
<section class="karte">
<h2 class="versal">Engine</h2>
<dl class="werte">
<dt>Version</dt><dd>{e(version)}</dd>
<dt>Zustand</dt><dd>{"Bereit" if health["status"] == "ok" else "Eingeschränkt: Spracherkennung nicht bereit"}</dd>
</dl>
</section>
<section class="karte">
<h2 class="versal">Spracherkennung (speaches)</h2>
<dl class="werte">
<dt>Adresse</dt><dd>{e(speaches_url)}</dd>
<dt>Erreichbar</dt><dd>{_ja_nein(speaches["reachable"])}</dd>
<dt>Modell</dt><dd>{e(speaches["model"])}</dd>
<dt>Modell vorhanden</dt><dd>{_ja_nein(speaches["model_available"])}</dd>
{meldung}
</dl>
</section>
<section class="karte">
<h2 class="versal">Gerät und GPU</h2>
<dl class="werte">
<dt>Gerät laut Konfiguration</dt><dd>{e(geraet)} <span class="meta">(VOXA_SPEACHES_DEVICE, speaches meldet kein Gerät)</span></dd>
<dt>GPU</dt><dd>nicht ermittelbar</dd>
</dl>
<p class="meta">{e(gpu)}</p>
</section>
<section class="karte">
<h2 class="versal">Speicher</h2>
<dl class="werte">
<dt>Datenbank</dt><dd class="pfad">{e(database_path)}</dd>
<dt>Audio</dt><dd class="pfad">{e(audio_dir)}</dd>
</dl>
</section>
<section class="karte">
<h2 class="versal">Besprechungen</h2>
<dl class="werte">{zeilen_status}<dt>Gesamt</dt><dd>{sum(anzahl.values())}</dd></dl>
</section>
</div>"""
