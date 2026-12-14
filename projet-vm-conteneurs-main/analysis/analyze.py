#!/usr/bin/env python3
# =============================================================================
# analysis/analyze.py : statistiques et graphiques à partir de results.csv
# S'EXÉCUTE SUR : n'importe quelle machine disposant de Python 3 (pandas, matplotlib ; scipy facultatif).
#
# Usage : python3 analysis/analyze.py <dossier_de_résultats ...> [--out DOSSIER]   (plusieurs dossiers : campagnes sur plusieurs jours)
#         options : --equiv-pct 5 (marge d'équivalence, en % de la médiane VM)  --stall-ms 200 (seuil de blocage)  --boot 5000  --seed 12345
#         python3 analysis/analyze.py --demo DOSSIER   (génère de FAUSSES données pour tester l'outil)
#
# Entrée : results.csv, colonnes date,scenario,env,profile,level,rep,warmup,instance,metric,value,unit
# Sorties (dans <dossier>/analysis/) :
#   summary.csv     par métrique : n, moyenne, écart-type, médiane, min, max, IC à 95 % (Student), IC bootstrap de la
#                   médiane, valeurs aberrantes, dérive temporelle (corrélation de Spearman essai/valeur)
#   comparison.csv  Docker contre VM : médianes, écart relatif des médianes avec IC bootstrap à 95 %, test de
#                   Mann-Whitney corrigé de Holm, et un verdict à trois issues : DIFFÉRENCE significative /
#                   ÉQUIVALENCE pratique (écart borné à ±equiv-pct) / INDÉTERMINÉ (IC trop large). Les colonnes
#                   « moyenne ± IC Student » de l'ancienne version sont conservées pour comparaison.
#   comparison_clean.csv  même chose SANS les essais « pollués » (une sonde a vu la machine de charge ou la cible
#                   se figer plus de --stall-ms). Les essais écartés sont listés dans qc_trials.csv : jamais
#                   supprimés des données brutes ni de comparison.csv ; c'est une analyse de sensibilité.
#   qc_trials.csv, qc_summary.txt   contrôle qualité par essai (blocages, throttling thermique)
#   pooled_latency.csv  percentiles de latence calculés sur les histogrammes de TOUS les essais réunis (wrk2) :
#                   plus fiable que la moyenne des p99 par essai. Figures latency_*.png (courbes de percentiles).
#   figures/*.png   barres avec barres d'erreur (IC 95 %), courbes selon le niveau, boîtes à moustaches
# Règles (CDC) : les essais d'échauffement sont exclus des statistiques mais conservés dans les
# données brutes ; les valeurs aberrantes sont SIGNALÉES (règle de l'écart interquartile), jamais supprimées.
# =============================================================================
import argparse
import glob
import math
import os
import re
import sys

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

# Quantiles de Student à 97,5 % (IC à 95 %) pour 1 à 30 degrés de liberté
T975 = [12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228,
        2.201, 2.179, 2.160, 2.145, 2.131, 2.120, 2.110, 2.101, 2.093, 2.086,
        2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042]
EQUIV_PCT = 5.0       # marge d'équivalence pratique (en % de la médiane VM) ; à fixer AVANT d'analyser
STALL_MS = 200.0      # un essai est « pollué » si une sonde a mesuré un blocage supérieur
N_BOOT = 5000
SEED = 12345
COLORS = {"vm": "#1f4e79", "docker": "#d98e04"}
LABELS = {"vm": "Machine virtuelle (KVM)", "docker": "Conteneur (Docker)"}


def t_crit(df_free):
    if df_free < 1:
        return float("nan")
    return T975[df_free - 1] if df_free <= 30 else 1.96


def load(paths):
    """Lit un ou plusieurs results.csv (campagnes menées sur plusieurs jours) et les concatène."""
    frames, base = [], None
    for path in paths:
        if os.path.isdir(path):
            path = os.path.join(path, "results.csv")
        d = pd.read_csv(path)
        d["source"] = os.path.dirname(os.path.abspath(path))
        frames.append(d)
        base = base or os.path.dirname(os.path.abspath(path))
    df = pd.concat(frames, ignore_index=True)
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    df = df.dropna(subset=["value"])
    df["rep_raw"] = df["rep"]
    # Essais de campagnes différentes : numéros de répétition rendus uniques (jamais fusionnés)
    df["rep"] = pd.factorize(df["source"].astype(str) + ":" + df["rep"].astype(str))[0]
    return df, base


def per_rep(df):
    """Une valeur par essai : moyenne sur les instances de l'essai (échauffement exclu)."""
    d = df[df["warmup"] == 0].copy()
    d["t"] = pd.to_datetime(d["date"], errors="coerce", utc=True)
    keys = ["scenario", "env", "profile", "level", "metric", "unit", "rep"]
    out = d.groupby(keys, as_index=False).agg(value=("value", "mean"), t=("t", "min"))
    return out


def spearman(x, y):
    """Corrélation de rang (Spearman) ; NaN si moins de 5 points ou série constante."""
    if len(x) < 5:
        return float("nan")
    rx, ry = pd.Series(x).rank().to_numpy(), pd.Series(y).rank().to_numpy()
    if rx.std() == 0 or ry.std() == 0:
        return float("nan")
    return float(np.corrcoef(rx, ry)[0, 1])


def boot_median_ci(v, rng, B):
    if len(v) < 3:
        return float("nan"), float("nan")
    idx = rng.integers(0, len(v), (B, len(v)))
    m = np.median(v[idx], axis=1)
    return float(np.percentile(m, 2.5)), float(np.percentile(m, 97.5))


def summarize(rep_df, rng, B):
    rows = []
    keys = ["scenario", "env", "profile", "level", "metric", "unit"]
    for k, g in rep_df.groupby(keys):
        g = g.sort_values("t")
        v = g["value"].to_numpy(dtype=float)
        n = len(v)
        mean = v.mean()
        std = v.std(ddof=1) if n > 1 else float("nan")
        ci = t_crit(n - 1) * std / math.sqrt(n) if n > 1 else float("nan")
        q1, q3 = np.percentile(v, [25, 75])
        iqr = q3 - q1
        out = int(((v < q1 - 1.5 * iqr) | (v > q3 + 1.5 * iqr)).sum()) if n >= 4 else 0
        lo, hi = boot_median_ci(v, rng, B)
        rho = spearman(np.arange(n), v)
        rows.append(dict(zip(keys, k), n=n, mean=mean, std=std, median=float(np.median(v)),
                         min=v.min(), max=v.max(), ci95=ci, ci95_median_lo=lo, ci95_median_hi=hi,
                         outliers_iqr=out, drift_rho=rho,
                         drift_flag=bool(n >= 8 and not math.isnan(rho) and abs(rho) > 0.7)))
    return pd.DataFrame(rows)


def mwu_p(a, b):
    """Test de Mann-Whitney bilatéral (sans hypothèse de normalité). Utilise scipy si présent."""
    if len(a) < 2 or len(b) < 2:
        return float("nan")
    x = np.concatenate([a, b])
    if np.ptp(x) == 0:
        return 1.0
    try:
        from scipy.stats import mannwhitneyu
        return float(mannwhitneyu(a, b, alternative="two-sided").pvalue)
    except ImportError:
        n1, n2, N = len(a), len(b), len(x)
        r = pd.Series(x).rank().to_numpy()
        u = r[:n1].sum() - n1 * (n1 + 1) / 2
        _, counts = np.unique(x, return_counts=True)
        sigma = math.sqrt(n1 * n2 / 12 * ((N + 1) - (counts ** 3 - counts).sum() / (N * (N - 1))))
        if sigma == 0:
            return 1.0
        z = (abs(u - n1 * n2 / 2) - 0.5) / sigma
        return float(math.erfc(max(z, 0) / math.sqrt(2)))


def holm(pvals):
    """Correction de Holm-Bonferroni (contrôle du risque d'erreur sur l'ensemble des comparaisons)."""
    p = np.array(pvals, dtype=float)
    out = np.full(len(p), np.nan)
    ok = ~np.isnan(p)
    idx = np.argsort(p[ok])
    m = ok.sum()
    adj, run = np.empty(m), 0.0
    for rank, j in enumerate(idx):
        run = max(run, (m - rank) * p[ok][j])
        adj[j] = min(1.0, run)
    out[ok] = adj
    return out


def boot_diff_ci(a, b, rng, B):
    """IC à 95 % (bootstrap) de médiane(Docker) - médiane(VM). a = VM, b = Docker."""
    ia = rng.integers(0, len(a), (B, len(a)))
    ib = rng.integers(0, len(b), (B, len(b)))
    d = np.median(b[ib], axis=1) - np.median(a[ia], axis=1)
    return float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))


def make_verdict(n1, n2, ident, p_holm, lo_abs, hi_abs, lo_pct, hi_pct, med_pct, equiv):
    if n1 < 4 or n2 < 4:
        return "DONNÉES INSUFFISANTES (moins de 4 essais d'un côté)"
    if ident:
        return "IDENTIQUES (toutes les valeurs sont égales)"
    excl0 = lo_abs > 0 or hi_abs < 0
    have_pct = not (math.isnan(lo_pct) or math.isnan(hi_pct))
    ci_txt = f"IC95 [{lo_pct:+.1f} ; {hi_pct:+.1f}] %" if have_pct else f"IC95 [{lo_abs:+.4g} ; {hi_abs:+.4g}]"
    if excl0 and not math.isnan(p_holm) and p_holm < 0.05:
        sens = "plus élevé" if (lo_abs > 0) else "plus bas"
        mag = f" d'environ {abs(med_pct):.1f} %" if have_pct else ""
        return f"DIFFÉRENCE significative : Docker {sens}{mag} ({ci_txt})"
    if excl0:
        return f"INDICE non confirmé : l'IC exclut 0 ({ci_txt}) mais la différence n'est pas significative après correction de Holm"
    if have_pct and lo_pct >= -equiv and hi_pct <= equiv:
        return f"ÉQUIVALENCE pratique : écart des médianes borné à ±{equiv:g} % ({ci_txt})"
    return f"INDÉTERMINÉ : {ci_txt} trop large (bruit ou trop peu d'essais) ; aucune affirmation possible"


def compare(summary, rep_df, rng, B, equiv):
    rows = []
    keys = ["scenario", "profile", "level", "metric", "unit"]
    for k, g in summary.groupby(keys):
        s = g.set_index("env")
        if "vm" not in s.index or "docker" not in s.index:
            continue
        vm, dk = s.loc["vm"], s.loc["docker"]
        sel = (rep_df.scenario == k[0]) & (rep_df.profile == k[1]) & (rep_df.level == k[2]) & (rep_df.metric == k[3])
        a = rep_df[sel & (rep_df.env == "vm")]["value"].to_numpy(dtype=float)
        b = rep_df[sel & (rep_df.env == "docker")]["value"].to_numpy(dtype=float)
        diff = dk["mean"] - vm["mean"]
        pct = 100 * diff / vm["mean"] if vm["mean"] not in (0, 0.0) else float("nan")
        mdiff = dk["median"] - vm["median"]
        mpct = 100 * mdiff / vm["median"] if vm["median"] not in (0, 0.0) else float("nan")
        lo = hi = float("nan"); p = float("nan")
        if len(a) >= 2 and len(b) >= 2:
            lo, hi = boot_diff_ci(a, b, rng, B)
            p = mwu_p(a, b)
        lo_pct = 100 * lo / vm["median"] if vm["median"] not in (0, 0.0) else float("nan")
        hi_pct = 100 * hi / vm["median"] if vm["median"] not in (0, 0.0) else float("nan")
        ident = bool(len(a) and len(b) and np.ptp(np.concatenate([a, b])) == 0)
        rows.append(dict(zip(keys, k), n_vm=int(vm["n"]), n_docker=int(dk["n"]),
                         vm_median=vm["median"], docker_median=dk["median"], diff_median_abs=mdiff,
                         diff_median_pct=mpct, ci95_diff_abs_lo=lo, ci95_diff_abs_hi=hi,
                         ci95_diff_pct_lo=lo_pct, ci95_diff_pct_hi=hi_pct, p_mannwhitney=p,
                         vm_mean=vm["mean"], vm_ci95=vm["ci95"], docker_mean=dk["mean"], docker_ci95=dk["ci95"],
                         diff_abs_docker_minus_vm=diff, diff_pct_vs_vm=pct, ident_flag=ident))
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df["p_holm"] = np.nan
    for sc, idx in df.groupby("scenario").groups.items():
        df.loc[idx, "p_holm"] = holm(df.loc[idx, "p_mannwhitney"].to_numpy())
    df["verdict"] = [make_verdict(r.n_vm, r.n_docker, r.ident_flag, r.p_holm, r.ci95_diff_abs_lo, r.ci95_diff_abs_hi,
                                  r.ci95_diff_pct_lo, r.ci95_diff_pct_hi, r.diff_median_pct, equiv)
                     for r in df.itertuples()]
    return df.drop(columns="ident_flag")


# ---- Contrôle qualité : essais pollués par un blocage de la machine de charge ou de la cible -------------
def qc_table(df, stall_ms):
    d = df[(df["warmup"] == 0) & df["metric"].isin(["lg_stall_max_ms", "tg_stall_max_ms", "tgt_throttle_events",
                                                    "tgt_temp_c", "tgt_freq_mhz"])]
    if d.empty:
        return pd.DataFrame()
    keys = ["source", "scenario", "env", "profile", "level", "rep_raw", "rep"]
    t = d.pivot_table(index=keys, columns="metric", values="value", aggfunc="max").reset_index()
    for c in ("lg_stall_max_ms", "tg_stall_max_ms"):
        if c not in t:
            t[c] = np.nan
    t["polluted"] = (t["lg_stall_max_ms"] > stall_ms) | (t["tg_stall_max_ms"] > stall_ms)
    return t


def drop_polluted(rep_df, qc):
    if qc.empty:
        return rep_df
    bad = qc[qc["polluted"]][["scenario", "env", "profile", "level", "rep"]].drop_duplicates()
    bad["_bad"] = True
    m = rep_df.merge(bad, on=["scenario", "env", "profile", "level", "rep"], how="left")
    return m[m["_bad"].isna()].drop(columns="_bad")


def qc_text(qc, stall_ms):
    if qc.empty:
        return "Aucune sonde de blocage dans ces données (anciennes campagnes) : contrôle qualité impossible.\n"
    lines = [f"Contrôle qualité (seuil de blocage : {stall_ms:g} ms ; essais hors échauffement)", ""]
    for (sc, env), g in qc.groupby(["scenario", "env"]):
        n, bad = len(g), int(g["polluted"].sum())
        lines.append(f"  {sc} / {env:7s}: {bad}/{n} essai(s) pollué(s) ; blocage max machine de charge "
                     f"{g['lg_stall_max_ms'].max():.0f} ms ; cible {g['tg_stall_max_ms'].max():.0f} ms"
                     + (f" ; throttling thermique : {int(g['tgt_throttle_events'].sum())} événement(s)" if "tgt_throttle_events" in g else ""))
    lines += ["", "Lecture : si la proportion d'essais pollués est du MÊME ordre dans les deux environnements, le bruit vient du banc",
              "(machine de charge, cible, alimentation), pas de la technologie : améliorer le banc avant de conclure sur les p99.", ""]
    return "\n".join(lines)


# ---- Latences : agrégation des histogrammes wrk2 de tous les essais ------------------------------------
SPEC = re.compile(r"^\s+([0-9.]+)\s+([0-9.]+)\s+(\d+)\s+(\S+)\s*$")
RAWNAME = re.compile(r"^(s\d)_(vm|docker)_r(\d+)_w(\d+)\.(lat|wrk2_r(\d+))\.txt$")


def read_spectrum(path):
    out, prev = [], 0
    with open(path, errors="replace") as fh:
        for line in fh:
            m = SPEC.match(line)
            if not m:
                continue
            tc = int(m.group(3))
            if tc > prev:
                out.append((float(m.group(1)), tc - prev))   # valeur (ms), nombre d'échantillons
                prev = tc
    return out


def wquantile(vals, wts, q):
    o = np.argsort(vals)
    v, w = np.asarray(vals)[o], np.asarray(wts)[o]
    c = np.cumsum(w) / w.sum()
    return float(v[min(np.searchsorted(c, q), len(v) - 1)])


def pooled_latency(sources, qc):
    bad = set()
    if not qc.empty:
        for r in qc[qc["polluted"]].itertuples():
            bad.add((r.source, r.scenario, r.env, int(r.rep_raw)))
    data = {}   # (scenario, label, env, subset) -> (valeurs, poids, nb d'essais)
    for src in sources:
        for path in glob.glob(os.path.join(src, "raw", "*.txt")):
            m = RAWNAME.match(os.path.basename(path))
            if not m or m.group(4) != "0":
                continue
            sc, env, rep = m.group(1), m.group(2), int(m.group(3))
            label = "lat_faible_debit" if m.group(5) == "lat" else f"r{m.group(6)}"
            sp = read_spectrum(path)
            if not sp:
                continue
            subsets = ["tous"] + ([] if (qc.empty or (src, sc, env, rep) in bad) else ["sans_essais_pollues"])
            for sub in subsets:
                v, w, n = data.setdefault((sc, label, env, sub), ([], [], [0]))
                v.extend(x[0] for x in sp); w.extend(x[1] for x in sp); n[0] += 1
    rows = []
    for (sc, label, env, sub), (v, w, n) in sorted(data.items()):
        rows.append(dict(scenario=sc, label=label, env=env, subset=sub, n_trials=n[0], n_samples=int(sum(w)),
                         p50_ms=wquantile(v, w, .5), p90_ms=wquantile(v, w, .9), p99_ms=wquantile(v, w, .99),
                         p999_ms=wquantile(v, w, .999), max_ms=float(max(v))))
    return pd.DataFrame(rows), data


def plot_latency(data, outdir):
    made = 0
    for (sc, label) in sorted({(k[0], k[1]) for k in data}):
        fig, ax = plt.subplots(figsize=(6.4, 4.2))
        q = np.concatenate([np.linspace(0.0, 0.9, 40), 1 - np.logspace(-1, -3.3, 60)])
        for env in ("vm", "docker"):
            for sub, ls in (("tous", "-"), ("sans_essais_pollues", "--")):
                if (sc, label, env, sub) not in data:
                    continue
                v, w, n = data[(sc, label, env, sub)]
                if sub != "tous" and n[0] == data[(sc, label, env, "tous")][2][0]:
                    continue   # aucun essai écarté : courbe identique, inutile
                ax.plot(1 / (1 - q), [wquantile(v, w, x) for x in q], ls, color=COLORS[env],
                        label=f"{LABELS[env]} - {'tous les essais' if sub == 'tous' else 'sans essais pollués'}")
        ax.set_xscale("log"); ax.set_yscale("log")
        ax.set_xlabel("1 / (1 - percentile)   (10 = p90, 100 = p99, 1000 = p99,9)")
        ax.set_ylabel("Latence (ms)")
        ax.set_title(f"{sc.upper()} : distribution de latence ({label}), essais réunis", fontsize=10)
        ax.grid(alpha=0.3, which="both"); ax.legend(fontsize=7)
        fig.tight_layout()
        fig.savefig(os.path.join(outdir, f"latency_{safe(sc)}_{safe(label)}.png"), dpi=130)
        plt.close(fig); made += 1
    return made


def safe(s):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(s))


def plot_metric(rep_df, summary, scenario, metric, unit, outdir):
    s = summary[(summary.scenario == scenario) & (summary.metric == metric)]
    levels = sorted(s["level"].unique())
    envs = [e for e in ("vm", "docker") if e in set(s["env"])]
    if not envs:
        return None
    fig, ax = plt.subplots(figsize=(6.4, 4.2))
    if len(levels) == 1:
        lv = levels[0]
        for i, e in enumerate(envs):
            r = s[(s.env == e) & (s.level == lv)].iloc[0]
            ax.bar(i, r["mean"], yerr=0 if math.isnan(r["ci95"]) else r["ci95"], capsize=6,
                   color=COLORS[e], label=LABELS[e], alpha=0.85)
            pts = rep_df[(rep_df.scenario == scenario) & (rep_df.metric == metric) & (rep_df.env == e) & (rep_df.level == lv)]["value"]
            ax.scatter(np.full(len(pts), i) + np.linspace(-0.12, 0.12, max(len(pts), 1))[:len(pts)], pts,
                       color="black", s=10, zorder=3)
        ax.set_xticks(range(len(envs)))
        ax.set_xticklabels([LABELS[e] for e in envs], fontsize=8)
    else:
        for e in envs:
            se = s[s.env == e].sort_values("level")
            ax.errorbar(se["level"], se["mean"], yerr=se["ci95"].fillna(0), marker="o", capsize=4,
                        color=COLORS[e], label=LABELS[e])
        ax.set_xlabel("Niveau (nombre d'instances)")
        ax.set_xticks(levels)
    ax.set_ylabel(f"{metric} ({unit})")
    ax.set_title(f"{scenario.upper()} : {metric}\nmoyenne et intervalle de confiance à 95 %", fontsize=10)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    path = os.path.join(outdir, f"{safe(scenario)}_{safe(metric)}.png")
    fig.savefig(path, dpi=130)
    plt.close(fig)
    # boîtes à moustaches (dispersion), pour les métriques à un seul niveau
    if len(levels) == 1:
        data, names = [], []
        for e in envs:
            v = rep_df[(rep_df.scenario == scenario) & (rep_df.metric == metric) & (rep_df.env == e)]["value"]
            if len(v):
                data.append(v.to_numpy()); names.append(LABELS[e])
        if data:
            fig, ax = plt.subplots(figsize=(5.6, 4.0))
            try:
                ax.boxplot(data, tick_labels=names)      # matplotlib >= 3.9
            except TypeError:
                ax.boxplot(data, labels=names)           # versions plus anciennes
            ax.set_ylabel(f"{metric} ({unit})")
            ax.set_title(f"{scenario.upper()} : {metric}\ndispersion des essais", fontsize=10)
            ax.grid(alpha=0.3)
            fig.tight_layout()
            fig.savefig(os.path.join(outdir, f"box_{safe(scenario)}_{safe(metric)}.png"), dpi=130)
            plt.close(fig)
    return path


def make_demo(folder):
    """Fausses données (aucune valeur réelle) pour tester la chaîne d'analyse."""
    rng = np.random.default_rng(1)
    rows = []
    def add(sc, env, level, rep, warm, metric, val, unit, inst="all"):
        rows.append(["2026-01-01T00:00:00", sc, env, "A", level, rep, warm, inst, metric, val, unit])
    for env, k in (("vm", 1.0), ("docker", 0.9)):
        for rep in range(1, 13):
            warm = 1 if rep <= 2 else 0
            r = rep if warm else rep - 2
            add("s1", env, 1, r, warm, "start_warm_s", rng.normal(14 if env == "vm" else 0.8, 0.6 if env == "vm" else 0.05), "s")
            add("s3", env, 1, r, warm, "tcp_up_gbps", rng.normal(0.93, 0.005), "Gbit/s")
            add("s5", env, 1, r, warm, "r2000_p99_ms", rng.normal(3.1 * k, 0.2), "ms")
            for lv in (1, 2, 4):
                for inst in range(1, lv + 1):
                    add("s2", env, lv, r, warm, "load_mem_used_mb", rng.normal(900 * lv * (1.4 if env == "vm" else 1.0), 30), "MB")
                    add("s4", env, lv, r, warm, "randread_iops", rng.normal(40000 / lv * (0.8 if env == "vm" else 0.95), 800), "iops", inst)
    os.makedirs(folder, exist_ok=True)
    pd.DataFrame(rows, columns=["date", "scenario", "env", "profile", "level", "rep", "warmup", "instance", "metric", "value", "unit"]
                 ).to_csv(os.path.join(folder, "results.csv"), index=False)
    print(f"Données de démonstration écrites dans {folder}/results.csv (valeurs fictives)")


def main():
    ap = argparse.ArgumentParser(description="Statistiques et graphiques des résultats.")
    ap.add_argument("path", nargs="*", help="un ou plusieurs dossiers de résultats (ou results.csv)")
    ap.add_argument("--out", help="dossier de sortie (défaut : <premier dossier>/analysis)")
    ap.add_argument("--demo", metavar="DOSSIER", help="génère de fausses données de test dans DOSSIER")
    ap.add_argument("--equiv-pct", type=float, default=EQUIV_PCT, help="marge d'équivalence pratique, en %% de la médiane VM (défaut 5)")
    ap.add_argument("--stall-ms", type=float, default=STALL_MS, help="blocage (ms) au-delà duquel un essai est dit pollué (défaut 200)")
    ap.add_argument("--boot", type=int, default=N_BOOT, help="nombre de rééchantillonnages bootstrap (défaut 5000)")
    ap.add_argument("--seed", type=int, default=SEED, help="graine du bootstrap (résultats reproductibles)")
    a = ap.parse_args()
    if a.demo:
        make_demo(a.demo)
        if not a.path:
            a.path = [a.demo]
    if not a.path:
        ap.print_help(); return 2
    df, base = load(a.path)
    n_sources = df["source"].nunique()
    if a.equiv_pct <= 0:
        ap.error("--equiv-pct doit être positif")
    out = a.out or os.path.join(base, "analysis")
    figs = os.path.join(out, "figures")
    os.makedirs(figs, exist_ok=True)
    n_warm = int((df["warmup"] == 1).sum())
    rng = np.random.default_rng(a.seed)
    rep_df = per_rep(df)
    summary = summarize(rep_df, rng, a.boot)
    summary.to_csv(os.path.join(out, "summary.csv"), index=False)
    comp = compare(summary, rep_df, np.random.default_rng(a.seed), a.boot, a.equiv_pct)
    comp.to_csv(os.path.join(out, "comparison.csv"), index=False)
    qc = qc_table(df, a.stall_ms)
    if not qc.empty:
        qc.to_csv(os.path.join(out, "qc_trials.csv"), index=False)
        clean_rep = drop_polluted(rep_df, qc)
        comp_clean = compare(summarize(clean_rep, np.random.default_rng(a.seed), a.boot), clean_rep,
                             np.random.default_rng(a.seed), a.boot, a.equiv_pct)
        comp_clean.to_csv(os.path.join(out, "comparison_clean.csv"), index=False)
    with open(os.path.join(out, "qc_summary.txt"), "w") as fh:
        fh.write(qc_text(qc, a.stall_ms))
    sources = sorted(df["source"].unique())
    pooled, pdata = pooled_latency(sources, qc)
    if len(pooled):
        pooled.to_csv(os.path.join(out, "pooled_latency.csv"), index=False)
        n_lat = plot_latency(pdata, figs)
    else:
        n_lat = 0
    n_fig = 0
    for (sc, m, u), _ in summary.groupby(["scenario", "metric", "unit"]):
        if plot_metric(rep_df, summary, sc, m, u, figs):
            n_fig += 1
    print(f"{len(df)} lignes lues dans {n_sources} campagne(s) ({n_warm} d'échauffement exclues des statistiques).")
    if n_sources > 1:
        print("RAPPEL : ne regrouper que des campagnes faites avec la MÊME configuration (config.env) et des conditions comparables.")
    print(f"{len(summary)} séries résumées -> {out}/summary.csv")
    print(f"{len(comp)} comparaisons VM/Docker -> {out}/comparison.csv")
    print(f"{n_fig} graphiques + {n_lat} courbes de latence -> {figs}/")
    print(qc_text(qc, a.stall_ms))
    if len(comp):
        vc = comp["verdict"].str.split(" ").str[0].value_counts()
        print("Verdicts (médianes, bootstrap, Mann-Whitney + Holm) : " + ", ".join(f"{k} : {v}" for k, v in vc.items()))
    drift = summary[summary["drift_flag"]]
    if len(drift):
        print(f"ATTENTION : {len(drift)} série(s) avec une dérive temporelle forte (|rho| > 0,7) : voir drift_rho dans summary.csv.")
    low = summary[summary["n"] < 10]
    if len(low):
        print(f"ATTENTION : {len(low)} série(s) avec moins de 10 répétitions (le CDC en demande au moins 10).")
    flagged = summary[summary["outliers_iqr"] > 0]
    if len(flagged):
        print(f"{len(flagged)} série(s) contiennent des valeurs aberrantes (signalées, non supprimées) : voir summary.csv.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
