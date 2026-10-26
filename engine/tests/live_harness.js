// Runs static/voxa.js against a small fake DOM and reports what it did as JSON.
// Used by test_engine_web.py (live Transkript): node live_harness.js <voxa.js> <scenario.json>
// scenario.json: {"start": html, "fragmente": [html, ...], "scroll": 400, "gemerkt": null | "123", "phasen": [...],
//                 "suche": "?doppelte=zeigen&unsichere=zeigen" (optional)}
// The rows of the live area are laid out 50 px apart from 300 px on, so the script can follow them.
"use strict";
const fs = require("fs");
const vm = require("vm");

const [, , scriptPfad, szenarioPfad] = process.argv;
const quelltext = fs.readFileSync(scriptPfad, "utf8");
const szenario = JSON.parse(fs.readFileSync(szenarioPfad, "utf8"));

const protokoll = {
  fetches: [], maxGleichzeitig: 0, neuGeladen: 0, replaceState: 0, scrollTo: [],
  gespeichert: {}, bereichGesetzt: 0, labelNachher: null, knopfDeaktiviert: null,
  zahlen: {}, quellenGeschlossen: 0, statusSchluessel: [],
};

function entschluesseln(text) {
  return text.replace(/&quot;/g, '"').replace(/&#x27;/g, "'").replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">").replace(/&amp;/g, "&");
}

const ZEILE = /<div class="zeile(?: zeile--doppelt)?(?: zeile--unsicher)?"( hidden)?><span class="zeit mono">(.*?)<\/span>(.*?)(?=<div class="zeile|<\/section>)/gs;

function zeilenAus(html) {
  return Array.from(html.matchAll(ZEILE)).map(function (treffer, index) {
    return {
      hidden: Boolean(treffer[1]),
      textContent: entschluesseln((treffer[2] + treffer[3]).replace(/<[^>]*>/g, "")),
      getBoundingClientRect: function () {
        const oben = 300 + 50 * index - fenster.scrollY;
        return { top: oben, bottom: oben + 50 };
      },
    };
  });
}

function bereichAus(html) {
  const dataset = {};
  const kopf = html.slice(0, html.indexOf(">") + 1);
  const attribute = new Set();
  for (const treffer of kopf.matchAll(/ data-([a-z-]+)(?:="([^"]*)")?/g)) {
    const name = treffer[1].replace(/-([a-z])/g, function (_, c) { return c.toUpperCase(); });
    dataset[name] = entschluesseln(treffer[2] || "");
    attribute.add("data-" + treffer[1]);
  }
  return { dataset: dataset, zeilen: zeilenAus(html), hasAttribute: function (n) { return attribute.has(n); } };
}

const fenster = {};
const stand = { bereich: bereichAus(szenario.start), hoehe: szenario.scroll };
const speicher = new Map();
if (szenario.gemerkt !== null) speicher.set("voxa-scroll:/besprechungen/abc", szenario.gemerkt);

function knopfElement() {
  const label = { textContent: "Bisherigen Stand kopieren" };
  return {
    disabled: true, label: label, classList: { contains: function () { return false; }, toggle() {}, remove() {} },
    querySelector: function () { return label; }, addEventListener() {}, focus() {},
  };
}
const kopieren = knopfElement();
const liveStatus = { dataset: { live: stand.bereich.dataset.liveBereich, status: "laeuft" }, querySelector: function () { return null; } };
const zahlen = ["abschnitte_eingegangen", "abschnitte_transkribiert"].map(function (name) {
  return { dataset: { liveZahl: name }, set textContent(v) { protokoll.zahlen[name] = v; } };
});
const suchfeld = { value: "", addEventListener() {} };
const treffer = { textContent: "" };
const suche = {
  hidden: true, querySelector: function () { return treffer; }, addEventListener() {},
};

const tabelle = {
  "[data-live-bereich]": function () { return stand.bereich; },
  "[data-kopieren]": function () { return kopieren; },
};
const listen = {
  "[data-live]": [liveStatus],
  "[data-live-zahl]": zahlen,
};
const ids = { suche: suche, suchfeld: suchfeld, kopiertext: { value: "", hidden: true } };

const dokument = {
  querySelector: function (sel) { return tabelle[sel] ? tabelle[sel]() : null; },
  querySelectorAll: function (sel) {
    return sel === "[data-live-bereich] .zeile" ? stand.bereich.zeilen : listen[sel] || [];
  },
  getElementById: function (id) { return ids[id] || null; },
  addEventListener() {},
  body: { classList: { toggle() {}, contains: function () { return false; } } },
};

// `outerHTML` of the live area swaps it like the browser does, and the browser clamps the scroll
// position while the area is gone: the script has to put it back.
function bereichSetzen(html) {
  protokoll.bereichGesetzt += 1;
  stand.bereich = bereichAus(html);
  Object.defineProperty(stand.bereich, "outerHTML", { set: bereichSetzen, configurable: true });
  fenster.scrollY = 0;
}
Object.defineProperty(stand.bereich, "outerHTML", { set: bereichSetzen, configurable: true });

let laufend = 0;
const quellen = [];
function EventSource(url) {
  this.url = url;
  this.handler = {};
  quellen.push(this);
}
EventSource.prototype.addEventListener = function (name, fn) { this.handler[name] = fn; };
EventSource.prototype.close = function () { protokoll.quellenGeschlossen += 1; };

const offene = [];
function holen(url) {
  const nummer = protokoll.fetches.length;
  protokoll.fetches.push(url);
  laufend += 1;
  protokoll.maxGleichzeitig = Math.max(protokoll.maxGleichzeitig, laufend);
  return new Promise(function (resolve) {
    offene.push(function () {
      laufend -= 1;
      const html = szenario.fragmente[Math.min(nummer, szenario.fragmente.length - 1)];
      resolve({ ok: true, text: function () { return Promise.resolve(html); } });
    });
  });
}

Object.assign(fenster, {
  document: dokument, EventSource: EventSource, fetch: holen, URL: URL, URLSearchParams: URLSearchParams,
  Intl: Intl, setTimeout: setTimeout, clearTimeout: clearTimeout, Promise: Promise, Set: Set,
  scrollY: szenario.scroll, isSecureContext: false, navigator: {},
  scrollTo: function (x, y) { protokoll.scrollTo.push(y); fenster.scrollY = y; },
  confirm: function () { return false; },
  location: {
    pathname: "/besprechungen/abc", search: szenario.suche || "", href: "http://127.0.0.1/besprechungen/abc",
    reload: function () { protokoll.neuGeladen += 1; },
  },
  history: { replaceState: function () { protokoll.replaceState += 1; } },
  sessionStorage: {
    getItem: function (k) { return speicher.has(k) ? speicher.get(k) : null; },
    setItem: function (k, v) { speicher.set(k, v); protokoll.gespeichert[k] = v; },
    removeItem: function (k) { speicher.delete(k); },
  },
});
fenster.window = fenster;
vm.createContext(fenster);

function warten() { return new Promise(function (resolve) { setImmediate(resolve); }); }
async function abarbeiten() {
  for (let i = 0; i < 6; i += 1) await warten();
}
async function antwortenLassen() {
  // Answer the oldest open request, as the engine would.
  const weiter = offene.shift();
  if (weiter) weiter();
  await abarbeiten();
}

async function lauf() {
  vm.runInContext(quelltext, fenster);
  protokoll.beimStartScrollTo = protokoll.scrollTo.slice();
  protokoll.gemerktNachStart = speicher.has("voxa-scroll:/besprechungen/abc");
  const quelle = quellen[0];
  protokoll.quelleUrl = quelle ? quelle.url : null;
  if (!quelle) return;
  function ereignis(status, eingegangen, transkribiert) {
    quelle.handler.status({ data: JSON.stringify({
      status: status, abschnitte_eingegangen: eingegangen, abschnitte_transkribiert: transkribiert,
    }) });
  }
  const phasen = szenario.phasen || [];
  if (phasen.includes("ergaenzen")) {
    // Another Abschnitt is transcribed: one fetch, then the area is swapped, nothing reloads.
    ereignis("laeuft", 2, 1);
    await abarbeiten();
    protokoll.fetchesNachErstem = protokoll.fetches.slice();
    await antwortenLassen();
    protokoll.nachErstem = {
      bereich: stand.bereich.dataset.transkribiert, label: kopieren.label.textContent,
      deaktiviert: kopieren.disabled, scrollTo: protokoll.scrollTo.slice(),
      neuGeladen: protokoll.neuGeladen, zahlen: Object.assign({}, protokoll.zahlen),
      replaceState: protokoll.replaceState,
    };
    // The same count again: nothing to fetch.
    ereignis("laeuft", 2, 1);
    await abarbeiten();
    protokoll.fetchesNachGleichem = protokoll.fetches.length;
  }
  if (phasen.includes("schub")) {
    // Two events while a fetch is open: no parallel request, exactly one follow-up.
    ereignis("laeuft", 3, 2);
    ereignis("laeuft", 4, 3);
    ereignis("laeuft", 4, 3);
    await abarbeiten();
    protokoll.gleichzeitigImSchub = laufend;
    await antwortenLassen();
    await antwortenLassen();
    protokoll.fetchesNachSchub = protokoll.fetches.slice();
    protokoll.bereichNachSchub = stand.bereich.dataset.transkribiert;
  }
  if (phasen.includes("zeilen")) {
    // The other Spur's Abschnitt is transcribed: rows arrive above the ones in view.
    ereignis("laeuft", 2, 2);
    await abarbeiten();
    await antwortenLassen();
    protokoll.nachZeilen = {
      fetches: protokoll.fetches.slice(), bereich: stand.bereich.dataset.transkribiert,
      scrollTo: protokoll.scrollTo.slice(), neuGeladen: protokoll.neuGeladen,
      zeilen: stand.bereich.zeilen.map(function (z) { return z.textContent; }),
    };
  }
  if (phasen.includes("fertig")) {
    ereignis("fertig", 4, 4);
    await abarbeiten();
  }
}

lauf().then(function () {
  process.stdout.write(JSON.stringify(protokoll));
}, function (fehler) {
  process.stderr.write(String(fehler && fehler.stack || fehler));
  process.exit(1);
});
