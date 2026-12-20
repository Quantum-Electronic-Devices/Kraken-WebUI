/** DOM builders of the topology page: graph nodes, edges, toolbar parts and the detail panel. Safe DOM only. */

import { copyButton } from "../lib/clipboard.js";
import { alertBox, h, icon, s, stateBadge, warningIcon } from "../lib/dom.js";
import { formatDateTime, formatEngineering, hostAddress, isoTime, plural } from "../lib/format.js";
import { MAX_PLOTTED } from "../live/channels.js";
import { newConfigUrl } from "../config/unconfigured.js";
import { COLUMNS, edgePath, edgeTrunks, sparklinePoints } from "./layout.js";
import { isUnassigned, knownNode, nodeDisplay, onlineText } from "../config/nodes.js";
import { ANY_NODE_ID, RUNTIME_DRIVERS, UNCONFIGURED_TEXT, formatUid } from "./model.js";

export { ANY_NODE_ID };

const UNASSIGNED_TEXT = "Unassigned: every running Kraken node will serve this host";

/** The warnings of a node (amber triangle), each a sentence for the tooltip. */
export function nodeWarnings(node) {
  const warnings = [];
  if (node.id === ANY_NODE_ID) {
    warnings.push(UNASSIGNED_TEXT);
  }
  if (node.invalid) {
    warnings.push("Invalid: the document failed schema validation");
  }
  if (node.flags.includes("conflict")) {
    warnings.push(
      `Conflict: ${node.data.publishers.length} publishers share this topic: ${node.publisherNames.join(", ")}`,
    );
  }
  if (node.noHosts) {
    warnings.push(`No ${RUNTIME_DRIVERS[node.runtime]} host: no host can discover this sensor`);
  }
  return warnings;
}

/** The state of a Kraken node of the configuration database that never published its status. */
const UNSEEN_TEXT = "Offline: never seen on MQTT";

/** The number of hosts a Kraken node shows: the hosts a running node reports to serve, else the configured ones. */
function hostCountLabel(node) {
  return node.reportedHosts === null
    ? `${plural(node.hostCount, "host")} configured`
    : plural(node.reportedHosts, "host");
}

/**
 * The hover text of the host count of a Kraken node (not "Any node"): where the count comes from. A node reports the
 * hosts it serves while it is online, including the unassigned ones; otherwise the hosts assigned to it are counted.
 */
export function hostCountTitle(node) {
  return node.reportedHosts === null
    ? `${hostCountLabel(node)}: the node reports the hosts it serves while it is online`
    : `Serves ${hostCountLabel(node)}, as reported by the node`;
}

/** The hover text of a node: disabled state, runtime matching and missing host. Falls back to the label. */
export function nodeTitle(node) {
  if (node.status) {
    // name, hostname (address), state and id
    return [nodeDisplay(node.data.node_id).title, hostCountTitle(node)].join("\n");
  }
  if (node.unseen) {
    // like a node that published its status
    return [node.label, UNSEEN_TEXT, node.data.node_id, hostCountTitle(node)].join("\n");
  }
  if (node.unconfigured) {
    return [node.label, UNCONFIGURED_TEXT].join("\n");
  }
  const parts = [];
  if (node.kind === "orphans") {
    parts.push("Missing host: these sensors reference a host that does not exist");
  } else if (!node.enabled) {
    parts.push(node.flags.includes("disabled") ? "Disabled" : "Disabled: it depends on a disabled entry");
  }
  if (node.runtime) {
    const driver = RUNTIME_DRIVERS[node.runtime];
    parts.push(parts.length ? `${driver}, matched by UID at runtime` : `${driver} · matched by UID at runtime`);
    if (node.notFound) {
      parts.push("not found by any host");
    }
  }
  if (node.flags.includes("orphan")) {
    parts.push("Missing host: the configured host does not exist");
  }
  if (node.online === false) {
    parts.push("Offline: no Kraken node is connected to this host");
  }
  return parts.length ? parts.join(" · ") : node.label;
}

/** The second line of a box node. */
export function nodeSubtitle(node) {
  const data = node.data;
  switch (node.kind) {
    case "kraken": {
      if (node.id === ANY_NODE_ID) {
        return "unassigned hosts";
      }
      const count = hostCountLabel(node);
      return node.mqttOnly ? `${count} · MQTT only` : count;
    }
    case "host": {
      const address =
        data.hostname === null || data.hostname === undefined
          ? (data.driver ?? "")
          : hostAddress(data.hostname, data.port);
      const text = data.pad === null || data.pad === undefined ? address : `${address} · pad ${data.pad}`;
      return text;
    }
    case "orphans":
      return "host not found";
    default:
      if (node.unconfigured) {
        // the dashed outline marks it
        return data.uid === null ? "unconfigured" : `UID ${formatUid(data.uid, data.subkind)}`;
      }
      if (data.subkind === "tinkerforge") {
        return `UID ${formatUid(data.uid, "tinkerforge")} · ${data.channels} ch`;
      }
      if (data.subkind === "labnode") {
        return `UID ${formatUid(data.uid, "labnode")} · labnode`;
      }
      return `generic · ${data.driver ?? "–"}`;
  }
}

/** "3 h ago": the age of a timestamp (Unix seconds) at `now` (Unix seconds), rounded down. */
export function formatAge(timestamp, now) {
  const seconds = Math.max(0, now - timestamp);
  if (seconds < 1) {
    return "just now";
  }
  const units = [
    [86400, "d"],
    [3600, "h"],
    [60, "min"],
  ];
  const [size, name] = units.find(([unit]) => seconds >= unit) ?? [1, "s"];
  return `${Math.floor(seconds / size)} ${name} ago`;
}

/** The tooltip of a channel value: "Last value 3 h ago", or null without a timestamp or clock. */
export function channelValueTitle(channel, live, now = null) {
  const timestamp = live.get(channel.data.topic)?.timestamp;
  return now === null || typeof timestamp !== "number" ? null : `Last value ${formatAge(timestamp, now)}`;
}

/**
 * The latest value of a channel pill: green dot plus value and unit, or "no data". The last value of the server's
 * cache is always shown, however old it is (the tooltip tells its age); "no data" means nothing was ever received.
 */
export function renderChannelValue(node, live, now = null) {
  const entry = live.get(node.data.topic);
  if (!entry) {
    return h("span", { class: "topo-node__value topo-node__value--none" }, "no data");
  }
  return h(
    "span",
    { class: "topo-node__value", title: channelValueTitle(node, live, now) },
    formatEngineering(entry.value, entry.unit ?? node.data.unit ?? ""),
  );
}

/**
 * The published online state of a Kraken node or host: true, false, or null if it is unknown. A Kraken node that never
 * published its status is offline.
 */
export function onlineState(node) {
  if (node.kind === "kraken" && !node.status) {
    return node.unseen ? false : null;
  }
  const online = node.kind === "kraken" ? node.status.online : node.online;
  return typeof online === "boolean" ? online : null;
}

/** The small dot in front of a label: green if online, red if offline, none if the state is unknown. */
function stateDot(node) {
  const online = onlineState(node);
  if (online === null) {
    return null;
  }
  return h("span", {
    class: ["topo-node__dot", online ? "topo-node__dot--online" : "topo-node__dot--offline"],
    aria: { hidden: "true" },
  });
}

function cornerIcon(node) {
  if (!node.enabled && node.kind !== "orphans" && node.kind !== "channel") {
    return h("span", { class: "topo-node__corner topo-node__corner--disabled" }, icon("cross"));
  }
  if (node.runtime) {
    return h("span", { class: "topo-node__corner topo-node__corner--runtime" }, icon("runtime"));
  }
  return null;
}

/** A graph node as a focusable button, absolutely positioned at `pos`. */
export function renderNode(node, pos, { live, onSelect, now = null }) {
  const warnings = nodeWarnings(node);
  const warning = warnings.length ? warningIcon(warnings.join("; ")) : null;
  const corner = cornerIcon(node);
  const classes = [
    "topo-node",
    `topo-node--${node.kind}`,
    node.id === ANY_NODE_ID && "topo-node--virtual",
    onlineState(node) === false && "topo-node--offline",
    !node.enabled && node.kind !== "orphans" && "topo-node--disabled",
    corner && "topo-node--cornered",
    node.unconfigured && "topo-node--unconfigured",
  ];
  const content =
    node.kind === "channel"
      ? [
          h("span", { class: "topo-node__topic" }, warning, h("span", { class: "topo-node__text" }, node.label)),
          renderChannelValue(node, live, now),
        ]
      : [
          corner,
          // A warning sits large to the left of both text lines (label and subtitle).
          warning,
          h(
            "span",
            { class: "topo-node__body" },
            h(
              "span",
              { class: "topo-node__label" },
              stateDot(node),
              h("span", { class: "topo-node__text" }, node.label),
            ),
            h("span", { class: ["topo-node__sub", node.kind !== "kraken" && "mono"] }, nodeSubtitle(node)),
          ),
        ];
  return h(
    "button",
    {
      type: "button",
      class: classes,
      title: nodeTitle(node),
      dataset: { id: node.id },
      aria: { pressed: "false" },
      style: { left: `${pos.x}px`, top: `${pos.y}px`, width: `${pos.width}px`, height: `${pos.height}px` },
      on: { click: () => onSelect(node.id) },
    },
    content,
  );
}

/** True if the edge leads to a channel that is enabled and receiving data. */
export function isLiveEdge(edge, byId, live) {
  const target = byId.get(edge.target);
  return edge.kind === "publishes" && target.enabled && live.has(target.data.topic);
}

/**
 * The SVG layer with one orthogonal path per edge, in the order of `edges`. Call raiseLiveEdges() once the paths are
 * indexed. `parents` maps each node to its parent in the layout forest (see treeParents()): the other edges
 * (a sensor seen by a second host, a channel with a second publisher) get trunks of their own, a bit to the right (see
 * edgeTrunks()), and the class topo-edge--cross.
 */
export function renderEdges(edges, positions, size, { byId, live, parents = {} }) {
  const trunks = edgeTrunks(edges, positions, parents);
  const paths = edges.map((edge, index) =>
    s("path", {
      class: [
        "topo-edge",
        `topo-edge--${edge.kind}`,
        isLiveEdge(edge, byId, live) && "topo-edge--live",
        trunks[index].cross && "topo-edge--cross",
      ],
      d: edgePath(positions[edge.source], positions[edge.target], { trunk: trunks[index].trunk }),
      dataset: { source: edge.source, target: edge.target },
    }),
  );
  return s("svg", { class: "topo-edges", width: size.width, height: size.height, aria: { hidden: "true" } }, paths);
}

/** Move the live edges to the end of the SVG layer, so that their colour is not covered on a shared trunk. */
export function raiseLiveEdges(svg) {
  svg.append(...svg.querySelectorAll(".topo-edge--live"));
}

/** The column captions above the graph. */
export function renderColumnLabels(columns) {
  return columns.map((index) =>
    h("div", { class: "topo-column-label", style: { left: `${COLUMNS[index].x}px` } }, COLUMNS[index].label),
  );
}

/** The legend below the graph. */
export function renderLegend() {
  const swatch = (kind, text) =>
    h(
      "span",
      { class: "topo-legend__item" },
      h("span", { class: `topo-legend__swatch topo-legend__swatch--${kind}` }),
      text,
    );
  return h(
    "div",
    { class: "topo-legend" },
    swatch("kraken", "Kraken node"),
    swatch("host", "Host"),
    swatch("sensor", "Sensor"),
    swatch("channel", "Channel"),
    swatch("disabled", "Disabled"),
    swatch("unconfigured", "Unconfigured"),
  );
}

/** A stat tile. */
export function statTile(label, value, accent = false) {
  return h(
    "div",
    { class: ["stat", accent && "stat--accent"] },
    h("div", { class: "stat__label" }, label),
    h("div", { class: "stat__value" }, value),
  );
}

/**
 * Show the number of nodes drawn {drawn, hidden} in the value of a stat tile: "N", with "(+M hidden)" in small muted
 * text if M nodes are hidden by the filters or the search.
 */
export function showCount(valueEl, { drawn, hidden }) {
  valueEl.replaceChildren(String(drawn));
  if (hidden) {
    valueEl.append(" ", h("span", { class: "stat__hidden" }, `(+${hidden} hidden)`));
  }
}

/** The sparkline of a channel's buffered history, or a muted note if there is no or too little data. */
export function renderSparkline(values) {
  const points = sparklinePoints(values);
  if (!points) {
    return h("span", { class: "topo-panel__nodata" }, values.length ? "Too few points for a trend" : "No data");
  }
  return s(
    "svg",
    { class: "topo-sparkline", viewBox: "0 0 300 34", preserveAspectRatio: "none", aria: { hidden: "true" } },
    s("polyline", { points }),
  );
}

const SENSOR_KINDS = { generic: "Generic", tinkerforge: "Tinkerforge", labnode: "Labnode" };

/** The caption above the panel title. */
export function kindLabel(node) {
  switch (node.kind) {
    case "kraken":
      return "Kraken node";
    case "host":
      return `Host · ${node.data.driver ?? "unknown driver"}`;
    case "orphans":
      return "Missing host";
    case "sensor":
      return `${node.unconfigured ? "Unconfigured sensor" : "Sensor"} · ${SENSOR_KINDS[node.data.subkind]}`;
    default:
      return "Channel (MQTT topic)";
  }
}

function field(label, value, { mono = false, id = null } = {}) {
  return h(
    "div",
    { class: "topo-panel__field" },
    h("dt", {}, label),
    h("dd", { class: mono && "mono", dataset: id ? { field: id } : undefined }, value),
  );
}

const text = (value) => (value === null || value === undefined || value === "" ? "–" : String(value));

/** The key fields of a node, as <div><dt/><dd/></div> entries. `parents` are the nodes linked to it. */
export function panelFields(node, parents) {
  const data = node.data;
  const enabled = field("Enabled", stateBadge(data.self_enabled ?? node.enabled));
  const modified = field("Modified", "…", { id: "modified" });
  // A UUID with a button to copy it next to the label
  const uuidField = (id) => field(["UUID", copyButton(id, { label: "Copy UUID" })], id, { mono: true });
  // The id of the configuration document of a host or sensor
  const uuid = () => uuidField(node.ref.id);
  // The hosts a running Kraken node reports to serve, and the hosts the configuration assigns to it
  const hosts = () => [
    ...(node.reportedHosts === null ? [] : [field("Hosts reported", String(node.reportedHosts))]),
    field("Hosts configured", String(node.hostCount)),
  ];
  switch (node.kind) {
    case "kraken":
      if (!node.status) {
        if (node.unseen) {
          return [uuidField(data.node_id), field("State", UNSEEN_TEXT), ...hosts()];
        }
        return [data.node_id ? uuidField(data.node_id) : field("UUID", "Any (unassigned)", { mono: true }), ...hosts()];
      }
      // The UUID first, like hosts and sensors
      return [
        uuidField(data.node_id),
        field("State", onlineText(node.status)),
        field("Hostname", text(node.status.hostname), { mono: true }),
        field("Address", text(node.status.address), { mono: true }),
        field("Version", text(node.status.version), { mono: true }),
        ...hosts(),
      ];
    case "host":
      return [
        uuid(),
        enabled,
        field("Driver", text(data.driver), { mono: true }),
        modified,
        field(
          "Address",
          data.hostname === null || data.hostname === undefined ? "–" : hostAddress(data.hostname, data.port),
          { mono: true },
        ),
        ...(data.pad === null || data.pad === undefined
          ? []
          : [field("PAD / SAD", `${data.pad} / ${text(data.sad)}`, { mono: true })]),
        // The label of the node if it published one, otherwise its id. No node, or the zero UUID of the daemon: any
        knownNode(data.node_id ?? "")?.label
          ? field("Kraken node", knownNode(data.node_id).label)
          : field("Kraken node", isUnassigned(data.node_id) ? "Any (unassigned)" : data.node_id, { mono: true }),
        // Whether a Kraken node is connected to the host, if one published it
        ...(node.online === null || node.online === undefined ? [] : [field("State", onlineText(node))]),
      ];
    case "orphans":
      return [];
    case "sensor":
      if (node.unconfigured) {
        return [
          field("Type", text(data.driver)),
          ...(data.uid === null ? [] : [field("UID", formatUid(data.uid, data.subkind), { mono: true })]),
          field("Host", parents.map((parent) => parent.label).join(", ")),
          ...(data.started ? [field("Found", formatDateTime(data.started))] : []),
        ];
      }
      return [
        uuid(),
        enabled,
        field(
          "Host",
          parents.length ? parents.map((parent) => parent.label).join(", ") : node.notFound ? "Not found" : "–",
        ),
        modified,
        data.subkind === "generic"
          ? field("Driver", text(data.driver), { mono: true })
          : field("UID", formatUid(data.uid, data.subkind), { mono: true }),
      ];
    default:
      return [
        field("Unit", text(data.unit), { mono: true }),
        field("Interval", data.interval === null || data.interval === undefined ? "–" : `${data.interval} s`, {
          mono: true,
        }),
        enabled,
        field("Publishers", parents.map((parent) => parent.label).join(", ")),
      ];
  }
}

/** The problems of a node shown as alerts in the panel. */
export function panelAlerts(node) {
  const alerts = nodeWarnings(node).map((warning) => alertBox("warning", "warning", warning));
  if (node.unconfigured) {
    alerts.push(
      alertBox(
        "note",
        "runtime",
        "A host found this device, but there is no sensor config for it, so it sends no data.",
      ),
    );
  }
  if (node.kind === "orphans" || node.flags.includes("orphan")) {
    alerts.push(
      alertBox("error", "cross", "The configured host does not exist. Assign an existing host in the configuration."),
    );
  }
  return alerts;
}

/**
 * The "Plot live data" button. It is disabled if there are more channels than the live page plots at once. It is only
 * marked as disabled, because browsers do not show the tooltip, that explains why, on a disabled button.
 */
function plotButton(count, href) {
  if (count > MAX_PLOTTED) {
    const why =
      `${count} channels: too many to plot at once (at most ${MAX_PLOTTED}). ` +
      "Select a host or sensor with fewer channels.";
    return h(
      "button",
      { class: "button button--primary", type: "button", "aria-disabled": "true", title: why },
      "Plot live data",
    );
  }
  return h("a", { class: "button button--primary", href }, "Plot live data");
}

/**
 * The detail panel content of a node.
 *
 * `channels` are the channel nodes to list with a sparkline slot each, `topics` the topics of the "Plot live data"
 * link, `editRef` the configuration document to edit. Sparkline slots carry data-sparkline=<topic>, the latest values
 * data-value=<topic>, so the page can fill and update them.
 */
export function renderPanel(node, { parents, channels, topics, editRef, live, urls, now = null }) {
  const description = node.kind === "kraken" && node.id === ANY_NODE_ID ? UNASSIGNED_TEXT : node.data.description;
  const fields = panelFields(node, parents);
  const channelList = channels.length
    ? h(
        "div",
        { class: "topo-panel__channels" },
        h("div", { class: "topo-panel__heading" }, "Channels"),
        channels.map((channel) =>
          h(
            "div",
            { class: "topo-panel__channel" },
            h(
              "div",
              { class: "topo-panel__channel-head" },
              h(
                "span",
                { class: "topo-panel__topic mono", title: channel.data.topic },
                channel.channelName
                  ? `${channel.channelName} · ${channel.data.topic}`
                  : channel.data.sid === null || channel.data.sid === undefined
                    ? channel.data.topic
                    : `sid ${channel.data.sid} · ${channel.data.topic}`,
              ),
              h(
                "span",
                {
                  class: "topo-panel__value mono",
                  dataset: { value: channel.data.topic },
                  title: channelValueTitle(channel, live, now),
                },
                channelValueText(channel, live),
              ),
            ),
            h("div", { class: "topo-panel__spark", dataset: { sparkline: channel.data.topic } }),
          ),
        ),
      )
    : null;
  const query = new URLSearchParams(topics.map((topic) => ["topic", topic])).toString();
  const hasLogs = hasNodeLogs(node);
  const actions = [
    topics.length ? plotButton(topics.length, `${urls.liveUrl}?${query}`) : null,
    editRef
      ? h("a", { class: "button", href: `${urls.configUrl}${editRef.collection}/${editRef.id}/` }, "Edit config")
      : null,
    // Only staff can create configs, like the "New" button of the configuration pages
    node.unconfigured && urls.canEdit === "true"
      ? h(
          "a",
          {
            class: "button",
            href: newConfigUrl(urls.configUrl, node.data.subkind, node.data.uid, node.data.device_uuid),
          },
          "Create config",
        )
      : null,
    hasLogs
      ? h(
          "button",
          { type: "button", class: "button", dataset: { logs: "" }, aria: { expanded: "false", controls: LOGS_ID } },
          "Show logs",
        )
      : null,
  ];
  return [
    h(
      "div",
      { class: "topo-panel__head" },
      h("div", { class: "topo-panel__kicker" }, kindLabel(node)),
      h("h2", { class: "topo-panel__title" }, node.label),
      description ? h("p", { class: "topo-panel__description" }, description) : null,
    ),
    panelAlerts(node),
    fields.length ? h("dl", { class: "topo-panel__fields" }, fields) : null,
    channelList,
    actions.some(Boolean) ? h("div", { class: "topo-panel__actions" }, actions) : null,
    // Filled by the page when the "Show logs" button is clicked
    hasLogs
      ? h("section", { class: "topo-logs", id: LOGS_ID, hidden: true, aria: { label: "Logs of the node" } })
      : null,
  ];
}

/** The id of the logs section of the panel, controlled by the "Show logs" button. */
export const LOGS_ID = "topo-panel-logs";

/** True if the node is a Kraken node, that publishes its logs (not the virtual "Any node"). */
export function hasNodeLogs(node) {
  return node.kind === "kraken" && node.id !== ANY_NODE_ID && Boolean(node.data.node_id);
}

/** The log levels of the node logs, the most severe first: [level, title of its group]. */
export const LOG_LEVELS = [
  ["critical", "Critical"],
  ["error", "Errors"],
  ["warning", "Warnings"],
  ["info", "Info"],
  ["debug", "Debug"],
];

function logEntry(entry, kind) {
  return h(
    "li",
    { class: ["topo-log", `topo-log--${kind}`] },
    h(
      "div",
      { class: "topo-log__meta" },
      h("span", { class: "topo-log__level" }, entry.level || kind.toUpperCase()),
      h(
        "time",
        { class: "topo-log__time mono", datetime: isoTime(entry.timestamp) },
        formatDateTime(entry.timestamp, { seconds: true }),
      ),
      entry.logger ? h("span", { class: "topo-log__logger mono", title: "Logger" }, entry.logger) : null,
    ),
    h("p", { class: "topo-log__message" }, entry.message || "–"),
    entry.exception
      ? h(
          "details",
          { class: "topo-log__trace" },
          h("summary", {}, "Traceback"),
          h("pre", { class: "mono" }, entry.exception),
        )
      : null,
  );
}

function logGroup(kind, title, entries) {
  return h(
    "div",
    { class: "topo-logs__group" },
    h("div", { class: "topo-panel__heading" }, `${title} · ${entries.length}`),
    // The newest first
    h(
      "ol",
      { class: "topo-logs__list" },
      [...entries].reverse().map((entry) => logEntry(entry, kind)),
    ),
  );
}

/**
 * The content of the logs section: the last log entries a node published per log level (GET
 * /api/live/nodes/<id>/logs/, each list null if it was not published, the oldest entry first). Each level with entries
 * is a group, the most severe first, the newest entry first. `online` is the state of the node: true, false or null
 * (unknown).
 */
export function renderLogs(logs, online) {
  const heading = h("div", { class: "topo-logs__title" }, "Last log entries");
  if (LOG_LEVELS.every(([kind]) => logs[kind] === null || logs[kind] === undefined)) {
    const reason =
      online === true
        ? "This node has not published any logs. Older versions of the Kraken daemon do not publish them."
        : online === false
          ? "No logs received from this node. It is offline."
          : "No logs received from this node.";
    return [heading, h("p", { class: "topo-logs__note" }, reason)];
  }
  const groups = LOG_LEVELS.map(([kind, title]) => [kind, title, logs[kind] ?? []]).filter(
    ([, , entries]) => entries.length,
  );
  const problems = groups.some(([kind]) => kind === "critical" || kind === "error" || kind === "warning");
  return [
    heading,
    online === false && groups.length
      ? h("p", { class: "topo-logs__note" }, "The node is offline. These are the last logs it published.")
      : null,
    problems ? null : h("p", { class: "topo-logs__note topo-logs__note--ok" }, icon("check"), "No errors or warnings"),
    ...groups.map(([kind, title, entries]) => logGroup(kind, title, entries)),
  ];
}

/** The latest value of a channel as text for the panel. */
export function channelValueText(channel, live) {
  const entry = live.get(channel.data.topic);
  return entry ? formatEngineering(entry.value, entry.unit ?? channel.data.unit ?? "") : "no data";
}
