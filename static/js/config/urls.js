/** URLs of the configuration API. */

/** The URL of another collection of the API, derived from the URL of the current one ("/api/config/hosts/"). */
export function collectionUrl(currentUrl, currentSlug, slug) {
  return `${currentUrl.slice(0, currentUrl.length - currentSlug.length - 1)}${slug}/`;
}
