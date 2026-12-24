/**
 * The data the editor of a configuration document (pages/config_edit.js) needs besides the document: its collection,
 * the referenced documents, the Kraken nodes and the live devices, and the values a new document starts with.
 */

import { ApiError, getJSON } from "../lib/api.js";
import { loadPage } from "../lib/retry.js";
import { formatUid } from "../topology/model.js";
import { findCollection, hasHint, referencedSlugs } from "./descriptors.js";
import { knownNodeIds, krakenNodeIds, loadKnownNodes } from "./nodes.js";
import { DISCOVERED_KINDS, unconfiguredDevices } from "./unconfigured.js";
import { collectionUrl } from "./urls.js";

/**
 * The values of a new document given in the query of the page: `uid` (the uid of a device without a config) and `id`
 * (the uuid of the device, if the collection finds its documents by it), see config/unconfigured.js.
 */
export function prefillOf(collection, search) {
  const query = new URLSearchParams(search);
  const prefill = {};
  if (/^\d+$/.test(query.get("uid") ?? "")) {
    prefill.uid = Number(query.get("uid"));
  }
  const id = query.get("id");
  if (collection.id_from_device && id) {
    prefill.id = id;
  }
  return prefill;
}

/**
 * The collection with an editable, required id, for a new document of a collection that finds its documents by the
 * uuid of their device (`id_from_device`, e.g. a LabNode): the id must be the uuid of the device.
 */
export function withDeviceId(collection) {
  const field = (desc) =>
    desc.name === "id"
      ? {
          ...desc,
          read_only: false,
          required: true,
          hint: "device-uuid",
          description: "The UUID of the device. The daemon finds the config by it.",
        }
      : desc;
  return { ...collection, form: { ...collection.form, fields: collection.form.fields.map(field) } };
}

async function loadReferences(collection, root, fetchFn) {
  const references = {};
  for (const slug of referencedSlugs(collection.form)) {
    try {
      references[slug] = (
        await getJSON(collectionUrl(root.dataset.collectionUrl, root.dataset.slug, slug), { fetchFn })
      ).documents;
    } catch {
      references[slug] = [];
    }
  }
  return references;
}

/**
 * The Kraken nodes to choose from: the nodes of the hosts in the graph (`graphIds`) and the nodes that published their
 * status, e.g. a new node that serves no host yet. The node dropdown sorts them by name, see nodeInput() of
 * config/form.js.
 */
export function nodeChoices(graphIds) {
  const seen = new Set(graphIds.map((id) => id.toLowerCase()));
  return [...graphIds, ...knownNodeIds().filter((id) => !seen.has(id.toLowerCase()))];
}

/**
 * The devices of the kind of `collection` that a host found without a config, to choose the device of a new config
 * from (see deviceInput() of config/form.js): [{uuid, uid, text}].
 */
export function deviceChoices(collection, data) {
  const subkind = DISCOVERED_KINDS[collection.slug];
  return unconfiguredDevices(data, subkind)
    .filter(({ device }) => device.device_uuid)
    .map(({ device, host }) => ({
      uuid: device.device_uuid,
      uid: device.uid,
      text: [
        device.driver || "Unknown device",
        `UID ${formatUid(device.uid, subkind)}`,
        host.label || host.host_uuid,
      ].join(" · "),
    }));
}

/**
 * Load the live devices (GET /api/live/devices/): the devices without a config, for a new config of a collection that
 * finds its documents by the device uuid, and the types of the devices, that name the channels (config/channels.js).
 * Null if neither is needed or the devices could not be loaded: "Other…" still takes the UUID, the sids are shown.
 */
async function loadDevices(collection, root, fetchFn, isNew) {
  if (!((isNew && collection.id_from_device) || collection.device_types) || !root.dataset.devicesUrl) {
    return null;
  }
  try {
    return await getJSON(root.dataset.devicesUrl, { fetchFn });
  } catch {
    return null;
  }
}

/** Load the ids of the Kraken nodes of the hosts in the graph, and the names of the nodes as well. */
async function loadGraphNodeIds(collection, root, fetchFn) {
  if (!hasHint(collection.form, "kraken-node-id")) {
    return [];
  }
  const graphIds = async () => {
    if (!root.dataset.graphUrl) {
      return [];
    }
    try {
      return krakenNodeIds(await getJSON(root.dataset.graphUrl, { fetchFn }));
    } catch {
      return [];
    }
  };
  const [ids] = await Promise.all([graphIds(), loadKnownNodes(root.dataset.devicesUrl, { fetchFn })]);
  return ids;
}

/**
 * Load the data of the editor. While the configuration database or the server is unavailable, the load is retried
 * (lib/retry.js). Returns null if it failed, else {collection, document, references, graphNodeIds, devices,
 * liveDevices}: `document` is null for a new document (no `docUrl`), `devices` are the choices of deviceChoices() and
 * `liveDevices` the devices of GET /api/live/devices/, for the device types that name the channels.
 */
export async function loadEditorData(root, docUrl, { fetchFn, doc, location, setTimeoutFn }) {
  let data = null;
  const loaded = await loadPage(
    async () => {
      const schema = await getJSON(root.dataset.schemaUrl, { fetchFn });
      let collection;
      try {
        collection = findCollection(schema, root.dataset.slug);
      } catch (error) {
        throw new ApiError(error.message, 404); // not retried
      }
      const document = docUrl ? await getJSON(docUrl, { fetchFn }) : null;
      const [references, graphNodeIds, live] = await Promise.all([
        loadReferences(collection, root, fetchFn),
        loadGraphNodeIds(collection, root, fetchFn),
        loadDevices(collection, root, fetchFn, !docUrl),
      ]);
      const devices = live && !docUrl && collection.id_from_device ? deviceChoices(collection, live) : [];
      data = { collection, document, references, graphNodeIds, devices, liveDevices: live?.devices ?? [] };
      return true;
    },
    { root, subject: "configuration", doc, location, setTimeoutFn },
  );
  return loaded ? data : null;
}
