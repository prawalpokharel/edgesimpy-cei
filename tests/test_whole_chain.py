"""Whole-chain moves, on hand-built line maps where the right answer is known.

Sites sit on a line with 5 ms links and a 5 ms wireless delay.
"""

import random

import networkx as nx
import numpy as np
import pytest

from edge_sim_py import Simulator
from edge_sim_py.components import (
    Application,
    BaseStation,
    CircularDurationAndIntervalAccessPattern,
    ContainerImage,
    ContainerLayer,
    EdgeServer,
    NetworkLink,
    Service,
    Topology,
    User,
)
from edge_sim_py.components.mobility_models import pathway
from edge_sim_py.dataset_generator import create_container_registries, e5430, sample_switch, worst_fit_registries

from edgesimpy_cei.failures import sites_of
from edgesimpy_cei.policy import (
    CriticalityAwarePlacement,
    LatencyAwarePlacement,
    SLAFilteredPlacement,
    WholeChainLatencyPlacement,
    has_room,
    planned_host,
)
from edgesimpy_cei.scenarios import build_scenario, export_components, image_specs, reset_components

from test_policies import run

CHAIN_POLICIES = [
    WholeChainLatencyPlacement,
    CriticalityAwarePlacement,
    lambda: SLAFilteredPlacement(rule="balanced"),
    lambda: SLAFilteredPlacement(rule="least_central"),
]


def line_map(sample, sites, servers, user_site, chain, sla):
    """Load a line map. ``servers`` is {site: free CPU}; the registry sits on an extra full server at the far end.

    Returns the servers by site.
    """
    random.seed(0)
    np.random.seed(0)
    reset_components()
    for i in range(sites + 1):
        bs = BaseStation()
        bs.coordinates = [i, 0]
        bs.wireless_delay = 5
        bs._connect_to_network_switch(sample_switch())
    stations = BaseStation.all()
    topo = Topology()
    topo.add_nodes_from(b.network_switch for b in stations)
    for a, b in zip(stations, stations[1:]):
        u, v = a.network_switch, b.network_switch
        link = NetworkLink()
        link["topology"], link["nodes"], link["delay"], link["bandwidth"] = topo, [u, v], 5, 12.5
        topo.add_edge(u, v)
        topo._adj[u][v] = topo._adj[v][u] = link
    for site, cpu in [*servers.items(), (sites, 1)]:
        server = e5430()
        server.cpu = cpu
        stations[site]._connect_to_edge_server(server)
    images = image_specs(sample)
    spec = [{"number_of_objects": 1, "cpu_demand": 1, "memory_demand": 0,
             "images": [{"name": im["name"], "tag": im["tag"]} for im in images]}]
    worst_fit_registries(create_container_registries(images, spec), [EdgeServer.all()[-1]])
    image = next(im for im in images if im["name"] != "registry")
    app = Application()
    for cpu in chain:
        app.connect_to_service(Service(image_digest=image["digest"], label=image["name"], cpu_demand=cpu, memory_demand=1))
    user = User()
    user.mobility_model = pathway
    user._set_initial_position(coordinates=[user_site, 0], number_of_replicates=2)
    user._connect_to_application(app=app, delay_sla=sla)
    CircularDurationAndIntervalAccessPattern(user=user, app=app, start=1, duration_values=[float("inf")], interval_values=[0])
    data = export_components()
    reset_components()

    sim = Simulator(
        tick_duration=1, tick_unit="seconds", stopping_criterion=lambda m: True,
        resource_management_algorithm=lambda parameters: None, dump_interval=float("inf"),
    )
    sim.initialize(input_file=data)
    return {s.base_station.coordinates[0]: s for s in EdgeServer.all()}


def host(service, server):
    service.server, service._available = server, True
    server.services.append(service)
    server.cpu_demand += service.cpu_demand
    server.memory_demand += service.memory_demand


def decide(policy):
    """One decision step. Returns the site each service will run on."""
    policy({"current_step": 1})
    return [planned_host(s).base_station.coordinates[0] for s in Application.first().services]


def far_chain(sample):
    # the reviewer's example: chain five hops from the user, idle server one hop away on the other side
    at = line_map(sample, sites=7, servers={0: 8, 6: 8}, user_site=5, chain=[1, 1], sla=25)
    for svc in Service.all():
        host(svc, at[0])
    return at


def test_moving_one_service_raises_the_delay_and_moving_both_lowers_it(sample2):
    at = far_chain(sample2)
    policy = WholeChainLatencyPlacement()
    policy._refresh()
    app = Application.first()
    a, b = app.services
    assert policy.chain_delay(app, {a: at[0], b: at[0]}) == 30
    assert policy.chain_delay(app, {a: at[6], b: at[0]}) == 40
    assert policy.chain_delay(app, {a: at[6], b: at[6]}) == 10


def test_old_baseline_stays_on_the_distant_server(sample2):
    far_chain(sample2)
    assert decide(LatencyAwarePlacement()) == [0, 0]


@pytest.mark.parametrize("make", CHAIN_POLICIES)
def test_whole_chain_policies_move_to_the_near_server(sample2, make):
    far_chain(sample2)
    policy = make()
    assert decide(policy) == [6, 6]
    assert policy.migrations_started == 2


@pytest.mark.parametrize("make", CHAIN_POLICIES)
def test_a_split_chain_is_moved_together(sample2, make):
    at = line_map(sample2, sites=8, servers={0: 8, 1: 8, 7: 8}, user_site=6, chain=[1, 1], sla=25)
    a, b = Application.first().services
    host(a, at[1])
    host(b, at[0])
    assert decide(make()) == [7, 7]


@pytest.mark.parametrize("make", CHAIN_POLICIES)
def test_no_service_moves_when_the_chain_does_not_fit(sample2, make):
    # the near server has room for one service only, and moving that one alone would raise the delay
    at = line_map(sample2, sites=7, servers={0: 8, 6: 2}, user_site=5, chain=[2, 2], sla=25)
    for svc in Service.all():
        host(svc, at[0])
    policy = make()
    assert decide(policy) == [0, 0]
    assert policy.migrations_started == 0
    assert at[6].cpu_demand == 0


@pytest.mark.parametrize("make", CHAIN_POLICIES)
def test_a_chain_is_split_only_when_that_lowers_the_delay(sample2, make):
    # no near server takes both services, but one on each of two near servers beats the distant one
    at = line_map(sample2, sites=9, servers={0: 8, 7: 2, 8: 2}, user_site=6, chain=[2, 2], sla=25)
    for svc in Service.all():
        host(svc, at[0])
    assert sorted(decide(make())) == [7, 8]


def test_latency_ties_go_to_the_server_with_more_free_cpu(sample2):
    line_map(sample2, sites=5, servers={1: 4, 3: 8}, user_site=2, chain=[1, 1], sla=25)
    assert decide(WholeChainLatencyPlacement()) == [3, 3]


def test_room_counts_shared_layers_once_and_ignores_services_already_there(sample2):
    at = line_map(sample2, sites=3, servers={0: 2, 1: 4}, user_site=0, chain=[2, 2], sla=25)
    a, b = Application.first().services
    layers = {layer.digest: layer.size for layer in ContainerLayer.all()}
    need = sum(layers[d] for d in ContainerImage.find_by("digest", a.image_digest).layers_digests)
    at[1].disk = need
    assert has_room(at[1], [a, b])
    at[1].disk = need - 1
    assert not has_room(at[1], [a, b])
    assert not has_room(at[0], [a, b])
    host(a, at[0])
    assert has_room(at[0], [a])
    assert not has_room(at[0], [a, b])


@pytest.mark.parametrize("make", CHAIN_POLICIES)
@pytest.mark.parametrize("topology", ["hex", "ba"])
def test_every_started_plan_is_complete_and_lowers_the_delay(sample2, make, topology):
    # loaded maps with moving users: check each re-plan as it happens
    seen = {"moves": 0}
    policy = make()
    plan_chain = policy.plan_chain
    step = policy.__call__

    def spy(app):
        plan = plan_chain(app)
        spy.plans[app] = (plan, policy.chain_delay(app, policy.current_hosts(app)))
        return plan

    policy.plan_chain = spy

    def checked(parameters):
        spy.plans = {}
        started = policy.migrations_started
        before = {svc: planned_host(svc) for svc in Service.all()}
        step(parameters)
        moved = {svc.application for svc in Service.all() if before[svc] not in (None, planned_host(svc))}
        for app in moved:
            plan, delay = spy.plans[app]
            assert policy.current_hosts(app) == plan
            assert policy.chain_delay(app, plan) < delay
        seen["moves"] += policy.migrations_started - started
        for server in EdgeServer.all():
            assert server.cpu_demand <= server.cpu and server.memory_demand <= server.memory
            assert server.disk_demand <= server.disk

    data = build_scenario(seed=3, sample_dataset=sample2, topology=topology, grid=(5, 5), n_servers=12, n_users=20, slas=(15, 25))
    run(data, checked, 400)
    assert seen["moves"] > 0


def test_line_map_is_a_line(sample2):
    at = line_map(sample2, sites=3, servers={0: 2}, user_site=0, chain=[1], sla=25)
    assert nx.diameter(nx.Graph(Topology.first().edges())) == 3
    assert len(sites_of(at.values())) == 2
