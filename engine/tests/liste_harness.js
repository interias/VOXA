// Runs static/voxa.js against a small fake DOM of the Seitenleiste and reports what it did as JSON.
// Used by test_engine_web.py (list refreshes itself): node liste_harness.js <voxa.js> <scenario.json>
// scenario.json: {"start": list html, "fragmente": [list html, ...], "suche": "" (search field at load),
//                 "api": {"<search>": [ids]}, "scroll": 300, "leiste": 120, "fokus": null | id,
//                 "haupt": null | {"id": ..., "status": ...}, "tippen": null | "text", "phasen": [...]}
// The list fragments are the ones the engine serves (`/besprechungen/liste`); the answers to the
// requests are given by the harness in the order of the phases.
"use strict";
const fs = require("fs");
const vm = require("vm");

const [, , scriptPfad, szenarioPfad] = process.argv;
const quelltext = fs.readFileSync(scriptPfad, "utf8");
const szenario = JSON.parse(fs.readFileSync(szenarioPfad, "utf8"));

const protokoll = {
  fetches: [], maxGleichzeitig: 0, neuGeladen: 0, listeGesetzt: 0, fokus: [], scrollTo: [],
  quellen: [], quellenGeschlossen: [],
};

const fenster = {};
const leiste = {
  scrollTop: szenario.leiste || 0,
  querySelector: function (sel) {
    if (sel === "[data-liste-signatur]") return stand.liste;
    if (sel === ".eintrag--ausgewaehlt") {
      return stand.gewaehlt ? { closest: function () { return { dataset: { id: stand.gewaehlt } }; } } : null;
    }
    return null;
  },
  contains: function (el) { return stand.liveElemente.indexOf(el) !== -1; },
};
const suchfeld = {
  value: szenario.suche || "",
  handler: {},
  addEventListener: function (name, fn) { this.handler[name] = fn; },
};
const leer = { hidden: true };
const stand = { liste: null, gewaehlt: null, liveElemente: [] };
const hauptElement = szenario.haupt
  ? { dataset: { live: szenario.haupt.id, status: szenario.haupt.status }, querySelector: function () { return null; } }
  : null;

function listeAus(html) {
  const wurzel = html.slice(0, html.indexOf(">") + 1);
  const gewaehlt = /<li data-id="([^"]*)"[^>]*><a class="eintrag eintrag--ausgewaehlt"/.exec(html);
  stand.gewaehlt = gewaehlt ? gewaehlt[1] : null;
  stand.liveElemente = [];
  const eintraege = wurzel.startsWith("<ul")
    ? Array.from(html.matchAll(/<li data-id="([^"]*)" data-titel="([^"]*)">(.*?)<\/li>/gs)).map(function (m) {
      const anker = { focus: function () { protokoll.fokus.push(m[1]); } };
      const live = /data-live="([^"]*)" data-status="([^"]*)"/.exec(m[3]);
      if (live) {
        stand.liveElemente.push({ dataset: { live: live[1], status: live[2] }, querySelector: function () { return null; } });
      }
      return { dataset: { id: m[1], titel: m[2] }, hidden: false, querySelector: function () { return anker; } };
    })
    : [];
  const liste = {
    dataset: { listeSignatur: /data-liste-signatur="([^"]*)"/.exec(wurzel)[1] },
    eintraege: eintraege, istListe: wurzel.startsWith("<ul"),
  };
  Object.defineProperty(liste, "outerHTML", { set: listeSetzen, configurable: true });
  return liste;
}

// Replacing the list swaps it like the browser does; the browser clamps the scroll positions
// while the content is gone, so the script has to put them back.
function listeSetzen(html) {
  protokoll.listeGesetzt += 1;
  stand.liste = listeAus(html);
  fenster.scrollY = 0;
  leiste.scrollTop = 0;
}
stand.liste = listeAus(szenario.start);

const ids = { listensuche: suchfeld, seitenleiste: leiste };
const dokument = {
  visibilityState: "visible",
  activeElement: szenario.fokus ? { closest: function () { return { dataset: { id: szenario.fokus } }; } } : suchfeld,
  querySelector: function (sel) {
    if (sel === ".liste") return stand.liste.istListe ? stand.liste : null;
    if (sel === "[data-liste-leer]") return leer;
    return null;
  },
  querySelectorAll: function (sel) {
    if (sel === ".liste > li") return stand.liste.eintraege;
    if (sel === "[data-live]") return stand.liveElemente.concat(hauptElement ? [hauptElement] : []);
    return [];
  },
  getElementById: function (id) { return ids[id] || null; },
  addEventListener: function (name, fn) { this.handler[name] = fn; },
  handler: {},
  body: { classList: { toggle() {}, contains: function () { return false; } } },
};

let laufend = 0;
const quellen = [];
function EventSource(url) {
  this.url = url;
  this.handler = {};
  protokoll.quellen.push(url);
  quellen.push(this);
}
EventSource.prototype.addEventListener = function (name, fn) { this.handler[name] = fn; };
EventSource.prototype.close = function () { protokoll.quellenGeschlossen.push(this.url); };

const offene = [];
function holen(url) {
  protokoll.fetches.push(url);
  laufend += 1;
  protokoll.maxGleichzeitig = Math.max(protokoll.maxGleichzeitig, laufend);
  return new Promise(function (resolve) {
    offene.push({ url: url, antworten: function () {
      laufend -= 1;
      if (url.startsWith("/api/besprechungen?q=")) {
        const suche = decodeURIComponent(url.split("q=")[1]);
        const treffer = (szenario.api || {})[suche] || [];
        resolve({ ok: true, json: function () { return Promise.resolve({ besprechungen: treffer.map(function (id) { return { id: id }; }) }); } });
      } else {
        const nummer = protokoll.fetches.filter(function (u) { return u.startsWith("/besprechungen/liste"); }).indexOf(url);
        const html = szenario.fragmente[Math.min(Math.max(nummer, 0), szenario.fragmente.length - 1)];
        resolve({ ok: true, text: function () { return Promise.resolve(html); } });
      }
    } });
  });
}

let takt = null;
Object.assign(fenster, {
  document: dokument, EventSource: EventSource, fetch: holen, URL: URL, URLSearchParams: URLSearchParams,
  Intl: Intl, setTimeout: setTimeout, clearTimeout: clearTimeout, Promise: Promise, Set: Set,
  setInterval: function (fn, ms) { protokoll.intervallMs = ms; takt = fn; return 1; },
  scrollY: szenario.scroll, isSecureContext: false, navigator: {},
  scrollTo: function (x, y) { protokoll.scrollTo.push(y); fenster.scrollY = y; },
  confirm: function () { return false; },
  location: { pathname: "/besprechungen", search: "", href: "http://127.0.0.1/besprechungen", reload: function () { protokoll.neuGeladen += 1; } },
  history: { replaceState() {} },
  sessionStorage: { getItem: function () { return null; }, setItem() {}, removeItem() {} },
});
fenster.window = fenster;
vm.createContext(fenster);

function warten() { return new Promise(function (resolve) { setImmediate(resolve); }); }
async function abarbeiten() { for (let i = 0; i < 6; i += 1) await warten(); }
async function antwortenLassen(praefix) {
  // Answer the oldest open request (of this kind), as the engine would.
  const index = offene.findIndex(function (o) { return o.url.startsWith(praefix || ""); });
  if (index === -1) return;
  offene.splice(index, 1)[0].antworten();
  await abarbeiten();
}
async function takten() {
  takt();
  await abarbeiten();
}
function zustand() {
  return {
    versteckt: stand.liste.eintraege.map(function (li) { return [li.dataset.id, li.hidden]; }),
    leerSichtbar: !leer.hidden, suchwert: suchfeld.value, scrollY: fenster.scrollY, leiste: leiste.scrollTop,
    gesetzt: protokoll.listeGesetzt, signatur: stand.liste.dataset.listeSignatur, neuGeladen: protokoll.neuGeladen,
    fetches: protokoll.fetches.slice(), fokus: protokoll.fokus.slice(),
  };
}

async function lauf() {
  vm.runInContext(quelltext, fenster);
  protokoll.beimStart = zustand();
  const phasen = szenario.phasen || [];
  if (phasen.includes("unveraendert")) {
    await takten();
    await antwortenLassen("/besprechungen/liste");
    protokoll.unveraendert = zustand();
  }
  if (phasen.includes("tippen")) {
    // Typed search: the title filters right away, the Transkript hits arrive through the API.
    suchfeld.value = szenario.tippen;
    suchfeld.handler.input();
    await new Promise(function (resolve) { setTimeout(resolve, 300); });
    await antwortenLassen("/api/besprechungen");
    protokoll.nachTippen = zustand();
  }
  if (phasen.includes("neu")) {
    await takten();
    protokoll.fetchesVorAntwort = protokoll.fetches.slice();
    await antwortenLassen("/besprechungen/liste");
    // Before the Transkript search is answered: the hits found so far are still shown.
    protokoll.nachNeuSofort = zustand();
    await antwortenLassen("/api/besprechungen");
    protokoll.nachNeu = zustand();
    protokoll.quellenNachNeu = protokoll.quellen.slice();
  }
  if (phasen.includes("verborgen")) {
    dokument.visibilityState = "hidden";
    const vorher = protokoll.fetches.length;
    await takten();
    protokoll.fetchesWaehrendVerborgen = protokoll.fetches.length - vorher;
    dokument.visibilityState = "visible";
    dokument.handler.visibilitychange();
    await abarbeiten();
    protokoll.fetchesBeimZurueckkommen = protokoll.fetches.length - vorher;
    await antwortenLassen("/besprechungen/liste");
  }
  if (phasen.includes("schub")) {
    // Ticks while a request is open: never two at once, one follow-up.
    const vorher = protokoll.fetches.length;
    await takten();
    await takten();
    await takten();
    protokoll.gleichzeitigImSchub = laufend;
    await antwortenLassen("/besprechungen/liste");
    await antwortenLassen("/besprechungen/liste");
    protokoll.fetchesImSchub = protokoll.fetches.length - vorher;
  }
  if (phasen.includes("status")) {
    // The SSE source of a Besprechung in the list reports another status: the list is fetched, the page stays.
    const quelle = quellen.find(function (q) { return q.url === "/api/besprechungen/" + szenario.statusId + "/status"; });
    protokoll.quelleGefunden = Boolean(quelle);
    quelle.handler.status({ data: JSON.stringify({ status: szenario.statusNeu, abschnitte_eingegangen: 1, abschnitte_transkribiert: 1 }) });
    await abarbeiten();
    protokoll.fetchesNachStatus = protokoll.fetches.slice();
    await antwortenLassen("/besprechungen/liste");
    protokoll.nachStatus = zustand();
    protokoll.quellenNachStatus = protokoll.quellen.slice();
  }
}

lauf().then(function () {
  protokoll.intervall = protokoll.intervallMs || null;
  process.stdout.write(JSON.stringify(protokoll));
}, function (fehler) {
  process.stderr.write(String(fehler && fehler.stack || fehler));
  process.exit(1);
});
