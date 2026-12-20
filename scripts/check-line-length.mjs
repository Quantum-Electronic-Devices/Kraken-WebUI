#!/usr/bin/env node
/**
 * Fail if a line of the JavaScript or CSS files is longer than the print width of Prettier (.prettierrc.json).
 * Prettier wraps the code, but neither comments nor strings, so those are checked here.
 *
 * Usage: check-line-length.mjs [file ...]. Without files, all tracked files below static/js/ and static/css/ are
 * checked. Generated files (the test fixtures) are skipped, like in .prettierignore.
 */
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";

const { printWidth } = JSON.parse(readFileSync(new URL("../.prettierrc.json", import.meta.url), "utf8"));
const CHECKED = /^static\/(js|css)\/.*\.(js|css)$/;
const SKIPPED = /^static\/js\/tests\/fixtures\//;

const tracked = () => execFileSync("git", ["ls-files", "-z", "static/js", "static/css"], { encoding: "utf8" });
const args = process.argv.slice(2);
const files = (args.length ? args : tracked().split("\0")).filter((file) => CHECKED.test(file) && !SKIPPED.test(file));

let failed = false;
for (const file of files) {
  readFileSync(file, "utf8")
    .split("\n")
    .forEach((line, index) => {
      // Counted in characters, not in UTF-16 code units or bytes
      const length = [...line.replace(/\r$/, "")].length;
      if (length > printWidth) {
        failed = true;
        console.error(`${file}:${index + 1}: ${length} characters, at most ${printWidth} are allowed`);
      }
    });
}
process.exitCode = failed ? 1 : 0;
