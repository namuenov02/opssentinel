#!/bin/bash
# Campagne scriptée sur la pile WordPress/MySQL (terrain 3 du cahier : test de généricité).
# Vérité terrain = les phases horodatées : calme, pic de trafic, panne de la base, retour au calme.
# Usage : bash labs/wordpress/charge_reelle.sh [dossier_de_sortie]
set -euo pipefail
URL=${WP_URL:-http://127.0.0.1:8082/}
RUN=${1:-labs/wordpress/runs/$(date +%Y%m%d-%H%M%S)}
mkdir -p "$RUN"
PHASES=$RUN/phases.txt
: > "$PHASES"

phase() { echo "$(date +%s) $1" | tee -a "$PHASES"; }
calme() {
  fin=$((SECONDS+$1))
  while [ $SECONDS -lt $fin ]; do curl -s -o /dev/null $URL; sleep 1; done
}

phase "calme"
calme 300
phase "pic_trafic"
fin=$((SECONDS+180))
while [ $SECONDS -lt $fin ]; do
  for i in $(seq 1 20); do curl -s -o /dev/null $URL & done
  wait
done
phase "calme"
calme 240
phase "panne_base"
docker stop wp-db > /dev/null
calme 120
docker start wp-db > /dev/null
phase "retour_calme"
calme 240
phase "fin"
echo "Terminé. Phases : $PHASES — export : uv run python labs/wordpress/exporter_donnees.py $RUN"
