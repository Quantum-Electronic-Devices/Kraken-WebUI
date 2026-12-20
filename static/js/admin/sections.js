/** The sections of the service settings page: one card per settings group and the read-only startup settings. */

import { h, icon } from "../lib/dom.js";
import { capitalize } from "../lib/format.js";
import { fieldControl, linkHostCredentials } from "./fields.js";

/**
 * The inline result of a connection test: {ok, message, latency_ms, warning}. A test that succeeded with a `warning`
 * (something else does not work, the message says what) is shown as a warning.
 */
export function testResult(result) {
  const message = result.message.replace(/\.$/, "");
  const latency = result.ok && typeof result.latency_ms === "number" ? ` · ${Math.round(result.latency_ms)} ms` : "";
  let kind = result.ok ? "ok" : "error";
  if (result.ok && result.warning) {
    kind = "warning";
  }
  return h(
    "div",
    { class: ["admin-result", `admin-result--${kind}`], role: "status" },
    icon({ ok: "check", warning: "warning", error: "cross" }[kind]),
    h("span", {}, message + latency),
  );
}

/**
 * One settings group as a card. `onTest(section)` is called by "Test connection" (only for testable groups),
 * `onTestEmail(section)` by "Send test email" (only for the group of the SMTP server).
 *
 * Returns {el, group, controls, setResult(result | null), setTesting(bool, button = "test")}: while testing, both
 * buttons are disabled and the one clicked ("test" or "email") tells what is going on.
 */
export function buildSection(section, { onTest, onTestEmail }) {
  const controls = section.fields.map(fieldControl);
  linkHostCredentials(controls);
  const titleId = `admin-section-${section.group}`;
  const resultSlot = h("div", { class: "admin-section__result" });
  const testButton = section.testable
    ? h("button", { type: "button", class: "button button--small admin-test" }, "Test connection")
    : null;
  const emailButton = section.testEmail
    ? h("button", { type: "button", class: "button button--small admin-test-email" }, "Send test email")
    : null;
  const result = {
    group: section.group,
    controls,
    setResult: (value) => resultSlot.replaceChildren(...(value ? [testResult(value)] : [])),
    setTesting: (testing, button = "test") => {
      testButton.disabled = testing;
      testButton.textContent = testing && button === "test" ? "Testing …" : "Test connection";
      if (emailButton) {
        emailButton.disabled = testing;
        emailButton.textContent = testing && button === "email" ? "Sending …" : "Send test email";
      }
    },
  };
  testButton?.addEventListener("click", () => onTest(result));
  emailButton?.addEventListener("click", () => onTestEmail(result));
  const grid = h(
    "div",
    { class: "admin-fields" },
    controls.map((control) => control.el),
  );
  result.el = h(
    "section",
    { class: "card admin-section", aria: { labelledby: titleId }, dataset: { group: section.group } },
    h(
      "div",
      { class: "admin-section__head" },
      h(
        "h2",
        { id: titleId },
        section.title,
        section.subtitle ? h("span", { class: "admin-section__sub" }, section.subtitle) : null,
      ),
      emailButton || testButton ? h("span", { class: "admin-section__actions" }, emailButton, testButton) : null,
    ),
    resultSlot,
    grid,
  );
  return result;
}

const STARTUP_LABELS = {
  allowed_hosts: "Allowed hosts",
  csrf_trusted_origins: "CSRF trusted origins",
  secret_key_configured: "Secret key",
  secure_cookies: "Secure cookies",
  debug: "Debug mode",
  database_path: "User database",
  version: "Version",
};

const BOOLEAN_TEXT = {
  secret_key_configured: ["Configured", "Not set, a random key is used"],
};

/** The settings that are fine when off (green check), the others when on. */
const GOOD_WHEN_OFF = new Set(["debug"]);

/** "csrf_trusted_origins" -> "Csrf trusted origins" for keys without a label. */
export function startupLabel(key) {
  return STARTUP_LABELS[key] ?? capitalize(key.replaceAll("_", " "));
}

function startupValue(key, value) {
  if (key === "debug" && value === true) {
    return h(
      "dd",
      { class: "admin-startup__flag admin-startup__flag--warning" },
      icon("warning"),
      "On, do not use in production",
    );
  }
  if (typeof value === "boolean") {
    const [on, off] = BOOLEAN_TEXT[key] ?? ["On", "Off"];
    const good = GOOD_WHEN_OFF.has(key) ? !value : value;
    return h(
      "dd",
      { class: ["admin-startup__flag", good ? "admin-startup__flag--on" : null] },
      icon(good ? "check" : "cross"),
      value ? on : off,
    );
  }
  const text = Array.isArray(value) ? value.join(", ") : value;
  return h("dd", { class: "mono" }, text === null || text === undefined || text === "" ? "–" : String(text));
}

/** The entries in the order of the labels, unknown keys last. */
export function startupEntries(environment) {
  const order = Object.keys(STARTUP_LABELS);
  const rank = (key) => (order.includes(key) ? order.indexOf(key) : order.length);
  return Object.entries(environment).sort(([a], [b]) => rank(a) - rank(b));
}

/** The read-only panel of the settings that are only read from the environment at startup. */
export function startupPanel(environment) {
  return h(
    "section",
    { class: "admin-startup", aria: { labelledby: "admin-startup-title" } },
    h(
      "h2",
      { id: "admin-startup-title" },
      "Startup settings",
      h("span", { class: "admin-section__sub" }, "read-only · environment variables, need a restart"),
    ),
    h(
      "dl",
      { class: "admin-startup__list" },
      startupEntries(environment).map(([key, value]) =>
        h("div", { dataset: { key } }, h("dt", {}, startupLabel(key)), startupValue(key, value)),
      ),
    ),
  );
}
