/**
 * Fixtures of the configuration page tests, produced with the real backend:
 *  - config_schema.json: the response of `GET /api/config/schema/` (configdb.schema_ui.describe_model of all
 *    collections)
 *  - config_data.json: documents based on docker/mongo/seed.js as returned by ConfigRepository (including a disabled,
 *    unassigned host and an invalid LabNode document), real pydantic 422 errors, a 409 error and the topology graph.
 */

import { readFileSync } from "node:fs";

const read = (name) => JSON.parse(readFileSync(new URL(`./fixtures/${name}`, import.meta.url), "utf8"));

/** Fresh copies, so tests may modify them. */
export const schema = () => read("config_schema.json");
export const data = () => read("config_data.json");

export function collectionOf(slug) {
  return schema().collections.find((item) => item.slug === slug);
}

export function documentsOf(slug) {
  return data().documents[slug].documents;
}

export const NODE_ID = "a4777632-3de5-4682-a0a7-3f86d879c74d";
export const TF_ID = "9f4e8b2a-6c1d-4e3f-a5b7-2d8c0e1f4a33";
export const HOST_ID = "6b1f2f0e-3c39-4c1e-9a49-0d6f4c2a7b11";
export const GENERIC_ID = "0d2f6f7e-8a5b-4b8e-b0c1-7f3e2d1c9a01";
export const INVALID_ID = "7b9d4f2a-1c3e-4a5b-8d6f-0e2a4c6e8a77";

/** A descriptor as created by schema_ui, with the defaults of a plain optional field. */
export function field(name, widget, extra = {}) {
  const types = {
    integer: "integer",
    number: "number",
    checkbox: "boolean",
    fieldset: "object",
    "keyed-map": "object",
    list: "array",
  };
  return {
    name,
    title: String(name ?? "")
      .replace(/_/g, " ")
      .replace(/\b\w/g, (c) => c.toUpperCase()),
    description: null,
    required: true,
    nullable: false,
    read_only: false,
    has_default: false,
    constraints: {},
    type: types[widget] ?? "string",
    widget,
    ...extra,
  };
}

/** A collection with the given top level fields (plus the server managed ones). */
export function fakeCollection(fields, extra = {}) {
  return {
    slug: "things",
    collection: "Thing",
    label: "Things",
    description: "Test things.",
    unique_fields: [],
    form: {
      ...field(null, "fieldset", { title: "Thing" }),
      fields: [
        field("id", "uuid", { read_only: true, required: false }),
        field("date_modified", "datetime", { read_only: true, required: false }),
        ...fields,
      ],
    },
    ...extra,
  };
}
