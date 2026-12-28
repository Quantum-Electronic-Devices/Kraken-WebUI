/**
 * The state of the two databases in the editor (pages/config_edit.js), with an alert for each: the configuration
 * database, which stores the documents, and the sensor data database, which stores the database settings of a sensor.
 */

import { setAlert } from "../lib/dom.js";
import { hiddenAlert } from "./editor_panels.js";
import { DATA_DB_AVAILABLE } from "./data_db.js";

/** That a database is read-only, with the reason if the server sends it: only admins get it. */
const readOnlyText = (database, reason) => `The ${database} is read-only${reason ? `: ${reason}` : "."}`;

/** That the sensor data database is offline: the server sends users who are no admins the `message` for it. */
const offlineText = (status) => status?.message ?? "The sensor data database is offline.";

export class DatabaseStatus {
  /**
   * `configured` tells whether a sensor data database is configured; `onWritable()` is called when the configuration
   * database is writable (again).
   */
  constructor({ configured, onWritable }) {
    this.configured = configured;
    this.onWritable = onWritable;
    /** Whether the database sections were read with the document (`_data_db`), see read(). */
    this.dataDb = null;
    /**
     * The status pushed by the server (service/datapool.py), null until it arrives. The sections are greyed out unless
     * both are available.
     */
    this.dataDbLive = null;
    this.configDbState = null;
    this.dataDbAlert = hiddenAlert("warning", "config-db-alert");
    this.configDbAlert = hiddenAlert("warning", "config-configdb-alert");
  }

  /** Take the status that comes with a stored sensor; a new document (null) has none. */
  read(value) {
    const { configured } = this;
    this.dataDb = value?._data_db ?? { ...DATA_DB_AVAILABLE, available: configured, configured };
  }

  /**
   * Take the status of the configuration database (the stream "configdb", see configdb/status.py): while it is
   * read-only, saving would fail.
   */
  setConfigDb(status) {
    if (status.state === "connected" && this.configDbState !== "connected") {
      this.onWritable();
    }
    this.configDbState = status.state;
    const text = `${readOnlyText("configuration database", status.reason)} Changes cannot be saved.`;
    setAlert(this.configDbAlert, status.state === "read-only" ? text : null);
  }

  /** The status of the database sections, see buildForm(): locked while the database is offline. */
  sections() {
    const live = this.dataDbLive;
    if (!this.dataDb.available || !live || live.connected) {
      return live?.connected && !this.dataDb.available && this.dataDb.configured
        ? {
            ...this.dataDb,
            text: "The sensor data database is online again. Save or reload the page to edit the database settings.",
          }
        : this.dataDb;
    }
    if (!live.configured) {
      return { available: false, configured: false, reason: live.reason };
    }
    if (live.state === "read-only") {
      return {
        available: false,
        configured: true,
        reason: live.reason,
        text: "The sensor data database is read-only. Updating it is locked.",
        tooltip: "Locked while the database is read-only",
      };
    }
    return {
      available: false,
      configured: true,
      reason: live.reason,
      text: `${offlineText(live)} Updating it is locked until it is back.`,
      tooltip: "Locked until the database comes back online",
    };
  }

  /** Show the alert while the database is offline or read-only, but its sections were read with the document. */
  showDataDbAlert() {
    const live = this.dataDbLive;
    const shown = this.dataDb.available && live && !live.connected;
    const text =
      live?.state === "read-only"
        ? `${readOnlyText("sensor data database", live.reason)} ` +
          "Updating it is locked; the other changes can still be saved."
        : `${offlineText(live)} ` + "Updating it is locked until it is back; the other changes can still be saved.";
    setAlert(this.dataDbAlert, shown ? text : null);
  }
}
