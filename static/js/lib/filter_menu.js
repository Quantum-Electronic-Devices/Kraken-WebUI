/**
 * The "Filters" dropdown of the topology and the live page: a native <details> whose panel holds a checkbox per filter,
 * with its label and a description below it. Its button shows how many filters differ from their defaults; a click
 * outside closes it. Escape is left to the page (close()), which may use the key for more.
 */
import { h, icon } from "./dom.js";
import { plural } from "./format.js";

/** The filters of the query string `search` (?<filter>=1 or 0); missing and invalid values give the `defaults`. */
export function readFilters(search, defaults) {
  const params = new URLSearchParams(search);
  return Object.fromEntries(
    Object.entries(defaults).map(([name, fallback]) => {
      const value = params.get(name);
      return [name, value === "1" ? true : value === "0" ? false : fallback];
    }),
  );
}

/** The query parameters of the filters `values` for replaceQuery(); those with the default are removed. */
export function filterParams(values, defaults) {
  return Object.fromEntries(
    Object.entries(defaults).map(([name, fallback]) => [
      name,
      values[name] === fallback ? null : values[name] ? "1" : "0",
    ]),
  );
}

/**
 * Build the dropdown.
 * @param {Document} doc the page, for the clicks outside
 * @param {{name: string, label: string, description: string}[]} options the filters, in their order
 * @param {Record<string, boolean>} defaults the default of each filter
 * @param {Record<string, boolean>} values the current value of each filter
 * @param {(name: string, checked: boolean) => void} onChange called when a checkbox is changed
 */
export function filterMenu(doc, options, defaults, values, onChange) {
  const count = h("span", { class: "count count--current filters__count", hidden: true });
  const button = h("summary", { class: "filters__button" }, "Filters", count, icon("chevron-down"));
  const inputs = new Map();
  const optionEl = ({ name, label, description }) => {
    const input = h("input", {
      type: "checkbox",
      checked: values[name],
      dataset: { filter: name },
      on: { change: () => onChange(name, input.checked) },
    });
    inputs.set(name, input);
    return h(
      "label",
      { class: "filters__option" },
      input,
      h("span", {}, h("span", { class: "filters__label" }, label), h("span", { class: "field__hint" }, description)),
    );
  };
  const element = h(
    "details",
    { class: "filters" },
    button,
    h("div", { class: "card filters__panel", role: "group", aria: { label: "Filters" } }, options.map(optionEl)),
  );
  const closeOutside = (event) => {
    if (element.open && !element.contains(event.target)) {
      element.open = false;
    }
  };
  doc.addEventListener("click", closeOutside);
  const menu = {
    element,
    button,
    /** Show the number of filters that differ from their defaults on the button. */
    showCount(current) {
      const changed = Object.keys(defaults).filter((name) => current[name] !== defaults[name]).length;
      count.textContent = changed ? String(changed) : "";
      count.hidden = changed === 0;
      button.title = changed ? `${plural(changed, "filter")} changed` : "";
    },
    /** Check or uncheck a filter without calling onChange, e.g. one that excludes the changed one. */
    setChecked(name, checked) {
      inputs.get(name).checked = checked;
    },
    /** Close the dropdown and give the focus back to its button; false if it was not open. */
    close() {
      if (!element.open) {
        return false;
      }
      element.open = false;
      button.focus();
      return true;
    },
    stop() {
      doc.removeEventListener("click", closeOutside);
    },
  };
  menu.showCount(values);
  return menu;
}
