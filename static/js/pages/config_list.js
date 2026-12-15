/**
 * The document list of one configuration collection (templates/web/config_list.html).
 *
 * The columns are generated from the collection's form descriptors (see config/columns.js). The page also fills the
 * document counts of the collection tabs and warns about documents that do not match the schema.
 *
 * The documents of all collections stay in memory and are updated live from the change stream (config/stream.js).
 */

import { ApiError, getJSON, loginRedirect } from "../lib/api.js";
import { clear, h, icon, updateChildren, warningIcon } from "../lib/dom.js";
import { findInSearchField, onPageRestore } from "../lib/page.js";
import { sharedSocket } from "../lib/socket.js";
import { connectionState, reportConnection } from "../lib/connection.js";
import { errorAlert, loadWithRetry, unavailableMessage } from "../lib/retry.js";
import { findCollection, referencedSlugs } from "../config/descriptors.js";
import { locText } from "../config/errors.js";
import { listColumns } from "../config/columns.js";
import { loadKnownNodes, setKnownNodes } from "../config/nodes.js";
import { collectionUrl } from "../config/urls.js";
import { DISCOVERED_KINDS, unconfiguredDevices, unconfiguredNote } from "../config/unconfigured.js";
import { hostSensors, withSensorsColumn } from "../config/sensors.js";
import { applyChange, debounce, openConfigStream } from "../config/stream.js";
import { newerChange, readLast, showLive } from "../lib/live_line.js";

/** "config.0.interval: Input should be ..." of the first validation error of an invalid document. */
export function firstProblem(doc) {
  const [error] = doc._invalid;
  return error ? `${locText(error.loc ?? [])}: ${error.msg}` : "does not match the schema";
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
      invalid.map((doc, index) => [
        index ? "; " : "",
        h("span", { class: "mono" }, `${doc.label || doc.id}: ${firstProblem(doc)}`),
      ]),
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

/** The order of the table: the key of a column (or "label") and the direction. */
export const DEFAULT_SORT = Object.freeze({ key: "label", descending: false });

/** The order of `?sort=<key>` or `?sort=-<key>` (descending), or the default. */
export function parseSort(search) {
  const value = new URLSearchParams(search).get("sort");
  if (!value || value === "-") {
    return DEFAULT_SORT;
  }
  return value.startsWith("-") ? { key: value.slice(1), descending: true } : { key: value, descending: false };
}

/** The search of `?q=<text>`, or "". */
export function parseSearch(search) {
  return new URLSearchParams(search).get("q") ?? "";
}

/** The query of an order: "" for the default, else "?sort=<key>" or "?sort=-<key>". */
export function sortQuery(sort) {
  if (sort.key === DEFAULT_SORT.key && sort.descending === DEFAULT_SORT.descending) {
    return "";
  }
  return `?sort=${sort.descending ? "-" : ""}${encodeURIComponent(sort.key)}`;
}

/** The query of the page: the order (see sortQuery()) and the search `?q=<text>`, "" for the defaults. */
export function listQuery(sort, search = "") {
  const parts = [sortQuery(sort).slice(1), search ? `q=${encodeURIComponent(search)}` : ""].filter(Boolean);
  return parts.length ? `?${parts.join("&")}` : "";
}

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

/** The text a cell shows, which the column is sorted by: "–" (no value) counts as empty. */
function cellText(value) {
  const text = (typeof value === "object" && value !== null ? value.textContent : String(value ?? "")).trim();
  return text === "–" ? "" : text;
}

/**
 * Sort the documents by a column: by the text its cells show, numbers by their value ("9" before "10"), case
 * insensitive. Empty cells come last in both directions; ties keep the order of the labels.
 */
export function sortDocuments(documents, columns, sort, ctx) {
  const column = columns.find((item) => item.key === sort.key);
  const key = column
    ? (doc) => cellText(column.sortValue ? column.sortValue(doc) : column.cell(doc, ctx))
    : (doc) => String(doc.label ?? "");
  const byLabel = (a, b) => collator.compare(String(a.doc.label ?? ""), String(b.doc.label ?? ""));
  return documents
    .map((doc) => ({ doc, text: key(doc) }))
    .sort((a, b) => {
      if (!a.text || !b.text) {
        return Number(!a.text) - Number(!b.text) || byLabel(a, b);
      }
      return (sort.descending ? -1 : 1) * collator.compare(a.text, b.text) || byLabel(a, b);
    })
    .map((item) => item.doc);
}

/**
 * Whether a document matches the search `query`: the text of one of its cells (the label and the description in the
 * first column) contains it, case insensitive, like the search of the topology graph. An empty query matches all.
 */
export function matchesSearch(doc, columns, query, ctx) {
  const needle = query.trim().toLowerCase();
  if (!needle) {
    return true;
  }
  const texts = [doc.label, doc.description, ...columns.map((column) => cellText(column.cell(doc, ctx)))];
  return texts.some((text) => typeof text === "string" && text.toLowerCase().includes(needle));
}

/** A column header that sorts the table by its column, see renderTable(). */
function sortHeader(key, title, sort, onSort) {
  const active = sort.key === key;
  const direction = active ? (sort.descending ? "descending" : "ascending") : null;
  const button = h(
    "button",
    { type: "button", class: "table__sort", dataset: { sort: key }, on: { click: () => onSort(key) } },
    title,
    active ? icon(sort.descending ? "chevron-down" : "chevron-up") : null,
  );
  return h("th", { scope: "col", ...(direction ? { aria: { sort: direction } } : {}) }, button);
}

/**
 * The table of the documents. Every column header sorts the table by its column (`sort`, see DEFAULT_SORT); a click
 * calls `onSort(key)` (without it, the headers are plain text). Only the documents that match `query` are listed (see
 * matchesSearch()).
 */
export function renderTable(
  collection,
  documents,
  {
    configUrl,
    topologyUrl,
    references,
    sensors = null,
    sort = DEFAULT_SORT,
    onSort = null,
    query = "",
    win = globalThis,
  },
) {
  const generated = listColumns(collection);
  const columns = collection.slug === "hosts" ? withSensorsColumn(generated) : generated;
  const header = (key, title) => (onSort ? sortHeader(key, title, sort, onSort) : h("th", { scope: "col" }, title));
  const head = h(
    "tr",
    {},
    header("label", "Label"),
    columns.map((column) => header(column.key, column.title)),
    h("th", { scope: "col" }, h("span", { class: "visually-hidden" }, "Actions")),
  );
  const sorted = sortDocuments(documents, columns, sort, { references, sensors }).filter((doc) =>
    matchesSearch(doc, columns, query, { references, sensors }),
  );
  const rows = sorted.map((doc) => {
    const editUrl = `${configUrl}${collection.slug}/${doc.id}/`;
    const graphUrl = `${topologyUrl}?collection=${encodeURIComponent(collection.slug)}&id=${encodeURIComponent(doc.id)}`;
    const title = h(
      "td",
      {},
      h(
        "a",
        { class: "table__title config-link", href: editUrl },
        doc.label || h("span", { class: "muted" }, "(no label)"),
      ),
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
      {
        class: ["config-row", doc.enabled === false && "is-disabled", doc._invalid && "config-row--invalid"],
        dataset: { id: doc.id, href: editUrl },
      },
      title,
      columns.map((column) => h("td", { class: column.className }, column.cell(doc, { references, sensors }))),
      actions,
    );
  });
  const empty = documents.length ? `Nothing matches “${query.trim()}”.` : `No ${collection.label.toLowerCase()} yet.`;
  const body = rows.length
    ? rows
    : [h("tr", {}, h("td", { class: "config-empty", colspan: columns.length + 2 }, empty))];
  return h(
    "div",
    { class: "card card--flush" },
    h("table", { class: "table config-table" }, h("thead", {}, head), linkRows(h("tbody", {}, body), win)),
  );
}

/** Fill the counts of the collection tabs. `counts` maps slug -> number of documents. */
export function setTabCounts(doc, counts) {
  for (const tab of doc.querySelectorAll(".tabs__tab[data-collection]")) {
    const count = counts[tab.dataset.collection];
    tab.querySelector(".count")?.remove();
    if (count !== undefined) {
      tab.append(
        " ",
        h("span", { class: ["count", tab.getAttribute("aria-current") === "page" && "count--current"] }, String(count)),
      );
    }
  }
}

/**
 * Fetch the documents of the tabs' collections that are not in `store` (slug -> documents) yet. Collections that fail
 * to load are left out (their count is optional; the error of the current collection is shown by the page).
 */
async function fetchMissing(doc, root, fetchFn, store) {
  const missing = [...doc.querySelectorAll(".tabs__tab[data-collection]")].filter(
    (tab) => !(tab.dataset.collection in store),
  );
  await Promise.all(
    missing.map(async (tab) => {
      const slug = tab.dataset.collection;
      try {
        store[slug] = (
          await getJSON(collectionUrl(root.dataset.collectionUrl, root.dataset.slug, slug), { fetchFn })
        ).documents;
      } catch {
        // No count for this tab
      }
    }),
  );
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

/** How long a changed row is highlighted (ms). */
export const FLASH_TIME = 1500;
/** The delay before the topology graph (sensors column) is reloaded after changes (ms). */
export const GRAPH_DELAY = 500;

/** The hint on the live indicator while it is green. */
export const LIVE_HINT = "Changes are written to MongoDB. The running Kraken nodes pick them up immediately.";

/**
 * The newest modification of the loaded documents as a last change (lib/live_line.js), or null. Who made it is not
 * stored in the documents.
 */
export function newestModification(store) {
  const times = Object.values(store)
    .flat()
    .map((doc) => doc.date_modified)
    .filter((time) => time && !Number.isNaN(Date.parse(time)));
  if (!times.length) {
    return null;
  }
  const at = times.reduce((newest, time) => (Date.parse(time) > Date.parse(newest) ? time : newest));
  return { at, user: null, outside: false };
}

/**
 * Load and render the page. Then follow the change stream (data-stream-url): changes of any loaded collection update
 * the table, the references and the tab counts, changed rows flash, and a reset reloads everything. The Kraken nodes
 * of the hosts follow the stream "devices" of the WebSocket (`socket`): a node that comes online, goes offline or
 * changes its label is shown at once. Resolves to the collection, or null if loading failed.
 */

export async function mount(
  root,
  {
    fetchFn = globalThis.fetch,
    location = globalThis.location,
    document: doc = globalThis.document,
    EventSourceClass = globalThis.EventSource,
    setTimeoutFn = globalThis.setTimeout,
    clearTimeoutFn = globalThis.clearTimeout,
    window: win = globalThis.window,
    socket = sharedSocket(doc),
  } = {},
) {
  const { slug } = root.dataset;
  // The order and the search of the table, kept in the URL (?sort=, ?q=), so that they survive the back button and can be shared
  let sort = parseSort(location.search);
  let query = parseSearch(location.search);
  const keepInUrl = () => win?.history?.replaceState(null, "", `${location.pathname}${listQuery(sort, query)}`);
  const onSort = (key) => {
    sort = { key, descending: sort.key === key && !sort.descending };
    keepInUrl();
    render();
    [...root.querySelectorAll(".table__sort")].find((button) => button.dataset.sort === key)?.focus();
  };
  // store: slug -> documents of every loaded collection; flashing: ids of highlighted rows
  // The "Live" line under the title, rendered by the server with the current state (components/live_line.html)
  let liveEl = doc.getElementById("live-line");
  if (!liveEl) {
    liveEl = h("p", { id: "live-line", class: "live-line status-dot status-dot--ok", role: "status" }, "Live");
    doc.querySelector(".page-head h1")?.after(liveEl);
  }
  const status = { live: !liveEl.classList.contains("status-dot--error"), reason: liveEl.title };
  const page = {
    collection: null,
    store: {},
    graph: null,
    devices: { devices: [], hosts: [] },
    unconfiguredOpen: false, // the list of the devices without a config is opened by the user
    flashing: new Set(),
    status,
    last: readLast(liveEl),
  };
  // The kind of sensor ("tinkerforge" or "labnode"), whose devices are found by the hosts, or undefined
  const subkind = DISCOVERED_KINDS[slug];

  const load = async () => {
    const graph = fetchGraph(root, fetchFn);
    // The names of the Kraken nodes in the node column of the hosts
    const nodes = slug === "hosts" ? loadKnownNodes(root.dataset.devicesUrl, { fetchFn }) : null;
    // The devices the hosts found without a config, listed above the table of their collection
    const devices = subkind
      ? getJSON(root.dataset.devicesUrl, { fetchFn }).catch(() => page.devices) // keep the last ones
      : null;
    const [schema, list] = await Promise.all([
      getJSON(root.dataset.schemaUrl, { fetchFn }),
      getJSON(root.dataset.collectionUrl, { fetchFn }),
    ]);
    let collection;
    try {
      collection = findCollection(schema, slug);
    } catch (error) {
      throw new ApiError(error.message, 404); // not retried
    }
    const store = { [slug]: list.documents };
    for (const target of referencedSlugs(collection.form)) {
      try {
        store[target] = (await getJSON(collectionUrl(root.dataset.collectionUrl, slug, target), { fetchFn })).documents;
      } catch {
        // Without the referenced documents, the ids are shown instead of the labels.
      }
    }
    await fetchMissing(doc, root, fetchFn, store);
    await nodes;
    Object.assign(page, { collection, store, graph: await graph, devices: (await devices) ?? page.devices });
  };

  const applyFlash = () => {
    for (const row of root.querySelectorAll("tr[data-id]")) {
      row.classList.toggle("config-row--flash", page.flashing.has(row.dataset.id));
    }
  };
  const render = () => {
    const documents = page.store[slug];
    const invalid = documents.filter((item) => item._invalid);
    const found = subkind ? unconfiguredDevices(page.devices, subkind) : [];
    const note = unconfiguredNote(found, subkind, {
      configUrl: root.dataset.configUrl,
      canEdit: root.dataset.canEdit === "true",
      // Collapsed by default; a repaint (e.g. a device found) keeps the list open if the user opened it
      open: page.unconfiguredOpen,
      onToggle: (open) => {
        page.unconfiguredOpen = open;
      },
    });
    // Unchanged parts stay, e.g. the table when only the devices without a config were pushed: a new table would make
    // the hover outline of the row under the mouse flicker
    updateChildren(root, [
      ...(note ? [note] : []),
      ...(invalid.length ? [invalidBanner(invalid, page.collection)] : []),
      renderTable(page.collection, documents, {
        configUrl: root.dataset.configUrl,
        topologyUrl: root.dataset.topologyUrl,
        references: page.store,
        sensors: hostSensors(page.graph),
        sort,
        onSort,
        query,
      }),
      h(
        "p",
        { class: "config-note" },
        page.collection.description,
        " Columns and forms are generated from the daemon's schema.",
      ),
    ]);
    applyFlash();
    setTabCounts(
      doc,
      Object.fromEntries(Object.entries(page.store).map(([key, documents]) => [key, documents.length])),
    );
  };
  const updateLive = () => showLive(liveEl, page.status, page.last, LIVE_HINT);
  // The documents may have been changed while nobody was watching: their newest modification counts, too
  const updateLast = () => {
    page.last = newerChange(page.last, newestModification(page.store));
    updateLive();
  };

  // While the configuration database or the server is unavailable, the load is retried (lib/retry.js)
  let attempt = 0;
  const loaded = await loadWithRetry(async () => (await load(), true), {
    onError: (error) => {
      const connection = connectionState(error);
      if (connection === "expired" && attempt === 0) {
        loginRedirect(location);
        return;
      }
      attempt += 1;
      reportConnection(connection, doc);
      if (connection !== "expired") {
        clear(root).append(
          errorAlert(
            unavailableMessage(error, "configuration") ?? `Could not load the configuration: ${error.message}`,
          ),
        );
      }
    },
    alive: () => root.isConnected,
    setTimeoutFn,
  });
  if (!loaded) {
    return null;
  }
  render();
  updateLast();
  // The search box of the tab bar (config_list.html): only the matching documents are listed, also after live updates
  const search = doc.getElementById("config-search");
  if (search) {
    findInSearchField(search, doc);
    search.value = query;
    search.addEventListener("input", () => {
      query = search.value;
      keepInUrl();
      render();
    });
  }

  const reloadGraph = debounce(
    async () => {
      page.graph = await fetchGraph(root, fetchFn);
      render();
    },
    GRAPH_DELAY,
    { setTimeoutFn, clearTimeoutFn },
  );
  const flash = (id) => {
    page.flashing.add(id);
    setTimeoutFn(() => {
      page.flashing.delete(id);
      applyFlash();
    }, FLASH_TIME);
  };
  const onChange = (change) => {
    if (!(change.slug in page.store)) {
      return;
    }
    page.store[change.slug] = applyChange(page.store[change.slug], change);
    page.last = { at: change.time ?? new Date().toISOString(), user: change.user ?? null, outside: true };
    if (change.slug === slug && change.op !== "delete") {
      flash(change.id);
    }
    render();
    updateLive();
    if (slug === "hosts") {
      reloadGraph(); // the sensors column
    }
  };
  const onStatus = (status) => {
    page.status = status;
    updateLive();
  };
  const reload = async () => {
    try {
      await load();
    } catch {
      return; // keep showing the last state; the stream reports the problem
    }
    render();
    updateLast();
  };
  // After the back button, e.g. from the editor after saving, the browser may show the list as it was left
  onPageRestore(reload, win);
  if (slug === "hosts" && socket) {
    socket.subscribe("devices", (data) => {
      setKnownNodes(data.nodes);
      render();
    });
  }
  // A device that is found, lost or gets a config updates the note
  if (subkind && socket) {
    socket.subscribe("devices", (data) => {
      page.devices = data;
      render();
    });
  }
  openConfigStream(root.dataset.streamUrl, { EventSourceClass, onStatus, onChange, onReset: reload });
  return page.collection;
}

export function autoMount(doc = globalThis.document) {
  const root = doc?.getElementById("config-list");
  return root ? mount(root) : null;
}

autoMount();
