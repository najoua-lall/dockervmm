#!/usr/bin/env bash
# =============================================================================
# Scénario 0 : ÉTALONNAGE du banc d'essai (à lancer avant s3/s5, et à refaire si le matériel change).
# (Fichier « sourcé » par run-experiment.sh.) Aucune VM ni aucun conteneur : on mesure le banc LUI-MÊME.
#   - ping : latence minimale et gigue du lien (machine de charge -> cible) ;
#   - iperf3 vers l'HÔTE de la cible : plafond réel du lien (référence « sans virtualisation ») ;
#   - sondes de blocage au repos sur les DEUX machines pendant S0_DURATION secondes : si elles notent des
#     gels de plusieurs centaines de ms alors que rien ne tourne, le bruit vient du banc (VirtualBox,
#     gestion d'énergie, thermique...) et aucune mesure de latence en queue ne sera exploitable.
# Résultats : scénario s0, environnement « host ». Lecture : un banc sain a lg_stall_max_ms et tg_stall_max_ms
# de l'ordre de quelques ms, et rtt_max_ms proche de rtt_avg_ms.
# =============================================================================
scenario_s0() {
  local f="${RAW_DIR}/s0_host" out m a x d bps retr n save_p="${PROBES:-0}" save_s="${PROBE_SCENARIOS:-s3 s5}"
  CUR_SC=s0; CUR_ENV=host; CUR_PROFILE="-"; CUR_LEVEL=0; CUR_REP=1; CUR_WARM=0
  tdown vm || true; tdown docker || true
  log "S0 | étalonnage : ping (200 paquets)"
  if ping -c 200 -i 0.2 -q "${TARGET_HOST}" > "${f}.ping.txt" 2>&1; then :; fi
  out="$(awk -F'[ =/]+' '/^rtt/{print $6, $7, $8, $9}' "${f}.ping.txt")"
  if [ -n "${out}" ]; then
    read -r m a x d <<<"${out}"
    record rtt_min_ms "${m}" ms; record rtt_avg_ms "${a}" ms; record rtt_max_ms "${x}" ms; record rtt_mdev_ms "${d}" ms
  else warn "S0 : ping sans résultat (${f}.ping.txt)"; fi
  record ping_loss_pct "$(awk -F', ' '/packet loss/{gsub(/%.*/,"",$3); print $3+0}' "${f}.ping.txt")" pct

  if tssh "command -v iperf3 >/dev/null"; then
    log "S0 | étalonnage : iperf3 vers l'hôte (${IPERF_TIME} s, deux sens)"
    tssh "pkill -x iperf3 2>/dev/null; iperf3 -s -D -p 5299 -1 >/dev/null 2>&1; true"; sleep 1
    iperf3 -c "${TARGET_HOST}" -p 5299 -t "${IPERF_TIME}" -O 2 -J > "${f}.iperf_up.json" 2>/dev/null || true
    bps="$(jq -r '.end.sum_received.bits_per_second // empty' "${f}.iperf_up.json" 2>/dev/null || true)"
    [ -n "${bps}" ] && record host_tcp_up_gbps "$(awk -v b="${bps}" 'BEGIN{printf "%.4f", b/1e9}')" Gbit/s
    retr="$(jq -r '.end.sum_sent.retransmits // empty' "${f}.iperf_up.json" 2>/dev/null || true)"
    [ -n "${retr}" ] && record host_tcp_up_retransmits "${retr}" count
    tssh "iperf3 -s -D -p 5299 -1 >/dev/null 2>&1; true"; sleep 1
    iperf3 -c "${TARGET_HOST}" -p 5299 -t "${IPERF_TIME}" -O 2 -R -J > "${f}.iperf_down.json" 2>/dev/null || true
    bps="$(jq -r '.end.sum_received.bits_per_second // empty' "${f}.iperf_down.json" 2>/dev/null || true)"
    [ -n "${bps}" ] && record host_tcp_down_gbps "$(awk -v b="${bps}" 'BEGIN{printf "%.4f", b/1e9}')" Gbit/s
  else
    warn "S0 : iperf3 absent sur la cible (relancez ./target/prepare-host.sh install) : étalonnage du lien ignoré."
  fi

  d="${S0_DURATION:-120}"
  log "S0 | sondes de blocage au repos sur les deux machines (${d} s) : ne touchez à rien"
  PROBES=1; CUR_SC=s0; PROBE_SCENARIOS="s0"
  probe_start "${f}"
  sleep "${d}"
  probe_stop
  PROBES="${save_p}"; PROBE_SCENARIOS="${save_s}"
  n="$(awk -F, '$2=="s0" && $9=="lg_stall_max_ms"{print $10; exit}' "${RUN_DIR}/results.csv")"
  log "S0 | blocage maximal au repos : machine de charge ${n:-?} ms ; cible : voir results.csv (tg_stall_max_ms)"
}
