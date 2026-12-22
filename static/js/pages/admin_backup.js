/**
 * The backup page (templates/web/admin_backup.html), admins only: one card for the configuration database (MongoDB)
 * and one for the table `sensors` of the sensor data database (PostgreSQL).
 *
 * "Download backup" saves the backup of the server: an archive for mongorestore (.tar.gz) or a script for psql
 * (.sql.gz). The server makes no backup of a configuration with invalid documents and names them instead. "Restore
 * from a file" sends the chosen file, compressed or not, to the server, which answers with a preview of what the
 * restore would change and changes nothing. The preview is shown in the card; "Restore" sends the file again with the
 * token of the preview. If the database was changed in between, the server refuses with 409 and the new preview, which
 * replaces the one shown.
 */

import { getFile, handleAuthError, postFile } from "../lib/api.js";
import { alertBox, clear, errorAlert, h } from "../lib/dom.js";
import { formatDateTime, plural } from "../lib/format.js";
import { adminTabs } from "../admin/common.js";

/** The lists of a section of a preview: key and heading. */
const GROUPS = [
  { key: "added", title: "Will be added" },
  { key: "changed", title: "Will be changed" },
  { key: "removed", title: "Will be removed" },
];

/** The number of entries of a preview that a restore writes. */
export function changeCount(preview) {
  return preview.sections
    .flatMap((section) => GROUPS.map((group) => section[group.key].length))
    .reduce((sum, count) => sum + count, 0);
}

/** "2 added, 1 removed" for the numbers of changes {added: 2, changed: 0, removed: 1}; "nothing" for none. */
export function countsText(counts) {
  const parts = Object.entries(counts)
    .filter(([, count]) => count > 0)
    .map(([name, count]) => `${count} ${name}`);
  return parts.length ? parts.join(", ") : "nothing";
}

/** Save `blob` as the file `filename` with a temporary link. */
export function saveBlob(blob, filename, { doc = globalThis.document, urlApi = globalThis.URL } = {}) {
  const href = urlApi.createObjectURL(blob);
  const link = h("a", { href, download: filename, hidden: true });
  doc.body.append(link);
  link.click();
  link.remove();
  urlApi.revokeObjectURL(href);
}

/** The message of an error, with the documents the server names in its details ([{section, id, label, messages}]). */
export function errorContent(error) {
  if (!Array.isArray(error.details)) {
    return error.message;
  }
  return [error.message, h("ul", { class: "admin-backup__errors" }, error.details.map(errorEntry))];
}

function errorEntry(error) {
  return h("li", {}, `${error.section}, ${error.label || error.id}: ${error.messages.join(" ")}`);
}

function entry(item) {
  return h(
    "li",
    {},
    item.label ? h("span", {}, item.label) : null,
    h("span", { class: "mono admin-backup__id" }, item.id),
    item.details ? h("span", { class: "muted" }, item.details) : null,
  );
}

function sectionEl(section) {
  const groups = GROUPS.filter((group) => section[group.key].length).map((group) =>
    h(
      "div",
      { class: "admin-backup__group", dataset: { group: group.key } },
      h("h4", {}, `${group.title} (${section[group.key].length})`),
      h("ul", { class: "admin-backup__list" }, section[group.key].map(entry)),
    ),
  );
  return h(
    "div",
    { class: "admin-backup__section" },
    h("h3", {}, section.title, h("span", { class: "admin-section__sub" }, `${section.unchanged} unchanged`)),
    groups,
  );
}

/** What the header of a backup file says: when and by which version it was made, and its schema if it has one. */
function aboutText(backup, name) {
  const parts = [`${name}: backup of ${formatDateTime(backup.created)}`, `web interface ${backup.webui_version}`];
  if ("schema_migration" in backup) {
    parts.push(`schema ${backup.schema_migration ?? "initial"}`);
  }
  return parts.join(" · ");
}

/**
 * The preview of a restore of the file `name`: what the backup is, its errors and the changes by section. `note` is a
 * warning above it, e.g. that the database was changed. A preview that deletes rows with their measurements says so in
 * a warning and on the button that restores. `onConfirm` restores, `onCancel` closes the preview.
 */
export function previewPanel(preview, { name, note = null, confirmLabel, onConfirm, onCancel }) {
  const changes = changeCount(preview);
  const errors = preview.errors.length
    ? alertBox(
        "error",
        "cross",
        ["The backup cannot be restored:", h("ul", { class: "admin-backup__errors" }, preview.errors.map(errorEntry))],
        { role: "alert" },
      )
    : null;
  const rows = preview.enabled_rows ?? { sensors: [], reason: null };
  const names = rows.sensors.map((sensor) => sensor.label || sensor.id).join(", ");
  const rowsNote = rows.sensors.length
    ? alertBox(
        "warning",
        "warning",
        `The restore removes ${plural(rows.sensors.length, "sensor")} whose rows in the sensor table stay enabled: ` +
          `${names}. The restore does not change the sensor table.`,
        { class: "admin-backup__rows" },
      )
    : null;
  const rowsUnknown = rows.reason
    ? alertBox(
        "note",
        "warning",
        `Whether rows of the removed sensors stay enabled in the sensor table could not be checked: ${rows.reason}`,
        { class: "admin-backup__rows" },
      )
    : null;
  // What a restore deletes for good: rows that are not in the backup, with their measurements
  const deletes = preview.deletes?.rows ? preview.deletes : null;
  const deleted = deletes ? `${plural(deletes.rows, "row")} with ${plural(deletes.measurements, "measurement")}` : null;
  const deletesNote = deletes
    ? alertBox(
        "error",
        "warning",
        `The restore deletes ${deleted}: the rows that are not in the backup and all data stored for them. ` +
          "This cannot be undone.",
        { class: "admin-backup__deletes" },
      )
    : null;
  const same =
    !errors && changes === 0
      ? alertBox("info", "check", "The database already has everything as in the backup.")
      : null;
  const label = deletes ? `Restore and delete ${deleted}` : confirmLabel;
  const confirmButton =
    preview.token && changes > 0
      ? h("button", { type: "button", class: "button button--danger", on: { click: onConfirm } }, label)
      : null;
  const cancelButton = h("button", { type: "button", class: "button", on: { click: onCancel } }, "Cancel");
  const el = h(
    "div",
    { class: "admin-backup__preview" },
    note ? alertBox("warning", "warning", note, { role: "alert" }) : null,
    h("p", { class: "admin-backup__about" }, aboutText(preview.backup, name)),
    errors,
    same,
    preview.sections.map(sectionEl),
    rowsNote,
    rowsUnknown,
    deletesNote,
    h("div", { class: "admin-backup__buttons" }, cancelButton, confirmButton),
  );
  return { el, confirmButton, cancelButton };
}

/**
 * The card of a database: {el, downloadButton, restoreButton, input, choose(file), busy()}. `card` is {key, title,
 * subtitle, text, hint, accept, downloadUrl, restoreUrl, fallbackName, confirmLabel, unavailable}: `hint` says how the
 * file is restored without the web interface, `accept` names the files of the picker, `unavailable` is why the
 * database cannot be backed up, which disables the buttons.
 */
export function backupCard(card, { fetchFn, location, maxFileSize, doc, urlApi }) {
  const titleId = `admin-backup-${card.key}`;
  const slot = h("div", { class: "admin-backup__slot" });
  const downloadButton = h("button", { type: "button", class: "button" }, "Download backup");
  const restoreButton = h("button", { type: "button", class: "button" }, "Restore from a file …");
  const input = h("input", {
    type: "file",
    accept: card.accept,
    hidden: true,
    aria: { label: "File" },
  });
  const buttons = [downloadButton, restoreButton];
  // The request in flight, for tests
  let pending = Promise.resolve();
  const setBusy = (busy) => {
    for (const button of buttons) {
      button.disabled = busy || Boolean(card.unavailable);
    }
  };
  const show = (...children) => slot.replaceChildren(...children);
  /** Run a request with the buttons disabled; an error is shown unless `onError` handles it. */
  const run = (request, onError = () => false) => {
    setBusy(true);
    pending = request()
      .catch((error) => {
        if (!handleAuthError(error, location) && !onError(error)) {
          show(errorAlert(errorContent(error)));
        }
      })
      .finally(() => setBusy(false));
    return pending;
  };

  const download = () =>
    run(async () => {
      show();
      const file = await getFile(card.downloadUrl, card.fallbackName, { fetchFn });
      saveBlob(file.blob, file.filename, { doc, urlApi });
    });

  const showPreview = (preview, file, note = null) => {
    const panel = previewPanel(preview, {
      name: file.name,
      note,
      confirmLabel: card.confirmLabel,
      onCancel: () => show(),
      onConfirm: () => restore(preview, file),
    });
    show(panel.el);
  };

  const restore = (preview, file) =>
    run(
      async () => {
        const url = `${card.restoreUrl}?confirm=${encodeURIComponent(preview.token)}`;
        const { restored } = await postFile(url, file, { fetchFn, doc });
        const summary = Object.entries(restored)
          .map(([name, counts]) => `${name}: ${countsText(counts)}`)
          .join("; ");
        show(alertBox("success", "check", `Restored ${file.name} (${summary}).`, { role: "status" }));
      },
      (error) => {
        // 409: the database is not as previewed; the answer is the preview as it is now
        if (error.status !== 409 || !error.details?.sections) {
          return false;
        }
        showPreview(error.details, file, error.message);
        return true;
      },
    );

  const choose = (file) =>
    run(async () => {
      show();
      if (maxFileSize && file.size > maxFileSize) {
        const megabytes = Number((maxFileSize / 1024 / 1024).toFixed(1));
        throw new Error(`${file.name} is larger than the ${megabytes} MB the server accepts.`);
      }
      showPreview(await postFile(card.restoreUrl, file, { fetchFn, doc }), file);
    });

  downloadButton.addEventListener("click", download);
  restoreButton.addEventListener("click", () => input.click());
  input.addEventListener("change", () => {
    const [file] = input.files;
    // Empty again, so that choosing the same file once more is a change
    input.value = "";
    if (file) {
      choose(file);
    }
  });
  setBusy(false);
  const el = h(
    "section",
    { class: "card admin-section", aria: { labelledby: titleId }, dataset: { backup: card.key } },
    h(
      "div",
      { class: "admin-section__head" },
      h("h2", { id: titleId }, card.title, h("span", { class: "admin-section__sub" }, card.subtitle)),
    ),
    h("p", { class: "admin-backup__text" }, card.text),
    h("p", { class: "admin-backup__hint" }, card.hint),
    card.unavailable ? alertBox("note", "warning", card.unavailable) : null,
    h("div", { class: "admin-backup__buttons" }, downloadButton, restoreButton, input),
    slot,
  );
  return { el, slot, downloadButton, restoreButton, input, choose, busy: () => pending };
}

/** Render the page. Returns {tabs, cards: {config, sensors}} (for tests). */
export function mount(
  root,
  {
    fetchFn = globalThis.fetch,
    location = globalThis.location,
    document: doc = globalThis.document,
    urlApi = globalThis.URL,
  } = {},
) {
  const { dataset } = root;
  const tabs = adminTabs({
    active: "backup",
    settingsUrl: dataset.settingsPageUrl,
    backupUrl: dataset.backupPageUrl,
    usersUrl: dataset.usersPageUrl,
    userCount: dataset.userCount,
  });
  const deps = { fetchFn, location, doc, urlApi, maxFileSize: Number(dataset.maxFileSize) || null };
  const cards = {
    config: backupCard(
      {
        key: "config",
        title: "Configuration",
        subtitle: "MongoDB",
        text:
          "All sensor hosts and sensors of the configuration database. A restore replaces them all: hosts and " +
          "sensors that are not in the backup are removed.",
        downloadUrl: dataset.configUrl,
        restoreUrl: dataset.configRestoreUrl,
        hint: "The backup is a signed .tar.gz archive that mongorestore can restore as well.",
        accept: ".tar.gz,.tgz,.gz,.tar,application/gzip",
        fallbackName: "kraken-config.tar.gz",
        confirmLabel: "Replace the configuration",
      },
      deps,
    ),
    sensors: backupCard(
      {
        key: "sensors",
        title: "Sensor table",
        subtitle: "PostgreSQL",
        text:
          "All rows of the table sensors of the sensor data database: the labels under which the data is stored. " +
          "A restore makes the table equal to the backup: rows that are not in the backup are deleted, with the " +
          "data stored for them.",
        downloadUrl: dataset.sensorsUrl,
        restoreUrl: dataset.sensorsRestoreUrl,
        hint: "The backup is a signed .sql.gz script that psql can restore as well.",
        accept: ".sql.gz,.gz,.sql,application/gzip",
        fallbackName: "kraken-sensors.sql.gz",
        confirmLabel: "Restore the rows",
        unavailable:
          dataset.sensorsConfigured === "true"
            ? null
            : "No sensor data database is configured on the service settings page.",
      },
      deps,
    ),
  };
  clear(root).append(tabs.el, h("div", { class: "admin-grid" }, cards.config.el, cards.sensors.el));
  return { tabs, cards };
}

export function autoMount(doc = globalThis.document) {
  const root = doc?.getElementById("admin-backup");
  return root ? mount(root) : null;
}

autoMount();
