#!/usr/bin/env python3
# =============================================================================
# lib/stallprobe.py : sonde de blocage de la machine (« gel » de l'horloge).
# S'EXÉCUTE SUR : la machine de charge ET la cible, pendant un essai (lancée par l'orchestrateur).
# Principe : le programme dort 5 ms en boucle et mesure le retard réel de chaque réveil. Un retard de
# plusieurs centaines de ms signifie que la machine (ou la VM VirtualBox qui l'héberge) a été figée :
# gestion d'énergie, throttling, ordonnancement de l'hôte... Ce n'est PAS un effet de KVM ou de Docker.
# Usage : stallprobe.py --stopfile FICHIER   (s'arrête quand le fichier apparaît) [--max-s 3600] [--interval-ms 5]
# Sortie (une ligne) : <retard_max_ms> <nb>50ms> <nb>200ms> <nb>1000ms>
# =============================================================================
import argparse
import os
import signal
import sys
import time

ap = argparse.ArgumentParser()
ap.add_argument("--stopfile", required=True)
ap.add_argument("--max-s", type=float, default=3600)
ap.add_argument("--interval-ms", type=float, default=5)
a = ap.parse_args()

stop = False


def _stop(*_):
    global stop
    stop = True


signal.signal(signal.SIGTERM, _stop)
signal.signal(signal.SIGINT, _stop)

iv = a.interval_ms / 1000.0
mx = 0.0
n50 = n200 = n1000 = 0
t_end = time.perf_counter() + a.max_s
last = time.perf_counter()
while not stop and time.perf_counter() < t_end:
    time.sleep(iv)
    now = time.perf_counter()
    gap = (now - last - iv) * 1000.0
    last = now
    if gap > mx:
        mx = gap
    if gap > 50:
        n50 += 1
    if gap > 200:
        n200 += 1
    if gap > 1000:
        n1000 += 1
    if os.path.exists(a.stopfile):
        break
print(f"{mx:.1f} {n50} {n200} {n1000}")
sys.stdout.flush()
