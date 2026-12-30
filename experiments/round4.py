"""Run the round 4 experiments described in ROUND4_PLAN.md.

    python experiments/round4.py --zoo ZOO_DIR --out results/round4
    python experiments/round4.py --zoo ZOO_DIR --out results/dev --dev    # old seeds, quick check

ZOO_DIR holds the ``.graphml`` files of the Internet Topology Zoo
(github.com/mroughan/InternetTopologyZoo at 5111884, CC BY 4.0).

Each finished run is appended to ``runs.jsonl``. Starting again with the same
``--out`` skips finished runs. The evaluation refuses to start from uncommitted code.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
import traceback
from multiprocessing import get_context
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NETWORKS = [
    "Arnes", "Bellcanada", "Carnet", "Cernet", "Cesnet201006", "Chinanet", "Dfn", "Forthnet", "Garr201201",
    "Geant2012", "Grnet", "Intellifiber", "Ion", "Iris", "Latnet", "Missouri", "Ntelos", "Oteglobe", "RedBestel",
    "Renater2010", "Sinet", "Surfnet", "Syringa", "Tinet", "Tw", "Ulaknet", "Uninett2011", "Uunet",
]
POLICIES = [
    "cei", "latency_chain", "sla_least_central", "cei_no_centrality", "sla_balanced", "cei:centrality_bands=3",
    "latency_aware",
]
THREE = ["cei", "latency_chain", "sla_least_central"]
MILAN = {"n_users": 64, "max_chain": 1, "cpu_choices": (1,)}
SENSITIVITY = {
    **{f"users{n}": {"n_users": n} for n in (12, 18, 30, 36)},
    "sla15-25": {"slas": (15, 25)},
    "sla45-90": {"slas": (45, 90)},
    "delay2-10": {"delay_range": (2.0, 10.0)},
    "follow0": MILAN,
    "follow8": {**MILAN, "user_exponent": 8, "mobility_exponent": 8},
}
HEX225 = {"grid": (15, 15), "n_servers": 72, "n_users": 108}


def jobs(dev: bool = False) -> list:
    """Every run as a dictionary. ``dev`` gives a small set on seeds from earlier rounds."""
    gen = range(101, 103) if dev else range(401, 501)
    zoo = range(101, 102) if dev else range(31, 41)
    networks = NETWORKS[:2] if dev else NETWORKS
    main = [(topology, "base", seed) for topology in ("ba", "hex") for seed in gen]
    main += [(f"zoo:{network}", "base", seed) for network in networks for seed in zoo]

    out = []
    for topology, variant, seed in main:
        where = {"topology": topology, "variant": variant, "seed": seed}
        for policy in POLICIES:
            for mode in ("central", "busiest"):
                out.append({"part": "main", **where, "policy": policy, "failure_mode": mode})
        for policy in THREE:
            for part in ("registry", "repair"):
                out.append({"part": part, **where, "policy": policy, "failure_mode": "busiest"})
    for topology in ("ba",) if dev else ("ba", "hex"):
        for variant in SENSITIVITY:
            for seed in gen[:1] if dev else gen[:30]:
                for policy in THREE:
                    out.append({"part": "sensitivity", "topology": topology, "variant": variant, "seed": seed,
                                "policy": policy, "failure_mode": "central"})
    for seed in () if dev else gen[:10]:
        for policy in THREE:
            out.append({"part": "sensitivity", "topology": "hex", "variant": "sites225", "seed": seed,
                        "policy": policy, "failure_mode": "central"})
    return out


def key(job: dict) -> str:
    return "|".join(str(job[k]) for k in ("part", "topology", "variant", "seed", "policy", "failure_mode"))


def dataset(job: dict, zoo_dir: str) -> dict:
    from edgesimpy_cei.scenarios import build_graph_scenario, build_scenario, geo_graph, load_dataset

    sample = load_dataset(ROOT / "tests" / "data" / "sample_dataset2.json")
    if job["topology"].startswith("zoo:"):
        import networkx as nx

        graph = geo_graph(nx.read_graphml(Path(zoo_dir) / f"{job['topology'][4:]}.graphml"))
        return build_graph_scenario(seed=job["seed"], sample_dataset=sample, graph=graph)
    settings = HEX225 if job["variant"] == "sites225" else SENSITIVITY.get(job["variant"], {})
    return build_scenario(seed=job["seed"], sample_dataset=sample, topology=job["topology"], **settings)


def run(args) -> dict:
    job, zoo_dir = args
    row = {"key": key(job), **job, "error": ""}
    try:
        from edgesimpy_cei.runner import simulate

        extra = {}
        if job["part"] == "main":
            extra["extra_fractions"] = (0.1, 0.3, 0.4)
        elif job["part"] == "registry":
            extra["registry_hosts_fail"] = True
        elif job["part"] == "repair":
            extra["repair_after"] = 120
        result = simulate(dataset(job, zoo_dir), job["policy"], seed=job["seed"], failure_mode=job["failure_mode"], **extra)
        row = {**result, **row}
    except Exception as exc:  # recorded and counted, not hidden
        row["error"] = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-1500:]}"
    return row


def git(*args) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--zoo", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--procs", type=int, default=6)
    ap.add_argument("--dev", action="store_true", help="small check on seeds from earlier rounds")
    a = ap.parse_args()

    missing = [n for n in NETWORKS if not (Path(a.zoo) / f"{n}.graphml").exists()]
    if missing:
        raise SystemExit(f"missing network files: {missing}")
    commit = git("rev-parse", "HEAD")
    if not a.dev:
        if git("status", "--porcelain", "--untracked-files=no") or git("status", "--porcelain", "src", "experiments"):
            raise SystemExit("commit the code and the plan before the evaluation runs")
        if "Status: draft" in (ROOT / "experiments" / "ROUND4_PLAN.md").read_text(encoding="utf-8"):
            raise SystemExit("the plan is still a draft")

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "runs.jsonl"
    done = set()
    if path.exists():
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        if any(r["commit"] != commit for r in rows):
            raise SystemExit(f"{path} has runs from another commit")
        done = {r["key"] for r in rows}
    todo = [j for j in jobs(a.dev) if key(j) not in done]
    print(f"{len(done)} runs done, {len(todo)} to go", flush=True)

    t0, errors = time.time(), 0
    with get_context("spawn").Pool(a.procs, maxtasksperchild=50) as pool, open(path, "a", encoding="utf-8") as fh:
        for i, row in enumerate(pool.imap_unordered(run, ((j, a.zoo) for j in todo)), 1):
            errors += bool(row["error"])
            fh.write(json.dumps({**row, "commit": commit}) + "\n")
            fh.flush()
            if i % 100 == 0 or i == len(todo):
                print(f"{i}/{len(todo)} runs, {errors} errors, {(time.time() - t0) / 60:.1f} min", flush=True)


if __name__ == "__main__":
    main()
