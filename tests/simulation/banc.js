// Banc de simulation : le VRAI script du Shelly, exécuté tel quel, face à une
// batterie, une pince et un Shelly simulés. Pas de Shelly ni de Zendure
// nécessaires : Node.js suffit.
//
//   const { simuler } = require("./banc");
//   const r = simuler({ script, duree: 600, maison: (t) => 800 });
//
// La simulation avance par pas de 50 ms. Le script voit les mêmes API qu'en
// réel (Shelly.call, Timer, KVS, composants virtuels) ; ses requêtes HTTP vers
// la Zendure sont servies par le modèle ci-dessous.

const vm = require("vm");
const fs = require("fs");

// Comportement de la Zendure, calé sur des relevés réels (tests/releves/,
// 4000 MIX PRO en RJ45, Shelly Pro 3EM) : c'est le modèle qui reproduit à la
// fois le calme de la 1.4.1, l'oscillation de la 1.4.0 et la lenteur de la
// 1.3.1 sur les relevés où chacune tournait (rejouer.js --fidelite).
const MODELE_ZENDURE = {
  mort: 1.5,             // s entre l'écriture et le début de la réponse de la batterie
  retardConsigne: 2.5,   // s avant que le rapport affiche la nouvelle consigne
  retardReel: 1.25,      // s de retard de la puissance réelle dans le rapport
  rampe: 400,            // W/s de montée ou de descente de la batterie
  pinceInst: true,       // la pince publie une valeur instantanée (pas une moyenne)
};

const DT = 0.05;

function simuler(opt) {
  opt = { ...MODELE_ZENDURE, ...opt };
  const code = fs.readFileSync(opt.script || process.env.SCRIPT, "utf8");
  let t = 0;
  const vcs = { "enum:200": opt.mode || "autoconso", "number:200": 3000, "number:201": 3000, "number:202": 0,
    "number:203": 20, "number:205": 20, "number:204": 10, "boolean:200": false, ...(opt.vcs || {}) };
  const kvs = { zendure_ip: "192.168.1.50", zendure_sn: "SN1", zendure_em: 0, ...(opt.kvs || {}) };
  let zIp = "192.168.1.50";
  // S : consigne appliquée, A : puissance fournie, Srap : consigne affichée par le rapport
  const bat = { S: 0, A: 0, acMode: 2, smart: 1, pending: [], pendRap: [], ...(opt.bat0 || {}) };
  bat.Srap = bat.S;
  let pince = 0, acc = 0, nacc = 0, nextPub = 1;
  const histA = [];
  const aRapport = () => {
    const i = histA.length - 1 - Math.round(opt.retardReel / DT);
    return i >= 0 ? histA[i] : bat.A;
  };
  const queue = [], timers = [];
  let httpEnVol = 0, chevauchements = 0; const httpTimes = []; let stallUntil = -1;
  let inflight = 0, crashed = null, writes = 0, writeErr = 0, flips = 0, throws = 0;
  const logs = []; const handlers = [];
  const en = (f) => f && f(t);   // prédicats temporels des options de panne

  function call(m, p, cb) {
    if (crashed) return;
    if (inflight >= 5) { throws++; throw new Error("Too many calls in progress"); }
    inflight++;
    const estHttp = m.startsWith("HTTP.");
    let lat = 0.02, r = {}, e = 0, perdu = false, penalite = 0;
    if (estHttp && p && String(p.url).includes(zIp)) httpTimes.push(t);
    if (estHttp) { httpEnVol++; if (httpEnVol > 1) { chevauchements++; if (opt.serveurSerie) penalite = 7; } }
    if (m === "KVS.GetMany") { const items = {}; for (const k in kvs) items[k] = { value: kvs[k] }; r = { items }; }
    else if (m === "KVS.Set") { kvs[p.key] = p.value; }
    else if (m === "Shelly.GetComponents") r = { components: [], total: 0 };
    else if (m === "HTTP.GET" || m === "HTTP.POST") {
      const host = p.url.split("/")[2];
      const joignable = host === zIp && !en(opt.zDown);
      // Saturation mesurée en réel : plus de 3 requêtes en 2 s, et la Zendure
      // ne répond plus pendant 8 s.
      if (opt.saturation && host === zIp && httpTimes.filter((u) => u > t - 2).length > 3) stallUntil = Math.max(stallUntil, t + 8);
      const lent = Math.max(en(opt.zLent) || 0, (opt.saturation && host === zIp && t < stallUntil) ? stallUntil - t : 0);
      if (!joignable) { lat = Math.min(p.timeout || 15, 2.6); e = -104; r = undefined; }
      else if (lent > (p.timeout || 15)) { lat = p.timeout; e = -104; r = undefined; }
      else {
        lat = 0.09 + lent;
        if (m === "HTTP.GET") {
          const props = { outputLimit: Math.max(bat.Srap, 0), inputLimit: Math.max(-bat.Srap, 0),
            outputHomePower: Math.max(aRapport(), 0), gridInputPower: Math.max(-aRapport(), 0),
            acMode: bat.acMode, socLimit: opt.socLimit ? opt.socLimit(t) : 0,
            inverseMaxPower: 3000, chargeMaxLimit: 3000, smartMode: bat.smart };
          if (opt.rapport) opt.rapport(props, t);
          r = { code: 200, body: opt.corps ? opt.corps(t, props) : JSON.stringify({ sn: "SN1", properties: props }) };
        } else {
          const pr = JSON.parse(p.body).properties; writes++;
          if (!en(opt.zIgnoreWrites)) {
            bat.pending.push({ at: t + opt.mort, pr });
            bat.pendRap.push({ at: t + opt.retardConsigne, S: (pr.outputLimit || 0) - (pr.inputLimit || 0) });
          }
          r = { code: 200, body: "" };
        }
      }
      if (e !== 0 && m === "HTTP.POST") writeErr++;
    }
    if (opt.perteRappel && en(opt.perteActive) && Math.random() < opt.perteRappel) perdu = true;
    if (penalite) { lat += penalite; if (lat > (p && p.timeout || 15)) { lat = p.timeout; e = -104; r = undefined; } }
    queue.push({ at: t + lat, fn: () => { inflight--; if (estHttp) httpEnVol--; if (!perdu && cb) cb(r, e); } });
  }

  const ctx = { print: (...a) => logs.push(t.toFixed(1) + " " + a.join(" ")), JSON, Math, Number, isNaN, Array,
    Timer: { set: (ms, rep, fn) => { timers.push({ ms: ms / 1000, next: t + ms / 1000, rep, fn }); return timers.length; },
             clear: (h) => { if (timers[h - 1]) timers[h - 1].dead = true; } },
    Shelly: { call,
      getComponentStatus: (k) => {
        if (k === "sys") return { uptime: Math.floor(t) + (opt.uptime0 || 0) };
        if (k === "em1") return en(opt.pinceKO) ? null : { act_power: pince };
        if (k === "wifi") return { sta_ip: "192.168.1.10" };
        return k in vcs ? { value: vcs[k] } : null;
      },
      addStatusHandler: (fn) => handlers.push(fn) } };
  const crash = (err) => {
    if (!crashed) { crashed = { t, err: String(err && err.message || err) }; logs.push(t.toFixed(1) + " SCRIPT ARRETE : " + crashed.err); }
  };
  vm.createContext(ctx);
  try { vm.runInContext(code, ctx); } catch (err) { crash(err); }

  const serie = [];
  while (t < opt.duree) {
    t = +(t + DT).toFixed(3);
    if (opt.evenement) opt.evenement(t, { vcs, kvs, setIp: (ip) => zIp = ip, bat,
      emit: (ev) => { for (const h of handlers) { try { h(ev); } catch (err) { crash(err); } } } });
    for (const w of bat.pending) if (w.at <= t) {
      const pr = w.pr;
      if (pr.acMode && pr.acMode !== bat.acMode) { bat.acMode = pr.acMode; flips++; }
      if ("smartMode" in pr) bat.smart = pr.smartMode;
      bat.S = (pr.outputLimit || 0) - (pr.inputLimit || 0);
    }
    bat.pending = bat.pending.filter(w => w.at > t);
    for (const w of bat.pendRap) if (w.at <= t) bat.Srap = w.S;
    bat.pendRap = bat.pendRap.filter(w => w.at > t);
    // Batterie : suit sa consigne à vitesse limitée, éventuellement bridée
    const pas = opt.rampe * DT;
    const bride = opt.cap ? opt.cap(t) : 1e9;
    const cible = Math.max(-bride, Math.min(bride, bat.S));
    bat.A += Math.max(-pas, Math.min(pas, cible - bat.A));
    // Autres clients de la Zendure (enregistreur, Home Assistant), en requêtes/s
    if (opt.autresReq && Math.floor(t * opt.autresReq) !== Math.floor((t - DT) * opt.autresReq)) httpTimes.push(t);
    const g = opt.maison(t) - bat.A;
    acc += g; nacc++;
    if (t >= nextPub) { pince = Math.round(opt.pinceInst ? g : acc / nacc); acc = 0; nacc = 0; nextPub += 1; }
    serie.push({ t, g, A: bat.A, S: bat.S }); histA.push(bat.A);
    if (crashed) continue;   // script arrêté : plus de timers ni de rappels
    for (const q of queue.filter(q => q.at <= t)) { try { q.fn(); } catch (err) { crash(err); } }
    for (let i = queue.length - 1; i >= 0; i--) if (queue[i].at <= t) queue.splice(i, 1);
    for (const tm of timers) if (!tm.dead && t + 1e-9 >= tm.next) {
      tm.next += tm.ms; if (!tm.rep) tm.dead = true;
      try { tm.fn(); } catch (err) { crash(err); }
    }
  }
  return { serie, logs, crashed, writes, writeErr, flips, throws, kvs, bat, chevauchements, httpTimes };
}

// Plus grand nombre de requêtes vers la Zendure dans une fenêtre de 2 s
function pireRafale(httpTimes, depuis = 0) {
  const h = httpTimes.filter(x => x >= depuis); let pire = 0;
  for (let i = 0, j = 0; i < h.length; i++) { while (h[i] - h[j] > 2) j++; pire = Math.max(pire, i - j + 1); }
  return pire;
}

module.exports = { simuler, pireRafale, MODELE_ZENDURE, DT };
