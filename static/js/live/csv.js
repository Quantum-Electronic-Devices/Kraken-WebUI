/** CSV export of the visible window. */

import { isoTime, pad2 } from "../lib/format.js";

/** The first characters that make a spreadsheet read a text cell as a formula. */
const FORMULA_START = /^[=+\-@\t\r]/;

/**
 * A CSV field (RFC 4180): a text is always quoted, with its quotes doubled. Spreadsheets drop the quotes when they open
 * a CSV, so a text starting with = + - @, a tab or a carriage return also gets a leading ', e.g. a topic "=1+1" is
 * written "'=1+1": the spreadsheet shows it as text instead of running it as a formula. Numbers stay unquoted (a
 * negative number too), a missing value is empty.
 */
export function csvField(value) {
  if (value === null || value === undefined) {
    return "";
  }
  if (typeof value !== "string") {
    return String(value);
  }
  const text = FORMULA_START.test(value) ? `'${value}` : value;
  return `"${text.replaceAll('"', '""')}"`;
}

/**
 * Build a CSV document from a list of series {topic, sid, unit, timestamps, values}. The rows are sorted by timestamp
 * (stable, so series order breaks ties). Columns: timestamp (ISO 8601, UTC), topic, sid (the id of the channel of the
 * sensor, which tells apart the readings of a sensor that publishes several to one topic; empty if unknown), value
 * (empty for NaN), unit. The texts are quoted, see csvField().
 *
 * A row whose timestamp is beyond the dates of JavaScript is left out: the timestamp is obviously wrong, so its value
 * may be as well. The live page only exports the visible window, so such a row should never get here.
 */
export function toCSV(series) {
  const rows = [];
  for (const { topic, sid, unit, timestamps, values } of series) {
    timestamps.forEach((timestamp, i) => rows.push({ timestamp, topic, sid, unit, value: values[i] }));
  }
  rows.sort((a, b) => a.timestamp - b.timestamp);
  const lines = ["timestamp,topic,sid,value,unit"];
  for (const row of rows) {
    const time = isoTime(row.timestamp);
    if (time !== null) {
      lines.push([time, row.topic, row.sid, row.value, row.unit].map(csvField).join(","));
    }
  }
  return `${lines.join("\r\n")}\r\n`;
}

/** The download file name for a local date: kraken-live-20261202-110405.csv */
export function csvFilename(date) {
  const day = `${date.getFullYear()}${pad2(date.getMonth() + 1)}${pad2(date.getDate())}`;
  return `kraken-live-${day}-${pad2(date.getHours())}${pad2(date.getMinutes())}${pad2(date.getSeconds())}.csv`;
}
