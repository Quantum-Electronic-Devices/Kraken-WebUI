/**
 * The requests around deleting a document in the editor (config/editor_requests.js): what the question before it needs
 * to know (config/delete_question.js) and deleting the sensors of a host as well. `root` is the mount element of the
 * editor with the URLs.
 */

import { ApiError, getJSON, sendJSON } from "../lib/api.js";
import { hostDeleteEffects } from "./delete_question.js";
import { collectionUrl } from "./urls.js";

/**
 * The sensors that stop if a host is deleted, from the current graph and the devices the hosts find now; undefined if
 * the document is no host or the graph cannot be loaded, and only those of the graph if the devices cannot be loaded.
 */
export async function deleteEffects(root, { fetchFn }) {
  const { slug, docId, graphUrl, devicesUrl } = root.dataset;
  if (slug !== "hosts" || !graphUrl) {
    return undefined;
  }
  const devices = async () => {
    try {
      return (await getJSON(devicesUrl, { fetchFn })).devices ?? [];
    } catch {
      return [];
    }
  };
  try {
    const [graph, found] = await Promise.all([getJSON(graphUrl, { fetchFn }), devices()]);
    return hostDeleteEffects(graph, docId, found);
  } catch {
    return undefined;
  }
}

/**
 * Which of the sensors `ids` have stored data ({<uuid>: bool}); null if there are none or this is not known, e.g. the
 * sensor data database is unavailable.
 */
export async function storedData(root, ids, { fetchFn, doc }) {
  if (!ids.length) {
    return null;
  }
  try {
    // POST: a host may have more sensors than fit into a URL
    return (await sendJSON(root.dataset.storedDataUrl, "POST", { ids }, { fetchFn, doc })).stored;
  } catch {
    return null;
  }
}

/** Delete the sensors checked in the dialog, "<collection>/<id>". Throws the error of the first that fails. */
export async function removeSensors(root, values, { fetchFn, doc }) {
  for (const value of values) {
    const [slug, id] = value.split("/");
    try {
      const url = `${collectionUrl(root.dataset.collectionUrl, root.dataset.slug, slug)}${id}/`;
      await sendJSON(url, "DELETE", undefined, { fetchFn, doc });
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 404)) {
        throw error;
      }
      // Deleted meanwhile
    }
  }
}
