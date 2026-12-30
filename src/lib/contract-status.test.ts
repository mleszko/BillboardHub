import { strict as assert } from "node:assert";
import { test } from "node:test";
import { contractStatusFromBackend } from "./contract-utils.ts";

function daysFromNow(days: number): string {
  const date = new Date();
  date.setDate(date.getDate() + days);
  return date.toISOString();
}

test("terminated contracts are vacant", () => {
  assert.equal(contractStatusFromBackend("terminated", daysFromNow(365)), "vacant");
});

test("expired and unknown expiry contracts use explicit status", () => {
  assert.equal(contractStatusFromBackend("expired", daysFromNow(-1)), "critical");
  assert.equal(contractStatusFromBackend("active", daysFromNow(365), true), "active");
  assert.equal(contractStatusFromBackend("active", null, false), "active");
});

test("expiry thresholds map to critical and expiring soon", () => {
  assert.equal(contractStatusFromBackend("active", daysFromNow(15)), "critical");
  assert.equal(contractStatusFromBackend("active", daysFromNow(45)), "expiring_soon");
  assert.equal(contractStatusFromBackend("active", daysFromNow(90)), "active");
});
