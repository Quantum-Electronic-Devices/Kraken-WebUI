import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { channelLabel, deviceTypeOf, functionText, liveDevice } from "../config/channels.js";

const LABNODE_ID = "5a8c3e1f-7b2d-4c9a-9e0f-3b6d8a2c1e55";
const PID = { name: "PID Controller", channels: [{ sid: -1, name: "GET_INPUT" }] };
const TEMPERATURE = { name: "Temperature Bricklet 2.0", channels: [{ sid: 0, name: "get_temperature" }] };
const tinkerforge = { slug: "tinkerforge-sensors", device_types: { 2113: TEMPERATURE } };
const labnode = { slug: "labnode-sensors", device_types: { 0: PID } };

describe("config channels", () => {
  it("names a sid with the sid in brackets", () => {
    assert.equal(channelLabel(0, TEMPERATURE.channels), "get_temperature (0)");
    assert.equal(channelLabel("-1", PID.channels), "GET_INPUT (-1)");
    assert.equal(channelLabel(5, TEMPERATURE.channels), "(5)");
    assert.equal(channelLabel(5), "(5)");
  });

  it("shows a function with its parameters", () => {
    const functions = [
      { name: "set_status_led_config", signature: "(config: LedConfig | int = LedConfig.SHOW_STATUS)" },
    ];
    assert.equal(
      functionText("set_status_led_config", functions),
      "set_status_led_config(config: LedConfig | int = LedConfig.SHOW_STATUS)",
    );
    assert.equal(functionText("write", functions), null);
    assert.equal(functionText("write"), null);
  });

  it("finds the live device of a document", () => {
    const devices = [
      { device_uuid: LABNODE_ID.toUpperCase(), uid: 1, device_type: 0 },
      { device_uuid: "x", uid: 125633, device_type: 2113 },
    ];
    assert.equal(liveDevice("tinkerforge-sensors", devices, { uid: 125633 }), devices[1]);
    assert.equal(liveDevice("tinkerforge-sensors", devices, { uid: 7 }), null);
    assert.equal(liveDevice("tinkerforge-sensors", devices, { uid: "125633" }), null);
    assert.equal(liveDevice("tinkerforge-sensors", devices, null), null);
    // A LabNode by the id of its config, not by its UID (the serial number)
    assert.equal(liveDevice("labnode-sensors", devices, { id: LABNODE_ID, uid: 125633 }), devices[0]);
    assert.equal(liveDevice("labnode-sensors", devices, {}), null);
    assert.equal(liveDevice("labnode-sensors", devices, undefined), null);
  });

  it("finds the device type of a document while its device is online", () => {
    const devices = [
      { device_uuid: LABNODE_ID, uid: 1, device_type: 0 }, // 0 is a type
      { device_uuid: "a", uid: 125633, device_type: 2113 },
      { device_uuid: "b", uid: 2, device_type: null }, // an older daemon
      { device_uuid: "c", uid: 3, device_type: 9999 }, // unknown to the libraries
    ];
    assert.equal(deviceTypeOf(tinkerforge, devices, { uid: 125633 }), TEMPERATURE);
    assert.equal(deviceTypeOf(labnode, devices, { id: LABNODE_ID }), PID);
    assert.equal(deviceTypeOf(tinkerforge, devices, { uid: 2 }), null);
    assert.equal(deviceTypeOf(tinkerforge, devices, { uid: 3 }), null);
    assert.equal(deviceTypeOf(tinkerforge, devices, { uid: 4 }), null);
    // Collections without device types
    assert.equal(deviceTypeOf({ slug: "generic-sensors" }, devices, { uid: 125633 }), null);
    assert.equal(deviceTypeOf({ slug: "generic-sensors", device_types: null }, devices, {}), null);
  });
});
