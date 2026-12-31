"""Analyse the round 4 runs as described in ROUND4_PLAN.md.

    python experiments/analyze_round4.py results/round4

Writes ``main_tests.csv`` (the 27 main tests), ``secondary.csv``, ``added_afterwards.csv``,
``runs.csv`` and ``checks.json`` next to ``runs.jsonl``. Needs pandas.
"""

from __future__ import annotations

import argparse
import json
from itertools import combinations
from pathlib import Path

import numpy as np
import pandas as pd
from round4 import POLICIES, THREE, jobs, key
from scipy import stats

BASELINES = ["latency_chain", "sla_least_central", "cei_no_centrality"]
MAIN = ["central_blast_radius_all", "busiest_blast_radius_all", "random_blast_radius_all"]
SAMPLES = 10_000
MARGIN = 5.0
BEFORE = [
    *MAIN, "neighbourhood_blast_radius_all", "central_blast_radius", "busiest_blast_radius", "random_blast_radius",
    "neighbourhood_blast_radius", *(f"{kind}{size}_blast_radius" for kind in ("central", "random") for size in (10, 30, 40)),
    "sla_violation_rate", "mean_delay", "power_all_on_w", "power_idle_off_w", "migrations",
]
AFTER = ["recovered", "recovery_steps_capped", "post_downtime_rate", "post_sla_violation_rate"]


def load(folder: Path) -> pd.DataFrame:
    df = pd.DataFrame([json.loads(line) for line in (folder / "runs.jsonl").read_text(encoding="utf-8").splitlines()])
    df["family"] = df.topology.str.split(":").str[0]
    return df


def units(df: pd.DataFrame, metrics: list) -> pd.DataFrame:
    """One row per unit of analysis and policy: the seed, or the network averaged over its seeds."""
    df = df.assign(unit=np.where(df.family == "zoo", df.topology, df.seed.astype(str)))
    df[metrics] = df[metrics].astype(float)
    return df.groupby(["family", "unit", "policy"])[metrics].mean()


def compare(x: np.ndarray, y: np.ndarray) -> dict:
    """Paired comparison of ``x`` (first policy) with ``y`` (second policy)."""
    d = x - y
    n = len(d)
    half = stats.t.ppf(0.975, n - 1) * d.std(ddof=1) / np.sqrt(n)
    pick = np.random.default_rng(0).integers(0, n, (SAMPLES, n))
    with np.errstate(divide="ignore", invalid="ignore"):
        ratios = 100 * (x[pick].mean(axis=1) / y[pick].mean(axis=1) - 1)
        change = 100 * (x.mean() / y.mean() - 1) if y.mean() else float("nan")
    # a relative change has no meaning when a resample of the baseline averages zero
    low, high = np.percentile(ratios, [2.5, 97.5]) if np.isfinite(ratios).all() else (float("nan"), float("nan"))
    p = stats.wilcoxon(x, y, zero_method="zsplit").pvalue if d.any() else 1.0
    return {
        "n": n, "mean": x.mean(), "baseline_mean": y.mean(), "change_pct": change, "change_low": low, "change_high": high,
        "diff": d.mean(), "diff_low": d.mean() - half, "diff_high": d.mean() + half, "p": p,
        "lower": int((d < 0).sum()), "higher": int((d > 0).sum()),
    }


def paired(table: pd.DataFrame, family: str, policy: str, baseline: str, metric: str) -> dict:
    wide = table.loc[family][metric].unstack("policy")[[policy, baseline]].dropna()
    return {"family": family, "policy": policy, "baseline": baseline, "metric": metric,
            **compare(wide[policy].to_numpy(), wide[baseline].to_numpy())}


def holm(p: np.ndarray) -> np.ndarray:
    order = np.argsort(p, kind="stable")
    stepped = np.maximum.accumulate((len(p) - np.arange(len(p))) * p[order])
    out = np.empty(len(p))
    out[order] = np.minimum(1.0, stepped)
    return out


def verdict(r) -> str:
    excludes = (r.change_low > 0 or r.change_high < 0) and (r.diff_low > 0 or r.diff_high < 0)
    if r.p_holm < 0.05 and excludes:
        return "fewer users hit" if r["diff"] < 0 else "more users hit"
    if r.change_low > -MARGIN and r.change_high < MARGIN:
        return "practically the same"
    return "unclear"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--dev", action="store_true")
    a = ap.parse_args()
    df = load(a.folder)
    df.drop(columns=["key", "wall_s"]).to_csv(a.folder / "runs.csv", index=False)

    ok = df[df.error == ""]
    grid = ok[ok.part == "main"]
    same = grid.groupby(["topology", "seed", "policy"])[BEFORE].nunique(dropna=False)
    planned = {key(j) for j in jobs(a.dev)}
    checks = {
        "planned": len(planned), "finished": len(df), "missing": len(planned - set(df.key)),
        "unplanned": len(set(df.key) - planned), "duplicates": int(df.key.duplicated().sum()),
        "errors": int((df.error != "").sum()), "failure_mode_mismatches": int((same.max(axis=1) > 1).sum()),
        "commits": sorted(df.commit.unique()),
    }
    (a.folder / "checks.json").write_text(json.dumps(checks, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(checks, indent=2))

    families = [f for f in ("ba", "hex", "zoo") if f in set(grid.family)]
    before = units(grid[grid.failure_mode == "central"], BEFORE)
    tests = pd.DataFrame([paired(before, f, "cei", b, m) for f in families for b in BASELINES for m in MAIN])
    tests["p_holm"] = holm(tests.p.to_numpy())
    tests["result"] = tests.apply(verdict, axis=1)
    tests.to_csv(a.folder / "main_tests.csv", index=False)
    show = ["family", "baseline", "metric", "change_pct", "change_low", "change_high", "p_holm", "result"]
    print(tests[show].round(3).to_string(index=False))

    order = ["cei", "cei:centrality_bands=3", *(p for p in POLICIES[1:] if p != "cei:centrality_bands=3")]
    pairs = list(combinations(order, 2))
    done = set(zip(tests.family, tests.policy, tests.baseline, tests.metric))
    rows = [
        {"part": "main", "variant": "base", "failure_mode": "before failure", **paired(before, f, p, b, m)}
        for f in families for p, b in pairs for m in BEFORE if (f, p, b, m) not in done
    ]
    three = [("cei", b) for b in THREE[1:]]
    for (part, variant, mode), group in ok.groupby(["part", "variant", "failure_mode"]):
        metrics = AFTER if part in ("main", "repair") else MAIN + AFTER
        if part == "sensitivity":
            metrics = metrics + ["sla_violation_rate", "mean_delay"]
        table = units(group, metrics)
        for f in sorted(set(group.family)):
            if len(table.loc[f].index.get_level_values("unit").unique()) < 2:
                continue
            rows += [{"part": part, "variant": variant, "failure_mode": mode, **paired(table, f, p, b, m)}
                     for p, b in (pairs if part == "main" else three) for m in metrics]
    pd.DataFrame(rows).to_csv(a.folder / "secondary.csv", index=False)

    # not in the plan: also count users whose own site failed. Each policy loses different sites
    # when the busiest servers fail, so leaving these users out affects the policies differently.
    own = grid[grid.failure_mode == "central"].copy()
    affected = []
    for kind in ("central", "busiest", "random"):
        users = own[f"{kind}_pairs_up"] + own[f"{kind}_unservable"]
        own[f"{kind}_hit_or_at_failed_site"] = own[f"{kind}_blast_radius_all"] + own[f"{kind}_unservable"] / users
        affected.append(f"{kind}_hit_or_at_failed_site")
    table = units(own, affected)
    extra = [paired(table, f, "cei", b, m) for f in families for b in POLICIES[1:] for m in affected]
    pd.DataFrame(extra).to_csv(a.folder / "added_afterwards.csv", index=False)
    print(len(rows), "secondary comparisons")


if __name__ == "__main__":
    main()
