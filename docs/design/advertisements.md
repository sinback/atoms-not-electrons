# Design note: pallets that advertise

> **Status:** a direction, not an implementation. Nothing here exists in code yet. It's meant to
> shape milestone 3 (the simulator) and milestone 6 (optimization). Expect it to change once the
> naive baseline (milestone 5) gives us real numbers to compare against.

## The question

`PROJECT_INSTRUCTIONS.md` suggests we "consider which robots are closest to which pallets." The
obvious way to answer that is in each robot: "for every pallet that has what I need, compute a path,
take the nearest." That's O(robots × pallets × pathfinding) per decision. It gets tangled fast once
pallets move (docking), run out, or wait on a refill.

Games solved a version of this problem long ago, and two of their ideas fit together well here:

- **Smart objects (The Sims).** Objects *advertise* what they offer ("I'm a toilet: Bladder +40").
  A Sim doesn't need code for every object type. It scores the ads it can see against its own
  needs and picks the best. The knowledge lives with the object, so the agent's decision logic stays
  small and generic.
- **Entity-component-system (ECS, e.g. Bevy).** Entities are bare ids, components are plain data
  attached to them, and systems are loops that run over every entity with a given set of components.
  It's a way to organize state and per-tick logic, not a decision-making technique.

They operate at different levels, which is why they combine well: an advertisement is just a
component, and "score the ads" is just a system.

## What actually limits the score

The numbers decide what "closest" should optimize, so here they are first.

- `BIG_ORDER.txt` asks for **64,506 picks** and **1,000 fulfills**. Every one costs one
  robot-timestep (one action per robot per timestep), so 5 robots can't finish in fewer than
  **⌈65,506 / 5⌉ = 13,102 timesteps**, even with zero travel.
- Demand is heavily skewed. SKU 0 alone is 7,824 units, about 37 pallets' worth. At the other end,
  **56 of 100 SKUs never need a refill**: the combined starting stock of their pallets already covers
  all their demand. (STORYTELLING's milestone 1 figure of 13 counts SKUs that need less than *one*
  pallet. Counting every pallet of the SKU gives 56.) Replenishment is a problem for under half the
  SKUs, and mostly for a handful of high runners.

So travel isn't the main cost. **Idle ticks are**: every tick a robot spends walking instead of
picking adds about 1/5 of a tick to the score. "Closeness" should therefore mean *keep every robot
picking on nearly every tick*, which shifts the goal from shortest paths toward **bringing pallets
to the robots**.

## Rules this design relies on

Pinned by tests against the official referee (`vendor/ti-testbench/README.md`):

- A robot may pick from **any adjacent pallet, including one docked to another robot**.
- At the end of a tick, a robot on `y=39` refills **all** its docked pallets (up to 4) at once.
- Storage is unlimited, but `fulfill` needs storage to **exactly** match an unfulfilled order, so a
  robot effectively works on one order at a time.
- Actions apply in a fixed order: undock → pick → dock → move → fulfill, then refill.
- Trains of robots are allowed. Our own simulator will reject head-on swaps and the other validator
  gaps listed there. <!-- TODO: a later PR turns off the no-swaps rule; when it lands, update this wording. -->

## The design

### 1. Advertisements are distance fields

For each SKU, a multi-source BFS over the live grid, starting from the free cells next to every
non-empty pallet of that SKU, gives a **field**: for every cell, the number of steps to the nearest
place a robot can pick that SKU. That's 100 fields of 60×40 = 2,400 cells, which is tiny.

- **Robots don't search; they read.** "How far am I from SKU 17?" is one array lookup, and following
  the field downhill gives the path.
- **Fields are the broadcast.** A pallet doesn't know who's listening, and a robot doesn't know which
  pallet answered. Adding a robot costs nothing.
- **Advertisements change as the state changes:**
  - A pallet that runs empty stops advertising its SKU and starts advertising **"refill me"**, with
    urgency set by its SKU's remaining demand that its sibling pallets can't cover. That
    urgency is zero for the 56 SKUs whose starting stock is already enough.
  - A moved pallet (dragged while docked) marks its SKU's field dirty. Only dirty fields are
    recomputed, once per tick.
- **Caveat:** a field is a snapshot taken before the tick's moves, and other robots are obstacles
  that move. Fields answer "roughly how far", while collision-free movement is the reservation
  system's job (section 3).

### 2. Mobile shelves: robots that advertise

Because any robot can pick from a pallet docked to *another* robot, a robot carrying four high-runner
pallets becomes a **mobile shelf**. It's a moving advertiser that parks near the fulfillment row,
with picker robots clustered around it. When its pallets run low, one trip to `y=39` refills all
four in a single tick. This is the instructions' docking tips ("park high runners near the
fulfillment row", "replenishment trips amortize") recast as the same broadcast mechanism: the
shelf's position feeds the four SKU fields like any other pallet.

Open questions for milestone 6: how many shelves (each one is a robot that isn't picking), which SKUs
ride on them, and whether a second shelf should go out for refills while the first one is serving.

### 3. ECS state in the simulator

The parsed `Worklist` (`src/warehouse/model.py`) is a frozen initial layout. The milestone 3
simulator holds the live state, and that's where ECS fits:

| Entity | Components |
|---|---|
| robot | `Position`, `Storage`, `Docked` (up to 4 pallet ids), `Assignment` |
| pallet | `Position`, `Stock(sku, count, max)`, `DockedTo` (optional robot id), `Advert` |
| order | `Demand`, `Status`, `ClaimedBy` |

Systems run in a fixed order each tick: **refresh dirty fields → assign tasks → plan and reserve
moves**, then the referee's own order: **undock → pick → dock → move → fulfill → refill**. The last
six double as the simulator proper, so planning and validation share one state model, and the
submission file falls out of the action log.

With 5 robots and 240 pallets, a struct-of-arrays layout (e.g. NumPy arrays per component) is a
speed choice, not a requirement. Start simple, and profile before optimizing.

### 4. Scoring is a market

The Sims put the scoring in the agent. With a central planner we can do better and score every
pairing at once. Each tick, open **tasks** bid for idle robots:

- *pick for order o*: cost = field distance to the next SKU it needs
- *refill pallet p*: urgency from remaining demand for its SKU
- *stage or relocate a shelf*: urgency from how far the pickers are walking

Score each pair as cost − urgency, and solve the assignment exactly (Hungarian algorithm; 5 robots
make this trivial). In the multi-robot task allocation literature, this is the contract-net /
auction family, so the games idea has a solid robotics counterpart.

The objects' advertisements stay dumb (where am I, what do I offer, how urgent am I), and all the
judgment sits in one scoring function we can tune and test.

## Scaling out (beyond the take-home)

The pattern repeats at a larger scale, which is what makes it attractive past one warehouse:

- **Inside a warehouse:** pallets advertise to robots through fields, and tasks bid for robots.
- **Across warehouses:** each warehouse is one entity advertising aggregate stock, queue depth and
  an ETA. Incoming orders bid for warehouses exactly as tasks bid for robots, and a warehouse can
  advertise "send me SKU k" the way an empty pallet advertises "refill me" (inter-site transfers).

Each level sees only the level below's advertisements, never its internals, so the levels scale
independently and fail independently. A warehouse that goes dark simply stops advertising.

## Risks

- **Greedy myopia.** Per-tick assignment can starve long-horizon work (a refill nobody bids on until
  it's urgent). The mitigation is urgency that grows over time, plus a check against the naive
  baseline.
- **Congestion.** Fields ignore other robots, so pickers crowding one shelf will block each other.
  Reservations handle correctness; layout (where shelves park) handles throughput.
- **Exact-match orders.** One wrong pick strands a robot's storage. Order claims must be exclusive
  and picks must be planned per order, never "grab whatever's close".
