import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { MAX_NAMED, deleteQuestion, hostDeleteEffects, namedList } from "../config/delete_question.js";

const HOST = "6B1F0C9E-0000-4000-8000-000000000001";
const OTHER = "6b1f0c9e-0000-4000-8000-000000000002";

const host = (id, label) => ({ id: `host:${id}`, kind: "host", label, ref: { collection: "hosts", id } });
const sensor = (id, label) => ({ id: `sensor:${id}`, kind: "sensor", label });
const edge = (source, target, kind) => ({ id: `${kind}:${source}->${target}`, source, target, kind });

/** A graph with the host HOST: two generic sensors on it, one on OTHER, and Tinkerforge sensors found by `tfHosts`. */
function graph(tfHosts) {
  const hostIds = tfHosts.map((id) => `host:${id}`);
  return {
    nodes: [
      host(HOST.toLowerCase(), "Bench"),
      host(OTHER, "Lab"),
      { id: "discovery:tinkerforge", kind: "discovery", label: "Tinkerforge", data: { hosts: tfHosts.length } },
      sensor("generic:a", "DMM"),
      sensor("generic:b", "Scope"),
      sensor("generic:c", "Furnace"),
      sensor("tinkerforge:t", "Climate"),
      { id: "channel:x", kind: "channel", label: "x" },
    ],
    edges: [
      edge(`host:${HOST.toLowerCase()}`, "sensor:generic:a", "connects"),
      edge(`host:${HOST.toLowerCase()}`, "sensor:generic:b", "connects"),
      edge(`host:${OTHER}`, "sensor:generic:c", "connects"),
      edge("sensor:generic:a", "channel:x", "publishes"),
      ...hostIds.map((id) => edge(id, "discovery:tinkerforge", "may_discover")),
      edge("discovery:tinkerforge", "sensor:tinkerforge:t", "contains"),
    ],
  };
}

describe("the question before deleting", () => {
  it("names the generic sensors of a host and the sensors only it finds", () => {
    assert.deepEqual(hostDeleteEffects(graph([HOST.toLowerCase()]), HOST), {
      generic: ["DMM", "Scope"],
      discovered: ["Climate"],
    });
    // Another host of the driver still finds the Tinkerforge sensors
    assert.deepEqual(hostDeleteEffects(graph([HOST.toLowerCase(), OTHER]), HOST).discovered, []);
    assert.deepEqual(hostDeleteEffects(graph([HOST.toLowerCase()]), OTHER), { generic: ["Furnace"], discovered: [] });
    // Not in the graph, e.g. a host created meanwhile
    assert.deepEqual(hostDeleteEffects(graph([]), "unknown"), { generic: [], discovered: [] });
  });

  it("asks with the sensors that stop", () => {
    assert.equal(deleteQuestion("Bench"), 'Delete "Bench"? This cannot be undone.');
    assert.equal(
      deleteQuestion("Bench", { generic: ["DMM", "Scope"], discovered: ["Climate"] }),
      'Delete "Bench"? This cannot be undone.\n\n' +
        "2 generic sensors use this host and stop until they get another one: DMM, Scope.\n\n" +
        "1 sensor is only found by this host and stops being read: Climate.",
    );
    assert.equal(
      deleteQuestion("Bench", { generic: [], discovered: ["A", "B"] }),
      'Delete "Bench"? This cannot be undone.\n\n2 sensors are only found by this host and stop being read: A, B.',
    );
  });

  it("names at most MAX_NAMED sensors and counts the rest", () => {
    const labels = Array.from({ length: MAX_NAMED + 2 }, (_, i) => `S${i + 1}`);
    assert.equal(namedList(labels), "S1, S2, S3, S4, S5 and 2 more");
    assert.equal(namedList(["A"]), "A");
  });
});
