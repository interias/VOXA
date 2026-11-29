// VOXA engine Web-UI: progressive enhancement of the server-rendered pages.
(function () {
  "use strict";

  const TERMINAL = ["fertig", "fehler", "abgebrochen"];

  // The page was reloaded because the Besprechung changed its status while the live
  // Transkript was open: scroll back to where it was read.
  const scrollSchluessel = "voxa-scroll:" + window.location.pathname;
  try {
    const gemerkt = window.sessionStorage.getItem(scrollSchluessel);
    if (gemerkt !== null) {
      window.sessionStorage.removeItem(scrollSchluessel);
      window.scrollTo(0, Number(gemerkt) || 0);
    }
  } catch (error) { /* no storage: the browser keeps its own position */ }

  // Timestamps in the browser's time zone (the server renders its own as fallback).
  const datum = new Intl.DateTimeFormat("de-DE", {
    day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit",
  });
  document.querySelectorAll("time[data-lokal]").forEach(function (el) {
    const value = new Date(el.getAttribute("datetime"));
    if (!isNaN(value)) el.textContent = datum.format(value);
  });

  // Status-Pille from /api/health.
  const pille = document.getElementById("status-pille");
  if (pille) {
    const text = pille.querySelector(".status-text");
    const detail = pille.querySelector(".status-detail");
    fetch("/api/health", { cache: "no-store" })
      .then(function (response) { return response.json(); })
      .then(function (health) {
        const speaches = health.speaches;
        const modell = String(speaches.model || "").split("/").pop();
        detail.textContent = modell + " · " + speaches.device;
        if (health.status === "ok") {
          pille.dataset.zustand = "bereit";
          text.textContent = "Engine bereit";
        } else {
          pille.dataset.zustand = "eingeschraenkt";
          text.textContent = speaches.reachable ? "Modell fehlt" : "Spracherkennung nicht erreichbar";
        }
        pille.title = text.textContent + ", " + detail.textContent;
      })
      .catch(function () {
        pille.dataset.zustand = "eingeschraenkt";
        text.textContent = "Engine nicht erreichbar";
        pille.title = text.textContent;
      });
  }

  // Seitenleiste at phone width.
  const menueKnopf = document.querySelector(".menue-knopf");
  const abdeckung = document.querySelector(".abdeckung");
  function leiste(offen) {
    document.body.classList.toggle("leiste-offen", offen);
    if (menueKnopf) menueKnopf.setAttribute("aria-expanded", String(offen));
    if (abdeckung) abdeckung.hidden = !offen;
  }
  if (menueKnopf) {
    menueKnopf.addEventListener("click", function () {
      leiste(!document.body.classList.contains("leiste-offen"));
    });
  }
  if (abdeckung) abdeckung.addEventListener("click", function () { leiste(false); });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      leiste(false);
      downloadMenue(false);
    }
  });

  // Live filter of the list: the title right away, the Transkript through the API
  // (the form also works without JS).
  // The list also refreshes itself: new Besprechungen and status changes show up without
  // reloading; the search, the focus and the scroll positions stay.
  const listensuche = document.getElementById("listensuche");
  const seitenleiste = document.getElementById("seitenleiste");
  let listeAktualisieren = null;
  if (listensuche) {
    const leer = document.querySelector("[data-liste-leer]");
    let warten = null;
    let anfrage = 0;
    let gefunden = null;  // the needle and the ids the last Transkript search found
    function filtern(needle, treffer) {
      let sichtbar = 0;
      document.querySelectorAll(".liste > li").forEach(function (li) {
        const passt = !needle || li.dataset.titel.indexOf(needle) !== -1 ||
          Boolean(treffer && treffer.has(li.dataset.id));
        li.hidden = !passt;
        if (passt) sichtbar += 1;
      });
      // "nothing found" only once the Transkript search answered
      if (leer) leer.hidden = sichtbar > 0 || !document.querySelector(".liste") || Boolean(needle && !treffer);
    }
    function transkriptSuchen(needle, nummer) {
      fetch("/api/besprechungen?q=" + encodeURIComponent(listensuche.value.trim()), { cache: "no-store" })
        .then(function (response) { return response.json(); })
        .then(function (body) {
          if (nummer !== anfrage) return;
          gefunden = { needle: needle, ids: new Set(body.besprechungen.map(function (b) { return b.id; })) };
          filtern(needle, gefunden.ids);
        })
        .catch(function () {
          if (nummer === anfrage) filtern(needle, new Set());
        });
    }
    // Opened with `?q=`: the server already filtered the list, what it shows are the hits.
    if (listensuche.value.trim()) {
      gefunden = {
        needle: listensuche.value.trim().toLowerCase(),
        ids: new Set(Array.from(document.querySelectorAll(".liste > li")).map(function (li) { return li.dataset.id; })),
      };
    }
    listensuche.addEventListener("input", function () {
      const needle = listensuche.value.trim().toLowerCase();
      const nummer = ++anfrage;
      filtern(needle, null);
      clearTimeout(warten);
      if (!needle) return;
      warten = setTimeout(function () { transkriptSuchen(needle, nummer); }, 250);
    });

    if (seitenleiste) {
      let listeHolt = false;
      let listeNochmal = false;
      listeAktualisieren = function () {
        if (listeHolt) { listeNochmal = true; return; }
        listeHolt = true;
        const gewaehlt = seitenleiste.querySelector(".eintrag--ausgewaehlt");
        const gewaehltLi = gewaehlt && gewaehlt.closest("li");
        fetch(
          "/besprechungen/liste" + (gewaehltLi ? "?ausgewaehlt=" + encodeURIComponent(gewaehltLi.dataset.id) : ""),
          { cache: "no-store" }
        )
          .then(function (response) {
            if (!response.ok) throw new Error("liste");
            return response.text();
          })
          .then(function (html) {
            const alt = seitenleiste.querySelector("[data-liste-signatur]");
            const neu = /data-liste-signatur="([^"]*)"/.exec(html);
            if (!alt || !neu || neu[1] === alt.dataset.listeSignatur) return;  // nothing changed
            const hoehe = window.scrollY;
            const leistenHoehe = seitenleiste.scrollTop;
            const fokus = document.activeElement && document.activeElement.closest
              ? document.activeElement.closest("li[data-id]") : null;
            alt.outerHTML = html;
            if (window.scrollY !== hoehe) window.scrollTo(0, hoehe);
            seitenleiste.scrollTop = leistenHoehe;
            if (fokus) {
              const eintrag = Array.from(document.querySelectorAll(".liste > li")).find(function (li) {
                return li.dataset.id === fokus.dataset.id;
              });
              if (eintrag) eintrag.querySelector("a").focus();
            }
            // The running search applies to the new list; the Transkript hits are asked for again.
            const needle = listensuche.value.trim().toLowerCase();
            filtern(needle, gefunden && gefunden.needle === needle ? gefunden.ids : null);
            if (needle) transkriptSuchen(needle, ++anfrage);
            statusVerfolgen();
          })
          .catch(function () { /* the next round tries again */ })
          .then(function () {
            listeHolt = false;
            if (listeNochmal) { listeNochmal = false; listeAktualisieren(); }
          });
      };
      setInterval(function () {
        if (document.visibilityState === "visible") listeAktualisieren();
      }, 5000);
      document.addEventListener("visibilitychange", function () {
        if (document.visibilityState === "visible") listeAktualisieren();
      });
    }
  }

  // Search in the Transkript: filter rows, highlight matches.
  let nachAustausch = null;  // set by the search: the live Transkript was swapped
  const suche = document.getElementById("suche");
  const suchfeld = document.getElementById("suchfeld");
  const umschalten = document.querySelector("[data-suche-umschalten]");
  if (suche && suchfeld) {
    let texte = [];
    function sammeln() {
      texte = Array.from(document.querySelectorAll(".zelle__text"));
      texte.forEach(function (el) { el.dataset.original = el.textContent; });
    }
    sammeln();
    const treffer = suche.querySelector(".treffer");

    function markieren(el, needle) {
      const original = el.dataset.original;
      el.textContent = "";
      if (!needle) { el.textContent = original; return false; }
      const lower = original.toLowerCase();
      let start = 0;
      let index = lower.indexOf(needle);
      if (index === -1) { el.textContent = original; return false; }
      while (index !== -1) {
        el.appendChild(document.createTextNode(original.slice(start, index)));
        const mark = document.createElement("mark");
        mark.textContent = original.slice(index, index + needle.length);
        el.appendChild(mark);
        start = index + needle.length;
        index = lower.indexOf(needle, start);
      }
      el.appendChild(document.createTextNode(original.slice(start)));
      return true;
    }

    function anwenden() {
      const needle = suchfeld.value.trim().toLowerCase();
      let anzahl = 0;
      texte.forEach(function (el) {
        const passt = markieren(el, needle);
        el.closest(".zeile").hidden = Boolean(needle) && !passt;
        if (passt) anzahl += 1;
      });
      treffer.textContent = needle ? anzahl + " Treffer" : "";
      const url = new URL(window.location.href);
      if (needle) url.searchParams.set("q", suchfeld.value.trim());
      else url.searchParams.delete("q");
      window.history.replaceState(null, "", url);
      document.querySelectorAll(".hinweis-doppelt a, .hinweis-unsicher a").forEach(function (link) {
        // Showing or hiding the doppelte Ich or unsichere segments keeps the current search.
        const ziel = new URL(link.href);
        if (needle) ziel.searchParams.set("q", suchfeld.value.trim());
        else ziel.searchParams.delete("q");
        link.href = ziel.pathname + ziel.search;
      });
    }

    nachAustausch = function () { sammeln(); anwenden(); };
    suchfeld.addEventListener("input", anwenden);
    suche.addEventListener("submit", function (event) { event.preventDefault(); anwenden(); });
    suchfeld.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && suchfeld.value) {
        event.stopPropagation();
        suchfeld.value = "";
        anwenden();
      }
    });
    if (umschalten) {
      umschalten.addEventListener("click", function () {
        const offen = suche.hidden;
        suche.hidden = !offen;
        umschalten.setAttribute("aria-expanded", String(offen));
        if (offen) suchfeld.focus();
        else { suchfeld.value = ""; anwenden(); }
      });
    }
  }

  // Download menu (.md / .txt).
  const downloadKnopf = document.querySelector("[data-download]");
  const downloadListe = document.getElementById("download-menue");
  function downloadMenue(offen) {
    if (!downloadKnopf || !downloadListe) return;
    downloadListe.hidden = !offen;
    downloadKnopf.setAttribute("aria-expanded", String(offen));
  }
  if (downloadKnopf && downloadListe) {
    downloadKnopf.addEventListener("click", function () {
      downloadMenue(downloadListe.hidden);
      if (!downloadListe.hidden) downloadListe.querySelector("a").focus();
    });
    downloadListe.addEventListener("click", function () { downloadMenue(false); });
    document.addEventListener("click", function (event) {
      if (!downloadKnopf.parentElement.contains(event.target)) downloadMenue(false);
    });
  }

  // Main action: copy the Transkript.
  // The text is looked up on each click: the live Transkript swaps it.
  const kopieren = document.querySelector("[data-kopieren]");
  let kopierLabel = null;
  if (kopieren && document.getElementById("kopiertext")) {
    const label = kopieren.querySelector(".knopf__text");
    let ruhetext = label.textContent;
    let zuruecksetzen = null;
    function rueckmeldung(text, kopiert) {
      label.textContent = text;
      kopieren.classList.toggle("ist-kopiert", kopiert);
      clearTimeout(zuruecksetzen);
      zuruecksetzen = setTimeout(function () {
        label.textContent = ruhetext;
        kopieren.classList.remove("ist-kopiert");
      }, 2000);
    }
    // What the button says when idle; the live Transkript changes it (Stand bis HH:MM).
    kopierLabel = function (text) {
      ruhetext = text;
      if (!kopieren.classList.contains("ist-kopiert")) label.textContent = text;
    };
    function auswahlKopieren() {
      const kopiertext = document.getElementById("kopiertext");
      kopiertext.hidden = false;
      kopiertext.focus();
      kopiertext.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch (error) { ok = false; }
      if (ok) {
        kopiertext.hidden = true;
        kopieren.focus();
        rueckmeldung("Kopiert", true);
      } else {
        // Fallback: leave the text selected for Ctrl+C.
        rueckmeldung("Text markiert, mit Ctrl+C kopieren", false);
      }
    }
    kopieren.addEventListener("click", function () {
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(document.getElementById("kopiertext").value).then(
          function () { rueckmeldung("Kopiert", true); },
          auswahlKopieren
        );
      } else {
        auswahlKopieren();
      }
    });
  }

  // Live status while recording or transcribing (SSE route of the API).
  let neuLaden = false;

  // Live Transkript: fetch the growing part again when another Abschnitt is
  // transcribed and swap it in; the reading position stays where it is.
  // Rows can arrive above what is being read (the other Spur's Abschnitt covers
  // the same minute), so the position follows the first rows in view, not the pixel.
  function zeilenImBild() {
    const gefunden = [];
    Array.from(document.querySelectorAll("[data-live-bereich] .zeile")).some(function (zeile) {
      if (zeile.hidden) return false;
      const rechteck = zeile.getBoundingClientRect();
      if (rechteck.bottom > 0) gefunden.push({ schluessel: zeile.textContent, oben: rechteck.top });
      return gefunden.length >= 5;
    });
    return gefunden;
  }
  function zeilenHalten(vorher, hoehe) {
    const jetzt = Array.from(document.querySelectorAll("[data-live-bereich] .zeile"));
    for (const alt of vorher) {
      const zeile = jetzt.find(function (z) { return !z.hidden && z.textContent === alt.schluessel; });
      if (zeile) {
        window.scrollTo(0, window.scrollY + zeile.getBoundingClientRect().top - alt.oben);
        return;
      }
    }
    window.scrollTo(0, hoehe);  // none of them is there any more
  }
  let liveHolt = false;
  let liveNochmal = false;
  function liveAktualisieren() {
    const bereich = document.querySelector("[data-live-bereich]");
    if (!bereich) return;
    if (liveHolt) { liveNochmal = true; return; }
    liveHolt = true;
    const parameter = new URLSearchParams(window.location.search);
    const zeigen = ["doppelte", "unsichere"].filter(function (name) {
      return parameter.get(name) === "zeigen";
    }).map(function (name) { return name + "=zeigen"; });
    fetch(
      "/besprechungen/" + encodeURIComponent(bereich.dataset.liveBereich) + "/live" +
        (zeigen.length ? "?" + zeigen.join("&") : ""),
      { cache: "no-store" }
    )
      .then(function (response) {
        if (!response.ok) throw new Error("live");
        return response.text();
      })
      .then(function (html) {
        const hoehe = window.scrollY;
        const vorher = zeilenImBild();
        document.querySelector("[data-live-bereich]").outerHTML = html;
        const neu = document.querySelector("[data-live-bereich]");
        if (kopierLabel) kopierLabel(neu.dataset.kopierText);
        if (kopieren) kopieren.disabled = neu.hasAttribute("data-kopier-leer");
        if (nachAustausch) nachAustausch();
        zeilenHalten(vorher, hoehe);
      })
      .catch(function () { /* the next event tries again */ })
      .then(function () {
        liveHolt = false;
        if (liveNochmal) { liveNochmal = false; liveAktualisieren(); }
      });
  }

  // One SSE source per running Besprechung on the page (page and list share it). The elements are
  // looked up on each event: swapping the list replaces the ones in it.
  const quellen = {};
  function statusQuelle(id) {
    const source = new EventSource("/api/besprechungen/" + encodeURIComponent(id) + "/status");
    source.addEventListener("status", function (event) {
      const snapshot = JSON.parse(event.data);
      const elemente = Array.from(document.querySelectorAll("[data-live]")).filter(function (el) {
        return el.dataset.live === id;
      });
      function veraltet(el) { return el.dataset.status !== snapshot.status; }
      if (elemente.some(veraltet)) {
        source.close();
        delete quellen[id];
        // The page itself shows another state: load it again. Only the list: swap it.
        if (elemente.some(function (el) { return veraltet(el) && !(seitenleiste && seitenleiste.contains(el)); })) {
          if (!neuLaden) {
            neuLaden = true;
            if (document.querySelector("[data-live-bereich]")) {
              try { window.sessionStorage.setItem(scrollSchluessel, String(window.scrollY)); } catch (error) { /* no storage */ }
            }
            window.location.reload();
          }
        } else if (listeAktualisieren) {
          listeAktualisieren();
        }
        return;
      }
      const prozent = snapshot.abschnitte_eingegangen
        ? Math.round(100 * snapshot.abschnitte_transkribiert / snapshot.abschnitte_eingegangen)
        : 0;
      document.querySelectorAll("[data-live-zahl]").forEach(function (el) {
        el.textContent = snapshot[el.dataset.liveZahl];
      });
      const bereich = document.querySelector("[data-live-bereich]");
      if (bereich && bereich.dataset.liveBereich === id &&
          snapshot.abschnitte_transkribiert !== Number(bereich.dataset.transkribiert)) {
        liveAktualisieren();
      }
      elemente.forEach(function (el) {
        const balken = el.querySelector(".fortschritt");
        if (balken) {
          balken.setAttribute("aria-valuenow", String(prozent));
          balken.firstElementChild.style.width = prozent + "%";
        }
        const wert = el.querySelector(".prozent");
        if (wert) wert.textContent = prozent + " %";
      });
      if (TERMINAL.indexOf(snapshot.status) !== -1) { source.close(); delete quellen[id]; }
    });
    return source;
  }
  function statusVerfolgen() {
    if (!window.EventSource) return;
    const ids = {};
    document.querySelectorAll("[data-live]").forEach(function (el) { ids[el.dataset.live] = true; });
    Object.keys(quellen).forEach(function (id) {
      if (!ids[id]) { quellen[id].close(); delete quellen[id]; }
    });
    Object.keys(ids).forEach(function (id) {
      if (!quellen[id]) quellen[id] = statusQuelle(id);
    });
  }
  statusVerfolgen();

  function antwortLesen(response) {
    return response.json().catch(function () { return {}; }).then(function (body) {
      if (!response.ok) {
        throw new Error(typeof body.detail === "string" ? body.detail : "Anfrage fehlgeschlagen.");
      }
      return body;
    });
  }

  // Delete the Besprechung after asking; then back to the list.
  const loeschen = document.querySelector("[data-loeschen]");
  if (loeschen) {
    loeschen.addEventListener("click", function () {
      const frage = "„" + loeschen.dataset.titel + "“ endgültig löschen?\n" +
        "Transkript, Wellenform und noch vorhandenes Audio werden entfernt. Das lässt sich nicht rückgängig machen.";
      if (!window.confirm(frage)) return;
      loeschen.disabled = true;
      fetch(loeschen.dataset.loeschen, { method: "DELETE" })
        .then(function (response) {
          if (!response.ok && response.status !== 404) return antwortLesen(response);
          return null;
        })
        .then(function () { window.location.href = "/besprechungen"; })
        .catch(function (error) {
          loeschen.disabled = false;
          window.alert(error.message);
        });
    });
  }

  // Rename inline: the button swaps the H1 for a field; Enter saves (PATCH), Esc cancels.
  const umbenennen = document.querySelector("[data-umbenennen]");
  const umbenennenFormular = document.querySelector("[data-umbenennen-formular]");
  if (umbenennen && umbenennenFormular) {
    const zeile = umbenennen.parentElement;
    const titelfeld = umbenennenFormular.querySelector("input");
    const meldung = umbenennenFormular.querySelector("[data-rueckmeldung]");
    const bisher = titelfeld.value;
    function bearbeiten(offen) {
      zeile.hidden = offen;
      umbenennenFormular.hidden = !offen;
      umbenennen.setAttribute("aria-expanded", String(offen));
      meldung.textContent = "";
      if (offen) { titelfeld.focus(); titelfeld.select(); }
      else { titelfeld.value = bisher; umbenennen.focus(); }
    }
    umbenennen.addEventListener("click", function () { bearbeiten(true); });
    titelfeld.addEventListener("keydown", function (event) {
      if (event.key === "Escape") { event.stopPropagation(); bearbeiten(false); }
    });
    umbenennenFormular.addEventListener("submit", function (event) {
      event.preventDefault();
      const titel = titelfeld.value.trim();
      if (titel === bisher) { bearbeiten(false); return; }
      titelfeld.disabled = true;
      fetch(umbenennenFormular.dataset.umbenennenFormular, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ titel: titel }),
      })
        .then(antwortLesen)
        .then(function () { window.location.reload(); })  // H1, list, copy text and file name
        .catch(function (error) {
          titelfeld.disabled = false;
          titelfeld.focus();
          meldung.textContent = error.message;
        });
    });
  }

  // Beenden / Verwerfen of a running Besprechung (e.g. its client is gone) and Neu transkribieren
  // of a finished one, after asking. A symbol button has no feedback line: it alerts.
  document.querySelectorAll("[data-aktion]").forEach(function (knopf) {
    const meldung = knopf.parentElement.querySelector("[data-rueckmeldung]");
    knopf.addEventListener("click", function () {
      if (!window.confirm(knopf.dataset.frage)) return;
      knopf.disabled = true;
      if (meldung) meldung.textContent = "";
      fetch(knopf.dataset.aktion, { method: "POST" })
        .then(antwortLesen)
        .then(function () { window.location.reload(); })
        .catch(function (error) {
          knopf.disabled = false;
          if (meldung) meldung.textContent = error.message;
          else window.alert(error.message);
        });
    });
  });

  // Transcribe a failed Besprechung again (its audio is still there).
  const erneut = document.querySelector("[data-erneut]");
  if (erneut) {
    const meldung = erneut.parentElement.querySelector("[data-rueckmeldung]");
    erneut.addEventListener("click", function () {
      erneut.disabled = true;
      meldung.textContent = "";
      fetch(erneut.dataset.erneut, { method: "POST" })
        .then(antwortLesen)
        .then(function () { window.location.reload(); })
        .catch(function (error) {
          erneut.disabled = false;
          meldung.textContent = error.message;
        });
    });
  }

  // Hochladen: create the Besprechung, upload the file, follow Umwandlung and Transkript (SSE).
  const hochladen = document.querySelector("[data-hochladen]");
  if (hochladen) {
    const ERLAUBT = [".mp4", ".wav", ".m4a", ".ogg"];
    const KEINE_DATEI = "MP4, WAV, M4A oder OGG";
    const formular = hochladen.querySelector("[data-hochladen-formular]");
    const dateiFeld = document.getElementById("datei");
    const titelFeld = document.getElementById("titel");
    const ablage = hochladen.querySelector("[data-ablage]");
    const dateiname = hochladen.querySelector("[data-dateiname]");
    const rueckmeldung = formular.querySelector("[data-rueckmeldung]");
    const verlauf = hochladen.querySelector("[data-verlauf]");
    const meldung = verlauf.querySelector("[data-meldung]");
    const abbrechenKnopf = verlauf.querySelector("[data-abbrechen]");
    const zumTranskript = verlauf.querySelector("[data-zum-transkript]");
    const schliessenHinweis = verlauf.querySelector("[data-schliessen-hinweis]");
    let datei = null;
    let besprechungId = null;
    let upload = null;
    let quelle = null;
    let vorbei = true;

    function endung(name) {
      const punkt = name.lastIndexOf(".");
      return punkt === -1 ? "" : name.slice(punkt).toLowerCase();
    }
    function groesse(bytes) {
      if (bytes >= 1e9) return (bytes / 1e9).toFixed(1).replace(".", ",") + " GB";
      return Math.max(1, Math.round(bytes / 1e6)) + " MB";
    }
    function waehlen(neu) {
      rueckmeldung.textContent = "";
      if (neu && ERLAUBT.indexOf(endung(neu.name)) === -1) {
        neu = null;
        rueckmeldung.textContent = "Nur MP4-, WAV-, M4A- und OGG-Dateien können hochgeladen werden.";
      }
      datei = neu || null;
      dateiname.textContent = datei ? datei.name + " · " + groesse(datei.size) : KEINE_DATEI;
    }
    function schritt(key, prozent, zustand) {
      const li = verlauf.querySelector('[data-schritt="' + key + '"]');
      const wert = Math.max(0, Math.min(100, Math.round(prozent)));
      li.dataset.zustand = zustand;
      const balken = li.querySelector(".fortschritt");
      balken.setAttribute("aria-valuenow", String(wert));
      balken.firstElementChild.style.width = wert + "%";
      li.querySelector(".prozent").textContent = wert + " %";
    }
    function ende(text, ok) {
      vorbei = true;
      upload = null;
      if (quelle) { quelle.close(); quelle = null; }
      meldung.textContent = text;
      meldung.classList.toggle("ist-ok", ok);
      schliessenHinweis.hidden = true;
      abbrechenKnopf.hidden = true;
      zumTranskript.hidden = !ok;
      if (!ok) {
        // Another file can be uploaded right away.
        formular.hidden = false;
        dateiFeld.value = "";
        waehlen(null);
      }
    }

    dateiFeld.addEventListener("change", function () { waehlen(dateiFeld.files[0]); });
    ["dragenter", "dragover"].forEach(function (name) {
      ablage.addEventListener(name, function (event) {
        event.preventDefault();
        ablage.classList.add("ist-ueber");
      });
    });
    ["dragleave", "drop"].forEach(function (name) {
      ablage.addEventListener(name, function () { ablage.classList.remove("ist-ueber"); });
    });
    ablage.addEventListener("drop", function (event) {
      event.preventDefault();
      if (event.dataTransfer.files.length) waehlen(event.dataTransfer.files[0]);
    });
    // A file dropped next to the drop zone must not replace the page.
    ["dragover", "drop"].forEach(function (name) {
      document.addEventListener(name, function (event) { event.preventDefault(); });
    });
    window.addEventListener("beforeunload", function (event) {
      if (upload) { event.preventDefault(); event.returnValue = ""; }
    });

    function verfolgen() {
      quelle = new EventSource("/api/besprechungen/" + encodeURIComponent(besprechungId) + "/status");
      quelle.addEventListener("status", function (event) {
        const snapshot = JSON.parse(event.data);
        const umwandlung = snapshot.umwandlung;
        if (umwandlung) {
          const fertig = umwandlung.status === "fertig";
          const anteil = umwandlung.sekunden_gesamt
            ? 100 * umwandlung.sekunden_verarbeitet / umwandlung.sekunden_gesamt
            : 0;
          schritt("umwandeln", fertig ? 100 : anteil, fertig ? "fertig" : umwandlung.status);
          if (umwandlung.status === "laeuft") meldung.textContent = "Wird umgewandelt …";
        }
        if (snapshot.status === "wird_transkribiert") {
          const anteil = snapshot.abschnitte_eingegangen
            ? 100 * snapshot.abschnitte_transkribiert / snapshot.abschnitte_eingegangen
            : 0;
          schritt("transkribieren", anteil, "laeuft");
          meldung.textContent = "Wird transkribiert …";
        } else if (snapshot.status === "fertig") {
          schritt("transkribieren", 100, "fertig");
          ende("Das Transkript ist fertig.", true);
        } else if (snapshot.status === "fehler") {
          ende(snapshot.fehlergrund || "Das Transkript konnte nicht erstellt werden.", false);
        } else if (snapshot.status === "abgebrochen") {
          ende("Abgebrochen. Das Audio ist gelöscht.", false);
        }
      });
    }

    function hochladenStarten() {
      const anfrage = new XMLHttpRequest();
      upload = anfrage;
      anfrage.open(
        "PUT",
        "/api/besprechungen/" + encodeURIComponent(besprechungId) + "/datei?dateiname=" + encodeURIComponent(datei.name)
      );
      anfrage.setRequestHeader("Content-Type", "application/octet-stream");
      anfrage.upload.addEventListener("progress", function (event) {
        if (event.lengthComputable) schritt("hochladen", 100 * event.loaded / event.total, "laeuft");
      });
      anfrage.addEventListener("load", function () {
        if (upload !== anfrage) return;
        upload = null;
        let body = {};
        try { body = JSON.parse(anfrage.responseText); } catch (error) { body = {}; }
        if (anfrage.status === 202) {
          schritt("hochladen", 100, "fertig");
          meldung.textContent = "Wird umgewandelt …";
          schliessenHinweis.hidden = false;
          verfolgen();
        } else {
          ende(typeof body.detail === "string" ? body.detail : "Hochladen fehlgeschlagen.", false);
        }
      });
      anfrage.addEventListener("error", function () {
        if (upload === anfrage) ende("Hochladen fehlgeschlagen. Ist die Engine erreichbar?", false);
      });
      anfrage.send(datei);
    }

    formular.addEventListener("submit", function (event) {
      event.preventDefault();
      if (!datei) {
        rueckmeldung.textContent = rueckmeldung.textContent || "Wähle zuerst eine Datei.";
        return;
      }
      vorbei = false;
      besprechungId = null;
      formular.hidden = true;
      verlauf.hidden = false;
      abbrechenKnopf.hidden = false;
      abbrechenKnopf.disabled = false;
      zumTranskript.hidden = true;
      schliessenHinweis.hidden = true;
      meldung.classList.remove("ist-ok");
      meldung.textContent = "Wird hochgeladen …";
      ["hochladen", "umwandeln", "transkribieren"].forEach(function (key) { schritt(key, 0, "wartet"); });
      schritt("hochladen", 0, "laeuft");
      const titel = (titelFeld.value.trim() || datei.name.replace(/\.[^.]+$/, "")).slice(0, titelFeld.maxLength);
      fetch("/api/besprechungen", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ titel: titel, spuren: ["gemischt"] }),
      })
        .then(antwortLesen)
        .then(function (besprechung) {
          if (vorbei) {  // cancelled while the Besprechung was being created
            fetch("/api/besprechungen/" + encodeURIComponent(besprechung.id) + "/abbrechen", { method: "POST" });
            return;
          }
          besprechungId = besprechung.id;
          zumTranskript.href = "/besprechungen/" + encodeURIComponent(besprechung.id);
          hochladenStarten();
        })
        .catch(function (error) { ende(error.message, false); });
    });

    abbrechenKnopf.addEventListener("click", function () {
      if (vorbei) return;
      const frage = "Hochladen abbrechen?\nDie Besprechung wird verworfen: Es entsteht kein Transkript, " +
        "die bereits übertragene Datei wird gelöscht.";
      if (!window.confirm(frage) || vorbei) return;
      if (!besprechungId) { ende("Abgebrochen.", false); return; }
      abbrechenKnopf.disabled = true;
      const laufend = upload;
      upload = null;
      // Tell the engine first, so it deletes the partial file instead of reporting a broken upload.
      fetch("/api/besprechungen/" + encodeURIComponent(besprechungId) + "/abbrechen", { method: "POST" })
        .then(antwortLesen)
        .then(function () {
          if (laufend) laufend.abort();
          ende("Abgebrochen. Das Audio ist gelöscht.", false);
        })
        .catch(function (error) {
          upload = laufend;
          abbrechenKnopf.disabled = false;
          meldung.textContent = error.message;
        });
    });
  }

  // Fachbegriffe: save through the API.
  const formular = document.querySelector("form[data-fachbegriffe]");
  if (formular) {
    const feld = formular.querySelector("textarea");
    const anzahl = formular.querySelector("[data-anzahl]");
    const meldung = formular.querySelector("[data-rueckmeldung]");
    formular.addEventListener("submit", function (event) {
      event.preventDefault();
      meldung.textContent = "";
      meldung.classList.remove("ist-ok");
      fetch("/api/fachbegriffe", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ fachbegriffe: feld.value.split("\n") }),
      })
        .then(function (response) {
          return response.json().then(function (body) {
            if (!response.ok) throw new Error(body.detail || "Speichern fehlgeschlagen.");
            return body;
          });
        })
        .then(function (body) {
          feld.value = body.fachbegriffe.join("\n");
          anzahl.textContent = body.fachbegriffe.length + (body.fachbegriffe.length === 1 ? " Fachbegriff" : " Fachbegriffe");
          meldung.textContent = "Gespeichert";
          meldung.classList.add("ist-ok");
        })
        .catch(function (error) {
          meldung.textContent = typeof error.message === "string" ? error.message : "Speichern fehlgeschlagen.";
        });
    });
  }
})();
