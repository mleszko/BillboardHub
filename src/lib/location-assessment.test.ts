import { strict as assert } from "node:assert";
import { test } from "node:test";
import {
  formatRent,
  formatRentRange,
  impressionScenarioPoint,
  locationAssessmentSchema,
} from "./location-assessment.ts";

const assessment = {
  status: "ready",
  stale: false,
  generated_at: "2026-12-30T12:00:00Z",
  model: "test-model",
  method_version: "llm-location-hypothesis-v1",
  daily_impressions_low: 1000,
  daily_impressions_high: 2000,
  location_score: null,
  reasoning: "Scenariusz, nie pomiar.",
  assumptions: ["Brak pomiaru ruchu."],
  missing_data: ["Kierunek ekspozycji."],
  error_message: null,
  currency: "PLN",
  monthly_rent_net: 1200,
  rent_per_thousand_low: 20,
  rent_per_thousand_high: 40,
};

test("missing and zero observations remain distinct and do not manufacture a score", () => {
  assert.equal(locationAssessmentSchema.parse(assessment).location_score, null);
  const missing = locationAssessmentSchema.parse({
    ...assessment,
    daily_impressions_low: null,
    daily_impressions_high: null,
    rent_per_thousand_low: null,
    rent_per_thousand_high: null,
  });
  assert.equal(missing.daily_impressions_low, null);
  const zero = locationAssessmentSchema.parse({
    ...assessment,
    daily_impressions_low: 0,
    daily_impressions_high: 0,
    rent_per_thousand_low: null,
    rent_per_thousand_high: null,
  });
  assert.equal(zero.daily_impressions_low, 0);
});

test("invalid ranges, nonfinite values and out-of-range scores are rejected", () => {
  for (const changes of [
    { daily_impressions_low: 3000 },
    { daily_impressions_high: null },
    { daily_impressions_low: -1 },
    { daily_impressions_high: Infinity },
    { location_score: 101 },
    { rent_per_thousand_low: 50 },
  ]) {
    assert.equal(locationAssessmentSchema.safeParse({ ...assessment, ...changes }).success, false);
  }
});

test("missing currency defaults to PLN while explicit currencies are preserved", () => {
  assert.match(formatRent(1200, undefined), /zł/);
  assert.match(formatRent(1200, ""), /zł/);
  assert.match(formatRent(1200, "invalid"), /waluta nieznana/);
  assert.match(formatRent(1200, "EUR"), /€/);
  assert.doesNotMatch(formatRent(1200, "EUR"), /zł/);
  assert.match(formatRent(0, "PLN"), /0/);
});

test("a zero lower impression bound preserves an unbounded rent scenario", () => {
  const partial = locationAssessmentSchema.parse({
    ...assessment,
    daily_impressions_low: 0,
    daily_impressions_high: 2000,
    monthly_rent_net: 3000,
    rent_per_thousand_low: 50,
    rent_per_thousand_high: null,
  });

  assert.equal(partial.rent_per_thousand_high, null);
  assert.match(formatRentRange(50, null, "PLN"), /^Co najmniej .*50/);
  assert.match(formatRentRange(null, 50, "PLN"), /^Co najwyżej .*50/);
  assert.equal(formatRentRange(null, null, "PLN"), "Za mało danych");
});

test("the displayed scenario is the rounded midpoint, not a fabricated missing value", () => {
  assert.equal(impressionScenarioPoint(1000, 2001), 1501);
  assert.equal(impressionScenarioPoint(0, 0), 0);
  assert.equal(impressionScenarioPoint(null, null), null);
});
