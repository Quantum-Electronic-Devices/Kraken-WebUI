/**
 * Deterministic left-to-right layout of the topology forest (pure functions, no DOM).
 *
 * Columns: Kraken nodes, hosts, sensors, channels. Leaves take the next free row below everything placed so far in
 * their own and the deeper columns; every parent is centred vertically on its children (and the whole subtree moves
 * down if the parent would overlap the node above it). Root trees are stacked with an extra gap.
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
 * Lay out a forest of {id, column, children}.
 *
 * Returns {positions: {id: {x, y, width, height}}, width, height}. The width covers the columns in use.
 */
export function layoutForest(roots, { columns = COLUMNS, ...options } = {}) {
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
      const first = positions[node.children[0].id];
      const last = positions[node.children[node.children.length - 1].id];
      const centre = (first.y + first.height / 2 + last.y + last.height / 2) / 2;
      y = centre - column.height / 2;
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

/** A cubic curve from the right edge of `a` to the left edge of `b`, both {x, y, width, height}. */
export function edgePath(a, b) {
  const x1 = a.x + a.width;
  const y1 = a.y + a.height / 2;
  const x2 = b.x;
  const y2 = b.y + b.height / 2;
  const mid = (x1 + x2) / 2;
  return `M${x1} ${y1} C ${mid} ${y1}, ${mid} ${y2}, ${x2} ${y2}`;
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
