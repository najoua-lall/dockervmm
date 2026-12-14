#!/usr/bin/env bash
# =============================================================================
# target/net-bridge.sh : crée (et défait) un pont réseau « br0 » sur la carte FILAIRE de la cible, pour mesurer
# les VM en mode « pont » (VM_NET_SPEC="bridge=br0,model=virtio" ; VM_FORWARD_PORTS=0).
# S'EXÉCUTE SUR : la machine cible, DEPUIS SA CONSOLE LOCALE (pas en SSH : l'adresse du câble bascule sur br0
# et la connexion SSH tombe quelques secondes).
#
# Usage : ./target/net-bridge.sh up|down|status
# Réglage : BRIDGE_NIC (config.env) = la carte filaire (ex. enx6c1ff7194a89). Impossible avec une carte Wi-Fi.
#
# Ce que fait « up » (tout est TEMPORAIRE : un redémarrage de la cible rétablit le réseau d'origine) :
#   1. NetworkManager cesse de gérer la carte ; 2. br0 est créé ; 3. la carte devient un port de br0 ;
#   4. l'adresse IPv4 de la carte passe sur br0 ; 5. bridge-nf-call-iptables passe à 0 : sinon le pare-feu de
#      Docker (politique FORWARD = DROP) bloque le trafic des VM à travers le pont.
# NON VÉRIFIÉ sur matériel réel (aucun test possible hors de la cible) : gardez un accès console.
# =============================================================================
set -Eeuo pipefail
TAG=bridge
# shellcheck disable=SC1091
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/lib/common.sh"
BR="${BRIDGE_NAME:-br0}"
NIC="${BRIDGE_NIC:-}"
STATE="${WORKDIR}/bridge-state.env"
mkdir -p "${WORKDIR}"

need_nic() {
  [ -n "${NIC}" ] || die "BRIDGE_NIC vide : renseignez la carte filaire dans config.env (voir « ip -br link »)."
  ip link show "${NIC}" >/dev/null 2>&1 || die "Carte ${NIC} introuvable."
  [ ! -d "/sys/class/net/${NIC}/wireless" ] || die "${NIC} est une carte Wi-Fi : elle ne peut pas être mise dans un pont."
}

do_up() {
  need_nic
  ip link show "${BR}" >/dev/null 2>&1 && die "${BR} existe déjà (status, ou down d'abord)."
  local addr gw nm_old=""
  addr="$(ip -4 -o addr show dev "${NIC}" | awk '{print $4}' | head -n1)"
  gw="$(ip -4 route show default dev "${NIC}" 2>/dev/null | awk '{print $3}' | head -n1)"
  [ -n "${addr}" ] || die "${NIC} n'a pas d'adresse IPv4 : rien à déplacer sur le pont."
  nm_old="$(nmcli -g GENERAL.NM-MANAGED dev show "${NIC}" 2>/dev/null || true)"
  {
    echo "ADDR=${addr}"; echo "GW=${gw}"; echo "NM_OLD=${nm_old}"
    echo "NFCALL_OLD=$(cat /proc/sys/net/bridge/bridge-nf-call-iptables 2>/dev/null || true)"
  } > "${STATE}"
  log "Pont ${BR} sur ${NIC} (adresse ${addr}) : la connexion SSH éventuelle va tomber quelques secondes."
  # Une seule commande atomique : si la session se coupe, la bascule va quand même à son terme
  ${SUDO} bash -c "
    set -e
    command -v nmcli >/dev/null && nmcli dev set '${NIC}' managed no || true
    ip link add '${BR}' type bridge
    ip link set '${BR}' up
    ip addr flush dev '${NIC}'
    ip link set '${NIC}' master '${BR}'
    ip addr add '${addr}' dev '${BR}'
    [ -z '${gw}' ] || ip route replace default via '${gw}' dev '${BR}' || true
    modprobe br_netfilter 2>/dev/null || true
    [ ! -e /proc/sys/net/bridge/bridge-nf-call-iptables ] || echo 0 > /proc/sys/net/bridge/bridge-nf-call-iptables
  "
  log "Pont prêt. Dans config.env : VM_NET_SPEC=\"bridge=${BR},model=virtio\"  VM_FORWARD_PORTS=0  et une IP fixe par VM (VM_STATIC_IP_PREFIX...) si le câble n'a pas de DHCP."
}

do_down() {
  [ -f "${STATE}" ] || die "Aucun état sauvegardé (${STATE})."
  # shellcheck disable=SC1090
  source "${STATE}"
  need_nic
  ${SUDO} bash -c "
    ip addr flush dev '${BR}' 2>/dev/null || true
    ip link set '${NIC}' nomaster
    ip link del '${BR}'
    ip addr add '${ADDR}' dev '${NIC}'
    [ -z '${GW}' ] || ip route replace default via '${GW}' dev '${NIC}' || true
    [ -z '${NFCALL_OLD:-}' ] || echo '${NFCALL_OLD:-1}' > /proc/sys/net/bridge/bridge-nf-call-iptables
    command -v nmcli >/dev/null && nmcli dev set '${NIC}' managed yes || true
  "
  rm -f "${STATE}"
  log "Réseau d'origine rétabli (${NIC} : ${ADDR})."
}

do_status() {
  ip -br addr show 2>/dev/null | grep -E "^(${BR}|${NIC:-nonic}) " || echo "(pont absent)"
  bridge link 2>/dev/null | grep -E "master ${BR}" || true
}

case "${1:-status}" in
  up) do_up ;; down) do_down ;; status) do_status ;;
  *) sed -n '2,18p' "${BASH_SOURCE[0]}"; exit 2 ;;
esac
