/** The channel list of the sidebar: channels grouped by the sensor publishing them, from the topology graph. */

import { matchesUuid } from "../lib/search.js";
import { naturalCompare } from "../lib/sort.js";

export const NOT_IN_CONFIG = "Not in config database";

/**
 * Index the channels of a topology graph (see topology/graph.py): topic -> {group, enabled, unit, uuids}. The group is
 * the label of the first sensor of the channel's ``data.publishers``, in the order of the server like the conflict
 * tooltip of the topology (by label, then sid), or else of the first sensor with a ``publishes`` edge to the channel.
 * `unit` is the configured unit, `uuids` are the ids of the sensors that publish the channel. A null graph gives an
 * empty index.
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
        unit: node.data.unit ?? null,
        uuids: (node.data.publishers ?? []).map((item) => item.sensor),
      });
    }
  }
  return index;
}

/**
 * Group topics for the sidebar: the groups in natural order of their labels, "Not in config database" last, the topics
 * of a group in natural order (case insensitive, numbers by their value). Returns [{label, topics: [...]}].
 */
export function groupTopics(topics, index) {
  const labels = new Set([...index.values()].map((info) => info.group).filter((label) => label !== NOT_IN_CONFIG));
  const groups = new Map([...[...labels].sort(naturalCompare), NOT_IN_CONFIG].map((label) => [label, []]));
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

/**
 * Whether a topic matches the filter text: a case-insensitive substring of the topic, its group label or the UUID of a
 * sensor that publishes it (`uuids`).
 */
export function matchesFilter(topic, group, text, uuids = []) {
  const needle = text.trim().toLowerCase();
  return (
    !needle ||
    topic.toLowerCase().includes(needle) ||
    group.toLowerCase().includes(needle) ||
    matchesUuid(uuids, needle)
  );
}
