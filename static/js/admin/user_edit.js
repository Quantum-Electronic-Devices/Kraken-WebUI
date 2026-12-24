/**
 * The open form for the username, name and email of a user on the users page (pages/admin_users.js), with its conflicts.
 *
 * If the user changes while the form is open, the new version is merged three-way like on the settings page
 * (pages/admin_settings.js): fields the admin did not touch take the new value, fields only the admin changed are kept,
 * and fields both changed are conflicts that block saving until the admin picks "Use theirs" or "Keep mine".
 */

import { clockTime, fieldConflicts, markUpdated } from "../lib/conflicts.js";
import { h } from "../lib/dom.js";
import { capitalize } from "../lib/format.js";
import { sameValue, threeWay } from "../lib/merge.js";
import { editForm, editValues, SOMEONE_ELSE } from "./users.js";

/** The labels of the fields of the form. */
const LABELS = { username: "the username", name: "the full name", email: "the email" };

export class UserEdit {
  /** `page` is the UsersPage, `user` the user as it is now: the edits start from it. */
  constructor(page, user) {
    this.page = page;
    this.id = user.id;
    this.form = editForm(user, {
      onSubmit: (data) => page.requests.saveDetails(user, data),
      onCancel: () => page.openEdit(null),
    });
    /** The boxes of the conflicts, below the form. */
    this.box = h("div", { class: "admin-edit__theirs" });
    /** The values and the revision of the user the edits are based on. */
    this.base = editValues(user);
    this.revision = user.revision;
    /** The open conflicts: field name -> {title, value, box}. */
    this.conflicts = new Map();
    this.fields = fieldConflicts("admin", this.conflicts, {
      banner: page.banner,
      fieldOf: (name) => this.form.fields[name].el,
      onChange: () => page.refreshConflicts(),
    });
    this.form.el.addEventListener("input", () => page.refreshConflicts());
  }

  /** Show the new value of a field both changed, below the form. */
  showConflict(name, value) {
    this.fields.show(name, {
      title: `${capitalize(SOMEONE_ELSE)} set ${LABELS[name]}`,
      value,
      empty: "empty",
      useTheirs: () => (this.form.fields[name].control.value = value),
      // A conflict that changed again keeps its place
      place: (box, previous) => (previous ? previous.replaceWith(box) : this.box.append(box)),
    });
  }

  /** Merge the new version of the user into the form, see the module docstring. */
  merge(user) {
    const { page } = this;
    const theirs = editValues(user);
    // The edits are based on this version now, also if only other fields (e.g. the role) were changed
    this.revision = user.revision;
    if (sameValue(this.base, theirs)) {
      return;
    }
    const { inputs, fields } = this.form;
    const mine = Object.fromEntries(Object.entries(inputs).map(([name, input]) => [name, input.value]));
    const result = threeWay(this.base, theirs, mine);
    this.base = theirs;
    for (const name of result.take) {
      inputs[name].value = theirs[name];
      // The tag goes after the text of the label; who changed it is not known
      markUpdated("admin", fields[name].el, fields[name].el.firstChild);
    }
    // Also the taken fields: the admin may have typed in the other version of a conflict that changed again
    for (const name of [...result.take, ...result.same]) {
      this.fields.resolve(name);
    }
    for (const name of result.conflicts) {
      this.showConflict(name, theirs[name]);
    }
    if (result.dirty) {
      page.mergeNote.show(
        `${user.username} was changed at ${clockTime(page.deps.now().toISOString())} while you were editing.`,
        SOMEONE_ELSE,
        { conflicts: this.conflicts.size, taken: result.take.length },
      );
    }
    page.refreshConflicts();
  }

  /** Show the values of the newest version instead of the edits. */
  discard() {
    for (const name of [...this.conflicts.keys()]) {
      this.fields.resolve(name);
    }
    for (const [name, input] of Object.entries(this.form.inputs)) {
      input.value = this.base[name];
    }
  }
}
