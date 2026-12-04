/**
 * The document list of one configuration collection (templates/web/config_list.html).
 *
 * The columns are generated from the collection's form descriptors (see config/columns.js). The page also fills the
 * document counts of the collection tabs and warns about documents that do not match the schema.
 */

import { ApiError, getJSON, loginRedirect } from "../lib/api.js";
import { clear, h, icon, warningIcon } from "../lib/dom.js";
import { findCollection, referencedSlugs } from "../config/descriptors.js";
import { locText } from "../config/errors.js";
import { listColumns } from "../config/columns.js";
import { collectionUrl } from "../config/urls.js";
import { hostSensors, withSensorsColumn } from "../config/sensors.js";

/** "config.0.interval: Input should be ..." of the first validation error of an invalid document. */
export function firstProblem(doc) {
  const [error] = doc._invalid;
  return error ? `${locText(error.loc ?? [])}: ${error.msg}` : "does not match the schema";
}

function errorAlert(message) {
  return h("div", { class: "alert alert--error", role: "alert" }, icon("warning"), h("span", {}, message));
}

function invalidBanner(invalid, collection) {
  const count = invalid.length;
  const noun = count === 1 ? "document" : "documents";
  return h(
    "div",
    { class: "alert alert--warning config-invalid", role: "status" },
    icon("warning"),
    h(
      "span",
      {},
      `${count} ${noun} of ${collection.label} in the database ${count === 1 ? "does" : "do"} not match the current schema (`,
      invalid.map((doc, index) => [index ? "; " : "", h("span", { class: "mono" }, `${doc.label || doc.id}: ${firstProblem(doc)}`)]),
      `). ${count === 1 ? "It is" : "They are"} listed, but the daemon skips ${count === 1 ? "it" : "them"} until fixed.`,
    ),
  );
}

/**
 * Render the table of documents. The hosts get a "Sensors" column from `sensors` (see config/sensors.js; null if
 * the topology graph could not be loaded).
 */
/** Elements that keep their own click behaviour inside a clickable row. */
const INTERACTIVE = "a, button, input, select, textarea, summary, label";

/**
 * Make the rows with a `data-href` clickable: a click opens the document, a middle click or a click with Ctrl/Cmd
 * opens it in a new tab. Links inside the row (the label, "Show in graph", references) and selecting text keep working.
 */
export function linkRows(tbody, win = globalThis) {
  const navigate = (url) => win.location.assign(url);
  const openTab = (url) => win.open(url, "_blank", "noopener");
  const target = (event) => {
    const row = event.target.closest("tr[data-href]");
    if (!row || event.target.closest(INTERACTIVE) || String(win.getSelection?.() ?? "")) {
      return null;
    }
    return row.dataset.href;
  };
  tbody.addEventListener("click", (event) => {
    const href = target(event);
    if (href) {
      (event.ctrlKey || event.metaKey ? openTab : navigate)(href);
    }
  });
  tbody.addEventListener("auxclick", (event) => {
    const href = event.button === 1 ? target(event) : null;
    if (href) {
      openTab(href);
    }
  });
  return tbody;
}

export function renderTable(collection, documents, { configUrl, topologyUrl, references, sensors = null, win = globalThis }) {
  const generated = listColumns(collection);
  const columns = collection.slug === "hosts" ? withSensorsColumn(generated) : generated;
  const head = h(
    "tr",
    {},
    h("th", { scope: "col" }, "Label"),
    columns.map((column) => h("th", { scope: "col" }, column.title)),
    h("th", { scope: "col" }, h("span", { class: "visually-hidden" }, "Actions")),
  );
  const sorted = [...documents].sort((a, b) => String(a.label ?? "").localeCompare(String(b.label ?? "")));
  const rows = sorted.map((doc) => {
    const editUrl = `${configUrl}${collection.slug}/${doc.id}/`;
    const graphUrl = `${topologyUrl}?collection=${encodeURIComponent(collection.slug)}&id=${encodeURIComponent(doc.id)}`;
    const title = h(
      "td",
      {},
      h("a", { class: "table__title config-link", href: editUrl }, doc.label || h("span", { class: "muted" }, "(no label)")),
      doc._invalid ? [" ", warningIcon(`Does not match the schema: ${firstProblem(doc)}`)] : null,
      doc.description ? h("div", { class: "table__sub" }, doc.description) : null,
    );
    const actions = h(
      "td",
      { class: "table__actions" },
      h("a", { class: "config-link", href: graphUrl }, "Show in graph"),
    );
    return h(
      "tr",
      { class: ["config-row", doc.enabled === false && "is-disabled", doc._invalid && "config-row--invalid"], dataset: { id: doc.id, href: editUrl } },
      title,
      columns.map((column) => h("td", { class: column.className }, column.cell(doc, { references, sensors }))),
      actions,
    );
  });
  const body = rows.length
    ? rows
    : [h("tr", {}, h("td", { class: "config-empty", colspan: columns.length + 2 }, `No ${collection.label.toLowerCase()} yet.`))];
  return h("div", { class: "card card--flush" }, h("table", { class: "table config-table" }, h("thead", {}, head), linkRows(h("tbody", {}, body), win)));
}

/** Fill the counts of the collection tabs. `counts` maps slug -> number of documents. */
export function setTabCounts(doc, counts) {
  for (const tab of doc.querySelectorAll(".tabs__tab[data-collection]")) {
    const count = counts[tab.dataset.collection];
    tab.querySelector(".count")?.remove();
    if (count !== undefined) {
      tab.append(" ", h("span", { class: ["count", tab.getAttribute("aria-current") === "page" && "count--current"] }, String(count)));
    }
  }
}

/** Fetch the number of documents of the tabs' collections that are not in `known` (slug -> documents) yet. */
async function fetchCounts(doc, root, fetchFn, known) {
  const counts = Object.fromEntries(Object.entries(known).map(([slug, documents]) => [slug, documents.length]));
  const missing = [...doc.querySelectorAll(".tabs__tab[data-collection]")].filter((tab) => !(tab.dataset.collection in known));
  await Promise.all(
    missing.map(async (tab) => {
      const slug = tab.dataset.collection;
      try {
        const data = await getJSON(collectionUrl(root.dataset.collectionUrl, root.dataset.slug, slug), { fetchFn });
        counts[slug] = data.documents.length;
      } catch {
        // The count is optional; the error of the current collection is shown by the page.
      }
    }),
  );
  return counts;
}

/** The topology graph for the "Sensors" column of the hosts, or null if it is not needed or fails to load. */
async function fetchGraph(root, fetchFn) {
  if (root.dataset.slug !== "hosts" || !root.dataset.graphUrl) {
    return null;
  }
  try {
    return await getJSON(root.dataset.graphUrl, { fetchFn });
  } catch {
    return null; // The column shows "–"; the table works without the graph.
  }
}

/** Load and render the page. */
export async function mount(root, { fetchFn = globalThis.fetch, location = globalThis.location, document: doc = globalThis.document } = {}) {
  const { slug } = root.dataset;
  clear(root).append(h("p", { class: "muted config-loading" }, "Loading …"));
  try {
    const graph = fetchGraph(root, fetchFn);
    const [schema, list] = await Promise.all([getJSON(root.dataset.schemaUrl, { fetchFn }), getJSON(root.dataset.collectionUrl, { fetchFn })]);
    const collection = findCollection(schema, slug);
    const references = {};
    for (const target of referencedSlugs(collection.form)) {
      try {
        references[target] = (await getJSON(collectionUrl(root.dataset.collectionUrl, slug, target), { fetchFn })).documents;
      } catch {
        // Without the referenced documents, the ids are shown instead of the labels.
      }
    }
    const invalid = list.documents.filter((item) => item._invalid);
    clear(root).append(
      ...(invalid.length ? [invalidBanner(invalid, collection)] : []),
      renderTable(collection, list.documents, { configUrl: root.dataset.configUrl, topologyUrl: root.dataset.topologyUrl, references, sensors: hostSensors(await graph) }),
      h("p", { class: "config-note" }, collection.description, " Columns and forms are generated from the daemon's schema."),
    );
    setTabCounts(doc, await fetchCounts(doc, root, fetchFn, { ...references, [slug]: list.documents }));
    return collection;
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      loginRedirect(location);
      return null;
    }
    clear(root).append(errorAlert(error instanceof ApiError ? error.message : `Could not load the configuration: ${error.message}`));
    return null;
  }
}

export function autoMount(doc = globalThis.document) {
  const root = doc?.getElementById("config-list");
  return root ? mount(root) : null;
}

autoMount();
