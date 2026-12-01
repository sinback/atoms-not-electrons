// Readable port of the official testbench's rules engine (vendor/ti-testbench/original.mjs).
//
// Same behavior, renamed and commented. `testbench.test.mjs` runs both versions on
// thousands of generated scenarios and requires identical results, error messages
// included, so this file can be read as the reference rules without trusting a manual
// translation. All rights to the original belong to Tutor Intelligence; see README.md.
//
// Shape of the data, as in the original:
//   worklist: { robots: [{x, y}], skuCapacities: [n], pallets: [{position: {x, y}, sku}],
//               orders: [Map<sku, quantity>] }
//   state:    { timestep, robots, pallets, orders, grid, totalOrders, fulfilledOrders }
//   action:   { timestep, robotId, type, target: {x, y} }

export const GRID_WIDTH = 60;
export const GRID_HEIGHT = 40;
export const FULFILL_Y = 0;
export const REPLENISH_Y = 39;

const ACTION_TYPES = ["move", "pick", "fulfill", "dock", "undock"];

/** Cells are keyed as 100*y + x (the grid is narrower than 100). */
const cellKey = (x, y) => 100 * y + x;

// --- parsing --------------------------------------------------------------------------------

/**
 * Parse a solution file into actions. Blank lines and lines starting with '#' are dropped
 * first, so "line" numbers in messages count only the remaining lines.
 */
export function parseSolution(text, robotCount) {
  const lines = text
    .trim()
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0 && !line.startsWith("#"));
  const actions = [];
  if (lines.length === 0) return actions;

  let previousTimestep = -1;
  const robotsActingAt = new Map(); // timestep -> Set of robot ids
  for (let index = 0; index < lines.length; index++) {
    const line = lines[index];
    const fields = line.split(/\s+/);
    const lineNo = index + 1;
    if (fields.length < 5) {
      throw Error(
        `error SB1: invalid action format on line ${lineNo} "${line}" - expected "<timestep> <robot_id> <action> <x> <y>"`,
      );
    }
    // parseInt is lenient: "12abc" reads as 12, and fields after the fifth are ignored.
    const timestep = parseInt(fields[0], 10);
    const robotId = parseInt(fields[1], 10);
    const type = fields[2].toLowerCase();
    const x = parseInt(fields[3], 10);
    const y = parseInt(fields[4], 10);

    if (isNaN(timestep) || timestep < 0) {
      throw Error(`error SB2: invalid timestep "${fields[0]}" on line ${lineNo} - must be a non-negative integer`);
    }
    if (timestep < previousTimestep) {
      throw Error(
        `error SB3: actions not in order on line ${lineNo} - timestep ${timestep} comes after timestep ${previousTimestep}`,
      );
    }
    if (isNaN(robotId) || robotId < 0) {
      throw Error(`error SB4: invalid robot ID "${fields[1]}" on line ${lineNo} - must be a non-negative integer`);
    }
    if (robotCount !== undefined && robotId >= robotCount) {
      throw Error(
        `error SB4: robot ID ${robotId} on line ${lineNo} is invalid - only ${robotCount} robots (IDs 0-${robotCount - 1})`,
      );
    }
    if (!robotsActingAt.has(timestep)) robotsActingAt.set(timestep, new Set());
    if (robotsActingAt.get(timestep).has(robotId)) {
      throw Error(`error SB5: robot ${robotId} has multiple actions at timestep ${timestep} (line ${lineNo})`);
    }
    robotsActingAt.get(timestep).add(robotId);
    if (!ACTION_TYPES.includes(type)) {
      throw Error(`error SB6: invalid action type "${fields[2]}" on line ${lineNo} - must be one of: ${ACTION_TYPES.join(", ")}`);
    }
    if (isNaN(x) || isNaN(y)) {
      throw Error(`error SB7: invalid coordinates (${fields[3]}, ${fields[4]}) on line ${lineNo} - must be integers`);
    }
    actions.push({ timestep, robotId, type, target: { x, y } });
    previousTimestep = timestep;
  }
  return actions;
}

/**
 * Parse a worklist. Like parseSolution, blank and '#' lines are dropped first (so blank lines
 * anywhere are accepted, and "line" numbers count only the remaining lines). It does NOT check
 * that pallets start outside the zone rows, or that every ordered SKU has a pallet.
 */
export function parseWorklist(text) {
  const lines = text
    .trim()
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0 && !line.startsWith("#"));
  if (lines.length === 0) throw Error("error WL18: worklist file is empty");

  let next = 0; // index of the next unread line; after reading line i, `next` is its 1-based number
  const occupied = new Set(); // "x,y" of every robot and pallet so far

  const robotCount = parseInt(lines[next++], 10);
  if (isNaN(robotCount) || robotCount < 0) {
    throw Error(`error WL1: invalid robot count "${lines[0]}" - must be a non-negative integer`);
  }
  const robots = [];
  for (let r = 0; r < robotCount; r++) {
    if (next >= lines.length) {
      throw Error(`error WL2: expected ${robotCount} robot positions but file ended after ${r} robots`);
    }
    const line = lines[next++];
    const fields = line.split(/\s+/);
    if (fields.length < 2) {
      throw Error(`error WL3: invalid robot position format on line ${next} "${line}" - expected "x y"`);
    }
    const x = parseInt(fields[0], 10);
    const y = parseInt(fields[1], 10);
    if (isNaN(x) || isNaN(y)) {
      throw Error(`error WL4: invalid robot coordinates on line ${next} "${line}" - x and y must be integers`);
    }
    if (x < 0 || x >= GRID_WIDTH || y < 0 || y >= GRID_HEIGHT) {
      throw Error(`error WL5: robot ${r} position (${x}, ${y}) is out of bounds (grid is ${GRID_WIDTH}x${GRID_HEIGHT})`);
    }
    const key = `${x},${y}`;
    if (occupied.has(key)) throw Error(`error WL6: robot ${r} at (${x}, ${y}) overlaps with another robot`);
    occupied.add(key);
    robots.push({ x, y });
  }

  if (next >= lines.length) throw Error("error WL19: missing SKU count - file ended after robot positions");
  const skuCount = parseInt(lines[next++], 10);
  if (isNaN(skuCount) || skuCount < 0) {
    throw Error(`error WL19: invalid SKU count "${lines[next - 1]}" - must be a non-negative integer`);
  }
  const skuCapacities = [];
  for (let sku = 0; sku < skuCount; sku++) {
    if (next >= lines.length) {
      throw Error(`error WL20: expected ${skuCount} SKU capacity lines but file ended after ${sku}`);
    }
    const line = lines[next++];
    const capacity = parseInt(line.split(/\s+/)[0], 10);
    if (isNaN(capacity) || capacity <= 0) {
      throw Error(`error WL21: invalid capacity for SKU ${sku} on line ${next} "${line}" - must be a positive integer`);
    }
    skuCapacities.push(capacity);
  }

  if (next >= lines.length) throw Error("error WL7: missing pallet count - file ended after SKU capacities");
  const palletCount = parseInt(lines[next++], 10);
  if (isNaN(palletCount) || palletCount < 0) {
    throw Error(`error WL7: invalid pallet count "${lines[next - 1]}" - must be a non-negative integer`);
  }
  const pallets = [];
  for (let p = 0; p < palletCount; p++) {
    if (next >= lines.length) throw Error(`error WL8: expected ${palletCount} pallets but file ended after ${p} pallets`);
    const line = lines[next++];
    const fields = line.split(/\s+/);
    if (fields.length < 3) {
      throw Error(`error WL9: invalid pallet data format on line ${next} "${line}" - expected "x y sku"`);
    }
    const x = parseInt(fields[0], 10);
    const y = parseInt(fields[1], 10);
    const sku = parseInt(fields[2], 10);
    if (isNaN(x) || isNaN(y) || isNaN(sku)) {
      throw Error(`error WL10: invalid pallet data on line ${next} "${line}" - x, y, and sku must be integers`);
    }
    if (x < 0 || x >= GRID_WIDTH || y < 0 || y >= GRID_HEIGHT) {
      throw Error(`error WL11: pallet ${p} position (${x}, ${y}) is out of bounds (grid is ${GRID_WIDTH}x${GRID_HEIGHT})`);
    }
    if (sku < 0 || sku >= skuCount) {
      throw Error(`error WL22: pallet ${p} references SKU ${sku} but only SKUs 0-${skuCount - 1} are declared`);
    }
    const key = `${x},${y}`;
    if (occupied.has(key)) {
      const robotIndex = robots.findIndex((robot) => robot.x === x && robot.y === y);
      if (robotIndex !== -1) throw Error(`error WL13: pallet ${p} at (${x}, ${y}) overlaps with robot ${robotIndex}`);
      throw Error(`error WL12: pallet ${p} at (${x}, ${y}) overlaps with another pallet`);
    }
    occupied.add(key);
    pallets.push({ position: { x, y }, sku });
  }

  if (next >= lines.length) throw Error("error WL14: missing order count - file ended after pallet data");
  const orderCount = parseInt(lines[next++], 10);
  if (isNaN(orderCount) || orderCount < 0) {
    throw Error(`error WL14: invalid order count "${lines[next - 1]}" - must be a non-negative integer`);
  }
  const orders = [];
  for (let o = 0; o < orderCount; o++) {
    if (next >= lines.length) throw Error(`error WL15: expected ${orderCount} orders but file ended after ${o} orders`);
    const tokens = lines[next++].split(/\s+/).filter((token) => token.length > 0);
    if (tokens.length === 0) throw Error(`error WL17: order ${o} on line ${next} is empty (no SKUs)`);
    const items = new Map(); // sku -> quantity
    for (const token of tokens) {
      const sku = parseInt(token, 10);
      if (isNaN(sku) || sku < 0) {
        throw Error(`error WL16: invalid SKU "${token}" in order ${o} on line ${next} - SKUs must be non-negative integers`);
      }
      if (sku >= skuCount) {
        throw Error(`error WL24: order ${o} on line ${next} references SKU ${sku} but only SKUs 0-${skuCount - 1} are declared`);
      }
      items.set(sku, (items.get(sku) || 0) + 1);
    }
    orders.push(items);
  }
  // Note: content after the last order is silently ignored.
  return { robots, skuCapacities, pallets, orders };
}

// --- state ----------------------------------------------------------------------------------

function emptyGrid() {
  const grid = [];
  for (let y = 0; y < GRID_HEIGHT; y++) {
    const row = [];
    for (let x = 0; x < GRID_WIDTH; x++) row.push({ robot: null, pallet: null });
    grid.push(row);
  }
  return grid;
}

/** Build timestep-0 state. Every pallet starts full: count = maxCount = its SKU's capacity. */
export function initialState(worklist) {
  const robots = worklist.robots.map((position, id) => ({
    id,
    position: { ...position },
    storage: new Map(), // sku -> quantity; unlimited capacity
    dockedPallets: [], // pallet ids
  }));
  const pallets = worklist.pallets.map((pallet, id) => {
    const capacity = worklist.skuCapacities[pallet.sku];
    return { id, position: { ...pallet.position }, sku: pallet.sku, dockedToRobot: null, count: capacity, maxCount: capacity };
  });
  const orders = worklist.orders.map((items, id) => ({ id, items: new Map(items), fulfilled: false }));
  const grid = emptyGrid();
  for (const robot of robots) {
    const { x, y } = robot.position;
    if (grid[y][x].robot !== null) {
      throw Error(`error ST1: multiple robots at position (${x}, ${y}) - robot ${grid[y][x].robot.id} and robot ${robot.id}`);
    }
    grid[y][x].robot = robot;
  }
  for (const pallet of pallets) {
    const { x, y } = pallet.position;
    if (grid[y][x].pallet !== null) {
      throw Error(`error ST2: multiple pallets at position (${x}, ${y}) - pallet ${grid[y][x].pallet.id} and pallet ${pallet.id}`);
    }
    if (grid[y][x].robot !== null) {
      throw Error(`error ST3: pallet ${pallet.id} and robot ${grid[y][x].robot.id} both at position (${x}, ${y})`);
    }
    grid[y][x].pallet = pallet;
  }
  return { timestep: 0, robots, pallets, orders, grid, totalOrders: orders.length, fulfilledOrders: 0 };
}

/** Recompute a state's display grid from robot and pallet positions. */
function rebuildGrid(state) {
  for (let y = 0; y < GRID_HEIGHT; y++) {
    const row = state.grid[y];
    for (let x = 0; x < GRID_WIDTH; x++) {
      const cell = row[x];
      if (cell.robot !== null || cell.pallet !== null) {
        cell.robot = null;
        cell.pallet = null;
      }
    }
  }
  for (const robot of state.robots) state.grid[robot.position.y][robot.position.x].robot = robot;
  for (const pallet of state.pallets) state.grid[pallet.position.y][pallet.position.x].pallet = pallet;
}

const isAdjacent = (a, b) => {
  const dx = Math.abs(a.x - b.x);
  const dy = Math.abs(a.y - b.y);
  return (dx === 1 && dy === 0) || (dx === 0 && dy === 1);
};

const inBounds = (p) => p.x >= 0 && p.x < GRID_WIDTH && p.y >= 0 && p.y < GRID_HEIGHT;

const palletAt = (palletsByCell, x, y) => palletsByCell.get(cellKey(x, y));

/** Does the robot's storage exactly match this order's items? */
function storageMatches(order, storage) {
  if (order.items.size !== storage.size) return false;
  for (const [sku, quantity] of storage) {
    if (order.items.get(sku) !== quantity) return false;
  }
  return true;
}

// --- one action -----------------------------------------------------------------------------

/**
 * Check one action against the state at the START of the timestep (other robots' actions in
 * the same timestep haven't happened yet). Returns an error message, or null if it's legal.
 * `vacatingCells` holds the cells of pallets docked to robots that are moving this timestep.
 */
function validateAction(robots, palletsByCell, orders, action, vacatingCells) {
  const robot = robots[action.robotId];
  if (!robot) return `error A: robot ${action.robotId} does not exist`;
  switch (action.type) {
    case "move": {
      if (!isAdjacent(robot.position, action.target)) return `error B: robot ${robot.id} cannot move to non-adjacent cell`;
      if (!inBounds(action.target)) return `error C: robot ${robot.id} cannot move out of bounds`;
      const { x, y } = action.target;
      const pallet = palletAt(palletsByCell, x, y);
      if (pallet && pallet.dockedToRobot !== robot.id) {
        // Moving into a pallet is fine if that pallet is docked to a robot that moves this
        // timestep, since it's assumed to vacate. (Where it moves to isn't compared with this target.)
        if (vacatingCells && vacatingCells.has(cellKey(x, y))) return null;
        const what =
          pallet.dockedToRobot !== null ? `pallet ${pallet.id} docked to robot ${pallet.dockedToRobot}` : `undocked pallet ${pallet.id}`;
        return `error E: robot ${robot.id} cannot move to (${x}, ${y}) occupied by ${what}`;
      }
      // Moving into another ROBOT's cell is checked later, in checkMoveConflicts.
      return null;
    }
    case "pick": {
      const { x, y } = action.target;
      if (!isAdjacent(robot.position, action.target)) return `error I: robot ${robot.id} cannot pick from non-adjacent cell`;
      const pallet = palletAt(palletsByCell, x, y);
      if (!pallet) return "error K: no pallet at pick target";
      if (pallet.count <= 0) {
        return `error AC: robot ${robot.id} cannot pick from empty pallet ${pallet.id} (SKU ${pallet.sku}) at (${x}, ${y})`;
      }
      return null; // any adjacent pallet works, including one docked to another robot
    }
    case "fulfill": {
      // The target coordinates are ignored.
      if (robot.position.y !== FULFILL_Y) return `error L: robot ${robot.id} not in fulfillment zone (must be on y=0)`;
      if (robot.storage.size === 0) return `error AB: robot ${robot.id} has empty storage`;
      for (const order of orders) {
        if (!order.fulfilled && storageMatches(order, robot.storage)) return null;
      }
      return "error M: robot storage doesn't match any order";
    }
    case "dock": {
      const { x, y } = action.target;
      if (!isAdjacent(robot.position, action.target)) return `error N: robot ${robot.id} cannot dock non-adjacent pallet`;
      const pallet = palletAt(palletsByCell, x, y);
      if (!pallet) return "error P: no pallet at dock target";
      if (pallet.dockedToRobot !== null) return "error Q: pallet already docked";
      if (robot.dockedPallets.length >= 4) return "error S: robot already has 4 docked pallets";
      return null;
    }
    case "undock": {
      // No adjacency check: a pallet docked to this robot is always adjacent.
      const { x, y } = action.target;
      const pallet = palletAt(palletsByCell, x, y);
      if (!pallet) return "error U: no pallet at undock target";
      if (pallet.dockedToRobot !== robot.id) return "error V: pallet not docked to this robot";
      return null;
    }
  }
}

/** Apply one (already validated) action, mutating the state. */
function applyAction(robots, pallets, palletsByCell, orders, action) {
  const robot = robots[action.robotId];
  switch (action.type) {
    case "move": {
      const { x, y } = action.target;
      const dx = x - robot.position.x;
      const dy = y - robot.position.y;
      robot.position.x = x;
      robot.position.y = y;
      for (const palletId of robot.dockedPallets) {
        const pallet = pallets[palletId];
        palletsByCell.delete(cellKey(pallet.position.x, pallet.position.y));
        pallet.position.x += dx; // docked pallets keep their offset from the robot
        pallet.position.y += dy;
        palletsByCell.set(cellKey(pallet.position.x, pallet.position.y), pallet);
      }
      return { fulfilledOrder: false };
    }
    case "pick": {
      const pallet = palletAt(palletsByCell, action.target.x, action.target.y);
      pallet.count -= 1;
      robot.storage.set(pallet.sku, (robot.storage.get(pallet.sku) || 0) + 1);
      return { fulfilledOrder: false };
    }
    case "fulfill":
      // Completes the FIRST unfulfilled order, in file order, that matches exactly.
      for (const order of orders) {
        if (!order.fulfilled && storageMatches(order, robot.storage)) {
          order.fulfilled = true;
          robot.storage.clear();
          return { fulfilledOrder: true };
        }
      }
      return { fulfilledOrder: false };
    case "dock": {
      const pallet = palletAt(palletsByCell, action.target.x, action.target.y);
      pallet.dockedToRobot = robot.id;
      robot.dockedPallets.push(pallet.id);
      return { fulfilledOrder: false };
    }
    case "undock": {
      const pallet = palletAt(palletsByCell, action.target.x, action.target.y);
      pallet.dockedToRobot = null;
      robot.dockedPallets = robot.dockedPallets.filter((id) => id !== pallet.id);
      return { fulfilledOrder: false };
    }
  }
}

// --- conflicts between robots in one timestep -----------------------------------------------

/**
 * Robot-vs-robot movement conflicts. Only two cases fail: two robots moving into the same
 * cell (Y), and a robot moving into a robot that ISN'T moving (Z). So moving into a cell
 * being vacated by a moving robot passes: trains, and also head-on swaps (A <-> B).
 */
function checkMoveConflicts(robots, moves) {
  if (moves.length === 0) return null;
  const moverByTarget = new Map();
  for (const move of moves) {
    const key = cellKey(move.target.x, move.target.y);
    if (moverByTarget.has(key)) return `error Y: robots ${moverByTarget.get(key)} and ${move.robotId} both moving to same cell`;
    moverByTarget.set(key, move.robotId);
  }
  const movingRobotIds = new Set(moves.map((move) => move.robotId));
  for (const move of moves) {
    const occupant = robots.find((robot) => robot.position.x === move.target.x && robot.position.y === move.target.y);
    if (occupant && !movingRobotIds.has(occupant.id)) {
      return `error Z: robot ${move.robotId} moving to (${move.target.x}, ${move.target.y}) occupied by stationary robot ${occupant.id}`;
    }
  }
  return null;
}

/** Two robots docking the same pallet in one timestep (X). */
function checkDockConflicts(docks) {
  if (docks.length <= 1) return null;
  const dockerByCell = new Map();
  for (const dock of docks) {
    const key = cellKey(dock.target.x, dock.target.y);
    if (dockerByCell.has(key)) {
      return `error X: robots ${dockerByCell.get(key)} and ${dock.robotId} both trying to dock pallet at (${dock.target.x}, ${dock.target.y}) simultaneously`;
    }
    dockerByCell.set(key, dock.robotId);
  }
  return null;
}

/** Several robots picking from one pallet must not take more than it holds (AC). */
function checkSharedPicks(palletsByCell, picks) {
  if (picks.length <= 1) return null;
  const picksPerPallet = new Map(); // pallet id -> number of picks
  for (const pick of picks) {
    const pallet = palletAt(palletsByCell, pick.target.x, pick.target.y);
    if (pallet) picksPerPallet.set(pallet.id, (picksPerPallet.get(pallet.id) || 0) + 1);
  }
  for (const [palletId, count] of picksPerPallet) {
    if (count > 1) {
      for (const pallet of palletsByCell.values()) {
        if (pallet.id === palletId) {
          if (pallet.count < count) {
            return `error AC: ${count} robots tried to pick from pallet ${pallet.id} (SKU ${pallet.sku}) at (${pallet.position.x}, ${pallet.position.y}) but only ${pallet.count} item(s) remain`;
          }
          break;
        }
      }
    }
  }
  return null;
}

/**
 * Where a moving robot's docked pallets land: in bounds (F), not on a robot that isn't
 * moving (G), and not on a pallet that isn't its own, unless that pallet is docked to a
 * moving robot (H). Not checked: two pallets (on different robots) landing in the same
 * cell, or a pallet landing where another robot is moving to.
 */
function checkDockedPalletMove(robots, pallets, move, movingRobotIds, palletsByCell, vacatingCells) {
  if (move.type !== "move") return null;
  const robot = robots[move.robotId];
  if (robot.dockedPallets.length === 0) return null;
  const dx = move.target.x - robot.position.x;
  const dy = move.target.y - robot.position.y;
  for (const palletId of robot.dockedPallets) {
    const pallet = pallets[palletId];
    const x = pallet.position.x + dx;
    const y = pallet.position.y + dy;
    if (!inBounds({ x, y })) return `error F: robot ${robot.id}'s docked pallet ${palletId} would move out of bounds to (${x}, ${y})`;
    for (const other of robots) {
      if (other.id !== robot.id && other.position.x === x && other.position.y === y) {
        if (movingRobotIds && movingRobotIds.has(other.id)) continue;
        return `error G: robot ${robot.id}'s docked pallet ${palletId} would collide with robot ${other.id} at (${x}, ${y})`;
      }
    }
    if (palletsByCell) {
      const key = cellKey(x, y);
      const occupant = palletsByCell.get(key);
      if (occupant && occupant.dockedToRobot !== robot.id) {
        if (vacatingCells && vacatingCells.has(key)) continue;
        const what =
          occupant.dockedToRobot !== null
            ? `pallet ${occupant.id} docked to robot ${occupant.dockedToRobot}`
            : `undocked pallet ${occupant.id}`;
        return `error H: robot ${robot.id}'s docked pallet ${palletId} would collide with ${what} at (${x}, ${y})`;
      }
    }
  }
  return null;
}

// --- one timestep ---------------------------------------------------------------------------

/**
 * Validate every action in a timestep against the starting state, then apply them in a fixed
 * order: undock, pick, dock, move, fulfill. Finally, every robot standing on the replenishment
 * row refills all its docked pallets (including any docked this timestep).
 */
function stepTimestep(robots, pallets, palletsByCell, orders, actions) {
  if (actions.length === 0) return { error: null, fulfilledOrders: 0 };

  const moves = actions.filter((action) => action.type === "move");
  const movingRobotIds = new Set(moves.map((move) => move.robotId));
  const vacatingCells = new Set();
  for (const move of moves) {
    const robot = robots[move.robotId];
    if (robot) {
      for (const palletId of robot.dockedPallets) {
        const pallet = pallets[palletId];
        vacatingCells.add(cellKey(pallet.position.x, pallet.position.y));
      }
    }
  }

  for (const action of actions) {
    const error = validateAction(robots, palletsByCell, orders, action, vacatingCells);
    if (error) return { error, fulfilledOrders: 0 };
  }
  const moveError = checkMoveConflicts(robots, moves);
  if (moveError) return { error: moveError, fulfilledOrders: 0 };
  const dockError = checkDockConflicts(actions.filter((action) => action.type === "dock"));
  if (dockError) return { error: dockError, fulfilledOrders: 0 };
  const pickError = checkSharedPicks(palletsByCell, actions.filter((action) => action.type === "pick"));
  if (pickError) return { error: pickError, fulfilledOrders: 0 };
  for (const move of moves) {
    const error = checkDockedPalletMove(robots, pallets, move, movingRobotIds, palletsByCell, vacatingCells);
    if (error) return { error, fulfilledOrders: 0 };
  }

  let fulfilledOrders = 0;
  for (const phase of ["undock", "pick", "dock", "move"]) {
    for (const action of actions) if (action.type === phase) applyAction(robots, pallets, palletsByCell, orders, action);
  }
  for (const action of actions) {
    if (action.type === "fulfill" && applyAction(robots, pallets, palletsByCell, orders, action).fulfilledOrder) {
      fulfilledOrders++;
    }
  }
  for (const robot of robots) {
    if (robot.position.y === REPLENISH_Y) {
      for (const palletId of robot.dockedPallets) {
        const pallet = pallets[palletId];
        pallet.count = pallet.maxCount;
      }
    }
  }
  return { error: null, fulfilledOrders };
}

// --- a whole solution -----------------------------------------------------------------------

/**
 * Run actions from `state`. Score = (index of the timestep that fulfills the last order) + 1;
 * any incomplete or invalid run scores -1. Actions after the completing timestep are never
 * checked. With validateOnly, per-timestep snapshots aren't kept.
 */
export function simulate(state, actions, options = {}) {
  const { validateOnly = false } = options;
  const robots = state.robots.map((robot) => ({
    ...robot,
    position: { ...robot.position },
    storage: new Map(robot.storage),
    dockedPallets: [...robot.dockedPallets],
  }));
  const pallets = state.pallets.map((pallet) => ({ ...pallet, position: { ...pallet.position } }));
  const orders = state.orders.map((order) => ({ ...order, items: new Map(order.items) }));
  const palletsByCell = new Map();
  for (const pallet of pallets) palletsByCell.set(cellKey(pallet.position.x, pallet.position.y), pallet);

  let fulfilled = state.fulfilledOrders;
  const total = state.totalOrders;
  const states = validateOnly ? [] : [state];
  if (fulfilled === total && actions.length === 0) {
    return { finalState: state, states, error: null, completed: true, score: 0 };
  }

  const actionsByTimestep = new Map();
  let lastTimestep = -1;
  for (const action of actions) {
    if (action.timestep > lastTimestep) lastTimestep = action.timestep;
    const bucket = actionsByTimestep.get(action.timestep);
    if (bucket) bucket.push(action);
    else actionsByTimestep.set(action.timestep, [action]);
  }

  const snapshot = (timestep) => {
    const copy = {
      robots: robots.map((robot) => ({
        ...robot,
        position: { ...robot.position },
        storage: new Map(robot.storage),
        dockedPallets: [...robot.dockedPallets],
      })),
      pallets: pallets.map((pallet) => ({ ...pallet, position: { ...pallet.position } })),
      orders: orders.map((order) => ({ ...order, items: new Map(order.items) })),
      grid: emptyGrid(),
      timestep,
      fulfilledOrders: fulfilled,
      totalOrders: total,
    };
    rebuildGrid(copy);
    return copy;
  };

  for (let t = 0; t <= lastTimestep; t++) {
    const result = stepTimestep(robots, pallets, palletsByCell, orders, actionsByTimestep.get(t) || []);
    if (result.error) {
      return { finalState: snapshot(t), states, error: `timestep ${t}: ${result.error}`, completed: false, score: -1 };
    }
    fulfilled += result.fulfilledOrders;
    if (!validateOnly) states.push(snapshot(t + 1));
    if (result.fulfilledOrders > 0 && fulfilled === total) {
      return {
        finalState: validateOnly ? snapshot(t + 1) : states[states.length - 1],
        states,
        error: null,
        completed: true,
        score: t + 1,
      };
    }
  }
  return { finalState: snapshot(lastTimestep + 1), states, error: null, completed: false, score: -1 };
}
