/** The channel list of the sidebar: channels grouped by the sensor publishing them, from the topology graph. */

import { naturalCompare } from "../lib/sort.js";

export const NOT_IN_CONFIG = "Not in config database";

/**
 * Index the channels of a topology graph (see topology/graph.py): topic -> {group, enabled}. The group is the label
 * of the first sensor of the channel's ``data.publishers``, in the order of the server like the conflict tooltip of
 * the topology (by label, then sid), or else of the first sensor with a ``publishes`` edge to the channel. A null
 * graph gives an empty index.
 */
export function indexGraph(graph) {
  const index = new Map();
  if (!graph) {
    return index;
  }
  const nodes = new Map(graph.nodes.map((node) => [node.id, node]));
  const publisher = new Map();
  for (const edge of graph.edges) {
    if (edge.kind === "publishes" && !publisher.has(edge.target)) {
      publisher.set(edge.target, nodes.get(edge.source));
    }
  }
  for (const node of graph.nodes) {
    if (node.kind === "channel") {
      const sensor = nodes.get(node.data.publishers?.[0]?.node) ?? publisher.get(node.id);
      index.set(node.data.topic, {
        group: sensor ? sensor.label : NOT_IN_CONFIG,
        enabled: node.enabled,
        inConfig: true,
      });
    }
  }
  return index;
}

/**
 * Group topics for the sidebar. Groups keep the order of the graph (sorted by label), "Not in config database"
 * comes last, topics are sorted within a group in natural order like the graph (numbers by their value). Returns [{label, topics: [...]}].
 */
export function groupTopics(topics, index) {
  const groups = new Map();
  for (const info of index.values()) {
    if (info.group !== NOT_IN_CONFIG && !groups.has(info.group)) {
      groups.set(info.group, []);
    }
  }
  groups.set(NOT_IN_CONFIG, []);
  for (const topic of [...new Set(topics)].sort(naturalCompare)) {
    groups.get(index.get(topic)?.group ?? NOT_IN_CONFIG).push(topic);
  }
  return [...groups].filter(([, list]) => list.length).map(([label, list]) => ({ label, topics: list }));
}

/**
 * The maximum number of channels plotted at once. Each plotted channel costs a series, a buffer and redraws in the
 * browser, so the live page and the "Plot live data" button of the topology stop there.
 */
export const MAX_PLOTTED = 20;

/** Whether a topic matches the filter text (case-insensitive substring of the topic or its group label). */
export function matchesFilter(topic, group, text) {
  const needle = text.trim().toLowerCase();
  return !needle || topic.toLowerCase().includes(needle) || group.toLowerCase().includes(needle);
}
