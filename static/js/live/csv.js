/** CSV export of the visible window. */

import { pad2 } from "../lib/format.js";

/**
 * A CSV field (RFC 4180): a text is always quoted, with its quotes doubled, so that a spreadsheet takes it as text, e.g.
 * a topic starting with "=". Numbers stay unquoted, a missing value is empty.
 */
export function csvField(value) {
  if (value === null || value === undefined) {
    return "";
  }
  return typeof value === "string" ? `"${value.replaceAll('"', '""')}"` : String(value);
}

/**
 * Build a CSV document from a list of series {topic, unit, timestamps, values}. The rows are sorted by timestamp
 * (stable, so series order breaks ties). Columns: timestamp (ISO 8601, UTC), topic, value (empty for NaN), unit. The texts
 * are quoted, see csvField().
 */
export function toCSV(series) {
  const rows = [];
  for (const { topic, unit, timestamps, values } of series) {
    timestamps.forEach((timestamp, i) => rows.push({ timestamp, topic, unit, value: values[i] }));
  }
  rows.sort((a, b) => a.timestamp - b.timestamp);
  const lines = ["timestamp,topic,value,unit"];
  for (const row of rows) {
    const iso = new Date(Math.round(row.timestamp * 1000)).toISOString();
    lines.push([iso, row.topic, row.value, row.unit].map(csvField).join(","));
  }
  return `${lines.join("\r\n")}\r\n`;
}

/** The download file name for a local date: kraken-live-20261202-110405.csv */
export function csvFilename(date) {
  const day = `${date.getFullYear()}${pad2(date.getMonth() + 1)}${pad2(date.getDate())}`;
  return `kraken-live-${day}-${pad2(date.getHours())}${pad2(date.getMinutes())}${pad2(date.getSeconds())}.csv`;
}
