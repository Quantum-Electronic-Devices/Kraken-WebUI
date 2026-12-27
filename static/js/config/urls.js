/** URLs of the configuration API. `root` is the mount element of a page of one collection. */

import { getJSON } from "../lib/api.js";

/** The URL of the collection `slug` of the API, derived from the URL of the one of the page ("/api/config/hosts/"). */
export function collectionUrl(root, slug) {
  const { collectionUrl: current, slug: currentSlug } = root.dataset;
  return `${current.slice(0, current.length - currentSlug.length - 1)}${slug}/`;
}

/** Load the documents of the collection `slug`. */
export async function fetchDocuments(root, slug, fetchFn) {
  return (await getJSON(collectionUrl(root, slug), { fetchFn })).documents;
}
