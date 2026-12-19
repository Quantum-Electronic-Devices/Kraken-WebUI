/**
 * Fixtures of the admin page tests (fixtures/admin_data.json), produced with the real backend through the Django test
 * client: `GET/PATCH /api/service/settings/` with MQTT_HOST and CONFIG_DATABASE_PASSWORD set in the environment
 * (locked fields), values stored on the page ("set here") and defaults, real 422/409 errors and a failed connection
 * test; `GET/POST/PATCH /api/service/users/` with an admin, an editor, a viewer and a deactivated user, and `email_422`,
 * the answer to the email address of another user.
 * `settings_host_credentials` stores a host with credentials (`mongodb://kraken:<password>@db.example.com...`, returned
 * masked), with CONFIG_DATABASE_PASSWORD still set; `host_credentials_422` is the answer to the masked password sent
 * with another user.
 */

import { readFileSync } from "node:fs";

const read = () => JSON.parse(readFileSync(new URL("./fixtures/admin_data.json", import.meta.url), "utf8"));

/** A fresh copy, so tests may modify it. */
export const data = () => read();

export const SETTINGS_URL = "/api/service/settings/";
export const TEST_URL = "/api/service/settings/test/";
export const USERS_URL = "/api/service/users/";

/** The id (UUID) of the logged-in admin (pbaus), the editor (mlab), the viewer (student1) and the deactivated user. */
export const ADMIN_ID = "5f0c2a9e-7b1d-4c3e-9a8f-1e2d3c4b5a61";
export const EDITOR_ID = "8a3e6b1c-2d4f-4a5b-8c9d-0e1f2a3b4c52";
export const STUDENT_ID = "c7d8e9f0-1a2b-4c3d-9e4f-5a6b7c8d9e03";
export const OLD_ID = "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d44";

/** The answer of a successful connection test, in the format of service.connection. */
export const TEST_OK = { ok: true, message: "Connected to MongoDB 7.0.14.", latency_ms: 12.4 };

export function fieldOf(body, name) {
  return body.fields.find((field) => field.name === name);
}
