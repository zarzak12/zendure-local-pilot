"""Analyse d'un relevé réel enregistré par tools/mesure_reseau.ps1.

    python tools/analyser_releve.py 2026-10-09_22h34_script-1.4.1 [autre ...]

Pour chaque relevé : réactivité de la Zendure (lectures sans réponse, trous,
temps de réponse), tenue du réseau, changements de consigne, et chaque
variation de plus de 80 W avec le délai de retour du réseau.
"""

from __future__ import annotations

import csv
import os
import statistics as st
import sys

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOSSIER = os.path.join(RACINE, "tests", "releves")


def lire(nom: str):
    with open(os.path.join(DOSSIER, f"{nom}_pince.csv"), encoding="utf-8") as f:
        pince = [(float(r["t"]), float(r["reseau"])) for r in csv.DictReader(f)]
    batterie, blancs = [], 0
    with open(os.path.join(DOSSIER, f"{nom}_batterie.csv"), encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["consigne"] == "":
                blancs += 1
                continue
            ms = int(r["reponse_ms"]) if r["reponse_ms"] else None
            batterie.append((float(r["t"]), int(r["consigne"]), int(r["reelle"]), ms))
    # la pince ne publie qu'une mesure par seconde : on ne garde que les nouvelles
    publiees = [pince[0]]
    for x in pince[1:]:
        if x[1] != publiees[-1][1]:
            publiees.append(x)
    return publiees, batterie, blancs


def analyser(nom: str) -> None:
    pince, bat, blancs = lire(nom)
    duree = pince[-1][0] - pince[0][0]
    trous = [y[0] - x[0] for x, y in zip(bat, bat[1:]) if y[0] - x[0] > 3]
    ms = sorted(x[3] for x in bat if x[3] is not None)
    print(f"[{nom}] {duree:.0f} s")
    print(f"  Zendure : {len(bat)} lectures, {blancs} sans réponse, {len(trous)} trous de plus de 3 s"
          + (f" (jusqu'à {max(trous):.1f} s)" if trous else ""))
    if ms:
        print(f"  temps de réponse : médiane {st.median(ms)} ms, 90 % sous {ms[int(len(ms) * 0.9)]} ms, max {ms[-1]} ms")
    v = [x[1] for x in pince]
    a = sorted(abs(x) for x in v)
    print(f"  réseau : moyenne {st.mean(v):.0f} W, écart-type {st.pstdev(v):.0f} W, 90 % sous |{a[int(len(a) * 0.9)]:.0f}| W")
    chg = sum(1 for x, y in zip(bat, bat[1:]) if x[1] != y[1])
    print(f"  consigne : {chg} changements vus, de {min(x[1] for x in bat)} à {max(x[1] for x in bat)} W")

    evts, dernier = [], -99.0
    for (t0, v0), (t, v1) in zip(pince, pince[1:]):
        if abs(v1 - v0) > 80 and t - dernier > 6:
            evts.append((t, v0, v1))
            dernier = t
    for t, v0, v1 in evts:
        seuil = max(100, abs(v1 - v0) * 0.25)
        stable, prec, ret = 0.0, t, None
        for tt, vv in pince:
            if tt <= t:
                continue
            stable = stable + (tt - prec) if abs(vv) <= seuil else 0.0
            prec = tt
            if stable >= 2:
                ret = tt - 2 - t
                break
            if tt > t + 30:
                break
        avant = [x for x in bat if x[0] <= t]
        c0 = avant[-1][1] if avant else None
        nc = next((x for x in bat if t < x[0] <= t + 15 and c0 is not None and abs(x[1] - c0) >= 10), None)
        print(f"  t={t:6.1f} s  réseau {v0:6.0f} -> {v1:6.0f} W"
              + (f"   consigne {c0} -> {nc[1]} W vue après {nc[0] - t:4.1f} s" if nc else "   consigne inchangée")
              + (f"   retour sous {seuil:.0f} W après {ret:4.1f} s" if ret is not None else "   pas de retour durable en 30 s"))
    print()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for nom in sys.argv[1:]:
        analyser(nom)
