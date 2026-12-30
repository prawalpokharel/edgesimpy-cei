"""Correlated failures for EdgeSimPy scenarios and the blast radius they cause.

Two kinds of measurement are provided.

``site_blast_radius`` is analytic: given the current placement, it removes a set of
base-station sites (the site's network switch and every edge server attached to
it) and counts the (user, application) pairs that break. A pair breaks when a
service it needs ran on a failed server, when its user can no longer reach the
chain, or when the rerouted chain misses a delay SLA it met before. Users attached
to a failed site are counted as unservable and left out of the blast radius,
because no placement could have saved them.

``inject_server_failure`` is dynamic: during a simulation it marks servers as
unavailable and takes their services down, so the running policy has to place
them again. Network switches keep routing in this mode. ``fail_sites`` also takes
the switches of whole sites down, for the policies and for the harness.
``restore_servers`` and ``restore_sites`` bring them back. EdgeSimPy's own
``User.delays`` and its container downloads keep using the full network.

By default servers that host a container registry never fail, so a service can
always be pulled again. Pass ``protect_registries=False`` to let them fail.
"""

from __future__ import annotations

import random

import networkx as nx

from edge_sim_py.components.application import Application
from edge_sim_py.components.base_station import BaseStation
from edge_sim_py.components.edge_server import EdgeServer
from edge_sim_py.components.service import Service
from edge_sim_py.components.topology import Topology

from .policy import in_flight, last_migration, planned_host
from .scoring import composite_centrality, failed_switches, surviving_graph

INF = float("inf")


def registry_hosts() -> set:
    return {s for s in EdgeServer.all() if s.container_registries}


def failure_candidates(protect_registries: bool = True) -> list:
    """Servers that may fail. Registry hosts are protected by default, so services can be re-pulled."""
    protected = registry_hosts() if protect_registries else set()
    return [s for s in EdgeServer.all() if s not in protected]


def central_servers(k: int, protect_registries: bool = True) -> list:
    """The ``k`` failure candidates whose switch has the highest composite centrality.

    Least-central placement and the CEI policies use the same centrality, so this
    failure favours them. Report ``busiest_servers`` next to it.
    """
    cen = composite_centrality(Topology.first())
    cands = failure_candidates(protect_registries)
    return sorted(cands, key=lambda s: (-cen.get(s.base_station.network_switch, 0.0), s.id))[:k]


def busiest_servers(k: int, protect_registries: bool = True) -> list:
    """The ``k`` failure candidates that serve the most users under the current placement.

    A server serves a (user, application) pair when it hosts any service of the
    application. The victims depend on the policy, so this is each policy's own
    worst case by load.
    """
    served = dict.fromkeys(failure_candidates(protect_registries), 0)
    for app in Application.all():
        for host in {planned_host(svc) for svc in app.services}:
            if host in served:
                served[host] += len(app.users)
    return sorted(served, key=lambda s: (-served[s], s.id))[:k]


def neighbourhood_sites(rng: random.Random, hops: int = 1, protect_registries: bool = True) -> set:
    """Every site within ``hops`` of a random base station, with or without a server.

    The centre is drawn from all sites. Sites with a protected registry host are
    left out.
    """
    centre = rng.choice(sorted(BaseStation.all(), key=lambda b: b.id))
    near = nx.single_source_shortest_path_length(Topology.first(), centre.network_switch, cutoff=hops)
    spared = sites_of(registry_hosts()) if protect_registries else set()
    return {sw.base_station for sw in near} - spared


def region_servers(rng: random.Random, hops: int = 1) -> list:
    """Servers within ``hops`` of a random base station that hosts a failure candidate.

    The neighbourhood failure of result rounds 1 to 3. Neighbouring sites without a
    server keep routing. ``neighbourhood_sites`` fails those too.
    """
    topo = Topology.first()
    cands = failure_candidates()
    if not cands:
        return []
    centre = rng.choice(sorted({s.base_station for s in cands}, key=lambda b: b.id))
    near = nx.single_source_shortest_path_length(topo, centre.network_switch, cutoff=hops)
    sites = {sw.base_station for sw in near}
    return [s for s in cands if s.base_station in sites]


def random_servers(rng: random.Random, k: int, protect_registries: bool = True) -> list:
    cands = sorted(failure_candidates(protect_registries), key=lambda s: s.id)
    return rng.sample(cands, min(k, len(cands)))


def _chain_delay(user, app, hosts: dict, delays: dict) -> float:
    delay = user.base_station.wireless_delay
    prev = user.base_station.network_switch
    for svc in app.services:
        host = hosts[svc]
        sw = host.base_station.network_switch
        if sw is not prev:
            d = delays.get(prev, {}).get(sw, INF)
            if d == INF:
                return INF
            delay += d
        prev = sw
    return delay


def site_blast_radius(failed_sites, base_delays: dict | None = None) -> dict:
    """Analytic impact of losing the given base-station sites under the current placement."""
    topo = Topology.first()
    failed_sites = set(failed_sites)
    failed_switches = {bs.network_switch for bs in failed_sites}
    failed_servers = {s for s in EdgeServer.all() if s.base_station in failed_sites}

    if base_delays is None:
        base_delays = dict(nx.all_pairs_dijkstra_path_length(topo, weight="delay"))
    after = dict(nx.all_pairs_dijkstra_path_length(surviving_graph(topo, failed_switches), weight="delay"))

    out = {"pairs_up": 0, "unservable": 0, "server_loss": 0, "path_broken": 0, "sla_broken": 0}
    for app in Application.all():
        hosts = {svc: planned_host(svc) for svc in app.services}
        if any(h is None for h in hosts.values()):
            continue
        for user in app.users:
            if user.base_station in failed_sites:
                out["unservable"] += 1
                continue
            sla = user.delay_slas[str(app.id)]
            before = _chain_delay(user, app, hosts, base_delays)
            out["pairs_up"] += 1
            if any(h in failed_servers for h in hosts.values()):
                out["server_loss"] += 1
                continue
            now = _chain_delay(user, app, hosts, after)
            if now == INF:
                out["path_broken"] += 1
            elif now > sla >= before:
                out["sla_broken"] += 1
    broken = out["server_loss"] + out["path_broken"] + out["sla_broken"]
    out["blast_radius"] = broken / out["pairs_up"] if out["pairs_up"] else 0.0
    # the same count as a share of all pairs, comparable when policies lose different sites
    pairs = out["pairs_up"] + out["unservable"]
    out["blast_radius_all"] = broken / pairs if pairs else 0.0
    out["services_lost"] = sum(1 for s in Service.all() if planned_host(s) in failed_servers)
    out["failed_servers"] = len(failed_servers)
    return out


def sites_of(servers) -> set:
    return {s.base_station for s in servers}


def inject_server_failure(servers) -> list:
    """Mark ``servers`` unavailable and take their services down.

    * A service hosted on a failed server and not moving loses its host and must be
      placed again by the policy.
    * A service moving away from a failed server keeps its migration and is down
      until that migration finishes.
    * A migration into a failed server is cancelled and its reservation released.
    * A registry on a failed server stops serving layers. Downloads from it start
      again from another registry, or wait until one is back.

    Returns the services that lost their host.
    """
    failed = set(servers)
    lost = []
    for server in failed:
        server.available = False
        for layer in server.waiting_queue:
            server.disk_demand -= layer.size
        server.waiting_queue = []
        for registry in server.container_registries:
            # detached, because EdgeSimPy sets ``available`` back to True on the next step
            registry.server = None
    if any(server.container_registries for server in failed):
        _restart_downloads(failed)
        _hold_or_resume_downloads()
    for svc in Service.all():
        m = last_migration(svc)
        moving = in_flight(svc)
        if moving and m["target"] in failed:
            target = m["target"]
            target.cpu_demand -= svc.cpu_demand
            target.memory_demand -= svc.memory_demand
            target.ongoing_migrations -= 1
            if svc.server is not None:
                svc.server.ongoing_migrations -= 1
            svc._Service__migrations.pop()
            svc.being_provisioned = False
            if svc.server is None:
                lost.append(svc)
            elif svc.server in failed:
                _drop(svc)
                lost.append(svc)
        elif svc.server in failed:
            if moving:
                svc._available = False
            else:
                _drop(svc)
                lost.append(svc)
    return lost


def restore_servers(servers) -> None:
    """Bring failed servers back, empty, with their registries and downloaded layers."""
    for server in servers:
        server.available = True
        for registry in server.container_registries:
            registry.server = server
    _hold_or_resume_downloads()


def fail_sites(sites) -> list:
    """Take whole sites down: their switches stop routing and their servers fail."""
    topo = Topology.first()
    topo._cei_failed_switches = failed_switches(topo) | {bs.network_switch for bs in sites}
    return inject_server_failure([s for s in EdgeServer.all() if s.base_station in sites])


def restore_sites(sites) -> None:
    """Undo ``fail_sites``."""
    topo = Topology.first()
    topo._cei_failed_switches = failed_switches(topo) - {bs.network_switch for bs in sites}
    restore_servers([s for s in EdgeServer.all() if s.base_station in sites])


def _restart_downloads(failed):
    """Stop layer downloads served by a failed registry host and queue the layers again."""
    topo = Topology.first()
    for target in EdgeServer.all():
        for flow in [f for f in target.download_queue if f.source in failed]:
            for u, v in zip(flow.path, flow.path[1:]):
                topo[u][v]["active_flows"].remove(flow)
            flow.status = "cancelled"
            target.download_queue.remove(flow)
            layer = flow.metadata["object"]
            if target.available:
                target.waiting_queue.append(layer)
            else:
                target.disk_demand -= layer.size


def _hold_or_resume_downloads():
    """Pause all layer downloads while a layer has no working registry.

    EdgeSimPy raises an error when it starts a download that no registry can serve.
    """
    known, live = set(), set()
    for host in registry_hosts():
        layers = {layer.digest for layer in host.container_layers}
        known |= layers
        if host.available:
            live |= layers
    for server in EdgeServer.all():
        if known - live:
            if not hasattr(server, "_cei_downloads"):
                server._cei_downloads = server.max_concurrent_layer_downloads
                server.max_concurrent_layer_downloads = 0
        elif hasattr(server, "_cei_downloads"):
            server.max_concurrent_layer_downloads = server._cei_downloads
            del server._cei_downloads


def _drop(svc):
    server = svc.server
    server.cpu_demand -= svc.cpu_demand
    server.memory_demand -= svc.memory_demand
    if svc in server.services:
        server.services.remove(svc)
    svc.server = None
    svc._available = False
    svc.being_provisioned = False


def base_station_count() -> int:
    return BaseStation.count()
