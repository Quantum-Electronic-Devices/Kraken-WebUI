/**
 * The data of the live page: the known channels, the selected ones, their points and the colours of their lines.
 *
 * A sensor may publish several readings with different SIDs and the same timestamp to one topic. Such a topic stays one
 * channel of the sidebar and the selection, but has a buffer per SID and is plotted as one line per SID.
 */

import { TopicBuffer } from "./buffer.js";
import { NOT_IN_CONFIG } from "./channels.js";
import { nextColour } from "./plots.js";
import { unplottedReason } from "./unplotted.js";

export class ChannelStore {
  /** `capacity` is the number of points a buffer holds. */
  constructor(capacity) {
    this.capacity = capacity;
    this.meta = new Map(); // topic -> {uuid, unit, value, timestamp, rate} from the channels API
    this.index = new Map(); // topic -> {group, enabled, unit, uuids} from the topology graph, see indexGraph()
    this.selected = [];
    this.colours = new Map(); // topic -> colour, also of the first SID of the topic
    this.sidColours = new Map(); // topic -> Map(sid -> colour) of the further SIDs of the topic
    this.buffers = new Map(); // topic -> TopicBuffer
    this.backfilled = new Set(); // the selected topics whose history was requested and answered
  }

  // ---- Known channels ----

  /** All known topics; a topic may be listed several times. */
  topics() {
    return [...this.index.keys(), ...this.meta.keys(), ...this.selected];
  }

  /** Store the channel list of the API. */
  updateMeta(channels) {
    for (const channel of channels) {
      this.meta.set(channel.topic, {
        uuid: channel.uuid,
        unit: channel.unit,
        value: channel.value,
        timestamp: channel.timestamp,
        rate: channel.rate,
      });
    }
  }

  /** Set the unit of a topic from its points, unless it is known already. */
  setUnit(topic, unit) {
    if (!this.meta.has(topic)) {
      this.meta.set(topic, { uuid: null, unit: null, value: null, timestamp: null, rate: null });
    }
    this.meta.get(topic).unit ??= unit;
  }

  isEnabled(topic) {
    return this.index.get(topic)?.enabled ?? true;
  }

  /** The unit of the messages of a topic, until there is one the configured unit. */
  unitOf(topic) {
    return this.meta.get(topic)?.unit ?? this.index.get(topic)?.unit ?? null;
  }

  /** The UUIDs of the sensors of a topic, also that of the last message: it may be missing in the configuration. */
  uuidsOf(topic) {
    return [...(this.index.get(topic)?.uuids ?? []), this.meta.get(topic)?.uuid];
  }

  /** The newest known point of a topic {timestamp, value}: from the buffer or the channels API. */
  latest(topic) {
    const buffered = this.buffers.get(topic)?.last() ?? null;
    const meta = this.meta.get(topic);
    const timestamp = meta?.timestamp ?? null;
    if (buffered && (timestamp === null || buffered.timestamp >= timestamp)) {
      return buffered;
    }
    return timestamp === null ? null : { timestamp, value: meta.value };
  }

  /** The total message rate of the selected channels. */
  selectedRate() {
    return this.selected.reduce((sum, topic) => sum + (this.meta.get(topic)?.rate ?? 0), 0);
  }

  // ---- Selection and points ----

  /** Select exactly `topics`: a new one gets a buffer and a colour, those of a deselected one are dropped. */
  select(topics) {
    for (const topic of this.selected) {
      if (!topics.includes(topic)) {
        this.buffers.delete(topic);
        this.backfilled.delete(topic);
        this.colours.delete(topic);
        this.sidColours.delete(topic);
      }
    }
    for (const topic of topics) {
      if (!this.buffers.has(topic)) {
        this.buffers.set(topic, new TopicBuffer(this.capacity));
        this.colours.set(topic, this.freeColour());
      }
    }
    this.selected = topics;
  }

  /** Add the points of the stream; those of other channels than the selected ones are ignored. */
  addPoints(points) {
    for (const point of points) {
      const buffer = this.buffers.get(point.topic);
      if (buffer) {
        buffer.push(point.sid ?? 0, point.timestamp, point.value);
        this.setUnit(point.topic, point.unit);
      }
    }
  }

  /** Merge the answer of the history API to a request for `topics`; null if it failed. */
  addHistory(topics, data) {
    for (const item of data ?? []) {
      const buffer = this.buffers.get(item.topic);
      if (buffer) {
        buffer.merge(item.timestamps, item.values, item.sids);
        this.setUnit(item.topic, item.unit);
      }
    }
    for (const topic of topics) {
      if (this.buffers.has(topic)) {
        this.backfilled.add(topic);
      }
    }
  }

  /** Drop the points before the timestamp `cutoff`. */
  dropBefore(cutoff) {
    for (const buffer of this.buffers.values()) {
      buffer.dropBefore(cutoff);
    }
  }

  // ---- Lines of the plots ----

  /** The next colour that no line has. */
  freeColour() {
    const extra = [...this.sidColours.values()].flatMap((colours) => [...colours.values()]);
    return nextColour([...this.colours.values(), ...extra]);
  }

  /**
   * The plot lines of a topic: one per SID, or one for a topic without points. [{key, topic, sid, label, colour}]
   * A topic with a single SID has the key and the label of the topic. A topic with several SIDs (a sensor that
   * publishes several readings to one topic) has lines labelled "<topic> · sid <n>": the first SID has the colour of
   * the topic, the others get the next free colours.
   */
  linesOf(topic) {
    const sids = this.buffers.get(topic).sids;
    if (sids.length < 2) {
      return [{ key: topic, topic, sid: sids[0] ?? null, label: topic, colour: this.colours.get(topic) }];
    }
    if (!this.sidColours.has(topic)) {
      this.sidColours.set(topic, new Map());
    }
    const extra = this.sidColours.get(topic);
    return sids.map((sid, i) => {
      if (i > 0 && !extra.has(sid)) {
        extra.set(sid, this.freeColour());
      }
      const colour = i ? extra.get(sid) : this.colours.get(topic);
      return { key: JSON.stringify([topic, sid]), topic, sid, label: `${topic} · sid ${sid}`, colour };
    });
  }

  /**
   * The visible points of the lines of the selected channels: [{key, topic, sid, label, colour, unit, timestamps,
   * values}].
   */
  visibleSeries({ start, end }) {
    return this.selected.flatMap((topic) =>
      this.linesOf(topic).map((line) => ({
        ...line,
        unit: this.unitOf(topic),
        ...this.buffers.get(topic).range(line.sid, start, end),
      })),
    );
  }

  /**
   * The sentences of the warning sign of a chart: one per channel of `group` with values that are not plotted, e.g.
   * "lab1/humidity (Humidity bricklet): timestamps 42 s ahead of the server clock". These are the channels without a
   * point in the window, and those whose newest values are ahead of it. A channel whose history is still loading is
   * left out. `start` is the start of the window and `clock` the server clock.
   */
  unplotted(group, start, clock) {
    return group.topics.flatMap((topic) => {
      const newest = this.latest(topic)?.timestamp ?? null;
      if (newest === null && !this.backfilled.has(topic)) {
        return [];
      }
      const plotted = group.lines.some((line) => line.topic === topic && line.timestamps.length);
      const reason = unplottedReason(newest, plotted ? -Infinity : start, clock);
      const sensor = this.index.get(topic)?.group ?? NOT_IN_CONFIG;
      return reason ? [`${topic}${sensor === NOT_IN_CONFIG ? "" : ` (${sensor})`}: ${reason}`] : [];
    });
  }
}
