// Rejoue la consommation réelle des relevés (tests/releves/) face au script.
//
//   node tests/simulation/rejouer.js               script actuel, comparé aux références
//   node tests/simulation/rejouer.js --fidelite    version qui tournait lors du relevé,
//                                                  comparée à ce qui a été mesuré
//   node tests/simulation/rejouer.js --references  réécrit les références (après une
//                                                  amélioration voulue du script)
//   node tests/simulation/rejouer.js --script chemin.js
//
// Code de sortie 1 si un contrôle échoue.
//
// Contrôles du script actuel, sur chaque relevé :
//   - il ne s'arrête pas et ne lève aucune exception ;
//   - jamais plus de 3 requêtes vers la Zendure en 2 s (elle sature au-delà) ;
//   - pas plus agité que la référence : écart-type du réseau, écritures par
//     minute et inversions rapprochées de la consigne, avec une tolérance.
// La fidélité vérifie que le banc reproduit la réalité : rejoué avec la version
// qui tournait, chaque relevé doit retrouver la fluctuation réellement mesurée
// (le calme de la 1.4.1 comme l'oscillation de la 1.4.0).

const fs = require("fs");
const path = require("path");
const { simuler, pireRafale } = require("./banc");
const { catalogue, charger, enFonction, parSeconde, ecartType, excesFluctuation, DOSSIER } = require("./releves");

const RACINE = path.join(__dirname, "..", "..");
const SCRIPT_ACTUEL = path.join(RACINE, "scripts", "zendure_solarflow_4000_mix_pro.js");
const FICHIER_REFERENCES = path.join(DOSSIER, "references.json");
const MISE_EN_ROUTE = 40;   // s simulées avant le début du relevé

function rejouer(releve, script) {
  const rel = charger(releve.nom);
  const maisonReleve = enFonction(rel.maison);
  const maison = (t) => maisonReleve(t - MISE_EN_ROUTE);
  const opt = {
    script, duree: MISE_EN_ROUTE + rel.duree, maison, saturation: true,
    kvs: releve.reglages.kvs, vcs: releve.reglages.composants,
    bat0: { S: rel.bat[0][1], A: rel.bat[0][2] },
  };
  if (releve.batterie && releve.batterie.socLimit) { const l = releve.batterie.socLimit; opt.socLimit = () => l; }
  const r = simuler(opt);
  // Réseau tel que la pince le publie : une valeur par seconde
  const reseau = [];
  for (let i = 0, s = MISE_EN_ROUTE + 1; i < r.serie.length && reseau.length < Math.floor(rel.duree); i++) {
    if (r.serie[i].t >= s) { reseau.push(r.serie[i].g); s++; }
  }
  const maisonParSeconde = parSeconde(maisonReleve, reseau.length);
  const consignes = [];
  const apres = r.serie.filter(x => x.t > MISE_EN_ROUTE);
  for (let i = 1; i < apres.length; i++) if (apres[i].S !== apres[i - 1].S) consignes.push([apres[i].t, apres[i].S - apres[i - 1].S]);
  let inversions = 0;
  for (let i = 1; i < consignes.length; i++) {
    const [t1, d1] = consignes[i - 1], [t2, d2] = consignes[i];
    if (t2 - t1 < 10 && Math.sign(d1) !== Math.sign(d2) && Math.abs(d1) > 30 && Math.abs(d2) > 30) inversions++;
  }
  const decharges = apres.filter(x => x.S > 0).length;
  return {
    rel,
    ecartType: ecartType(reseau),
    exces: excesFluctuation(reseau, maisonParSeconde),
    ecrituresMin: r.writes / (rel.duree / 60),
    inversions,
    rafale: pireRafale(r.httpTimes, MISE_EN_ROUTE),
    vivant: !r.crashed,
    exceptions: r.throws,
    dechargeEnButee: releve.batterie && releve.batterie.socLimit === 2 ? decharges : 0,
    logs: r.logs,
  };
}

const arrondi = (x) => Math.round(x * 10) / 10;
const args = process.argv.slice(2);
const mode = args.includes("--fidelite") ? "fidelite" : args.includes("--references") ? "references" : "controle";
const iScript = args.indexOf("--script");
const script = iScript >= 0 ? path.resolve(args[iScript + 1]) : SCRIPT_ACTUEL;
// Les relevés sont personnels et jamais publiés (.gitignore) : sans eux, il
// n'y a rien à rejouer, ce n'est pas un échec.
if (!fs.existsSync(path.join(DOSSIER, "releves.json"))) {
  console.log("aucun relevé dans tests/releves/ (banc d'essai personnel) : rien à rejouer");
  process.exit(0);
}
const releves = catalogue().releves;
let echecs = 0;
const echec = (msg) => { echecs++; console.log("    ÉCHEC : " + msg); };

if (mode === "fidelite") {
  for (const releve of releves) {
    const version = path.join(__dirname, "versions", `zendure_${releve.script}.js`);
    const m = rejouer(releve, version);
    const n = Math.floor(m.rel.duree);
    const reseauReel = parSeconde(enFonction(m.rel.pince), n);
    const reelET = ecartType(reseauReel);
    const reelExces = excesFluctuation(reseauReel, parSeconde(enFonction(m.rel.maison), n));
    console.log(`${releve.nom}`);
    console.log(`    réel   : écart-type du réseau ${reelET.toFixed(0)} W, excès de fluctuation ${reelExces.toFixed(0)} W`);
    console.log(`    simulé : écart-type du réseau ${m.ecartType.toFixed(0)} W, excès de fluctuation ${m.exces.toFixed(0)} W`);
    // Écart toléré : un facteur 1,8 environ, sur des grandeurs augmentées de 15 W
    // pour ne pas juger les relevés calmes sur quelques watts.
    const ecart = (a, b) => Math.abs(Math.log((a + 15) / (b + 15)));
    if (ecart(m.ecartType, reelET) > 0.6) echec("écart-type du réseau trop éloigné du réel");
    if (ecart(m.exces, reelExces) > 0.6) echec("excès de fluctuation trop éloigné du réel");
  }
} else {
  const refs = fs.existsSync(FICHIER_REFERENCES) ? JSON.parse(fs.readFileSync(FICHIER_REFERENCES, "utf8")) : {};
  const nouvelles = {};
  for (const releve of releves) {
    const m = rejouer(releve, script);
    const ind = { ecartType: arrondi(m.ecartType), ecrituresMin: arrondi(m.ecrituresMin), inversions: m.inversions };
    nouvelles[releve.nom] = ind;
    const ref = refs[releve.nom];
    console.log(`${releve.nom}`);
    console.log(`    écart-type du réseau ${ind.ecartType} W, ${ind.ecrituresMin} écritures/min, ${ind.inversions} inversions rapprochées, `
      + `${m.rafale} requêtes max en 2 s` + (ref ? `   (référence : ${ref.ecartType} W, ${ref.ecrituresMin}/min, ${ref.inversions})` : ""));
    if (!m.vivant) echec("le script s'est arrêté : " + m.logs.filter(l => /ARRETE/.test(l)).join(" "));
    if (m.exceptions) echec(`${m.exceptions} exceptions « too many calls »`);
    if (m.rafale > 3) echec(`${m.rafale} requêtes vers la Zendure en 2 s (elle sature au-delà de 3)`);
    if (m.dechargeEnButee) echec("décharge demandée alors que la batterie est au SOC minimal");
    if (mode === "controle" && ref) {
      if (ind.ecartType > ref.ecartType * 1.1 + 5) echec("réseau plus agité que la référence");
      if (ind.ecrituresMin > ref.ecrituresMin * 1.5 + 0.5) echec("nettement plus d'écritures que la référence");
      if (ind.inversions > ref.inversions + 3) echec("plus d'inversions rapprochées de la consigne que la référence");
    }
    if (mode === "controle" && !ref) echec("aucune référence : lance --references une fois le script validé");
  }
  if (mode === "references") {
    fs.writeFileSync(FICHIER_REFERENCES, JSON.stringify(nouvelles, null, 2) + "\n");
    console.log(`\nréférences écrites dans ${path.relative(RACINE, FICHIER_REFERENCES)}`);
  }
}

console.log(echecs ? `\n${echecs} contrôle(s) en échec` : "\nRESULTAT : tous les contrôles passent");
process.exit(echecs ? 1 : 0);
