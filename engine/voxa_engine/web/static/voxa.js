// VOXA engine Web-UI: progressive enhancement of the server-rendered pages.
(function () {
  "use strict";

  const TERMINAL = ["fertig", "fehler", "abgebrochen"];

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

  // Live filter of the list by title (the form also works without JS).
  const listensuche = document.getElementById("listensuche");
  if (listensuche) {
    const leer = document.querySelector("[data-liste-leer]");
    listensuche.addEventListener("input", function () {
      const needle = listensuche.value.trim().toLowerCase();
      let sichtbar = 0;
      document.querySelectorAll(".liste > li").forEach(function (li) {
        const passt = !needle || li.dataset.titel.indexOf(needle) !== -1;
        li.hidden = !passt;
        if (passt) sichtbar += 1;
      });
      if (leer) leer.hidden = sichtbar > 0 || !document.querySelector(".liste");
    });
  }

  // Search in the Transkript: filter rows, highlight matches.
  const suche = document.getElementById("suche");
  const suchfeld = document.getElementById("suchfeld");
  const umschalten = document.querySelector("[data-suche-umschalten]");
  if (suche && suchfeld) {
    const texte = Array.from(document.querySelectorAll(".zelle__text"));
    texte.forEach(function (el) { el.dataset.original = el.textContent; });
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
    }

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
  const kopieren = document.querySelector("[data-kopieren]");
  const kopiertext = document.getElementById("kopiertext");
  if (kopieren && kopiertext) {
    const label = kopieren.querySelector(".knopf__text");
    let zuruecksetzen = null;
    function rueckmeldung(text, kopiert) {
      label.textContent = text;
      kopieren.classList.toggle("ist-kopiert", kopiert);
      clearTimeout(zuruecksetzen);
      zuruecksetzen = setTimeout(function () {
        label.textContent = "Transkript kopieren";
        kopieren.classList.remove("ist-kopiert");
      }, 2000);
    }
    function auswahlKopieren() {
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
        navigator.clipboard.writeText(kopiertext.value).then(
          function () { rueckmeldung("Kopiert", true); },
          auswahlKopieren
        );
      } else {
        auswahlKopieren();
      }
    });
  }

  // Live status while recording or transcribing (SSE route of the API).
  const live = {};
  document.querySelectorAll("[data-live]").forEach(function (el) {
    (live[el.dataset.live] = live[el.dataset.live] || []).push(el);
  });
  let neuLaden = false;
  Object.keys(live).forEach(function (id) {
    if (!window.EventSource) return;
    const source = new EventSource("/api/besprechungen/" + encodeURIComponent(id) + "/status");
    source.addEventListener("status", function (event) {
      const snapshot = JSON.parse(event.data);
      const elemente = live[id];
      if (elemente.some(function (el) { return el.dataset.status !== snapshot.status; })) {
        source.close();
        if (!neuLaden) { neuLaden = true; window.location.reload(); }
        return;
      }
      const prozent = snapshot.abschnitte_eingegangen
        ? Math.round(100 * snapshot.abschnitte_transkribiert / snapshot.abschnitte_eingegangen)
        : 0;
      elemente.forEach(function (el) {
        const balken = el.querySelector(".fortschritt");
        if (balken) {
          balken.setAttribute("aria-valuenow", String(prozent));
          balken.firstElementChild.style.width = prozent + "%";
        }
        const wert = el.querySelector(".prozent");
        if (wert) wert.textContent = prozent + " %";
      });
      if (TERMINAL.indexOf(snapshot.status) !== -1) source.close();
    });
  });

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
