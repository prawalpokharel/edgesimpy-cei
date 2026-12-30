"""A policy-agnostic measurement harness for EdgeSimPy runs.

``Harness`` wraps any resource management policy. At the start of each step it
records the state left by the previous step, injects the dynamic failure when
the failure step comes, takes analytic failure snapshots, and then calls the
policy. Every policy is measured by the same code.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict

import networkx as nx
import numpy as np

from edge_sim_py.components.application import Application
from edge_sim_py.components.base_station import BaseStation
from edge_sim_py.components.edge_server import EdgeServer
from edge_sim_py.components.service import Service
from edge_sim_py.components.topology import Topology
from edge_sim_py.components.user import User

from .failures import (
    busiest_servers,
    central_servers,
    fail_sites,
    failure_candidates,
    inject_server_failure,
    neighbourhood_sites,
    random_servers,
    region_servers,
    restore_servers,
    restore_sites,
    site_blast_radius,
    sites_of,
)
from .policy import in_flight, planned_host, server_power
from .scoring import composite_centrality, failed_switches, server_scores, switch_delays
from .screening import spearman

INF = float("inf")


def app_delay(user, app, delays: dict) -> float:
    """Delay seen by ``user`` for ``app`` now: infinite if any service is down or unreachable."""
    if any((s.server is None) or (not s._available) for s in app.services):
        return INF
    delay = user.base_station.wireless_delay
    prev = user.base_station.network_switch
    for svc in app.services:
        sw = svc.server.base_station.network_switch
        if sw is not prev:
            delay += delays.get(prev, {}).get(sw, INF)
        prev = sw
    return delay


class Harness:
    """Measure ``policy`` and inject one failure at ``fail_step``.

    Args:
        failure_mode: ``"central"``, ``"busiest"`` (the servers with the most users
            under this policy), ``"neighbourhood"`` (every site within one hop of a
            random site, switches included) or ``"region"`` (the neighbourhood of
            result rounds 1 to 3: servers only).
        fail_fraction: share of servers that fail in the central, busiest and random
            failures, rounded up. The summary reports the count and the real share.
        registry_hosts_fail: let servers that host a container registry fail too.
        repair_after: steps until the failed servers and switches return. ``None``
            keeps them down.
    """

    def __init__(
        self,
        policy,
        horizon: int,
        fail_step: int,
        failure_mode: str,
        seed: int,
        warmup: int = 100,
        snapshot_every: int = 50,
        fail_fraction: float = 0.2,
        draws: int = 3,
        extra_fractions=(),
        registry_hosts_fail: bool = False,
        repair_after: int | None = None,
    ):
        if failure_mode not in ("central", "busiest", "neighbourhood", "region"):
            raise ValueError(failure_mode)
        if repair_after is not None and repair_after < 1:
            raise ValueError("repair_after must be at least 1 step")
        self.protect = not registry_hosts_fail
        self.repair_after = repair_after
        self.repaired_at = None
        self.failed_sites = set()
        self.policy = policy
        self.horizon, self.fail_step, self.mode = horizon, fail_step, failure_mode
        self.warmup, self.snapshot_every = warmup, snapshot_every
        self.fail_fraction, self.draws = fail_fraction, draws
        self.rng = random.Random(10_000 + seed)
        # a separate stream, so extra measurements never change the draws above
        self.extra_fractions = tuple(extra_fractions)
        self.rng_extra = random.Random(20_000 + seed)
        self.rng_sites = random.Random(30_000 + seed)
        self.failed_at = None
        self.failed_servers = []
        self.records = []
        self.snapshots = []
        self._delays = None
        self.history = defaultdict(list)

    # ------------------------------------------------------------------
    def __call__(self, parameters):
        step = parameters["current_step"]
        if self._delays is None:
            self._delays = dict(nx.all_pairs_dijkstra_path_length(Topology.first(), weight="delay"))
        if step > 1:
            self._record(step - 1)
        if self.warmup <= step < self.fail_step and (step - self.warmup) % self.snapshot_every == 0:
            self._snapshot(step)
        if self.failed_at is None and step >= self.fail_step:
            self._try_fail(step)
        elif self.failed_at is not None and self.repaired_at is None and self.repair_after is not None:
            if step >= self.failed_at + self.repair_after:
                self._repair(step)
        self.policy(parameters)

    def k_fail(self) -> int:
        return max(1, math.ceil(self.fail_fraction * EdgeServer.count()))

    # ------------------------------------------------------------------
    def _record(self, step):
        pairs = viol = down = cut_off = 0
        dsum = dn = 0.0
        dead = failed_switches(Topology.first())
        for user in User.all():
            for app in user.applications:
                req = user.making_requests.get(str(app.id), {}).get(str(step), True)
                if not req:
                    continue
                if user.base_station.network_switch in dead:
                    cut_off += 1  # the user's own site is down, so no placement could serve them
                    continue
                d = app_delay(user, app, self._delays)
                pairs += 1
                if d == INF:
                    down += 1
                    viol += 1
                else:
                    dsum += d
                    dn += 1
                    if d > user.delay_slas[str(app.id)]:
                        viol += 1
        servers = EdgeServer.all()
        power_off = sum(server_power(s, s.cpu_demand) for s in servers if s.available)
        power_on = sum(s.get_power_consumption() for s in servers if s.available)
        active = sum(1 for s in servers if s.available and s.cpu_demand > 0)
        for s in servers:
            self.history[s].append(s.cpu_demand / s.cpu if s.cpu else 0.0)
        self.records.append(
            {
                "step": step,
                "pairs": pairs,
                "violations": viol,
                "down": down,
                "cut_off": cut_off,
                "delay_sum": dsum,
                "delay_n": dn,
                "power_idle_off": power_off,
                "power_all_on": power_on,
                "active_servers": active,
            }
        )

    def _count_migrations(self, start, end) -> int:
        """Migrations (not first placements) whose start step is in [start, end)."""
        return sum(
            1
            for svc in Service.all()
            for m in svc._Service__migrations
            if m["origin"] is not None and start <= m["start"] < end
        )

    def _try_fail(self, step):
        # count before injecting: cancelling a migration into a failed server drops its record
        self.migrations_pre = self._count_migrations(self.warmup, step)
        records_before = sum(len(svc._Service__migrations) for svc in Service.all())
        k = self.k_fail()
        if self.mode == "neighbourhood":
            self.failed_sites = neighbourhood_sites(self.rng_sites, protect_registries=self.protect)
            victims = [s for s in EdgeServer.all() if s.base_station in self.failed_sites]
            self.lost = fail_sites(self.failed_sites)
            self._delays = switch_delays(Topology.first(), failed_switches(Topology.first()))
        else:
            if self.mode == "central":
                victims = central_servers(k, self.protect)
            elif self.mode == "busiest":
                victims = busiest_servers(k, self.protect)
            else:
                victims = region_servers(self.rng)
            self.lost = inject_server_failure(victims)
        self.failed_servers = victims
        self.cancelled_at_failure = records_before - sum(len(svc._Service__migrations) for svc in Service.all())
        self.failed_at = step

    def _repair(self, step):
        if self.failed_sites:
            restore_sites(self.failed_sites)
            self._delays = switch_delays(Topology.first(), failed_switches(Topology.first()))
        else:
            restore_servers(self.failed_servers)
        self.repaired_at = step

    def _snapshot(self, step):
        k = self.k_fail()
        snap = {"step": step}
        central = site_blast_radius(sites_of(central_servers(k, self.protect)), self._delays)
        snap.update({f"central_{key}": v for key, v in central.items()})
        busiest = site_blast_radius(sites_of(busiest_servers(k, self.protect)), self._delays)
        snap.update({f"busiest_{key}": v for key, v in busiest.items()})
        vals = [
            site_blast_radius(neighbourhood_sites(self.rng_sites, protect_registries=self.protect), self._delays)
            for _ in range(self.draws)
        ]
        snap.update({f"neighbourhood_{key}": float(np.mean([v[key] for v in vals])) for key in vals[0]})
        for kind in ("region", "random"):
            vals = []
            for _ in range(self.draws):
                victims = region_servers(self.rng) if kind == "region" else random_servers(self.rng, k, self.protect)
                vals.append(site_blast_radius(sites_of(victims), self._delays))
            for key in vals[0]:
                snap[f"{kind}_{key}"] = float(np.mean([v[key] for v in vals]))
        for frac in self.extra_fractions:
            kf = max(1, math.ceil(frac * EdgeServer.count()))
            tag = f"{int(round(100 * frac))}"
            res = site_blast_radius(sites_of(central_servers(kf, self.protect)), self._delays)
            snap[f"central{tag}_blast_radius"] = res["blast_radius"]
            snap[f"central{tag}_services_lost"] = res["services_lost"]
            vals = [site_blast_radius(sites_of(random_servers(self.rng_extra, kf, self.protect)), self._delays) for _ in range(self.draws)]
            snap[f"random{tag}_blast_radius"] = float(np.mean([v["blast_radius"] for v in vals]))
        snap.update(self._rank_validity())
        snap.update(self._screen())
        self.snapshots.append(snap)

    def _rank_validity(self) -> dict:
        """Does a server score rank servers by the damage their own site failure does?"""
        cands = failure_candidates()
        if len(cands) < 3:
            return {}
        impact = [site_blast_radius(sites_of([s]), self._delays)["blast_radius"] for s in cands]
        scores = server_scores(cands, Topology.first(), self.history)
        load = [s.cpu_demand / s.cpu for s in cands]
        return {
            "rho_score_impact": spearman([scores[s]["score"] for s in cands], impact),
            "rho_centrality_impact": spearman([scores[s]["centrality"] for s in cands], impact),
            "rho_load_impact": spearman(load, impact),
        }

    def _screen(self) -> dict:
        """Centrality-demand screen: is structure separable from where users are?"""
        cen = composite_centrality(Topology.first())
        bss = BaseStation.all()
        users = [len(b.users) for b in bss]
        hosted = defaultdict(float)
        for svc in Service.all():
            h = planned_host(svc)
            if h is not None:
                hosted[h.base_station] += svc.cpu_demand
        return {
            "rho_centrality_users": spearman([cen[b.network_switch] for b in bss], users),
            "rho_centrality_hosted": spearman([cen[b.network_switch] for b in bss], [hosted[b] for b in bss]),
        }

    # ------------------------------------------------------------------
    def summary(self) -> dict:
        recs = self.records
        pre = [r for r in recs if self.warmup <= r["step"] < (self.failed_at or self.fail_step)]
        post = [r for r in recs if self.failed_at is not None and r["step"] >= self.failed_at]

        def rate(rows, key, den="pairs"):
            d = sum(r[den] for r in rows)
            return sum(r[key] for r in rows) / d if d else float("nan")

        def mean(rows, key):
            return float(np.mean([r[key] for r in rows])) if rows else float("nan")

        out = {
            "sla_violation_rate": rate(pre, "violations"),
            "downtime_rate": rate(pre, "down"),
            "mean_delay": (sum(r["delay_sum"] for r in pre) / sum(r["delay_n"] for r in pre)) if pre else float("nan"),
            "power_idle_off_w": mean(pre, "power_idle_off"),
            "power_all_on_w": mean(pre, "power_all_on"),
            "active_servers": mean(pre, "active_servers"),
            "post_sla_violation_rate": rate(post, "violations"),
            "post_downtime_rate": rate(post, "down"),
            "outage_pair_steps": sum(r["down"] for r in post),
            "failed_at": self.failed_at,
            "failed_servers": len(self.failed_servers),
            "failed_server_share": len(self.failed_servers) / EdgeServer.count(),
            "failed_sites": len(self.failed_sites or sites_of(self.failed_servers)),
            "repaired_at": self.repaired_at,
            "post_cut_off": sum(r["cut_off"] for r in post),
            "services_lost_dynamic": len(getattr(self, "lost", [])),
        }

        # first full availability, and recovery after the failure
        first_up = next((r["step"] for r in recs if r["down"] == 0 and r["pairs"] > 0), None)
        out["provisioning_steps"] = first_up
        if self.failed_at is not None:
            rec = next((r["step"] for r in post if r["down"] == 0), None)
            out["recovery_steps"] = (rec - self.failed_at) if rec is not None else float("nan")
            # runs that never recover drop out of recovery_steps, so also count them up to the end of the run
            out["recovered"] = rec is not None
            out["recovery_steps_capped"] = (rec if rec is not None else self.horizon) - self.failed_at
        else:
            out["recovery_steps"] = float("nan")

        # migrations counted from the services' own records, the same way for every policy
        mig_pre = mig_post = place_post = 0
        end_pre = self.failed_at or self.fail_step
        for svc in Service.all():
            for m in svc._Service__migrations:
                if m["origin"] is not None:
                    if self.warmup <= m["start"] < end_pre:
                        mig_pre += 1
                    elif m["start"] >= end_pre:
                        mig_post += 1
                elif m["start"] >= end_pre:
                    place_post += 1
        if getattr(self, "migrations_pre", None) is not None:
            mig_pre = self.migrations_pre
        out["migrations"] = mig_pre
        out["migrations_cancelled_at_failure"] = getattr(self, "cancelled_at_failure", 0)
        out["migrations_post"] = mig_post
        out["replacements_post"] = place_post
        hours = max(1, (end_pre - self.warmup)) / 3600.0
        users = max(1, User.count())
        out["migrations_per_user_hour"] = mig_pre / users / hours

        if self.snapshots:
            for key in self.snapshots[0]:
                if key == "step":
                    continue
                vals = [s[key] for s in self.snapshots if key in s and s[key] == s[key]]
                out[key] = float(np.mean(vals)) if vals else float("nan")
        out["n_snapshots"] = len(self.snapshots)
        out["in_flight_at_end"] = sum(1 for s in Service.all() if in_flight(s))
        return out
