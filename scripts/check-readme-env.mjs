#!/usr/bin/env node
// Checks that the copy of .env.example in README.md, the code block between the markers
// "<!-- BEGIN .env.example" and "<!-- END .env.example", is the same as the file.
//
//   node scripts/check-readme-env.mjs            exit code 1 if they differ
//   node scripts/check-readme-env.mjs --write    copy .env.example into README.md

import { readFileSync, writeFileSync } from "node:fs";

const root = new URL("../", import.meta.url);
const readmeUrl = new URL("README.md", root);
const readme = readFileSync(readmeUrl, "utf8");
const example = readFileSync(new URL(".env.example", root), "utf8").trimEnd().split("\n");

// The markers, the opening fence with its indentation (the block is part of a list item) and the closing fence
const block = new RegExp(
  String.raw`(<!-- BEGIN \.env\.example[^\n]*-->\n\s*\n([ \t]*)\`\`\`[a-z]*\n)(.*?\n)` +
    String.raw`([ \t]*\`\`\`\n\s*\n[ \t]*<!-- END \.env\.example -->)`,
  "s",
);
const match = block.exec(readme);
if (match === null) {
  console.error("README.md: no code block between the markers BEGIN .env.example and END .env.example.");
  process.exit(1);
}
const [, head, indent, body, tail] = match;
const expected = example.map((line) => (line === "" ? "\n" : `${indent}${line}\n`)).join("");

if (body === expected) {
  process.exit(0);
}
if (process.argv.includes("--write")) {
  writeFileSync(
    readmeUrl,
    readme.replace(block, () => `${head}${expected}${tail}`),
  );
  console.log("README.md: updated the copy of .env.example.");
  process.exit(0);
}

const copy = body.split("\n").map((line) => line.slice(line.startsWith(indent) ? indent.length : 0));
const first = example.findIndex((line, index) => line !== copy[index]);
const line = first === -1 ? example.length + 1 : first + 1;
console.error(`README.md: the copy of .env.example differs from the file, first at line ${line} of .env.example.`);
console.error("Run: node scripts/check-readme-env.mjs --write");
process.exit(1);
