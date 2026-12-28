import assert from "node:assert/strict";
import { beforeEach, describe, it } from "node:test";

import { autoMount, changeCount, countsText, mount, previewPanel, saveBlob } from "../pages/admin_backup.js";
import { click, fakeFetch, fakeLocation, jsonResponse } from "./helpers.js";

const CONFIG_URL = "/api/service/backup/config/";
const CONFIG_RESTORE_URL = "/api/service/backup/config/restore/";
const SENSORS_URL = "/api/service/backup/sensors/";
const SENSORS_RESTORE_URL = "/api/service/backup/sensors/restore/";

/** A preview in the format of configdb.backup: one host to add, one to change, one to remove. */
const preview = (changes = {}) => ({
  backup: { created: "2026-12-21T22:05:09Z", webui_version: "1.2.3", schema_migration: null },
  sections: [
    {
      title: "Sensor hosts",
      added: [{ id: "a1", label: "Gateway" }],
      changed: [{ id: "c1", label: "Stack", details: "label, port" }],
      removed: [{ id: "r1", label: "" }],
      unchanged: 4,
    },
    { title: "Sensors", added: [], changed: [], removed: [], unchanged: 2 },
  ],
  errors: [],
  token: "token-1",
  ...changes,
});

const unchanged = () =>
  preview({
    sections: [{ title: "Rows", added: [], changed: [], removed: [], unchanged: 3 }],
  });

/** A chosen file: the page sends the object itself, whatever its bytes are. */
const file = (name = "kraken-config.tar.gz", size = 40) => ({ name, size });

/** A blob response of the download. */
const download = (name) => async () => ({
  ok: true,
  status: 200,
  headers: { get: () => `attachment; filename="${name}"` },
  blob: async () => ({ name }),
});

/** A stand-in for URL: lists the blobs given a URL and the URLs revoked. */
function fakeUrlApi() {
  const api = { created: [], revoked: [] };
  api.createObjectURL = (blob) => (api.created.push(blob), `blob:${api.created.length}`);
  api.revokeObjectURL = (url) => api.revoked.push(url);
  return api;
}

function rootEl(dataset = {}) {
  const root = document.createElement("div");
  root.id = "admin-backup";
  Object.assign(root.dataset, {
    configUrl: CONFIG_URL,
    configRestoreUrl: CONFIG_RESTORE_URL,
    sensorsUrl: SENSORS_URL,
    sensorsRestoreUrl: SENSORS_RESTORE_URL,
    sensorsConfigured: "true",
    maxFileSize: "1000",
    settingsPageUrl: "/admin/settings/",
    backupPageUrl: "/admin/backup/",
    usersPageUrl: "/admin/users/",
    userCount: "3",
    ...dataset,
  });
  document.body.replaceChildren(root);
  return root;
}

function setup(routes, dataset) {
  const fetchFn = fakeFetch(routes);
  const location = fakeLocation("/admin/backup/");
  const urlApi = fakeUrlApi();
  const state = mount(rootEl(dataset), { fetchFn, location, urlApi });
  return { ...state, fetchFn, location, urlApi };
}

const posts = (fetchFn) => fetchFn.calls.filter((call) => call.init.method === "POST");
const groups = (card) => [...card.slot.querySelectorAll("[data-group]")].map((el) => el.dataset.group);
const confirmButton = (card) => card.slot.querySelector(".button--danger");

beforeEach(() => {
  document.documentElement.dataset.csrfCookie = "kraken_1f3a09bc_csrftoken";
  document.cookie = "kraken_1f3a09bc_csrftoken=secret";
});

describe("backup helpers", () => {
  it("counts the changes of a preview", () => {
    assert.equal(changeCount(preview()), 3);
    assert.equal(changeCount(unchanged()), 0);
  });

  it("names the numbers of changes", () => {
    assert.equal(countsText({ added: 2, changed: 0, removed: 1 }), "2 added, 1 removed");
    assert.equal(countsText({ added: 0, changed: 0 }), "nothing");
  });

  it("saves a blob through a temporary link", () => {
    const urlApi = fakeUrlApi();
    const blob = {};
    let clicked = null;
    const onClick = (event) => {
      clicked = { href: event.target.getAttribute("href"), name: event.target.getAttribute("download") };
      event.preventDefault();
    };
    document.body.addEventListener("click", onClick);
    saveBlob(blob, "backup.json", { urlApi });
    document.body.removeEventListener("click", onClick);
    assert.deepEqual(clicked, { href: "blob:1", name: "backup.json" });
    assert.deepEqual(urlApi.created, [blob]);
    assert.deepEqual(urlApi.revoked, ["blob:1"]);
    assert.equal(document.querySelector("a[download]"), null);
  });

  it("renders a preview with its changes by section", () => {
    const panel = previewPanel(preview(), { name: "b.json", confirmLabel: "Go", onConfirm() {}, onCancel() {} });
    const [hosts, sensors] = panel.el.querySelectorAll(".admin-backup__section");
    assert.deepEqual(
      [...hosts.querySelectorAll("[data-group]")].map((el) => [el.dataset.group, el.querySelectorAll("li").length]),
      [
        ["added", 1],
        ["changed", 1],
        ["removed", 1],
      ],
    );
    assert.match(hosts.querySelector("[data-group=changed] li").textContent, /Stack.*c1.*label, port/);
    assert.equal(hosts.querySelector("[data-group=removed] li").textContent, "r1");
    assert.match(hosts.querySelector("h3").textContent, /4 unchanged/);
    assert.equal(sensors.querySelector("[data-group]"), null);
    assert.match(panel.el.querySelector(".admin-backup__about").textContent, /b\.json.*1\.2\.3.*initial/);
    assert.ok(panel.confirmButton);
    assert.equal(panel.el.querySelector(".alert"), null);
  });

  it("names the schema of a backup that has one", () => {
    const about = (backup) =>
      previewPanel(preview({ backup }), { name: "b.json" }).el.querySelector(".admin-backup__about").textContent;
    assert.match(about({ created: "", webui_version: "1", schema_migration: "2026-01-01T000000Z_x" }), /_x$/);
    assert.doesNotMatch(about({ created: "", webui_version: "1" }), /schema/);
  });

  it("offers no restore of a backup with errors or without changes", () => {
    const errors = [{ id: "e1", label: "", section: "Sensors", messages: ["uid: Field required", "Unknown."] }];
    const failed = previewPanel(preview({ errors, token: null }), { name: "b.json" });
    assert.equal(failed.confirmButton, null);
    assert.match(failed.el.querySelector(".alert--error li").textContent, /Sensors, e1: uid: Field required Unknown\./);
    errors[0].label = "Bricklet";
    const named = previewPanel(preview({ errors, token: null }), { name: "b.json" });
    assert.match(named.el.querySelector(".alert--error li").textContent, /Sensors, Bricklet:/);
    const same = previewPanel(unchanged(), { name: "b.json" });
    assert.equal(same.confirmButton, null);
    assert.ok(same.el.querySelector(".alert--info"));
  });
});

describe("backup deletions", () => {
  const rows = (deletes, removed) =>
    preview({
      sections: [{ title: "Rows", added: [], changed: [], removed, unchanged: 3 }],
      deletes,
    });
  const panel = (data) => previewPanel(data, { name: "b.sql.gz", confirmLabel: "Restore the rows" });

  it("warns about the rows and measurements a restore deletes, also on the button", () => {
    const removed = [
      { id: "6", label: "Oven", details: "1200 measurements" },
      { id: "7", label: "Spare", details: "0 measurements" },
    ];
    const { el, confirmButton } = panel(rows({ rows: 2, measurements: 1200 }, removed));
    const warning = el.querySelector(".admin-backup__deletes");
    assert.match(warning.className, /alert--error/);
    assert.match(warning.textContent, /2 rows with 1200 measurements/);
    assert.equal(confirmButton.textContent, "Restore and delete 2 rows with 1200 measurements");
    assert.match(el.querySelector("[data-group=removed] li").textContent, /Oven.*6.*1200 measurements/);
    const one = panel(rows({ rows: 1, measurements: 1 }, removed.slice(0, 1)));
    assert.equal(one.confirmButton.textContent, "Restore and delete 1 row with 1 measurement");
  });

  it("keeps the usual button without deletions", () => {
    for (const deletes of [{ rows: 0, measurements: 0 }, undefined]) {
      const data = rows(deletes, []);
      data.sections[0].added = [{ id: "5", label: "Laser" }];
      const { el, confirmButton } = panel(data);
      assert.equal(el.querySelector(".admin-backup__deletes"), null);
      assert.equal(confirmButton.textContent, "Restore the rows");
    }
  });
});

describe("backup notes", () => {
  const panel = (enabledRows) =>
    previewPanel(preview(enabledRows === undefined ? {} : { enabled_rows: enabledRows }), { name: "b.json" });
  const notes = (el) => [...el.querySelectorAll(".admin-backup__rows")].map((note) => note.textContent);

  it("names the removed sensors whose rows stay enabled", () => {
    const sensors = [
      { id: "s1", label: "Lab climate" },
      { id: "s2", label: "" },
    ];
    const [note] = notes(panel({ sensors, reason: null }).el);
    assert.match(note, /2 sensors/);
    assert.match(note, /Lab climate, s2/);
    assert.deepEqual(notes(panel({ sensors: [], reason: null }).el), []);
    assert.deepEqual(notes(panel(undefined).el), []);
  });

  it("says why the rows could not be checked", () => {
    const [note] = notes(panel({ sensors: [], reason: "connection refused" }).el);
    assert.match(note, /connection refused/);
  });

  it("lists the documents an error names", () => {
    const details = [{ section: "Sensors", id: "e1", label: "Bricklet", messages: ["uid: Field required"] }];
    const { cards } = setup({
      [CONFIG_URL]: () => jsonResponse({ error: "No backup was made.", details }, 422),
      [SENSORS_URL]: () => jsonResponse({ error: "Unavailable.", details: "connection refused" }, 503),
    });
    click(cards.config.downloadButton);
    click(cards.sensors.downloadButton);
    return Promise.all([cards.config.busy(), cards.sensors.busy()]).then(() => {
      const alert = cards.config.slot.querySelector(".alert--error");
      assert.match(alert.textContent, /^No backup was made\./);
      assert.equal(alert.querySelector("li").textContent, "Sensors, Bricklet: uid: Field required");
      assert.equal(cards.sensors.slot.querySelector(".alert--error").textContent, "Unavailable.");
    });
  });
});

describe("backup page", () => {
  it("takes the file of each database and says how else it is restored", () => {
    const { cards } = setup({});
    assert.match(cards.config.input.getAttribute("accept"), /\.tar\.gz/);
    assert.match(cards.sensors.input.getAttribute("accept"), /\.sql\.gz/);
    assert.match(cards.config.el.querySelector(".admin-backup__hint").textContent, /mongorestore/);
    assert.match(cards.sensors.el.querySelector(".admin-backup__hint").textContent, /psql/);
  });

  it("shows the tabs and a card per database", () => {
    const { tabs, cards } = setup({});
    assert.equal(tabs.el.querySelector('[aria-current="page"]').textContent, "Backup");
    assert.deepEqual(
      [...document.querySelectorAll("[data-backup]")].map((el) => el.dataset.backup),
      ["config", "sensors"],
    );
    assert.equal(cards.config.downloadButton.disabled, false);
    assert.equal(cards.sensors.restoreButton.disabled, false);
    assert.equal(cards.sensors.el.querySelector(".alert"), null);
  });

  it("disables the card of a database that is not configured", () => {
    const { cards } = setup({}, { sensorsConfigured: "false" });
    assert.equal(cards.sensors.downloadButton.disabled, true);
    assert.equal(cards.sensors.restoreButton.disabled, true);
    assert.ok(cards.sensors.el.querySelector(".alert"));
    assert.equal(cards.config.downloadButton.disabled, false);
  });

  it("downloads the backup of each database", async () => {
    const { cards, urlApi, fetchFn } = setup({
      [CONFIG_URL]: download("kraken-config-1.json"),
      [SENSORS_URL]: download("kraken-sensors-1.json"),
    });
    click(cards.config.downloadButton);
    assert.equal(cards.config.downloadButton.disabled, true);
    assert.equal(cards.config.restoreButton.disabled, true);
    await cards.config.busy();
    assert.equal(cards.config.downloadButton.disabled, false);
    click(cards.sensors.downloadButton);
    await cards.sensors.busy();
    assert.deepEqual(urlApi.created, [{ name: "kraken-config-1.json" }, { name: "kraken-sensors-1.json" }]);
    assert.deepEqual(
      fetchFn.calls.map((call) => call.url),
      [CONFIG_URL, SENSORS_URL],
    );
  });

  it("shows why a download failed, until the next one", async () => {
    const answers = [() => jsonResponse({ error: "The configuration database is unavailable." }, 503)];
    const { cards, urlApi } = setup({ [CONFIG_URL]: (...args) => (answers.shift() ?? download("b.json"))(...args) });
    click(cards.config.downloadButton);
    await cards.config.busy();
    assert.equal(
      cards.config.slot.querySelector(".alert--error").textContent,
      "The configuration database is unavailable.",
    );
    assert.equal(cards.config.downloadButton.disabled, false);
    click(cards.config.downloadButton);
    await cards.config.busy();
    assert.equal(cards.config.slot.childNodes.length, 0);
    assert.equal(urlApi.created.length, 1);
  });

  it("sends the signed-out user to the login page", async () => {
    const { cards, location } = setup({ [CONFIG_URL]: () => jsonResponse({ error: "Authentication required." }, 401) });
    click(cards.config.downloadButton);
    await cards.config.busy();
    assert.equal(location.assigned.length, 1);
    assert.equal(cards.config.slot.childNodes.length, 0);
  });

  it("opens the file dialog and previews the chosen file", async () => {
    const { cards, fetchFn } = setup({ [CONFIG_RESTORE_URL]: preview() });
    let opened = 0;
    cards.config.input.click = () => (opened += 1);
    click(cards.config.restoreButton);
    assert.equal(opened, 1);
    const chosen = file();
    Object.defineProperty(cards.config.input, "files", { value: [chosen], configurable: true });
    cards.config.input.dispatchEvent(new Event("change"));
    await cards.config.busy();
    const [post] = posts(fetchFn);
    assert.equal(post.url, CONFIG_RESTORE_URL);
    assert.equal(post.init.body, chosen);
    assert.equal(post.init.headers["X-CSRFToken"], "secret");
    assert.deepEqual(groups(cards.config), ["added", "changed", "removed"]);
    assert.ok(confirmButton(cards.config));
    // Closing the dialog without a file changes nothing
    Object.defineProperty(cards.config.input, "files", { value: [], configurable: true });
    cards.config.input.dispatchEvent(new Event("change"));
    await cards.config.busy();
    assert.equal(posts(fetchFn).length, 1);
    assert.ok(confirmButton(cards.config));
  });

  it("restores the previewed file with the token of the preview", async () => {
    const { cards, fetchFn } = setup({
      [CONFIG_RESTORE_URL]: (url) =>
        url.includes("?")
          ? jsonResponse({
              restored: {
                "Sensor hosts": { added: 1, changed: 1, removed: 1 },
                Sensors: { added: 0, changed: 0, removed: 0 },
              },
            })
          : jsonResponse(preview({ token: "a b&c" })),
    });
    const chosen = file("old.json");
    await cards.config.choose(chosen);
    click(confirmButton(cards.config));
    await cards.config.busy();
    const [, confirm] = posts(fetchFn);
    assert.equal(confirm.url, `${CONFIG_RESTORE_URL}?confirm=a%20b%26c`);
    assert.equal(confirm.init.body, chosen);
    const done = cards.config.slot.querySelector(".alert--success");
    assert.match(done.textContent, /old\.json/);
    assert.match(done.textContent, /Sensor hosts: 1 added, 1 changed, 1 removed; Sensors: nothing/);
    assert.equal(confirmButton(cards.config), null);
  });

  it("closes the preview without restoring", async () => {
    const { cards, fetchFn } = setup({ [SENSORS_RESTORE_URL]: preview() });
    await cards.sensors.choose(file());
    click(cards.sensors.slot.querySelector(".admin-backup__buttons .button:not(.button--danger)"));
    assert.equal(cards.sensors.slot.childNodes.length, 0);
    assert.equal(posts(fetchFn).length, 1);
  });

  it("shows the new preview if the database changed since", async () => {
    const stale = {
      error: "The database was changed since the preview.",
      details: preview({ token: "token-2", sections: [preview().sections[1]] }),
    };
    const answers = [preview(), stale];
    const { cards } = setup({
      [CONFIG_RESTORE_URL]: () => {
        const answer = answers.shift();
        return jsonResponse(answer, answer.error ? 409 : 200);
      },
    });
    await cards.config.choose(file());
    click(confirmButton(cards.config));
    await cards.config.busy();
    assert.equal(cards.config.slot.querySelector(".alert--warning").textContent, stale.error);
    assert.equal(cards.config.slot.querySelectorAll(".admin-backup__section").length, 1);
    assert.deepEqual(groups(cards.config), []);
  });

  it("confirms the new preview with its token", async () => {
    const stale = { error: "Changed.", details: preview({ token: "token-2" }) };
    const answers = [preview(), stale, { restored: { "Sensor hosts": { added: 1 } } }];
    const { cards, fetchFn } = setup({
      [CONFIG_RESTORE_URL]: () => {
        const answer = answers.shift();
        return jsonResponse(answer, answer.error ? 409 : 200);
      },
    });
    await cards.config.choose(file());
    click(confirmButton(cards.config));
    await cards.config.busy();
    click(confirmButton(cards.config));
    await cards.config.busy();
    assert.deepEqual(
      posts(fetchFn).map((call) => call.url),
      [CONFIG_RESTORE_URL, `${CONFIG_RESTORE_URL}?confirm=token-1`, `${CONFIG_RESTORE_URL}?confirm=token-2`],
    );
    assert.ok(cards.config.slot.querySelector(".alert--success"));
  });

  it("shows other errors of a restore", async () => {
    const answers = [
      jsonResponse(preview()),
      jsonResponse({ error: "Conflict without a preview." }, 409),
      jsonResponse({ error: "The file is no backup of this kind." }, 422),
    ];
    const { cards } = setup({ [CONFIG_RESTORE_URL]: () => answers.shift() });
    await cards.config.choose(file());
    click(confirmButton(cards.config));
    await cards.config.busy();
    assert.equal(cards.config.slot.querySelector(".alert--error").textContent, "Conflict without a preview.");
    await cards.config.choose(file());
    assert.equal(cards.config.slot.querySelector(".alert--error").textContent, "The file is no backup of this kind.");
    assert.equal(confirmButton(cards.config), null);
  });

  it("refuses a file larger than the server accepts without sending it", async () => {
    const { cards, fetchFn } = setup({ [CONFIG_RESTORE_URL]: preview() });
    await cards.config.choose({ ...file(), name: "huge.json", size: 1001 });
    assert.match(cards.config.slot.querySelector(".alert--error").textContent, /huge\.json/);
    assert.equal(fetchFn.calls.length, 0);
    await cards.config.choose({ ...file(), size: 1000 });
    assert.equal(fetchFn.calls.length, 1);
  });

  it("sends a file of any size if the server has no limit", async () => {
    const { cards, fetchFn } = setup({ [CONFIG_RESTORE_URL]: preview() }, { maxFileSize: "" });
    await cards.config.choose({ ...file(), size: 10 ** 9 });
    assert.equal(fetchFn.calls.length, 1);
  });

  it("mounts on the element of the page only", () => {
    document.body.replaceChildren();
    assert.equal(autoMount(), null);
    assert.equal(autoMount(null), null);
    rootEl();
    globalThis.fetch = fakeFetch({});
    assert.ok(autoMount().cards.config);
    delete globalThis.fetch;
  });
});
