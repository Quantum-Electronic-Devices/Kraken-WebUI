/**
 * The database sections of a sensor: each channel has one, its row in the sensor data database. They are part of the
 * form (form.js), but not of the document in the configuration database.
 */

import { h } from "../lib/dom.js";
import { CHANNEL_LIST } from "./channels.js";

/** The section of a channel that is its row in the sensor data database, see configdb.datadb. */
export const DATA_DB_FIELD = "database";

/** Whether a descriptor (e.g. `collection.form`) has a database section anywhere, i.e. describes a sensor. */
export function hasDataDbField(desc) {
  if (desc.name === DATA_DB_FIELD && desc.widget === "fieldset") {
    return true;
  }
  return [...(desc.fields ?? []), desc.values, desc.items].some((child) => child && hasDataDbField(child));
}

/** The status of the sensor data database while it is available (`_data_db` of a sensor). */
export const DATA_DB_AVAILABLE = Object.freeze({ available: true, configured: true, reason: null });

/**
 * Shown in the database section of a channel while the sensor data database is unavailable (`status`, see
 * DATA_DB_AVAILABLE, with an optional `text` that replaces the default, and an optional `tooltip` of the locked
 * section). Without a host, admins get a link to the settings page (`settingsUrl`, null for other users).
 */
export function dataDbNote(status, settingsUrl) {
  if (status.text) {
    return h("p", { class: "field__hint config-group__note" }, status.text);
  }
  if (status.configured) {
    const reason = status.reason ? ` (${status.reason})` : "";
    const text = status.message ?? `The sensor data database is unavailable${reason}.`;
    return h("p", { class: "field__hint config-group__note" }, `${text} The database settings cannot be changed now.`);
  }
  const page = settingsUrl ? h("a", { href: settingsUrl }, "admin settings page") : "admin settings page";
  const action = settingsUrl ? "Set its host on the " : "An admin can set its host on the ";
  return h(
    "p",
    { class: "field__hint config-group__note" },
    "No sensor data database is configured. ",
    action,
    page,
    ".",
  );
}

export const isPlainObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);

/** The channel with the sid `sid` of a version of a document, undefined if it has none. */
function channelOf(doc, sid) {
  const channels = Array.isArray(doc?.[CHANNEL_LIST]) ? doc[CHANNEL_LIST] : [];
  return channels.find((channel) => isPlainObject(channel) && channel.sid === sid);
}

/**
 * A copy of a document with `fn(channel, pick)` applied to each of its channels, where `pick(other)` is the channel
 * with the same sid of another version of the document (or undefined).
 */
function eachChannel(target, fn) {
  if (!Array.isArray(target[CHANNEL_LIST])) {
    return { ...target };
  }
  const channels = target[CHANNEL_LIST].map((channel) =>
    isPlainObject(channel) ? fn(channel, (other) => channelOf(other, channel.sid)) : channel,
  );
  return { ...target, [CHANNEL_LIST]: channels };
}

/**
 * Where a database section given to buildForm() was loaded from, if it was edited since: see fieldsetControl() of
 * form.js.
 */
export const DATA_DB_LOADED = Symbol("loaded database section");

/**
 * A copy of the document `target` with the database sections of `source`, where `source` has them (not undefined).
 * With `loaded`, the version the form was loaded with, the copied sections stay edited: they are saved, even if the
 * form is built anew with them (e.g. after raw editing).
 */
export function copyDataDb(target, source, loaded = null) {
  return eachChannel(target, (part, pick) => {
    const section = pick(source)?.[DATA_DB_FIELD];
    if (section === undefined) {
      return { ...part };
    }
    return {
      ...part,
      [DATA_DB_FIELD]:
        loaded && isPlainObject(section) ? { ...section, [DATA_DB_LOADED]: pick(loaded)?.[DATA_DB_FIELD] } : section,
    };
  });
}

/**
 * The form value `value` with a database section in each channel. The form leaves out the unchanged ones: they are
 * those of the version of the document it was loaded with (`docs`, the first one that has the section).
 */
export function withDataDb(value, ...docs) {
  return [value, ...docs].reduceRight((filled, doc) => copyDataDb(filled, doc), value);
}

/**
 * Whether two versions of a document are the same: the document itself, and the rows of its database sections, which
 * can be changed without the document. Rows that were not read in one of the versions are not compared.
 */
export function sameVersion(a, b) {
  const [rows, others] = [a, b].map((doc) => doc._data_db?.revision);
  return a._revision === b._revision && (!rows || !others || rows === others);
}

/**
 * The document without its database sections: they are rows of the sensor data database, not part of the document
 * in the configuration database (the JSON preview and raw editing).
 */
export function withoutDataDb(value) {
  return eachChannel(value, (part) => {
    const { [DATA_DB_FIELD]: _section, ...rest } = part;
    return rest;
  });
}

/**
 * Copy the database sections of the channels and `_data_db` of `current` to a newer version of the document that comes
 * without them: from the change stream (the configuration database does not store them), or read while the sensor
 * data database was unavailable.
 */
export function keepDataDb(theirs, current) {
  if (theirs._data_db?.available || !current?._data_db) {
    return theirs;
  }
  return copyDataDb({ ...theirs, _data_db: current._data_db }, current);
}
