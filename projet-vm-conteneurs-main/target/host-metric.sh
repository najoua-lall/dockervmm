#!/usr/bin/env bash
# =============================================================================
# target/host-metric.sh : une valeur sur la mémoire ou le CPU de la machine cible.
# Usage : ./target/host-metric.sh mem_total_mb | mem_used_mb | mem_used_pct | ncpu | snapshot
#   snapshot : « température_max_°C fréquence_moyenne_MHz compteur_de_throttling_thermique »
# =============================================================================
set -u
case "${1:-}" in
  mem_total_mb) awk '/^MemTotal:/{printf "%d\n", $2/1024}' /proc/meminfo ;;
  mem_used_mb)  awk '/^MemTotal:/{t=$2} /^MemAvailable:/{a=$2} END{printf "%d\n", (t-a)/1024}' /proc/meminfo ;;
  mem_used_pct) awk '/^MemTotal:/{t=$2} /^MemAvailable:/{a=$2} END{printf "%.2f\n", 100*(t-a)/t}' /proc/meminfo ;;
  ncpu)         nproc ;;
  snapshot)
    t="$(cat /sys/class/thermal/thermal_zone*/temp 2>/dev/null | sort -n | tail -n1)"; t="${t:-0}"
    f="$(cat /sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq 2>/dev/null | awk '{s+=$1;n++} END{if(n) printf "%d", s/n/1000; else print 0}')"
    h="$(cat /sys/devices/system/cpu/cpu*/thermal_throttle/core_throttle_count 2>/dev/null | awk '{s+=$1} END{print s+0}')"
    echo "$((t / 1000)) ${f:-0} ${h:-0}" ;;
  *) echo "Usage : $0 mem_total_mb|mem_used_mb|mem_used_pct|ncpu|snapshot" >&2; exit 2 ;;
esac
