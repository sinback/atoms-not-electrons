# Naive solutions

Quick, valid, single-robot solutions to the Big Order: a safety net to submit while the real solver is built. One robot does everything. The other four are parked against the right-hand wall first (left where they start, one of them boxes in a pallet) and never move again.

| Style | Idea | Score (timesteps) | File |
|---|---|---|---|
| A. Milk run (`milk_run.py`) | Orders in file order. Walk to the nearest pallet that has something the order still needs, pick, repeat, then fulfill at the top row. | **299,257** (scored locally, never uploaded) | `solutions/naive_milk_run.txt` |
| B. Supermarket (`supermarket.py`) | First drag one pallet of every SKU into a shelf around row 1. Then sweep that row once per order and fulfill without leaving the top. | **172,541** (submitted 2026-12-01; the site showed the same score) | `solutions/naive_supermarket.txt` |

Solution files are generated, not committed: nobody can review hundreds of thousands of robot moves, and they rebuild in seconds. The solvers are deterministic, and `tests/test_naive_smoke.py` checks that the supermarket still reproduces the submitted file byte for byte (by SHA-256) and that the referee still scores it 172,541.

Both use one rule for replenishment: the moment a pallet is emptied, drag it to the bottom row and put it back. No pallet is ever found empty, so there's nothing to plan. (A no-docking solution, which the instructions suggest starting with, isn't possible: 44 SKUs have more demand than starting stock.)

Neither relies on the referee's validator gaps (`vendor/ti-testbench/README.md`): with one robot moving at a time, swaps and shared landings can't happen.

## Run and score

```bash
PYTHONPATH=src python3 -m naive milk_run        # ~1 minute; writes solutions/naive_milk_run.txt
PYTHONPATH=src python3 -m naive supermarket     # ~3 seconds; writes solutions/naive_supermarket.txt
node vendor/ti-testbench/cli.mjs solutions/naive_supermarket.txt   # the real referee's verdict
```

## Where the supermarket's 172,541 timesteps go

| Part | Timesteps |
|---|---|
| Picks (one per item; unavoidable for one robot) | 64,506 |
| Walking the lane and stepping up to fulfill | ~68,000 |
| 321 refill round trips (~96 each) | 30,834 |
| Building the shelf (100 pallets) | 7,646 |
| Fulfills | 1,000 |
| Parking the idle robots | 156 |

The shelf layout and why it has that shape are described at the top of `supermarket.py`. It's built around a simplification: the robot never re-grips a pallet from another side. [`docs/design/docking-geometry.md`](../docs/design/docking-geometry.md) explains the rule and what re-gripping would buy.

## Code quality: deliberately lighter here

This directory is outside `src/`, so the branch-coverage and dead-code gates don't apply to it. It's still linted and formatted, and `tests/test_naive_smoke.py` has the real referee check both solvers on a tiny warehouse. `engine.py`'s `Driver` keeps its own minimal copy of the warehouse state to plan with; it isn't a validator, and it should be replaced by the real simulator (`src/warehouse/sim/`) when the proper solver is built.
