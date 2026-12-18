import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  STATUS_FADE_AFTER,
  STATUS_FADE_DURATION,
  clearUpdated,
  conflictBox,
  markUpdated,
  mergeBanner,
  resolveText,
  statusSetter,
} from "../config/merge_ui.js";
import { h } from "../lib/dom.js";

describe("conflictBox", () => {
  it("shows who set which value, with the two choices", () => {
    const clicked = [];
    const box = conflictBox("config", {
      title: "alice set",
      value: { port: 1234 },
      onUseTheirs: () => clicked.push("theirs"),
      onKeepMine: () => clicked.push("mine"),
    });
    assert.equal(box.className, "merge-theirs config-theirs");
    assert.equal(box.querySelector(".config-theirs__who").textContent, "alice set");
    assert.equal(box.querySelector(".config-theirs__value").textContent, '{"port":1234}');
    const buttons = [...box.querySelectorAll(".config-theirs__actions button")];
    assert.deepEqual(
      buttons.map((button) => [button.className, button.type, button.textContent]),
      [
        ["button button--small config-use-theirs", "button", "Use theirs"],
        ["button button--small config-keep-mine", "button", "Keep mine"],
      ],
    );
    buttons.forEach((button) => button.click());
    assert.deepEqual(clicked, ["theirs", "mine"]);
  });

  it("names an empty text only if asked to", () => {
    const options = { title: "Someone else set", value: "", onUseTheirs() {}, onKeepMine() {} };
    assert.equal(conflictBox("admin", options).querySelector(".admin-theirs__value").textContent, "");
    assert.equal(
      conflictBox("admin", { ...options, empty: "empty" }).querySelector(".admin-theirs__value").textContent,
      "empty",
    );
    assert.equal(
      conflictBox("admin", { ...options, value: "x", empty: "empty" }).querySelector(".admin-theirs__value")
        .textContent,
      "x",
    );
  });
});

describe("markUpdated", () => {
  /** A field: the label, a hint and the input. */
  const field = () => {
    const label = h("label", { for: "f" }, "Name");
    const input = h("input", { id: "f", class: "input" });
    const el = h("div", { class: "field" }, label, h("span", { class: "field__hint" }, "hint"), input);
    return { el, label, input };
  };
  const tags = (el, prefix) => [...el.querySelectorAll(`.${prefix}-updated-tag`)].map((tag) => tag.textContent);

  it("tints the field and tags it after the anchor, with who changed it if known", () => {
    const { el, label } = field();
    markUpdated("admin", el, label, "bob");
    assert.equal(el.className, "field merge-updated admin-updated");
    assert.deepEqual(tags(el, "admin"), ["updated by bob"]);
    assert.equal(label.nextElementSibling.className, "merge-updated-tag admin-updated-tag");
    // Marked again: one tag, with the new name
    markUpdated("admin", el, label);
    assert.deepEqual(tags(el, "admin"), ["updated"]);
    // The anchor can be a text node, e.g. the text of a label
    const other = field();
    markUpdated("config", other.el, other.label.firstChild, "alice");
    assert.equal(other.label.lastElementChild.className, "merge-updated-tag config-updated-tag");
    assert.equal(other.label.textContent, "Nameupdated by alice");
    assert.ok(other.el.classList.contains("config-updated"));
  });

  it("goes with the next edit of the field", () => {
    const { el, label, input } = field();
    markUpdated("admin", el, label, "bob");
    markUpdated("admin", el, label, "bob");
    input.value = "mine";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    assert.equal(el.className, "field");
    assert.deepEqual(tags(el, "admin"), []);
    // Marked again, it is tagged again
    markUpdated("admin", el, label, "carol");
    assert.deepEqual(tags(el, "admin"), ["updated by carol"]);
  });

  it("is removed by clearUpdated()", () => {
    const { el, label } = field();
    clearUpdated("admin", el);
    markUpdated("admin", el, label);
    clearUpdated("admin", el);
    assert.equal(el.className, "field");
    assert.deepEqual(tags(el, "admin"), []);
  });
});

describe("mergeBanner", () => {
  it("is hidden until it is shown and offers the buttons that apply", () => {
    const clicked = [];
    const banner = mergeBanner("admin", {
      onReview: () => clicked.push("review"),
      onDiscard: () => clicked.push("discard"),
    });
    assert.equal(banner.el.className, "alert alert--warning merge-banner admin-banner");
    assert.equal(banner.el.getAttribute("role"), "alert");
    assert.equal(banner.el.hidden, true);
    assert.equal(banner.el.childElementCount, 0);

    banner.show("Alice changed the settings at 14:02:00 while you were editing.", "alice", { conflicts: 1, taken: 2 });
    banner.setConflicts(1);
    assert.equal(banner.el.hidden, false);
    assert.equal(
      banner.el.querySelector(".admin-banner__body").textContent,
      "Alice changed the settings at 14:02:00 while you were editing. 1 field you changed was also changed by alice. " +
        "Pick a value for each before saving. 2 fields you did not touch were updated to the new value.",
    );
    assert.equal(
      banner.el.querySelector(".admin-banner__body strong").textContent,
      "Alice changed the settings at 14:02:00 while you were editing.",
    );
    const [review, discard, dismiss] = banner.el.querySelectorAll(".admin-banner__actions button");
    assert.deepEqual(
      [review, discard, dismiss].map((button) => [button.className, button.textContent, button.hidden]),
      [
        ["button button--small admin-review", "Review conflicts", false],
        ["button button--small admin-discard", "Discard mine, load theirs", false],
        ["button button--small admin-dismiss", "Dismiss", true],
      ],
    );
    review.click();
    discard.click();
    assert.deepEqual(clicked, ["review", "discard"]);

    // Without conflicts the banner can be dismissed; shown again, it keeps its buttons
    banner.setConflicts(0);
    assert.deepEqual([review.hidden, dismiss.hidden], [true, false]);
    dismiss.click();
    assert.equal(banner.el.hidden, true);
    banner.show("Alice changed the settings at 14:03:00 while you were editing.", "alice", { taken: 1 });
    assert.equal(banner.el.hidden, false);
    assert.equal(banner.el.querySelector(".admin-dismiss"), dismiss);
    assert.equal(banner.el.querySelectorAll("button").length, 3);
  });
});

describe("status", () => {
  it("sets the text and the class next to the save button", () => {
    const status = document.createElement("span");
    const setStatus = statusSetter(status, "admin-status");
    setStatus(resolveText(2), "warning");
    assert.equal(status.textContent, "Resolve 2 conflicts to save");
    assert.equal(status.className, "admin-status admin-status--warning");
    setStatus("Saved");
    assert.deepEqual([status.textContent, status.className], ["Saved", "admin-status"]);
    assert.equal(resolveText(1), "Resolve 1 conflict to save");
  });

  it("fades a confirmation away, but keeps a warning", () => {
    const timers = new Map();
    let next = 0;
    const timerDeps = {
      setTimeoutFn: (run, ms) => {
        next += 1;
        timers.set(next, { run, ms });
        return next;
      },
      clearTimeoutFn: (id) => timers.delete(id),
    };
    /** Run the pending timer, which must wait `ms`. */
    const fire = (ms) => {
      const [[id, timer]] = [...timers];
      assert.equal(timer.ms, ms);
      timers.delete(id);
      timer.run();
    };
    const status = document.createElement("span");
    const setStatus = statusSetter(status, "config-status", timerDeps);
    setStatus("Saved");
    fire(STATUS_FADE_AFTER);
    assert.equal(status.className, "config-status status-fading");
    assert.equal(status.textContent, "Saved");
    fire(STATUS_FADE_DURATION);
    assert.deepEqual([status.textContent, status.className], ["", "config-status"]);
    // A note fades, too; setting the status again cancels the fade
    setStatus("Updated by bob at 15:00:01", "muted");
    assert.equal(timers.size, 1);
    setStatus(resolveText(1), "warning");
    assert.equal(timers.size, 0);
    assert.equal(status.textContent, "Resolve 1 conflict to save");
    // Clearing the status starts no fade
    setStatus("");
    assert.equal(timers.size, 0);
  });

  it("does without timers that can be unreferenced", () => {
    const status = document.createElement("span");
    const setStatus = statusSetter(status, "admin-status", {
      setTimeoutFn: () => 1,
      clearTimeoutFn: () => {},
    });
    setStatus("Saved");
    assert.equal(status.textContent, "Saved");
  });
});
