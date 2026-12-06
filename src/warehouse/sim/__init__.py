"""Our own simulator: live warehouse state, the rules, and solution files.

Semantics follow the official testbench's rules engine (vendor/ti-testbench/), but
stricter where PROJECT_INSTRUCTIONS.md is: see `rules.py`.

How one timestep flows, and where to read about each part:

1. `actions.py`: a solution file becomes a `Solution`, timestep -> that timestep's actions.
2. `world.py`: `World` is the live state (robots, pallets, orders, who is in which cell).
3. `rules.py`: `check_timestep(world, actions)` returns the first rule the actions break,
   or None. It never changes the world.
4. `systems.py`: `step(world, actions)` calls that check, then applies the actions in the
   referee's order: undock, pick, dock, move, fulfill, refill. An illegal timestep leaves
   the world untouched.
5. `simulate.py`: `simulate(worklist, solution)` steps through a whole solution and scores it.

A solver uses the same pieces: propose actions, ask `check_timestep` (or `step` a
`world.copy()`) whether they're legal, then `step` the real world.
"""
