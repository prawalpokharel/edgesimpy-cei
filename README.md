# edgesimpy-cei

Criticality-aware service placement for [EdgeSimPy](https://github.com/EdgeSimPy/EdgeSimPy),
the Python edge computing simulator of Souza, Ferreto and Calheiros (FGCS 2023).

The policy scores every edge server with the Centrality-Entropy Index (CEI) and places
applications where they meet their delay SLA while keeping load spread out and off the
servers whose loss would hurt most. It plugs into EdgeSimPy as an ordinary
`resource_management_algorithm`, so no EdgeSimPy code changes.

## Install

```bash
pip install "git+https://github.com/EdgeSimPy/EdgeSimPy.git@76eb5ea"
pip install -e .
```

Tested with Python 3.12, EdgeSimPy at commit `76eb5ea` (10 Jun 2025), Mesa 1.2.1 and NetworkX 3.4.2.

## Use

```python
from edge_sim_py import Simulator
from edgesimpy_cei import CriticalityAwarePlacement

policy = CriticalityAwarePlacement(lam=0.35, g=0.5)
sim = Simulator(
    tick_duration=1,
    tick_unit="seconds",
    stopping_criterion=lambda model: model.schedule.steps == 600,
    resource_management_algorithm=policy,
)
sim.initialize(input_file="https://raw.githubusercontent.com/EdgeSimPy/edgesimpy-tutorials/master/datasets/sample_dataset2.json")
sim.run_model()
print(policy.scores())  # latest score of every server and its parts
```

`notebooks/tutorial.ipynb` walks through a full comparison on a generated 49-site scenario.

## How it works

**Server score.** For server *i*, `score_i = α·C_i + β·H_i + γ·R_i`:

- *C_i* is the composite centrality of the network switch the server hangs off (0.35 PageRank, 0.30 betweenness, 0.20 degree, 0.15 closeness, divided by the largest value). It is computed on EdgeSimPy's `Topology`, which is a `networkx.Graph`.
- *H_i* is the Shannon entropy of the server's CPU utilisation over the last 60 steps.
- *R_i* is an optional operator-declared risk tier (`risk={server: value}`).

The default weights are α = 0.40, β = 0.35 and γ = 0.25.

**Host choice.** Among the servers that keep the application within its delay SLA, the policy maximises the CEI placement objective

`J = (1 − λ)·(H(p)/log n − g·Φ) − λ·E`

where *p* is each server's share of utilisation, *Φ* is the score-weighted load share and *E* is cluster power divided by maximum power, from each server's own EdgeSimPy power model. λ = 0.35 and g = 0.5 are the defaults from the IEMCON 2026 study. When no server meets the SLA, the lowest-delay server is used.

**Chains move as units.** An EdgeSimPy application is up only when every service in its chain is up, so a chain split over three servers is exposed to three failures. The policy looks for one server with room for the whole chain. It splits a chain only when no such server meets the SLA and a split has a lower delay. After a failure, lost services are placed one by one if part of the chain is still up. Applications are spread across servers. The services of one application are not.

**Migration.** When an application misses its SLA (for example because its user moved) and every service in it has been still for 10 steps, the chain is re-planned and the services whose host changes are migrated, if the new plan lowers the delay. Room is checked for every service first, so either all planned moves start or none do. `WholeChainLatencyPlacement` uses the same loop and picks the lowest-delay host, so it differs from CEI only in how it ranks hosts.

**Earlier behaviour.** Rounds 1 to 3 used an older migration step, which could leave part of a chain behind, and `LatencyAwarePlacement`, which chooses a host for each service separately. `whole_chain=False` restores that step for the CEI and SLA-filtered policies (`cei:whole_chain=false` in `simulate`).

## What else is in the package

| Module | Contents |
|---|---|
| `baselines` | First-fit (the placement tutorial), best-fit (the dataset generator's rule), worst-fit with migration (the migration tutorial) |
| `policy` | Besides the CEI policy: `WholeChainLatencyPlacement` (`latency_chain` in `simulate`), the older `LatencyAwarePlacement`, and `SLAFilteredPlacement` with `rule="balanced"` or `rule="least_central"`, which share the CEI policy's SLA filter and chain units |
| `mobility` | `central_pathway`: Pathway mobility with destinations drawn in proportion to centrality^k |
| `failures` | Correlated failures: the most central servers, the servers with the most users, a site and all its neighbours, random servers. Registry hosts are spared unless you let them fail, and failed servers can return after a repair time. Analytic blast radius under the current placement, and dynamic failure injection during a run |
| `evaluation` | A policy-agnostic harness that measures SLA violations, delay, power, migrations, failure snapshots and recovery the same way for every policy |
| `screening` | `screen()`: the correlation between site centrality and the number of users. When it is high, centrality only repeats demand and a structure-aware policy has little to add |
| `scenarios` | Larger scenarios built with EdgeSimPy's own dataset generator (hexagonal grid, hexagonal mesh or Barabási–Albert topology, its six server models), and `build_graph_scenario` for any geocoded network graph, such as an Internet Topology Zoo map |

`examples/failure_aware_tutorial_maps.py` compares least-central, closest-server and first-fit placement on ten generated 49-site maps under central, neighbourhood and single-site failures, with 25/45 ms and 15/25 ms delay SLAs.

## Results

> **Updated after a correction.** Mark Colley (UCL) pointed out in December 2026 that the earlier latency baseline was too weak and that the central-failure test favours least-central placement. Checking this also turned up a migration bug. The baseline and the bug are fixed, a busiest-server failure test was added, and the main comparisons were rerun on new seeds (round 4). The analysis plan was [published before the runs](experiments/ROUND4_PLAN.md). The earlier results and the full correction are in [ROUNDS_1_TO_3.md](experiments/ROUNDS_1_TO_3.md).

**In short:** no policy is best for every failure. Compared with a latency-aware policy, fewer users are hit under CEI when the busiest servers fail, and on the generated maps when the central ones fail. More are hit when random servers fail. Least-central placement is much better than CEI when central servers fail, and worse when the busiest ones do.

Round 4 has 11,250 simulations. The main comparison uses 100 new scenarios for each generated topology and 10 new seeds on each of 28 real operator networks from the Internet Topology Zoo. All runs finished without errors.

### Users hit when servers fail

About 20% of the servers fail together: 4 of 16 on the generated maps and 20–27% on the real networks. "Busiest" means the servers with the most users under the policy being tested. Servers that host a container registry are spared.

A user is hit when their application loses a service, can no longer be reached, or newly misses its delay SLA. I compute this from the placement every 50 seconds from second 300 to second 850, before the servers fail at second 900, by removing the failed servers and the network switches at their sites. Users at a failed site are not counted as hit, because no placement could serve them, but they stay in the total.

The table shows the change in the share of all users hit when CEI is used, with a 95% interval. Negative is better for CEI.

| CEI compared with | Servers that fail | Barabási–Albert, 49 sites | Hexagonal mesh, 49 sites | 28 real networks |
|---|---|---|---|---|
| Whole-chain latency | Central | **−19%** (−23% to −15%) | **−14%** (−18% to −9%) | −3% (−5% to −1%), unclear |
| | Busiest | **−7%** (−10% to −5%) | **−6%** (−8% to −4%) | **−14%** (−17% to −11%) |
| | Random | **+6%** (+5% to +8%) | **+4%** (+2% to +6%) | **+6%** (+5% to +8%) |
| SLA filter + least-central | Central | **+158%** (+128% to +199%) | **+94%** (+77% to +113%) | **+16%** (+13% to +20%) |
| | Busiest | **−25%** (−27% to −22%) | **−18%** (−20% to −15%) | **−10%** (−12% to −8%) |
| | Random | **+4%** (+1% to +6%) | **+4%** (+2% to +6%) | −2% (−3% to 0%), same |
| CEI without centrality (`g=0`) | Central | **−10%** (−13% to −7%) | **−8%** (−13% to −4%) | **−3%** (−5% to −1%) |
| | Busiest | 0% (−3% to +2%), same | −1% (−3% to +1%), same | **−5%** (−8% to −3%) |
| | Random | +2% (0% to +3%), same | +1% (−1% to +2%), same | **+2%** (+1% to +3%) |

Bold marks a difference after correcting for all 27 tests. "Same" means the whole interval is within ±5%. CEI hits fewer users in 12 tests and more in 9. Five are practically the same. One is unclear: its interval excludes zero, but its corrected p-value is 0.076.

- **Against whole-chain latency:** this baseline moves whole chains, as CEI does, and picks the server with the lowest delay. It hits 6–11% fewer users than the old latency baseline when central servers fail, so CEI's earlier advantage was overstated.
- **Against least-central:** the central test ranks servers by the same centrality this rule avoids, so it favours the rule. The busiest-server test favours policies that spread load, which CEI is built to do. Neither test is neutral between the two.
- **What the centrality term adds:** 3–10% fewer users hit when central servers fail, and 5% fewer on the real networks when the busiest ones fail. Otherwise it makes little or no difference, and on the real networks it is 2% worse in random failures.
- **Against plain load balancing** (`sla_balanced`, a secondary comparison): when the busiest servers fail, CEI shows no clear difference on the Barabási–Albert maps and hits 3% fewer users on the mesh and 10% fewer on the real networks. In random failures it hits 2% more users on the Barabási–Albert maps, with no clear difference elsewhere. It uses 4–7% less power.

**Added after the runs:** each policy loses different sites when the busiest servers fail, so leaving out users at failed sites affects the policies differently. Counting those users as well gives these changes for the busiest-server test:

| CEI compared with | Barabási–Albert | Hexagonal mesh | Real networks |
|---|---|---|---|
| Whole-chain latency | −16% (−19% to −13%) | −8% (−10% to −6%) | −18% (−21% to −14%) |
| SLA filter + least-central | −19% (−22% to −17%) | −11% (−13% to −9%) | −3% (−6% to −1%) |
| CEI without centrality | −6% (−9% to −4%) | −3% (−5% to −1%) | −10% (−13% to −6%) |

CEI's gains over whole-chain latency and over CEI without centrality get larger. Its gain over least-central gets smaller, and on the real networks it falls from 10% to 3%.

### Delay, power and SLA violations

These results are secondary and are not corrected for multiple tests. Values are the change with CEI, for Barabási–Albert / hexagonal mesh / real networks. "n.s." means the interval includes zero. SLA violations are in percentage points.

| CEI compared with | Mean delay | Power, servers on | Power, idle servers off | SLA violations |
|---|---|---|---|---|
| Whole-chain latency | +3% / +3% / +4% | −5% / −3% / −2% | −3% / −1% / +2% | n.s. in all three |
| SLA filter + least-central | −4% / −4% / −2% n.s. | −4% / −3% / −3% | +9% / +2% / +3% | n.s. / n.s. / +0.6 points (3.2% against 2.6%) |

The large SLA advantage reported earlier came from the old latency baseline. Against whole-chain latency there is no clear difference.

CEI makes 10% more migrations than whole-chain latency on the real networks and 11% fewer than least-central on the mesh. The other migration differences are unclear.

### Other findings

These are also secondary. The intervals are in `results/round4/secondary.csv`.

- **Neighbourhood failure** (a random site and its neighbours): compared with whole-chain latency, CEI hits 7% fewer users on the Barabási–Albert maps and 5% more on the real networks, with no clear difference on the mesh. Compared with least-central, it hits 13% and 6% more on the generated maps, with no clear difference on the real networks.
- **Recovery:** when the busiest servers fail and registry hosts can fail too, 59–61% of CEI runs have every service up again within the 300 simulated seconds. The figures are 36–54% for whole-chain latency and 40–54% for least-central. In a separate set of runs, registry hosts are spared and the failed servers return after 120 seconds. There every run recovers, and CEI recovers sooner than both.
- **Random failures with registry hosts (added after the runs):** if registry hosts can fail too, CEI is no longer clearly worse than whole-chain latency on the generated maps. On the real networks it still hits 4% more users.
- **Load and SLAs** (exploratory, 30 seeds per topology unless noted): against whole-chain latency, CEI has no clear gain in central failures at 30 or 36 users, or with 15 and 25 ms SLAs. With 12 users the gain is 39% on the Barabási–Albert maps and 26% on the mesh, but random failures then hit 20% and 14% more users. The gain in central failures holds with 18 users, looser SLAs, 2–10 ms links, 225 sites (mesh only, 10 seeds), and 64 single-service users whose demand ignores or follows centrality.
- **Three centrality tiers** (`centrality_bands=3`): 2–17% more users hit than least-central when central servers fail, but 3–6% fewer when the busiest ones fail, and 1–2% less power.

### Which policy to use

- **Central sites are the main worry:** `SLAFilteredPlacement(rule="least_central")`. `CriticalityAwarePlacement(centrality_bands=3)` comes close on the real networks and uses slightly less power.
- **Busy servers are the main worry:** `CriticalityAwarePlacement()`. On the main measure it is clearly the best of the seven policies only on the real networks, and there `centrality_bands=3` does about as well if users at failed sites are counted too. On the generated maps, CEI without centrality does about as well on the main measure, and so does plain load balancing on the Barabási–Albert maps.
- **Delay matters most:** `WholeChainLatencyPlacement()`. It also hits the fewest users in random failures on the real networks. In random failures on the generated maps, least-central does about as well.

These results come from simulations with synthetic servers, applications and movement. The real networks supply only the site locations and links. Failure sizes and times are choices, not estimates from outage data. Test the policies on your own network before relying on them.

### Data and scripts

`results/round4/` has the 27 main tests, the secondary comparisons, the comparison added afterwards and the individual runs. To repeat the analysis:

```bash
pip install pandas
gunzip -k results/round4/runs.jsonl.gz
python experiments/analyze_round4.py results/round4
```

To repeat the simulations, which took 3 hours 38 minutes on 6 cores of a laptop:

```bash
python experiments/round4.py --zoo ZOO_DIR --out results/rerun
```

`ZOO_DIR` is a folder with the `.graphml` files from github.com/mroughan/InternetTopologyZoo at commit `5111884`. The published runs used commit `12c2572` of this repository.

## Citation

If you use this package, please cite the CEI papers and EdgeSimPy:

- P. Pokharel, "Self-Tuning Governance of the Energy–Resilience Tradeoff in GPU Cluster Scheduling: A Production-Trace and Grid-Carbon Study," IEEE IEMCON 2026, Berkeley, CA. To appear in IEEE Xplore.
- P. Pokharel, "Evaluation of the CEI Framework Enterprise Cloud Governance in Multi-Tier Distributed Environments," Future Technologies Conference (FTC) 2026.
- P. S. Souza, T. Ferreto and R. N. Calheiros, "EdgeSimPy: Python-based modeling and simulation of edge computing resource management policies," Future Generation Computer Systems, 2023. doi:10.1016/j.future.2023.06.013.
- If you use the real-network scenarios: S. Knight, H. X. Nguyen, N. Falkner, R. Bowden and M. Roughan, "The Internet Topology Zoo," IEEE JSAC 29(9), 2011. The maps (CC BY 4.0) are not included; get them from github.com/mroughan/InternetTopologyZoo.

## Contributing

Contributions are welcome: bug reports, results from your own system, and pull requests. See [CONTRIBUTING.md](CONTRIBUTING.md) and the issues labelled [`good first issue`](https://github.com/prawalpokharel/edgesimpy-cei/labels/good%20first%20issue). I review pull requests within a few days.

## Licence

GPL-3.0-or-later, the same licence as EdgeSimPy, which this package imports. `tests/data/sample_dataset2.json` is copied unchanged from the EdgeSimPy tutorials repository (GPL-3.0).
