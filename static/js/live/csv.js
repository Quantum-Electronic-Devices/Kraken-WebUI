/** CSV export of the visible window. */

/** Quote a CSV field if needed (RFC 4180). */
export function csvField(value) {
  const text = value === null || value === undefined ? "" : String(value);
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

/**
 * Build a CSV document from a list of series {topic, unit, timestamps, values}. The rows are sorted by timestamp
 * (stable, so series order breaks ties). Columns: timestamp (ISO 8601, UTC), topic, value (empty for NaN), unit.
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
  const pad = (number) => String(number).padStart(2, "0");
  const day = `${date.getFullYear()}${pad(date.getMonth() + 1)}${pad(date.getDate())}`;
  return `kraken-live-${day}-${pad(date.getHours())}${pad(date.getMinutes())}${pad(date.getSeconds())}.csv`;
}
