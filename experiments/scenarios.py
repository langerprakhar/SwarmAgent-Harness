"""Scenario sets.  Held-out scenarios were written down and committed before any was run."""
from sharewave.sim.world import Scenario

BASE = dict(change_rate=0.3, dep_density=3.5)

DEV = {
    "D1_churn_b5": Scenario("dev", **BASE, coord_budget=0.05),
    "D2_churn_b2": Scenario("dev", **BASE, coord_budget=0.02),
    "D3_mixed_open": Scenario("dev"),
    "D4_costly_b5": Scenario("dev", **BASE, refresh_base=6.0, verify=1.5, coord_budget=0.05),
    "D5_high_churn": Scenario("dev", change_rate=0.6, dep_density=4.0, coord_budget=0.08),
}

HELDOUT = {
    # structure shifts
    "H1_small_team_slow_notices": Scenario("held", n_agents=3, delay=8.0, change_rate=0.25, dep_density=3.0,
                                           coord_budget=0.04),
    "H2_large_team": Scenario("held", n_agents=12, n_tasks=80, change_rate=0.4, dep_density=3.0, coord_budget=0.04),
    "H3_dense_dependencies": Scenario("held", change_rate=0.3, dep_density=6.0, coord_budget=0.05),
    # information-quality shifts
    "H4_noisy_metadata": Scenario("held", **BASE, misreport=0.35, scan_recall=0.4, scan_false=0.4, undeclared=0.4,
                                  coord_budget=0.05),
    "H5_harm_shifts_midway": Scenario("held", **BASE, shift_at=0.4, coord_budget=0.05,
                                      harm_after=(0.0, 0.10, 0.60, 0.40, 0.20, 0.50)),
    # stale information is mostly harmless / mostly harmful / open budget with dear verification
    "H6_stale_mostly_harmless": Scenario("held", **BASE, coord_budget=0.05,
                                         harm_ref=(0.0, 0.0, 0.01, 0.01, 0.08, 0.10),
                                         harm_unref=(0.0, 0.0, 0.0, 0.0, 0.01, 0.01)),
    "H7_stale_mostly_harmful": Scenario("held", **BASE, coord_budget=0.05,
                                        harm_ref=(0.05, 0.3, 0.7, 0.6, 0.95, 0.98),
                                        harm_unref=(0.0, 0.1, 0.4, 0.3, 0.6, 0.7)),
    "H8_open_budget_dear_verify": Scenario("held", **BASE, verify=2.0),
}


def confirm(n: int = 12, seed: int = 2026) -> dict:
    """Second held-out set: drawn at random, so nobody chose which shapes to include."""
    import random
    r = random.Random(seed)
    out = {}
    for i in range(n):
        hot = r.uniform(0.2, 1.0)   # how harmful stale contracts are in this project
        out[f"C{i + 1:02d}"] = Scenario(
            "confirm", n_agents=r.choice((3, 4, 6, 8, 12)), n_tasks=r.choice((30, 40, 60)),
            dep_density=r.uniform(1.5, 6.0), undeclared=r.uniform(0.0, 0.4), scan_recall=r.uniform(0.5, 0.95),
            scan_false=r.uniform(0.05, 0.35), change_rate=r.uniform(0.05, 0.5), side_changes=r.uniform(0.2, 1.0),
            delay=r.uniform(0.5, 12.0), loss=r.uniform(0.0, 0.3), misreport=r.uniform(0.0, 0.3),
            harm_ref=(0.0, 0.05 * hot, 0.4 * hot, 0.3 * hot, 0.95 * hot, 0.98 * hot),
            harm_unref=(0.0, 0.01, 0.1 * hot, 0.05 * hot, 0.25 * hot, 0.3 * hot),
            effort=r.choice((20.0, 40.0, 80.0)), hetero=r.uniform(0.0, 0.5),
            late_rework=r.uniform(0.25, 0.75), early_rework=r.uniform(0.1, 0.35),
            test_sensitivity=r.uniform(0.75, 0.98), refresh_base=r.uniform(1.0, 6.0), verify=r.uniform(0.1, 3.0),
            judge=r.uniform(0.3, 1.2), judge_miss=r.uniform(0.02, 0.2), judge_false=r.uniform(0.02, 0.2),
            coord_budget=r.choice((0.02, 0.04, 0.08, None)))
    return out
