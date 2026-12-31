# Round 4 analysis plan

**Status: final.** This plan was published before any round 4 run started. Later changes go in the change log at the end, with the date and the reason.

## Why there is a round 4

Mark Colley (UCL) reviewed the repository on 30 December 2026 and found two problems in the published comparisons:

- `LatencyAwarePlacement` re-plans one service at a time, while CEI moves whole chains. Part of CEI's advantage came from that difference.
- The "central failure" test ranks servers by the same centrality that least-central placement avoids, so it favours that rule.

Checking these turned up a third problem. The old migration step could leave part of a chain behind when the target server filled up. The code was fixed in pull request #7. Round 4 repeats the main comparisons with the fixed code, a fair latency baseline and a second worst-case failure.

## What I have already seen

This is not a blind test. Before writing this plan I ran small pilots on seeds from earlier rounds: 20 maps per generated topology and one run on each of the 28 real networks. They used an earlier version of the fix that never split a chain. The table shows the change in the share of all users hit, which is the main measure below. Negative numbers mean fewer users hit with CEI.

| CEI compared with | Failure | Barabási-Albert | Hexagonal mesh | Real networks |
|---|---|---|---|---|
| Whole-chain latency | Central | -25.2% | -9.1% | +0.7% |
| Whole-chain latency | Busiest | -6.7% | -9.7% | -7.8% |
| Whole-chain latency | Random | +1.0% | +3.0% | +5.2% |
| Least-central | Central | +125.3% | +146.8% | +10.6% |
| Least-central | Busiest | -28.6% | -19.2% | -1.7% |
| Least-central | Random | +5.7% | +7.1% | -0.7% |
| CEI without centrality | Central | -11.2% | -5.4% | +0.3% |
| CEI without centrality | Busiest | +1.0% | -3.4% | -1.5% |
| CEI without centrality | Random | +1.5% | +4.5% | +2.0% |

These samples are too small to draw conclusions from.

I expect CEI to lose some of the main tests below. They are included for that reason.

## Questions

1. Does CEI hit fewer users than a latency-aware policy that also moves whole chains?
2. Does CEI beat least-central placement when the busiest servers fail, and by how much does it lose when the central ones fail?
3. Does the centrality term add anything? This compares CEI with the same policy at `g=0`.

## Scenarios

| Family | Scenarios | Unit of analysis |
|---|---|---|
| Barabási-Albert, 49 sites, 16 servers, 24 users | seeds 401-500 | seed (100) |
| Hexagonal mesh, 49 sites, 16 servers, 24 users | seeds 401-500 | seed (100) |
| 28 Internet Topology Zoo networks | seeds 31-40 on each | network (28), after averaging its 10 seeds |

No run in rounds 1 to 3 used these seeds. I built some of these maps once to check where the container registries sit, but simulated none of them. The 28 networks themselves are not new. Earlier rounds used all of them, including to choose the 3-tier CEI variant.

The networks are Arnes, Bellcanada, Carnet, Cernet, Cesnet201006, Chinanet, Dfn, Forthnet, Garr201201, Geant2012, Grnet, Intellifiber, Ion, Iris, Latnet, Missouri, Ntelos, Oteglobe, RedBestel, Renater2010, Sinet, Surfnet, Syringa, Tinet, Tw, Ulaknet, Uninett2011 and Uunet.

Each run lasts 1,200 one-second steps. Measurement starts at step 300, and servers fail at step 900. Users hit are computed every 50 steps from step 300 to step 850 and averaged.

## Policies

| Name in `simulate` | Policy |
|---|---|
| `cei` | CEI with default weights |
| `latency_chain` | Lowest delay, whole chains |
| `sla_least_central` | Least central server that meets the SLA |
| `cei_no_centrality` | CEI with `g=0` |
| `sla_balanced` | Most free CPU among servers that meet the SLA |
| `cei:centrality_bands=3` | CEI with 3 centrality tiers |
| `latency_aware` | The old latency baseline, to show how much the baseline change matters |

## Failures

About 20% of servers fail, rounded up. That is 4 of 16 (25%) on the generated maps and 20-27% on the real networks.

- **Central:** the servers at the most central sites.
- **Busiest:** the servers that serve the most users under the policy being tested. Each policy faces its own worst case by load.
- **Random:** randomly chosen servers, the same ones for every policy.
- **Neighbourhood (secondary):** a random site and every site one hop away, including sites without a server.

Servers that host a container registry are spared, except in the registry runs below.

## Main measure and tests

The main measure is **the share of all users hit** (`central_`, `busiest_` and `random_blast_radius_all`). A user is hit when their application loses a service, becomes unreachable, or newly misses its delay SLA. Users whose own site failed are not counted as hit, but they stay in the total. This matters for the busiest-server failure, where each policy loses different sites.

There are 27 main tests: CEI against `latency_chain`, `sla_least_central` and `cei_no_centrality`, for central, busiest and random failure, in each of the three families. All are two-sided.

For each test I will report the relative change in the mean with a 95% paired bootstrap interval (10,000 samples), the mean difference with a 95% t-interval, and a Wilcoxon signed-rank p-value. The p-values are Holm-corrected across all 27 tests.

How a result will be described:

- **A difference:** the corrected p-value is below 0.05 and both intervals exclude zero.
- **Practically the same:** there is no difference by that rule, and the whole bootstrap interval lies between -5% and +5%.
- **Unclear:** anything else, reported with its interval.

No overall winner will be named. Results will be given for each failure type and family, and all 27 will be in the README whether they favour CEI or not.

## Expected precision

These are the smallest differences each test should detect with 80% power, at the strictest Holm level (0.05/27). They come from the spread in the pilots and in round 2, so they are approximate.

| CEI compared with | Central | Busiest | Random |
|---|---|---|---|
| Whole-chain latency, generated maps | 8% | 4% | 3-4% |
| CEI without centrality, generated maps | 7% | 4-5% | 3-4% |
| Least-central, generated maps | 50-61% | 5% | 5-7% |
| Any of the three, real networks | 3-7% | 16-18% or better | 2-4% |

The central test against least-central is imprecise because so few users are hit under that rule. The pilot differences there were over 100%. The real-network figures for central and random failure come from round 2, which used the old latency baseline. The real-network figures for busiest servers come from one run per network, so ten runs should do better.

## Secondary results

These are reported with uncorrected 95% intervals and labelled as secondary:

- all other policy comparisons, including `latency_chain` against `latency_aware`
- users hit among those whose own site is still up, which is the measure used in earlier rounds
- neighbourhood failure, and central and random failure of 10%, 30% and 40% of servers
- SLA violations in percentage points, mean delay, power and migrations
- recovery after the failure: the share of runs that recover by the end, and recovery time with unrecovered runs counted up to the end of the run

## Runs

| Part | Design | Runs |
|---|---|---|
| Main | 480 scenarios, 7 policies, central and busiest servers failing during the run | 6,720 |
| Registry and repair | 480 scenarios, 3 policies, 2 settings | 2,880 |
| Sensitivity | 550 scenarios, 3 policies, central servers failing during the run | 1,650 |
| **Total** | | **11,250** |

**Registry and repair** uses `cei`, `latency_chain` and `sla_least_central`, with the busiest servers failing during the run. One setting lets registry hosts fail. The other brings the failed servers back after 120 seconds. That time was chosen to fit in the 300 seconds simulated after the failure. It is not an estimate of real repair times.

**Sensitivity** uses the same three policies. It covers both generated topologies with seeds 401-430 and one change at a time:

- 12, 18, 30 or 36 users
- delay SLAs of 15 and 25 ms, or 45 and 90 ms
- link delays drawn from 2 to 10 ms
- 64 single-service users whose positions either ignore centrality or follow it strongly (k = 0 and k = 8)

It also includes a 225-site hexagonal mesh with seeds 401-410. All sensitivity results are exploratory.

## Rules

- No scenario, seed, network or policy will be dropped or added after seeing results.
- Runs that fail with an error will be counted and reported. If a bug has to be fixed, every affected run will be repeated on the same seeds and the change logged below.
- The main runs measure users hit before the failure, so both failure modes must give identical values. Any mismatch will be reported.
- Any analysis not described here will be labelled as added afterwards.

## Software and files

The runs use EdgeSimPy at commit 76eb5ea and this package at the commit that contains the final plan. The driver (`round4.py`) and the analysis script (`analyze_round4.py`) are in this folder and were committed before the first run. The per-run results will be published with the analysis.

## Limits

- Everything is simulated, and the servers, applications and movement patterns are synthetic. The real networks supply only the site locations and links.
- In a neighbourhood failure during a run, container downloads can still pass through failed switches, because EdgeSimPy does its own routing.
- The failure sizes and times are choices, not estimates from outage data.

## Change log

- **30 December 2026, after the runs:** `analyze_round4.py` left out some of the secondary policy comparisons promised above. It now covers every pair of policies. The main tests and the secondary results it had already produced are unchanged.
- **30 December 2026, after the runs:** two comparisons were added to the README. One also counts users whose own site failed, because each policy loses different sites when the busiest servers fail (`added_afterwards.csv`). The other compares random failures when registry hosts can fail too. Both are labelled as added afterwards.
