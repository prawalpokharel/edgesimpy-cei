import copy
import random

import numpy as np

from edge_sim_py import Simulator
from edge_sim_py.components import Application, EdgeServer, Service, Topology, User

from edgesimpy_cei.failures import (
    central_servers,
    failure_candidates,
    inject_server_failure,
    registry_hosts,
    site_blast_radius,
    sites_of,
)
from edgesimpy_cei.policy import LatencyAwarePlacement


def start(dataset, steps=40, seed=1):
    random.seed(seed)
    np.random.seed(seed)
    policy = LatencyAwarePlacement()
    sim = Simulator(
        tick_duration=1,
        tick_unit="seconds",
        stopping_criterion=lambda m: m.schedule.steps == steps,
        resource_management_algorithm=policy,
        dump_interval=float("inf"),
    )
    sim.monitor = lambda: None
    sim.initialize(input_file=copy.deepcopy(dataset))
    sim.run_model()
    return sim, policy


def test_registry_hosts_never_fail(sample2):
    start(sample2)
    protected = registry_hosts()
    assert protected
    assert not protected & set(failure_candidates())
    assert not protected & set(central_servers(3))


def test_blast_radius_counts_server_loss(sample2):
    start(sample2)
    hosts = {s.server for s in Service.all()}
    victim = sorted((h for h in hosts if h in failure_candidates()), key=lambda s: s.id)[0]
    users_on_victim_site = {u for u in User.all() if u.base_station is victim.base_station}
    expected = 0
    for app in Application.all():
        if any(s.server is victim for s in app.services):
            expected += sum(1 for u in app.users if u not in users_on_victim_site)
    out = site_blast_radius(sites_of([victim]))
    assert out["server_loss"] == expected
    assert out["services_lost"] == sum(1 for s in Service.all() if s.server is victim)
    assert 0.0 <= out["blast_radius"] <= 1.0


def test_blast_radius_does_not_add_topology_agents(sample2):
    start(sample2)
    before = len(Topology.all())
    site_blast_radius(sites_of(failure_candidates()[:2]))
    assert len(Topology.all()) == before == 1


def test_injected_failure_releases_demand_and_policy_recovers(sample2):
    sim, policy = start(sample2, steps=40)
    hosts = sorted({s.server for s in Service.all() if s.server in failure_candidates()}, key=lambda s: s.id)
    victim = hosts[0]
    on_victim = [s for s in Service.all() if s.server is victim]
    lost = inject_server_failure([victim])
    assert set(lost) == set(on_victim)
    assert victim.available is False
    assert victim.cpu_demand == 0 and victim.services == []
    assert all(s.server is None and not s._available for s in lost)

    sim.stopping_criterion = lambda m: m.schedule.steps == 140
    sim.running = True
    sim.run_model()
    assert all(s.server is not None and s.server is not victim and s._available for s in Service.all())
    assert all(s.server.available for s in Service.all())


def test_pre_failure_migrations_do_not_depend_on_the_failure(sample2):
    # worst-fit keeps migrating, so some migrations are in flight when servers fail;
    # cancelling them must not change the pre-failure count
    from edgesimpy_cei.runner import simulate
    from edgesimpy_cei.scenarios import build_scenario

    data = build_scenario(seed=2, sample_dataset=sample2, grid=(5, 5), n_servers=8, n_users=8)
    runs = [simulate(data, "worst_fit", seed=2, horizon=400, fail_step=300, warmup=100, failure_mode=m) for m in ("central", "region")]
    assert runs[0]["migrations"] == runs[1]["migrations"]
    assert any(r["migrations_cancelled_at_failure"] > 0 for r in runs)


def scenario(sample2, seed=2, topology="hex"):
    from edgesimpy_cei.scenarios import build_scenario

    data = build_scenario(seed=seed, sample_dataset=sample2, topology=topology, grid=(5, 5), n_servers=12, n_users=8)
    # EdgeSimPy never finishes a placement on a server that holds two registries (it has every layer twice)
    assert len({r["relationships"]["server"]["id"] for r in data["ContainerRegistry"]}) == 2
    return data


def test_busiest_servers_are_the_ones_serving_the_most_users(sample2):
    from edgesimpy_cei.failures import busiest_servers

    start(scenario(sample2), steps=60)
    served = {s: sum(len(a.users) for a in Application.all() if any(v.server is s for v in a.services)) for s in failure_candidates()}
    top = busiest_servers(3)
    assert len(top) == 3
    assert min(served[s] for s in top) >= max(v for s, v in served.items() if s not in top)
    assert not registry_hosts() & set(top)
    assert set(busiest_servers(12, protect_registries=False)) == set(EdgeServer.all())


def test_neighbourhood_includes_sites_without_a_server(sample2):
    from edgesimpy_cei.failures import neighbourhood_sites

    start(scenario(sample2), steps=5)
    topo = Topology.first()
    spared = sites_of(registry_hosts())
    empty = 0
    for seed in range(20):
        sites = neighbourhood_sites(random.Random(seed))
        assert not sites & spared
        empty += sum(1 for b in sites if not b.edge_servers)
        everything = neighbourhood_sites(random.Random(seed), protect_registries=False)
        # exactly one site and its direct neighbours
        assert any({b.network_switch for b in everything} == {n, *topo.neighbors(n)} for n in topo.nodes)
    assert empty > 0


def test_failed_sites_stop_routing_for_policy_until_restored(sample2):
    from edgesimpy_cei.failures import fail_sites, restore_sites

    _, policy = start(scenario(sample2), steps=30)
    site = next(s.base_station for s in failure_candidates())
    other = next(s.base_station for s in EdgeServer.all() if s.base_station is not site)
    before = policy.link_delay(other, site)
    assert before < float("inf")
    fail_sites({site})
    policy._refresh()
    assert policy.link_delay(other, site) == float("inf")
    assert all(not s.available for s in site.edge_servers)
    restore_sites({site})
    policy._refresh()
    assert policy.link_delay(other, site) == before
    assert all(s.available for s in site.edge_servers)


def test_every_failure_mode_runs_and_reports_its_size(sample2):
    from edgesimpy_cei.runner import simulate

    data = scenario(sample2)
    for mode in ("central", "busiest", "neighbourhood", "region"):
        out = simulate(data, "latency_chain", seed=2, horizon=300, fail_step=200, warmup=100, failure_mode=mode)
        assert out["failed_server_share"] == out["failed_servers"] / 12
        assert out["recovery_steps_capped"] <= 100
        assert out["recovered"] == (out["recovery_steps"] == out["recovery_steps"])
        assert 0 <= out["busiest_blast_radius_all"] <= out["busiest_blast_radius"] <= 1
    assert out["failed_sites"] >= 1


def test_servers_return_after_the_repair_time(sample2):
    from edgesimpy_cei.runner import simulate

    data = scenario(sample2)
    for mode in ("central", "neighbourhood"):
        out = simulate(data, "cei", seed=2, horizon=400, fail_step=200, warmup=100, failure_mode=mode, repair_after=50)
        assert out["repaired_at"] == 250
        assert all(s.available for s in EdgeServer.all())
        assert not getattr(Topology.first(), "_cei_failed_switches", None)
        assert all(s.server is not None and s._available for s in Service.all())


def test_all_registries_down_pauses_downloads_until_repair(sample2):
    from edge_sim_py.components import ContainerRegistry

    from edgesimpy_cei.failures import restore_servers

    sim, _ = start(scenario(sample2), steps=300)
    assert all(s._available for s in Service.all())
    hosts = registry_hosts()
    limits = {s: s.max_concurrent_layer_downloads for s in EdgeServer.all()}
    # also fail every server in use, so services need layers on new servers
    victims = hosts | {s.server for s in Service.all()}
    assert len(victims) < 12
    inject_server_failure(victims)
    assert all(r.server is None for r in ContainerRegistry.all())
    sim.stopping_criterion = lambda m: m.schedule.steps == 360
    sim.running = True
    sim.run_model()
    # still detached: EdgeSimPy did not bring the registries back by itself
    assert all(r.server is None for r in ContainerRegistry.all())
    assert not any(s.download_queue for s in EdgeServer.all() if s.available)
    restore_servers(victims)
    assert {r.server for r in ContainerRegistry.all()} == hosts
    assert {s: s.max_concurrent_layer_downloads for s in EdgeServer.all()} == limits
    sim.stopping_criterion = lambda m: m.schedule.steps == 800
    sim.running = True
    sim.run_model()
    assert all(s.server is not None and s._available for s in Service.all())


def test_downloads_restart_from_the_surviving_registry(sample2):
    sim, _ = start(scenario(sample2), steps=3)
    flows = [(t, f) for t in EdgeServer.all() for f in t.download_queue]
    assert flows
    source = flows[0][1].source
    inject_server_failure([source])
    assert not any(f.source is source for t in EdgeServer.all() for f in t.download_queue)
    sim.stopping_criterion = lambda m: m.schedule.steps == 300
    sim.running = True
    sim.run_model()
    assert all(s.server is not None and s.server is not source and s._available for s in Service.all())


def test_unknown_failure_settings_are_rejected(sample2):
    import pytest

    from edgesimpy_cei.runner import simulate

    with pytest.raises(ValueError):
        simulate(sample2, "cei", seed=1, failure_mode="nope")
    with pytest.raises(ValueError):
        simulate(sample2, "cei", seed=1, repair_after=0)
