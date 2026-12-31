import test from "node:test";
import assert from "node:assert/strict";
import { add } from "./math.js";

test("adds positive and negative integers", () => {
  assert.equal(add(7, -2), 5);
});

test("adds decimal values", () => {
  assert.equal(add(0.25, 0.5), 0.75);
});
