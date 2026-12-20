import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

import { deleteDialog, hostDeleteEffects, sensorValue } from "../config/delete_question.js";
import { ALTERNATIVE, confirmDialog } from "../lib/confirm_dialog.js";

const HOST = "6B1F0C9E-0000-4000-8000-000000000001";
const OTHER = "6b1f0c9e-0000-4000-8000-000000000002";

const host = (id, label) => ({ id: `host:${id}`, kind: "host", label, ref: { collection: "hosts", id } });
const sensor = (kind, id, label) => ({
  id: `sensor:${kind}:${id}`,
  kind: "sensor",
  label,
  ref: { collection: `${kind}-sensors`, id },
});
const edge = (source, target, kind) => ({ id: `${kind}:${source}->${target}`, source, target, kind });
const ref = (kind, id) => ({ collection: `${kind}-sensors`, id });

/** A graph with the host HOST: two generic sensors on it, one on OTHER, and Tinkerforge sensors found by `tfHosts`. */
function graph(tfHosts) {
  const hostIds = tfHosts.map((id) => `host:${id}`);
  return {
    nodes: [
      host(HOST.toLowerCase(), "Bench"),
      host(OTHER, "Lab"),
      { id: "discovery:tinkerforge", kind: "discovery", label: "Tinkerforge", data: { hosts: tfHosts.length } },
      sensor("generic", "a", "DMM"),
      sensor("generic", "b", "Scope"),
      sensor("generic", "c", "Furnace"),
      sensor("tinkerforge", "t", "Climate"),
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

describe("the dialog before deleting", () => {
  it("finds the generic sensors of a host and the sensors only it finds", () => {
    assert.deepEqual(hostDeleteEffects(graph([HOST.toLowerCase()]), HOST), {
      generic: [
        { label: "DMM", ref: ref("generic", "a") },
        { label: "Scope", ref: ref("generic", "b") },
      ],
      discovered: [{ label: "Climate", ref: ref("tinkerforge", "t") }],
    });
    // Another host of the driver still finds the Tinkerforge sensors
    assert.deepEqual(hostDeleteEffects(graph([HOST.toLowerCase(), OTHER]), HOST).discovered, []);
    assert.deepEqual(hostDeleteEffects(graph([HOST.toLowerCase()]), OTHER), {
      generic: [{ label: "Furnace", ref: ref("generic", "c") }],
      discovered: [],
    });
    // With another Tinkerforge host: a bricklet only stops if only this host finds it now
    const two = graph([HOST.toLowerCase(), OTHER]);
    const found = (...hosts) => hosts.map((host) => ({ host_uuid: host, device_uuid: "T" }));
    assert.deepEqual(hostDeleteEffects(two, HOST, found(HOST)).discovered, [
      { label: "Climate", ref: ref("tinkerforge", "t") },
    ]);
    assert.deepEqual(hostDeleteEffects(two, HOST, found(HOST, OTHER)).discovered, []);
    assert.deepEqual(hostDeleteEffects(two, HOST, found(OTHER)).discovered, []);
    assert.deepEqual(hostDeleteEffects(two, HOST, [{ host_uuid: HOST, device_uuid: "other" }]).discovered, []);
    // Not in the graph, e.g. a host created meanwhile
    assert.deepEqual(hostDeleteEffects(graph([]), "unknown"), { generic: [], discovered: [] });
  });

  it("sorts the sensors by name, numbers by their value, ties by the name", () => {
    const g = graph([HOST.toLowerCase()]);
    g.nodes.find((node) => node.id === "sensor:generic:a").label = "Lab 10";
    g.nodes.find((node) => node.id === "sensor:generic:b").label = "lab 2";
    assert.deepEqual(
      hostDeleteEffects(g, HOST).generic.map((s) => s.label),
      ["lab 2", "Lab 10"],
    );
    g.nodes.find((node) => node.id === "sensor:generic:a").label = "Lab 2";
    assert.deepEqual(
      hostDeleteEffects(g, HOST).generic.map((s) => s.label),
      ["Lab 2", "lab 2"],
    );
  });

  it("offers the sensors that stop to delete as well", () => {
    assert.deepEqual(deleteDialog("Bench"), {
      title: 'Delete "Bench"?',
      text: "This cannot be undone.",
      groups: [],
    });
    const two = [
      { label: "DMM", ref: ref("generic", "a") },
      { label: "Scope", ref: ref("generic", "b") },
    ];
    const one = [{ label: "Climate", ref: ref("tinkerforge", "t") }];
    assert.deepEqual(deleteDialog("Bench", { generic: two, discovered: one }).groups, [
      {
        text: "2 generic sensors use this host and stop until they get another one. Delete as well:",
        options: [
          { value: "generic-sensors/a", label: "DMM" },
          { value: "generic-sensors/b", label: "Scope" },
        ],
      },
      {
        text: "1 sensor is only found by this host and stops being read. Delete as well:",
        options: [{ value: "tinkerforge-sensors/t", label: "Climate" }],
      },
    ]);
    assert.deepEqual(
      deleteDialog("Bench", { generic: one, discovered: two }).groups.map((group) => group.text),
      [
        "1 generic sensor uses this host and stops until it gets another one. Delete as well:",
        "2 sensors are only found by this host and stop being read. Delete as well:",
      ],
    );
    assert.equal(sensorValue(ref("labnode", "x")), "labnode-sensors/x");
  });

  it("warns that the data of a sensor stays, and offers to disable an enabled sensor instead", () => {
    const enabled = deleteDialog("DMM", undefined, { enabled: true });
    assert.deepEqual(enabled.groups, []);
    assert.equal(
      enabled.note,
      "Deleting the sensor config will not delete the sensor data. To prevent orphaned data, disable the sensor.",
    );
    assert.equal(enabled.alternative, "Disable sensor");
    // Already disabled: nothing to offer, but keeping it so keeps its data findable
    const disabled = deleteDialog("DMM", undefined, { enabled: false });
    assert.equal(
      disabled.note,
      "Deleting the sensor config will not delete the sensor data. To prevent orphaned data, keep the disabled sensor.",
    );
    assert.equal("alternative" in disabled, false);
    assert.equal("checkedNote" in disabled, false);
  });

  it("asks plainly for a sensor without stored data, and warns if that is not known", () => {
    const sensor = { id: "AB-1", enabled: true };
    assert.deepEqual(deleteDialog("DMM", undefined, sensor, { "ab-1": false }), {
      title: 'Delete "DMM"?',
      text: "This cannot be undone.",
      groups: [],
    });
    for (const stored of [{ "ab-1": true }, { other: false }, null]) {
      assert.equal(deleteDialog("DMM", undefined, sensor, stored).alternative, "Disable sensor");
    }
  });

  it("warns about the sensors of a host that have stored data only", () => {
    const effects = {
      generic: [{ ref: ref("generic", "a"), label: "DMM" }],
      discovered: [{ ref: ref("tinkerforge", "t"), label: "Climate" }],
    };
    const quiet = (stored) =>
      deleteDialog("Bench", effects, null, stored).groups.map((group) => group.options[0].quiet ?? false);
    assert.deepEqual(quiet({ a: false, t: true }), [true, false]);
    assert.deepEqual(quiet({ a: false }), [true, false]);
    assert.equal("checkedNote" in deleteDialog("Bench", effects, null, { a: false, t: true }), true);
    // None of them has data: nothing to warn about
    const plain = deleteDialog("Bench", effects, null, { a: false, t: false });
    assert.deepEqual(quiet({ a: false, t: false }), [true, true]);
    assert.equal("checkedNote" in plain, false);
  });

  it("warns that the data of the sensors of a host stays, for the sensors that can be deleted as well", () => {
    const sensors = [{ ref: ref("generic", "a"), label: "DMM" }];
    for (const effects of [
      { generic: sensors, discovered: [] },
      { generic: [], discovered: sensors },
    ]) {
      const host = deleteDialog("Bench", effects);
      assert.equal(
        host.checkedNote,
        "Deleting the sensor config will not delete the sensor data. To prevent orphaned data, keep the sensors.",
      );
      assert.equal("note" in host, false);
    }
  });
});

describe("the confirm dialog", () => {
  const proto = window.HTMLDialogElement.prototype;
  afterEach(() => {
    delete proto.showModal;
    delete proto.close;
  });
  const content = {
    title: 'Delete "Bench"?',
    text: "This cannot be undone.",
    groups: [
      {
        text: "Delete as well:",
        options: [
          { value: "a", label: "DMM" },
          { value: "b", label: "Scope" },
        ],
      },
    ],
  };
  const dialog = () => document.querySelector("dialog.confirm-dialog");

  it("resolves with the checked options, none by default, and goes away", async () => {
    const answer = confirmDialog({ ...content, doc: document });
    const el = dialog();
    assert.equal(el.hasAttribute("open"), true);
    assert.equal(el.querySelector("h2").textContent, 'Delete "Bench"?');
    assert.equal(el.getAttribute("aria-labelledby"), el.querySelector("h2").id);
    const boxes = [...el.querySelectorAll(".confirm-dialog__options input[type=checkbox]")];
    assert.deepEqual(
      boxes.map((box) => box.checked),
      [false, false],
    );
    assert.equal(el.querySelector(".confirm-dialog__group").getAttribute("aria-label"), "Delete as well:");
    // Enter right away cancels: the focus is on Cancel
    assert.equal(document.activeElement.textContent, "Cancel");
    // "Select all" checks and unchecks the options of its group, and follows them
    const all = el.querySelector(".confirm-dialog__all");
    const click = (box, checked) => {
      box.checked = checked;
      box.dispatchEvent(new Event("change"));
    };
    click(all, true);
    assert.deepEqual(
      boxes.map((box) => box.checked),
      [true, true],
    );
    click(boxes[0], false);
    assert.equal(all.checked, false);
    assert.equal(all.indeterminate, true);
    click(boxes[0], true);
    assert.equal(all.checked, true);
    assert.equal(all.indeterminate, false);
    click(all, false);
    boxes[1].checked = true;
    el.querySelector("form").dispatchEvent(new Event("submit", { cancelable: true }));
    assert.deepEqual(await answer, ["b"]);
    assert.equal(dialog(), null);
    // A single option needs no "Select all"
    const single = confirmDialog({ ...content, groups: [{ text: "One:", options: [{ value: "a", label: "DMM" }] }] });
    assert.equal(dialog().querySelector(".confirm-dialog__all"), null);
    dialog()
      .querySelector("form")
      .dispatchEvent(new Event("submit", { cancelable: true }));
    assert.deepEqual(await single, []);
    // Without options
    const plain = confirmDialog({ title: "Delete?", text: "Sure?", confirmLabel: "Remove", doc: document });
    assert.equal(dialog().querySelector(".button--danger").textContent, "Remove");
    dialog()
      .querySelector("form")
      .dispatchEvent(new Event("submit", { cancelable: true }));
    assert.deepEqual(await plain, []);
  });

  it("shows a note and resolves with ALTERNATIVE when the alternative is chosen", async () => {
    const answer = confirmDialog({ ...content, note: "Data stays.", alternative: "Disable sensor", doc: document });
    const el = dialog();
    const note = el.querySelector(".confirm-dialog__note");
    assert.equal(note.textContent, "Data stays.");
    assert.ok(note.classList.contains("alert--warning"));
    // Between Cancel and the dangerous button; the focus stays on Cancel
    assert.deepEqual(
      [...el.querySelectorAll(".confirm-dialog__actions .button")].map((button) => button.textContent),
      ["Cancel", "Disable sensor", "Delete"],
    );
    assert.equal(document.activeElement.textContent, "Cancel");
    el.querySelector(".confirm-dialog__alternative").click();
    assert.equal(await answer, ALTERNATIVE);
    assert.equal(dialog(), null);
    // Without them: neither is shown
    const plain = confirmDialog({ ...content, doc: document });
    assert.equal(dialog().querySelector(".confirm-dialog__note"), null);
    assert.equal(dialog().querySelector(".confirm-dialog__alternative"), null);
    dialog().querySelector(".close-button").click();
    assert.equal(await plain, null);
  });

  it("shows the note about the checked options only while one of them is checked", async () => {
    const answer = confirmDialog({ ...content, checkedNote: "Data stays.", doc: document });
    const el = dialog();
    const note = el.querySelector(".confirm-dialog__note");
    const change = (box, checked) => {
      box.checked = checked;
      box.dispatchEvent(new Event("change", { bubbles: true }));
    };
    const [first, second] = el.querySelectorAll(".confirm-dialog__options input");
    assert.equal(note.textContent, "Data stays.");
    assert.equal(note.getAttribute("role"), "status");
    // Below the checkboxes, above the buttons
    assert.equal(note.previousElementSibling.className, "confirm-dialog__group");
    assert.equal(note.nextElementSibling.className, "confirm-dialog__actions");
    assert.equal(note.hidden, true);
    change(first, true);
    assert.equal(note.hidden, false);
    change(second, true);
    change(first, false);
    assert.equal(note.hidden, false);
    change(second, false);
    assert.equal(note.hidden, true);
    // "Select all" checks them too
    change(el.querySelector(".confirm-dialog__all"), true);
    assert.equal(note.hidden, false);
    el.querySelector(".close-button").click();
    assert.equal(await answer, null);
  });

  it("does not show the note about the checked options for a quiet option", async () => {
    const groups = [
      {
        text: "Delete as well:",
        options: [
          { value: "a", label: "DMM", quiet: true },
          { value: "b", label: "Scope" },
        ],
      },
    ];
    const answer = confirmDialog({
      title: "Delete?",
      text: "Sure?",
      groups,
      checkedNote: "Data stays.",
      doc: document,
    });
    const el = dialog();
    const note = el.querySelector(".confirm-dialog__note");
    const [quiet, other] = el.querySelectorAll(".confirm-dialog__options input");
    quiet.checked = true;
    quiet.dispatchEvent(new Event("change", { bubbles: true }));
    assert.equal(note.hidden, true);
    other.checked = true;
    other.dispatchEvent(new Event("change", { bubbles: true }));
    assert.equal(note.hidden, false);
    el.querySelector(".close-button").click();
    assert.equal(await answer, null);
  });

  it("resolves with null when cancelled, and uses the native modal where there is one", async () => {
    const calls = [];
    proto.showModal = function showModal() {
      calls.push("showModal");
      this.setAttribute("open", "");
    };
    proto.close = function close() {
      calls.push("close");
      this.dispatchEvent(new Event("close"));
    };
    let answer = confirmDialog({ ...content, doc: document });
    dialog().querySelector(".close-button").click();
    assert.equal(await answer, null);
    answer = confirmDialog(content);
    dialog().querySelector(".confirm-dialog__actions .button:not(.button--danger)").click();
    assert.equal(await answer, null);
    assert.deepEqual(calls, ["showModal", "close", "showModal", "close"]);
  });
});
