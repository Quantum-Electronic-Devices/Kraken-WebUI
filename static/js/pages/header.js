/**
 * The site header (every page): shows the MQTT listener state, whether the configuration database (MongoDB) and the
 * sensor data database (PostgreSQL) are online, and watches the connection to the server.
 *
 * All come from the WebSocket of the page (lib/socket.js): the server pushes the listener state ("status" stream), the
 * state of the configuration database ("configdb" stream) and of the sensor data database ("datadb" stream) whenever
 * they change. While the socket is closed (e.g. the server restarts) a "connection lost" notice is shown and
 * the socket reconnects. If the server closes it as unauthorized (4401, the 401 of the JSON API), the session is gone
 * (e.g. a new secret key or a logout in another tab): the notice then asks the user to sign in again. Pages report the
 * failures of their own requests with lib/connection.js. The socket reconnects at once when the browser goes online and
 * when the tab is shown or focused again.
 *
 * The username, the role of the user next to it and the "Admin" item of the navigation (admins only) follow the
 * "profile" stream, so a new username (an admin renamed the user) or a new role shows at once. An admin page whose
 * user is no longer an admin is reloaded: the server then answers that the page may not be opened. A page that goes
 * elsewhere by itself (`data-leaving` on the body, e.g. the users page after the admin demoted their own account) is
 * not reloaded. A page that offers to change the configuration (`data-can-edit`: the topology, the lists and the
 * editor) is reloaded as well when the user becomes a viewer or is no longer one: it was built for the old role, with
 * or without its buttons and editable fields.
 */

import { loginUrl } from "../lib/api.js";
import { CONNECTION_EVENT } from "../lib/connection.js";
import { h, icon } from "../lib/dom.js";
import { sharedSocket } from "../lib/socket.js";

export const LOST_TEXT = "Connection to the server lost. Reconnecting…";
export const EXPIRED_TEXT = "Your session has expired. Please sign in again to continue.";

/**
 * Show a status of the header: the name next to a dot coloured by the state (`ok` green, `warning` yellow, `error`
 * red, else grey). The state, and the reason of an error or warning, are the tooltip and are read by screen readers.
 * The server sends users who are no admins a `message` for an error, which is the tooltip instead.
 */
function showDot(el, name, stateText, { ok, error, warning = false, reason = null, message = null }) {
  const label = `${name} ${message ? "unavailable" : stateText}`;
  el.classList.toggle("status-dot--ok", ok);
  el.classList.toggle("status-dot--warning", warning);
  el.classList.toggle("status-dot--error", error);
  el.textContent = name;
  el.title = message ?? (reason ? `${label}\n${reason}` : label);
  el.setAttribute("aria-label", label);
}

/** Show a listener state ("connected", "disconnected", ..., or "unreachable"/"unknown" without a connection). */
export function renderStatus(el, state, message = null) {
  showDot(el, "MQTT", state, { ok: state === "connected", error: state !== "connected", message });
}

/**
 * Show the state of the configuration database ("connected", "connecting", "disconnected", or "unreachable"/"unknown").
 * "read-only" (connected to a secondary member of a replica set, see configdb/status.py) is a warning: the
 * configuration can be read, but not saved.
 */
export function renderConfigDb(el, state, reason = null, message = null) {
  const warning = state === "read-only";
  showDot(el, "MongoDB", state, {
    ok: state === "connected",
    warning,
    error: state !== "connected" && !warning,
    reason,
    message,
  });
}

/**
 * Show the state of the sensor data database: grey if it is not configured, yellow if it is "read-only" (the rows can
 * be read, but not saved, see service/datapool.py) or `limited` (connected, but something optional does not work; the
 * `reason` says what, to admins only), otherwise like the listener state.
 */
export function renderDataDb(el, state, reason = null, limited = false, message = null) {
  const configured = state !== "unconfigured";
  const warning = state === "read-only" || limited;
  const text = limited ? `${state} (limited)` : state;
  showDot(el, "PostgreSQL", configured ? text : "not configured", {
    ok: state === "connected" && !limited,
    warning,
    error: state !== "connected" && configured && !warning,
    reason,
    message,
  });
}

/** Show the username of `profile` in the header (`userEl`, the link to the profile page). */
function renderUsername(userEl, profile) {
  if (profile?.username) {
    userEl.textContent = profile.username;
  }
}

/**
 * Show the role of the user (`profile.role`, "viewer", "editor" or "admin") next to the name (`roleEl`) and the "Admin"
 * item of the navigation `nav` (to admins only). Reloads an admin page (its "Admin" item is current) when the user is
 * no longer an admin, unless the page leaves by itself (`data-leaving` on the body). Reloads a page that offers to
 * change the configuration (`data-can-edit`) when the user becomes a viewer or is no longer one. A profile without a
 * role (the user was deleted) changes nothing: the session ends.
 */
export function renderRole(roleEl, nav, profile, loc = globalThis.location) {
  const role = profile?.role;
  if (!role) {
    return;
  }
  const wasViewer = roleEl.textContent.trim() === "";
  roleEl.textContent = role === "viewer" ? "" : ` · ${role}`;
  // A page built for a user who may (or may not) change the configuration no longer fits
  if (wasViewer !== (role === "viewer") && roleEl.ownerDocument.querySelector("[data-can-edit]")) {
    loc.reload();
    return;
  }
  if (!nav) {
    return;
  }
  let item = nav.querySelector("[data-nav='admin']");
  if (role === "admin" && !item) {
    item = h(
      "a",
      { class: "site-nav__link", href: nav.dataset.adminUrl, dataset: { nav: "admin", label: "Admin" } },
      "Admin",
    );
    nav.append(item);
  } else if (role !== "admin" && item) {
    if (item.getAttribute("aria-current") === "page") {
      if (nav.ownerDocument.body.dataset.leaving === undefined) {
        loc.reload();
      }
      return;
    }
    item.remove();
  }
}

/** Show the notice for a connection state ("ok" hides it). */
export function renderNotice(notice, connection, loc) {
  if (notice.dataset.connection === connection) {
    return; // do not rebuild: screen readers would announce it again
  }
  notice.dataset.connection = connection;
  notice.hidden = connection === "ok";
  notice.classList.toggle("alert--warning", connection === "lost");
  notice.classList.toggle("alert--error", connection === "expired");
  if (connection === "lost") {
    notice.replaceChildren(icon("warning"), h("span", {}, LOST_TEXT));
  } else if (connection === "expired") {
    notice.replaceChildren(
      icon("cross"),
      h("span", {}, `${EXPIRED_TEXT} `, h("a", { class: "connection-notice__login", href: loginUrl(loc) }, "Sign in")),
    );
  } else {
    notice.replaceChildren();
  }
}

/**
 * Show the status and watch the connection of `socket` (a LiveSocket). `el` is the status part of the header, after
 * which the connection notice is placed. `mqtt`, `configDb` and `dataDb` are the elements of the state of the MQTT
 * broker (default: `el`), of the configuration database and of the sensor data database, if any. For a user who must
 * change the password they are hidden and empty, and shown with the first states the server sends. `role` is the
 * element of the role of the user and `nav` the navigation, see renderRole(), `user` the element of the username, see
 * renderUsername(). Returns the watcher {notice, connection}.
 */
export function mount(
  el,
  {
    socket,
    mqtt = el,
    configDb = null,
    dataDb = null,
    role = null,
    nav = null,
    user = null,
    doc = globalThis.document,
    win = globalThis.window,
    loc = globalThis.location,
  } = {},
) {
  const notice = h("div", { class: "alert connection-notice", role: "alert", hidden: true });
  // The dock has no height: the notice floats over the page, right below the header, and sticks to the top of the
  // window when scrolling (see .connection-notice-dock in kraken.css).
  const dock = h("div", { class: "connection-notice-dock" }, notice);
  (el.closest(".site-header") ?? el).after(dock);
  const watcher = { notice, connection: "ok", leaving: false };

  const show = (connection) => {
    watcher.connection = connection;
    renderNotice(notice, connection, loc);
  };

  socket.onState((state) => {
    // The socket is closed when the page is left: that is no lost connection. Some browsers (Firefox) report it while
    // the page is still shown, so neither the status nor the notice may change.
    if (watcher.leaving && state === "lost") {
      return;
    }
    if (state === "open") {
      show("ok");
    } else {
      // A hidden dot (a user who must change the password) stays hidden: it has no state to lose
      const lost = state === "expired" ? "unknown" : "unreachable";
      if (mqtt && !mqtt.hidden) {
        renderStatus(mqtt, lost);
      }
      if (configDb && !configDb.hidden) {
        renderConfigDb(configDb, lost);
      }
      if (dataDb && !dataDb.hidden) {
        renderDataDb(dataDb, lost);
      }
      show(state);
    }
  });
  // The server refuses these streams while the user must change the password, and the dots stay hidden. Once it is
  // changed, the page opens a new connection, whose first states show them.
  if (mqtt) {
    socket.subscribe("status", (status) => {
      mqtt.hidden = false;
      renderStatus(mqtt, status.connected ? "connected" : status.state, status.message);
    });
  }
  if (configDb) {
    socket.subscribe("configdb", (status) => {
      configDb.hidden = false;
      renderConfigDb(configDb, status.state, status.reason, status.message);
    });
  }
  if (dataDb) {
    socket.subscribe("datadb", (status) => {
      dataDb.hidden = false;
      renderDataDb(dataDb, status.state, status.reason, status.limited, status.message);
    });
  }
  if (role) {
    socket.subscribe("profile", (profile) => {
      if (user) {
        renderUsername(user, profile);
      }
      renderRole(role, nav, profile, loc);
    });
  }

  doc.addEventListener(CONNECTION_EVENT, (event) => {
    const { state } = event.detail;
    if (state === "lost") {
      if (watcher.connection !== "expired") {
        socket.reconnect(); // the socket tells whether the server is reachable
      }
    } else if (state !== watcher.connection) {
      show(state);
      if (state === "ok") {
        socket.reconnect(); // e.g. logged in again in another tab
      }
    }
  });
  win.addEventListener("beforeunload", () => (watcher.leaving = true));
  const reconnect = () => socket.reconnect();
  for (const type of ["online", "focus"]) {
    win.addEventListener(type, reconnect);
  }
  doc.addEventListener("visibilitychange", () => doc.visibilityState === "visible" && reconnect());
  return watcher;
}

export function autoMount(doc = globalThis.document) {
  // The status part of the header; its dots are left out for a user who must change the password
  const el = doc?.querySelector("[data-socket-url]");
  const socket = el ? sharedSocket(doc) : null;
  return socket
    ? mount(el, {
        socket,
        mqtt: doc.querySelector("[data-status='mqtt']"),
        configDb: doc.querySelector("[data-status='configdb']"),
        dataDb: doc.querySelector("[data-status='datadb']"),
        role: doc.querySelector("[data-header-role]"),
        nav: doc.querySelector(".site-nav"),
        user: doc.querySelector(".site-header__user"),
      })
    : null;
}

autoMount();
