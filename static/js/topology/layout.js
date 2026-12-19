/**
 * Deterministic left-to-right layout of the topology forest (pure functions, no DOM).
 *
 * Columns: Kraken nodes, hosts, sensors, channels. Leaves take the next free row below everything placed so far in
 * their own and the deeper columns; every parent is centred vertically on its children, or, with `align: "top"` (narrow
 * screens), level with its first child, so that its trunk only runs down, like a file tree. The whole subtree moves down
 * if the parent would overlap the node above it. Root trees are stacked with an extra gap.
 */

/** Column geometry in px, following the approved design (hosts, sensors and channels a bit wider for real labels). */
export const COLUMNS = [
  { x: 24, width: 170, height: 64, label: "Kraken nodes" },
  { x: 236, width: 196, height: 64, label: "Hosts" },
  { x: 484, width: 196, height: 56, label: "Sensors" },
  { x: 732, width: 250, height: 40, label: "Channels (MQTT topic)" },
];

export const LAYOUT_DEFAULTS = { top: 44, gap: 20, rootGap: 28, padding: 24 };

/**
 * Lay out a forest of {id, column, children}. `align` places a parent "centre"d on its children or level with the first
 * one ("top").
 *
 * Returns {positions: {id: {x, y, width, height}}, width, height}. The width covers the columns in use.
 */
export function layoutForest(roots, { columns = COLUMNS, align = "centre", ...options } = {}) {
  const { top, gap, rootGap, padding } = { ...LAYOUT_DEFAULTS, ...options };
  const positions = {};
  const bottoms = columns.map(() => top);
  const used = new Set();

  const settle = (ids) => {
    for (const id of ids) {
      const pos = positions[id];
      bottoms[pos.column] = Math.max(bottoms[pos.column], pos.y + pos.height + gap);
    }
  };

  const place = (node) => {
    const column = columns[node.column];
    used.add(node.column);
    const ids = [];
    let y;
    if (node.children.length === 0) {
      y = Math.max(...bottoms.slice(node.column));
    } else {
      for (const child of node.children) {
        ids.push(...place(child));
      }
      const middle = (pos) => pos.y + pos.height / 2;
      const first = middle(positions[node.children[0].id]);
      const last = middle(positions[node.children[node.children.length - 1].id]);
      y = (align === "top" ? first : (first + last) / 2) - column.height / 2;
      const delta = bottoms[node.column] - y;
      if (delta > 0) {
        for (const id of ids) {
          positions[id].y += delta;
        }
        settle(ids);
        y += delta;
      }
    }
    positions[node.id] = { x: column.x, y, width: column.width, height: column.height, column: node.column };
    ids.push(node.id);
    settle([node.id]);
    return ids;
  };

  roots.forEach((root, index) => {
    if (index > 0) {
      bottoms.fill(Math.max(...bottoms) + rootGap - gap);
    }
    place(root);
  });

  const right = Math.max(0, ...[...used].map((index) => columns[index].x + columns[index].width));
  return {
    positions,
    width: right + padding,
    height: Math.max(...bottoms) - gap + padding,
    columns: [...used].sort((a, b) => a - b),
  };
}

/** The radius of the rounded corners of the edges (px). */
export const EDGE_RADIUS = 6;

/**
 * How far the trunks of the edges outside the tree (a second host or publisher) are moved right of the shared trunk, and
 * apart from each other (px, less if the column gap is too narrow for all of them).
 */
export const CROSS_OFFSET = 8;

/**
 * An orthogonal edge from the right edge of `a` to the left edge of `b`, both {x, y, width, height}: right to the
 * vertical trunk at `trunk` (default: halfway), along it, then right to `b`, with rounded corners. All edges of a parent
 * share its trunk, so the edges to its children draw a single comb instead of a fan of curves.
 */
export function edgePath(a, b, { trunk = null, radius = EDGE_RADIUS } = {}) {
  const x1 = a.x + a.width;
  const y1 = a.y + a.height / 2;
  const x2 = b.x;
  const y2 = b.y + b.height / 2;
  const x = trunk ?? (x1 + x2) / 2;
  const dy = y2 - y1;
  const r = Math.min(radius, Math.abs(dy) / 2, x - x1, x2 - x);
  if (r <= 0) {
    return `M${x1} ${y1} H${x} V${y2} H${x2}`;
  }
  const sign = Math.sign(dy);
  return (
    `M${x1} ${y1} H${x - r} Q${x} ${y1} ${x} ${y1 + sign * r} ` + `V${y2 - sign * r} Q${x} ${y2} ${x + r} ${y2} H${x2}`
  );
}

/** The x of the shared trunk between the column of `a` and the next one: halfway between them. */
export function trunkX(a, columns = COLUMNS) {
  const next = columns.find((column) => column.x > a.x);
  return next ? (a.x + a.width + next.x) / 2 : a.x + a.width + 24;
}

/**
 * The trunk of each edge {source, target} of the layout `positions`: {trunk (x), cross}, in the order of `edges`. The edges
 * of the layout tree (`parents`, see treeParents()) share the trunk of their parent halfway into the column gap. The
 * other edges (cross: a sensor seen by a second host, a channel with a second publisher) run on trunks right of it; those
 * of one source share a lane, and the sources whose edges overlap vertically in the same gap get lanes of their own.
 */
export function edgeTrunks(edges, positions, parents, columns = COLUMNS) {
  const middle = (id) => positions[id].y + positions[id].height / 2;
  const gaps = new Map(); // per column gap (x of the sources): the cross edges of each source {source, edges, top, bottom}
  const trunks = edges.map((edge, index) => {
    const source = positions[edge.source];
    const cross = parents[edge.target] !== undefined && parents[edge.target] !== edge.source;
    if (cross) {
      const groups = gaps.get(source.x) ?? new Map();
      const y = middle(edge.source);
      const group = groups.get(edge.source) ?? { source: edge.source, edges: [], top: y, bottom: y };
      group.edges.push(index);
      group.top = Math.min(group.top, middle(edge.target));
      group.bottom = Math.max(group.bottom, middle(edge.target));
      gaps.set(source.x, groups.set(edge.source, group));
    }
    return { trunk: trunkX(source, columns), cross };
  });
  for (const [x, groups] of gaps) {
    // Give each source the first lane that is free at its top (greedy interval colouring), top to bottom
    const list = [...groups.values()].sort((a, b) => a.top - b.top || a.bottom - b.bottom);
    const lanes = []; // the bottom of the last source in each lane
    const laneOf = list.map((group) => {
      const free = lanes.findIndex((bottom) => bottom + 2 * EDGE_RADIUS <= group.top);
      const lane = free < 0 ? lanes.length : free;
      lanes[lane] = group.bottom;
      return lane;
    });
    const trunk = trunks[list[0].edges[0]].trunk;
    const next = columns.find((column) => column.x > x);
    const room = next ? next.x - EDGE_RADIUS - trunk : Infinity;
    const step = Math.max(2, Math.min(CROSS_OFFSET, Math.floor(room / lanes.length)));
    list.forEach((group, index) => {
      for (const edge of group.edges) {
        trunks[edge].trunk = trunk + (laneOf[index] + 1) * step;
      }
    });
  }
  return trunks;
}

/** The parent of each node in the layout forest {id, children}: {child id: parent id}. */
export function treeParents(roots) {
  const parents = {};
  const walk = (node) => {
    for (const child of node.children) {
      parents[child.id] = node.id;
      walk(child);
    }
  };
  roots.forEach(walk);
  return parents;
}

/** Polyline points of a sparkline for the finite numbers in `values`, or null if there are fewer than two. */
export function sparklinePoints(values, width = 300, height = 34, inset = 3) {
  const points = values.filter((value) => typeof value === "number" && Number.isFinite(value));
  if (points.length < 2) {
    return null;
  }
  const min = Math.min(...points);
  const span = Math.max(...points) - min || 1;
  const step = width / (points.length - 1);
  const round = (number) => Math.round(number * 100) / 100;
  return points
    .map(
      (value, index) =>
        `${round(index * step)},${round(height - inset - ((value - min) / span) * (height - 2 * inset))}`,
    )
    .join(" ");
}
