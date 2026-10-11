// Scénarios de panne : le script face à une Zendure muette, lente, qui change
// d'adresse, qui renvoie n'importe quoi, une pince muette, des rappels perdus…
//
//   node tests/simulation/pannes.js [filtre] [--script chemin.js]
//
// Code de sortie 1 si un contrôle échoue. Contrôles :
//   - le script ne s'arrête jamais et ne lève aucune exception ;
//   - la régulation revient dans ±100 W au plus 60 s après la fin de la panne
//     (sauf là où elle ne doit pas revenir : Arrêt, SOC minimal) ;
//   - en Arrêt et au SOC minimal, la batterie finit à 0 W ;
//   - une Zendure qui change d'adresse est retrouvée.

const path = require("path");
const { simuler } = require("./banc");

const args = process.argv.slice(2);
const iScript = args.indexOf("--script");
const script = iScript >= 0 ? path.resolve(args[iScript + 1])
  : path.join(__dirname, "..", "..", "scripts", "zendure_solarflow_4000_mix_pro.js");
const filtre = args.filter((a, i) => !a.startsWith("--") && (iScript < 0 || i !== iScript + 1))[0];

const entre = (a, b) => (t) => t >= a && t < b;
// Maison : 1500 W, puis 300 W à t=125 (pire cas : la batterie décharge fort au moment de la panne)
const maisonChute = (t) => (t < 125 ? 1500 : 300) + 40 * Math.sin(t * 1.3);
const maison = (t) => 1500 + 40 * Math.sin(t * 1.3);

// [nom, options, fin de la panne, attendu]
const S = [
  ["Référence sans panne", { maison: maisonChute }, 120],
  ["Zendure muette 20 s", { maison: maisonChute, zDown: entre(120, 140) }, 140],
  ["Zendure muette 45 s", { maison: maisonChute, zDown: entre(120, 165) }, 165],
  ["Zendure muette 90 s", { maison: maisonChute, zDown: entre(120, 210) }, 210],
  ["Zendure muette 5 min", { maison: maisonChute, zDown: entre(120, 420) }, 420],
  ["Zendure change d'adresse", { maison: maisonChute, evenement: (t, x) => { if (t >= 120 && t < 120.06) x.setIp("192.168.1.200"); } }, 420, "retrouvee"],
  ["Zendure lente (4 s/réponse) 2 min", { maison: maisonChute, zLent: (t) => t >= 120 && t < 240 ? 4 : 0 }, 240],
  ["Zendure lente (2 s/réponse) 2 min", { maison: maisonChute, zLent: (t) => t >= 120 && t < 240 ? 2 : 0 }, 240],
  ["Zendure ignore les écritures 2 min", { maison: maisonChute, zIgnoreWrites: entre(120, 240) }, 240],
  ["Réponse illisible 1 min", { maison: maisonChute, corps: (t, p) => t >= 120 && t < 180 ? "<html>busy</html>" : JSON.stringify({ sn: "SN1", properties: p }) }, 180],
  ["Rapport sans gridInputPower", { maison: maisonChute, rapport: (p) => { delete p.gridInputPower; } }, 120],
  ["Rapport sans outputLimit/inputLimit", { maison: maisonChute, rapport: (p) => { delete p.outputLimit; delete p.inputLimit; } }, 120],
  ["Rapport sans acMode", { maison: maisonChute, rapport: (p) => { delete p.acMode; } }, 120],
  ["Pince muette 3 min", { maison: maisonChute, pinceKO: entre(120, 300) }, 300],
  ["Rappels perdus 30 % pendant 3 min", { maison: maisonChute, perteRappel: 0.3, perteActive: entre(120, 300) }, 300],
  ["Rappels perdus 100 % pendant 1 min", { maison: maisonChute, perteRappel: 1, perteActive: entre(120, 180) }, 180],
  ["Rafale de réglages depuis HA (20 kvs_rev en 2 s)", { maison: maisonChute, evenement: (t, x) => { if (t >= 120 && t < 122 && Math.round(t * 20) % 2 === 0) x.emit({ component: "sys", delta: { kvs_rev: Math.round(t * 10) } }); } }, 122],
  ["Passage en Arrêt pendant une décharge", { maison, evenement: (t, x) => { if (t >= 120) x.vcs["enum:200"] = "arret"; } }, 120, "zero"],
  ["SOC minimal atteint pendant une décharge", { maison, socLimit: (t) => t >= 120 ? 2 : 0 }, 120, "zero"],
  ["Script relancé sur un Shelly allumé depuis 3 h", { maison: maisonChute, uptime0: 10800 }, 120],
];

// Délai de retour durable (10 s) dans ±100 W après t0, ou null
function retour(res, t0) {
  let ok = 0;
  for (const x of res.serie) { if (x.t < t0) continue; ok = Math.abs(x.g) <= 100 ? ok + 0.05 : 0; if (ok >= 10) return x.t - 10 - t0; }
  return null;
}

let echecs = 0;
for (const [nom, opt, finPanne, attendu] of S) {
  if (filtre && !nom.includes(filtre)) continue;
  // Le pire moment : une décharge déjà installée quand la maison chute à 125 s
  let debutControle = Math.max(finPanne, 126);
  const r = simuler({ script, duree: Math.max(600, finPanne + 300), saturation: true, ...opt });
  // Changement d'adresse : la recherche sur le réseau prend plusieurs minutes,
  // le retour se juge à partir du moment où la Zendure est retrouvée.
  const trouvee = r.logs.find(l => /retrouvée sur 192\.168\.1\.200/.test(l));
  if (attendu === "retrouvee" && trouvee) debutControle = parseFloat(trouvee);
  const ret = retour(r, debutControle);
  const pb = [];
  if (r.crashed) pb.push(`script arrêté à t=${r.crashed.t.toFixed(1)} (${r.crashed.err})`);
  if (r.throws) pb.push(`${r.throws} exceptions « too many calls »`);
  if (attendu === "zero") {
    if (Math.abs(r.bat.A) > 1 || r.bat.S !== 0) pb.push(`batterie à ${Math.round(r.bat.A)} W au lieu de 0`);
  } else if (ret === null || ret > 60) {
    pb.push(ret === null ? "jamais revenue dans ±100 W" : `revenue dans ±100 W après ${ret.toFixed(0)} s seulement`);
  }
  if (attendu === "retrouvee" && !trouvee) pb.push("Zendure jamais retrouvée");
  const resume = attendu === "zero" ? `batterie finale ${Math.round(r.bat.A)} W`
    : `retour dans ±100 W ${ret === null ? "jamais" : ret.toFixed(0) + " s"} après `
      + (attendu === "retrouvee" ? `l'avoir retrouvée (à ${debutControle.toFixed(0)} s)` : "la fin de la panne");
  console.log(`${pb.length ? "ÉCHEC" : "ok   "}  ${nom.padEnd(50)} ${resume}, ${r.writes} écritures, ${r.flips} bascules`);
  for (const p of pb) console.log("         " + p);
  echecs += pb.length ? 1 : 0;
}
console.log(echecs ? `\n${echecs} scénario(s) en échec` : "\nRESULTAT : tous les scénarios passent");
process.exit(echecs ? 1 : 0);
