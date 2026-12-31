# Results of rounds 1 to 3

These are the original results, kept for the record. Round 4 replaced the main comparisons. See the [README](../README.md#results). The text below is unchanged from the README of 30 December 2026, so "the numbers below" and "the rerun" refer to that date.

To reproduce the policies used here, set `whole_chain=False` on the CEI and SLA-filtered policies and use `LatencyAwarePlacement` as the latency baseline.

> **Correction, 30 December 2026.** Some of the comparisons below are biased. Mark Colley (UCL) pointed out the first two problems, and checking them turned up the third.
>
> - **Baseline.** `LatencyAwarePlacement` re-plans one service at a time, while CEI moves whole chains. Part of CEI's advantage comes from this and has nothing to do with criticality. Against a baseline that moves whole chains, expect smaller gains on the generated maps. The 6% gain on the real networks may disappear.
> - **Central failure.** The servers that fail are ranked by the same centrality that least-central placement avoids, so this test favours that rule. It also favours CEI over latency-aware placement, because CEI uses the same centrality. In a small check where the servers with the most users failed, CEI hit fewer users than least-central on the generated maps, with no clear difference on the real networks.
> - **Migration.** When a target server fills up, part of a chain can stay behind. This affects every policy that uses the shared placement loop, so any of the results for those policies may change. The code now moves a chain completely or not at all, but these results predate that fix.
>
> The numbers below are the original ones. The main comparisons will be rerun on new seeds, and the analysis plan will be published first.

Three rounds, about 26,300 simulations in all (including a superseded first pass of round 1). Every comparison is paired by scenario and given as the change with a 95% CI. "Central failure" means the most central 20% of servers fail, rounded up: 4 of 16 (25%) on the generated maps and 3 to 6 servers (20–27%) on the real networks. "Random failure" means the same number of randomly chosen servers fail together. Servers that host a container registry never fail in these tests.

## Against latency-aware placement

Latency-aware placement puts each service on the server that gives its application the lowest delay. Like CEI, it moves an application only after it misses its SLA. See the correction above before using these numbers. Round 2 used 100 new generated scenarios per topology and 28 real operator networks from the Internet Topology Zoo:

| | Barabási–Albert, 49 sites | Hexagonal mesh, 49 sites | 28 real networks |
|---|---|---|---|
| Users hit by a central failure | −29% (−32% to −25%) | −20% (−24% to −16%) | −6% (−8% to −4%), better in 26 of 28 |
| Users hit by a random failure | −9% | −7% | −1%, not significant |
| SLA violations | −73% | −76% | −51% |
| Mean delay | −2% | −4% | −5% |
| Power, servers on | −2% | −1% | −1% |
| Power, idle servers off | −1%, not significant | −1%, not significant | **+3%** |
| Migrations | −75% | **+28%** | **+100%** |

## Against SLA filter + least-central

In these central and random failure tests, this rule matches or beats every CEI variant on users hit. The central test favours it, as the correction above explains. It places each application on the least central server that meets its SLA, using this package's SLA filter and chain units. Change for CEI (BA / hex / real networks; n.s. = not significant):

| CEI variant | Users hit, central failure | Users hit, random failure | SLA violations | Mean delay | Power, servers on | Power, idle off |
|---|---|---|---|---|---|---|
| Untiered (default) | +125% / +109% / +15% | +6% / +5% / −0.5% n.s. | +166% / +8% n.s. / +23% | −4% / −5% / −2% | −4% / −3% / −2.5% | +10% / +1% / +2% |
| `centrality_bands=3` | +11% / +9% / +2% n.s. | +2% / +2% / +1% n.s. | −9% n.s. / +33% / +6% n.s. | about 0 | −1% / −2% / −2% | about 0 / about 0 / −1% |
| `centrality_bands=8` | +3% n.s. / +7% / +2% | about 0 | n.s. | about 0 | −0.4% / −0.7% / −0.8% | about 0 / −1% / −1% |
| `centrality_bands=16` | 0% / +2% n.s. / 0% | about 0 | n.s. | about 0 | about 0 | about 0 |

The same holds outside the main scenarios: with 2–10 ms links untiered CEI hits 87% (BA) and 63% (hex) more users in a central failure than least-central, and 50% more at 225 sites.

## Governance tiers (round 3)

`centrality_bands=k` uses CEI's governance term as hard tiers. Each chain goes to the least central of k centrality tiers that can host it within its SLA, and the CEI objective chooses within the tier.

- 3 tiers was chosen on development seeds and tested once on fresh seeds. It came within the 5% non-inferiority margin of least-central on the real networks (about 2% worse), but not on the generated maps. It uses less power, and its delay is no lower.
- 8 and 16 tiers were added after that test, on another set of fresh seeds. 16 tiers had no development run. Their non-inferiority tests, written down before those runs but not publicly registered, were not met.
- 16 tiers reproduces least-central's ordering (identical central-failure results in 97 of 100 BA scenarios, and 37 of 100 on the hexagonal mesh, where equally central servers break ties differently), so it is a sanity check, not a method.

## Which policy to use

These recommendations are provisional until the rerun.

- For the lowest exposure to failures of central sites, use `SLAFilteredPlacement(rule="least_central")`. This may not hold when the busiest servers fail.
- `CriticalityAwarePlacement(centrality_bands=3)` is about 2% worse than that on real-network-like topologies and 9–11% worse on the generated maps, for 1–2% less power with servers on.
- The untiered objective has 2–5% lower delay and up to 4% less power than least-central, but many more users are hit when central sites fail.
- In the round-1 sweep, λ = 0.9 was at least as good as the default λ = 0.35 everywhere, and significantly better on random-failure reach (by 6–9%) and power (by 5–8%). It has not been tested on fresh seeds.

## Where the advantage over latency-aware placement holds

The comparisons with latency-aware placement in this section use the original baseline and need to be rerun.

- It holds with link delays of 2–10 ms, with stateful services and on a 225-site map. Against least-central it does not hold in any of these.
- It does not shrink when user demand follows centrality, up to ρ = 0.81 on the hexagonal mesh and 0.57 on the Barabási–Albert maps. These runs use single-service applications, so the chain problems do not affect them. The Milan study's regime, ρ = 0.95 against demand-based k-median placement, was not reached.
- It grows with SLA slack and shrinks with load. At about 90% CPU load on the hexagonal mesh it is gone.
- If idle servers could be switched off, first-fit would draw about 13% less power than CEI on the generated maps and 9% less on the real networks, but 10–27% of its user-application steps miss the SLA.
