// Example configuration for the local development stack (docker-compose.yml). Run by the "mongo-seed" service with
// mongosh against the "sensor_config" database, the database the Kraken sensor daemon reads its configuration from.
//
// The documents follow the schema of the daemon (database/models.py of PatrickBaus/sensorDaemon). The daemon uses
// uuidRepresentation="standard", so all UUIDs are stored as BSON binary subtype 4, which is what UUID() creates.
//
// The script is idempotent: a document is only inserted if no document with the same _id exists yet, so changes made
// in the web interface survive a restart of the stack. Delete the "mongodb-data" volume to start from scratch.

/* global db, UUID */

// The node id of the demo setup. Set NODE_ID to this value for the daemon (profile "daemon" in docker-compose.yml) to
// make it pick up the hosts below.
const NODE_ID = UUID("a4777632-3de5-4682-a0a7-3f86d879c74d");

const now = new Date();

function insertIfMissing(collection, document) {
  const result = db
    .getCollection(collection)
    .updateOne(
      { _id: document._id },
      { $setOnInsert: { ...document, date_created: now, date_modified: now } },
      { upsert: true },
    );
  const state = result.upsertedCount === 1 ? "inserted" : "exists";
  print(`${collection}: ${document.label} (${state})`);
}

// The unique indexes the daemon creates as well (Beanie, from the Settings of each model)
db.SensorHost.createIndex({ hostname: 1, port: 1 }, { unique: true });
// All sensors share the collection Sensor: the topics are unique among the enabled sensors, the uid among the sensors of
// a type and the host among the generic sensors
db.Sensor.createIndex(
  { "channels.topic": 1 },
  {
    name: "channels.topic_1_enabled_True_channels.topic_exists_True",
    unique: true,
    partialFilterExpression: { enabled: true, "channels.topic": { $exists: true } },
  },
);
for (const type of ["tinkerforge", "labnode"]) {
  db.Sensor.createIndex({ uid: 1 }, { name: `uid_1_type_${type}`, unique: true, partialFilterExpression: { type } });
}
db.Sensor.createIndex(
  { host: 1 },
  { name: "host_1_type_generic", unique: true, partialFilterExpression: { type: "generic" } },
);

// ---------------------------------------------------------------------------------------------------------------------
// 1. A generic SCPI device (a digital multimeter) connected via Ethernet
// ---------------------------------------------------------------------------------------------------------------------
const scpiHostId = UUID("6b1f2f0e-3c39-4c1e-9a49-0d6f4c2a7b11");
insertIfMissing("SensorHost", {
  _id: scpiHostId,
  hostname: "192.168.1.50",
  port: 5025,
  pad: null,
  sad: null,
  driver: "generic_ethernet2",
  node_id: NODE_ID,
  reconnect_interval: 5.0,
  enabled: true,
  label: "DMM lab 101",
  description: "Keysight 34465A digital multimeter, connected via LAN (SCPI raw socket)",
});
insertIfMissing("Sensor", {
  _id: UUID("0d2f6f7e-8a5b-4b8e-b0c1-7f3e2d1c9a01"),
  type: "generic",
  host: scpiHostId,
  driver: "generic_scpi2",
  interval: 1.0,
  on_connect: [
    { function: "write", args: ["*RST"], kwargs: {}, timeout: 1.0 },
    { function: "write", args: ["CONF:VOLT:DC 10"], kwargs: {}, timeout: 1.0 },
  ],
  on_read: { function: "query_number", args: ["READ?"], kwargs: {}, timeout: 2.0 },
  on_after_read: [],
  on_disconnect: [],
  // One channel per value returned by on_read: the sid is the index of the value
  channels: [{ sid: 0, topic: "sensors/lab101/dmm/voltage", unit: "V", description: "" }],
  enabled: true,
  label: "DMM lab 101 voltage",
  description: "DC voltage reference measurement",
});

// ---------------------------------------------------------------------------------------------------------------------
// 2. A Tinkerforge stack (Ethernet Master Extension) with a Humidity Bricklet 2.0
// ---------------------------------------------------------------------------------------------------------------------
insertIfMissing("SensorHost", {
  _id: UUID("3c0a51e4-2f1d-4f6a-8d2b-5e9c7a1b3d22"),
  hostname: "192.168.1.60",
  port: 4223,
  pad: null,
  sad: null,
  driver: "tinkerforge2",
  node_id: NODE_ID,
  reconnect_interval: 3.0,
  enabled: true,
  label: "Tinkerforge lab 101",
  description: "Master Brick with Ethernet Extension",
});
insertIfMissing("Sensor", {
  _id: UUID("9f4e8b2a-6c1d-4e3f-a5b7-2d8c0e1f4a33"),
  type: "tinkerforge",
  uid: 125633, // The Tinkerforge UID (base58 "Hex") as an integer
  channels: [
    {
      sid: 0,
      interval: 1.0,
      trigger_only_on_change: false,
      description: "Relative humidity",
      topic: "sensors/lab101/humidity",
      unit: "%rH",
    },
    {
      sid: 1,
      interval: 1.0,
      trigger_only_on_change: false,
      description: "Ambient temperature",
      topic: "sensors/lab101/temperature",
      unit: "°C",
    },
  ],
  on_connect: [{ function: "set_moving_average_configuration", args: [5, 5], kwargs: {}, timeout: 1.0 }],
  enabled: true,
  label: "Humidity Bricklet 2.0 lab 101",
  description: "Air humidity and temperature next to the optical table",
});

// ---------------------------------------------------------------------------------------------------------------------
// 3. A LabNode (temperature controller)
// ---------------------------------------------------------------------------------------------------------------------
insertIfMissing("SensorHost", {
  _id: UUID("e2d7c4b1-9a3f-4d5e-8c6b-1f0a2e3d4c44"),
  hostname: "192.168.1.70",
  port: 4223,
  pad: null,
  sad: null,
  driver: "labnode",
  node_id: NODE_ID,
  reconnect_interval: 3.0,
  enabled: true,
  label: "LabNode lab 101",
  description: "LabNode PID controller of the laser table",
});
// The id of a LabNode sensor document is the UUID the device reports.
insertIfMissing("Sensor", {
  _id: UUID("5a8c3e1f-7b2d-4c9a-9e0f-3b6d8a2c1e55"),
  type: "labnode",
  uid: 1,
  channels: [
    {
      sid: 0,
      interval: 1000,
      description: "Board temperature",
      topic: "sensors/lab101/labnode/temperature",
      unit: "K",
      timeout: 1.0,
    },
    {
      sid: 17,
      interval: 1000,
      description: "PID output",
      topic: "sensors/lab101/labnode/output",
      unit: "",
      timeout: 1.0,
    },
  ],
  on_connect: [],
  enabled: true,
  label: "LabNode lab 101",
  description: "Temperature controller of the laser table",
});
