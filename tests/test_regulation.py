"""Le script de régulation du Shelly, exécuté dans le banc de simulation.

Lance les bancs Node.js de tests/simulation/ : les scénarios de panne, et les
relevés réels de tests/releves/ (personnels, jamais publiés) rejoués face au
script actuel, avec la fidélité du banc à ces relevés. Sans relevés, le rejeu
n'a rien à faire ; sans Node.js, tout est ignoré.

    python tests/test_regulation.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BANC = os.path.join(RACINE, "tests", "simulation")
NODE = shutil.which("node")


def _banc(*args: str) -> None:
    if NODE is None:
        print("           (Node.js absent : ignoré)")
        return
    r = subprocess.run([NODE, *args], cwd=RACINE, capture_output=True, text=True,
                       encoding="utf-8", timeout=1800)
    assert r.returncode == 0, "\n".join(
        l for l in r.stdout.splitlines() if "ÉCHEC" in l or l.startswith(" " * 9)) or r.stderr


def test_releves_reels_rejoues():
    """Le script actuel, face à la consommation réelle des relevés, ne doit
    pas être plus agité que la référence, ni saturer la Zendure."""
    _banc(os.path.join(BANC, "rejouer.js"))


def test_banc_fidele_aux_releves():
    """Rejoué avec la version qui tournait, chaque relevé retrouve la
    fluctuation mesurée : le banc reste calé sur la réalité."""
    _banc(os.path.join(BANC, "rejouer.js"), "--fidelite")


def test_scenarios_de_panne():
    _banc(os.path.join(BANC, "pannes.js"))


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    echecs = 0
    for t in tests:
        try:
            t()
            print(f"  OK     {t.__name__}")
        except AssertionError as err:
            echecs += 1
            print(f"  ECHEC  {t.__name__}\n           {err}")
        except Exception as err:  # noqa: BLE001
            echecs += 1
            print(f"  ERREUR {t.__name__}\n           {type(err).__name__}: {err}")
    print(f"RESULTAT : {len(tests) - echecs}/{len(tests)} tests au vert")
    sys.exit(1 if echecs else 0)
