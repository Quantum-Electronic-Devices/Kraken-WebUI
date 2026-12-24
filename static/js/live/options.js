/** The options of the live page in its query string (?topic=, ?window= and the filters): they survive a reload. */

/** The time windows of the plots. */
export const WINDOWS = [
  { label: "1 min", seconds: 60 },
  { label: "5 min", seconds: 300 },
  { label: "15 min", seconds: 900 },
  { label: "1 h", seconds: 3600 },
];
export const DEFAULT_WINDOW = 300;

/** The filters of the channel list and their defaults: the options of its "Filters" dropdown. */
export const DEFAULT_FILTERS = Object.freeze({ hideDisabled: true });

/** The topics preselected by the server (the ?topic= parameters). */
export function readSelectedTopics(doc) {
  const el = doc.getElementById("live-selected-topics");
  return el ? JSON.parse(el.textContent) : [];
}

/** The time window (seconds) of the ?window= parameter of the page, if it is one of WINDOWS, else DEFAULT_WINDOW. */
export function readWindow(search) {
  const value = new URLSearchParams(search).get("window");
  return WINDOWS.find((option) => String(option.seconds) === value)?.seconds ?? DEFAULT_WINDOW;
}

/** The filters of the query string `search` (?<filter>=1 or 0); missing and invalid values give the defaults. */
export function readFilters(search) {
  const params = new URLSearchParams(search);
  return Object.fromEntries(
    Object.entries(DEFAULT_FILTERS).map(([name, fallback]) => {
      const value = params.get(name);
      return [name, value === "1" ? true : value === "0" ? false : fallback];
    }),
  );
}

/** The query string ?topic=a&topic=b[&since=t] (without "?") of a request to the history API. */
export function topicQuery(topics, since = null) {
  const params = new URLSearchParams();
  for (const topic of topics) {
    params.append("topic", topic);
  }
  if (since !== null) {
    params.set("since", String(since));
  }
  return params.toString();
}
