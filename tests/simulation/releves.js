// Relevés réels (tests/releves/) : lecture, et reconstitution de la
// consommation de la maison pour la rejouer dans le banc.
//
// La pince mesure le réseau, c'est-à-dire la maison moins ce que fournit la
// batterie. La maison se retrouve donc en rajoutant la puissance réelle de la
// batterie, lue dans son rapport. Ce rapport a deux défauts dont il faut tenir
// compte : il n'est relevé que toutes les 1,5 s (interpolation linéaire entre
// deux lectures), et il affiche la puissance avec 1,25 s de retard. La pince,
// elle, est relevée 4 fois par seconde mais ne publie qu'une mesure par
// seconde : seules les nouvelles valeurs sont gardées.
//
// Limite : quand la batterie bouge beaucoup et vite (oscillation), cette
// reconstitution garde des artefacts de quelques dizaines de watts.

const fs = require("fs");
const path = require("path");

const DOSSIER = path.join(__dirname, "..", "releves");
// Instant de la batterie qui correspond à une mesure de la pince relevée à t :
// t - 0,5 s (publication) + 1,25 s (retard du rapport).
const DECALAGE_RAPPORT = 0.75;

function lireCsv(fichier) {
  const lignes = fs.readFileSync(fichier, "utf8").trim().split("\n");
  const entetes = lignes[0].split(",");
  return lignes.slice(1).map((l) => {
    const v = l.split(","); const o = {};
    entetes.forEach((e, i) => { o[e] = v[i] === undefined || v[i] === "" ? null : +v[i]; });
    return o;
  });
}

function catalogue() {
  return JSON.parse(fs.readFileSync(path.join(DOSSIER, "releves.json"), "utf8"));
}

function charger(nom) {
  const brut = lireCsv(path.join(DOSSIER, `${nom}_pince.csv`));
  const pince = [];
  for (const r of brut) if (!pince.length || r.reseau !== pince[pince.length - 1][1]) pince.push([r.t, r.reseau]);
  const lignesBat = lireCsv(path.join(DOSSIER, `${nom}_batterie.csv`));
  const bat = lignesBat.filter(r => r.consigne !== null).map(r => [r.t, r.consigne, r.reelle, r.reponse_ms]);
  const sansReponse = lignesBat.length - bat.length;
  const reelle = (t) => {
    const i = bat.findIndex(x => x[0] >= t);
    if (i === 0) return bat[0][2];
    if (i < 0) return bat[bat.length - 1][2];
    const [t0, , a0] = bat[i - 1], [t1, , a1] = bat[i];
    return a0 + (a1 - a0) * (t - t0) / (t1 - t0);
  };
  const maison = pince.map(([t, v]) => [t, v + reelle(t + DECALAGE_RAPPORT)]);
  const changements = bat.filter((x, i) => i > 0 && x[1] !== bat[i - 1][1]).length;
  return { nom, pince, bat, maison, sansReponse, changements, duree: pince[pince.length - 1][0] };
}

// Série [t, valeur] vue comme une fonction du temps : la dernière valeur
// publiée à l'instant t (la première avant le début).
function enFonction(serie) {
  let k = 0;
  return (t) => {
    while (k < serie.length - 1 && serie[k + 1][0] <= t) k++;
    while (k > 0 && serie[k][0] > t) k--;
    return serie[k][1];
  };
}

// Une valeur par seconde, de 1 à duree : les indicateurs comparent ainsi des
// séries échantillonnées de la même façon (la pince publie irrégulièrement).
function parSeconde(f, duree) {
  const v = [];
  for (let s = 1; s <= duree; s++) v.push(f(s));
  return v;
}

const ecartType = (a) => {
  const m = a.reduce((p, v) => p + v, 0) / a.length;
  return Math.sqrt(a.reduce((p, v) => p + (v - m) ** 2, 0) / a.length);
};

// Plus forte fluctuation du réseau AU-DELÀ de celle de la maison, sur 30 s
// glissantes : nulle si la batterie n'ajoute rien, élevée si elle oscille.
// reseau et maison : une valeur par seconde (parSeconde).
function excesFluctuation(reseau, maison) {
  let exces = 0;
  for (let a = 0; a + 30 <= reseau.length; a += 5) {
    exces = Math.max(exces, ecartType(reseau.slice(a, a + 30)) - ecartType(maison.slice(a, a + 30)));
  }
  return exces;
}

module.exports = { DOSSIER, catalogue, charger, enFonction, parSeconde, ecartType, excesFluctuation };
