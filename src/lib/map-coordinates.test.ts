import { strict as assert } from "node:assert";
import { test } from "node:test";
import { resolveMapCoordinates } from "./map-coordinates.ts";

test("uses valid stored coordinates, including zero", () => {
  assert.deepEqual(
    resolveMapCoordinates(0, 0, "53, 23", () => null),
    { lat: 0, lng: 0 },
  );
});

test("uses raw GPS when either stored coordinate is missing or invalid", () => {
  for (const [lat, lng] of [
    [null, null],
    [53, null],
    [91, 23],
    [53, 181],
  ] as const) {
    assert.deepEqual(
      resolveMapCoordinates(lat, lng, "53.2, 23.1", () => null),
      {
        lat: 53.2,
        lng: 23.1,
      },
    );
  }
});

test("uses fallback or omits locations when coordinates are unavailable", () => {
  const fallback = { lat: 53.1, lng: 23.2 };
  assert.deepEqual(
    resolveMapCoordinates(null, null, null, () => fallback),
    fallback,
  );
  assert.deepEqual(
    resolveMapCoordinates(null, null, "91, 23", () => fallback),
    fallback,
  );
  assert.equal(
    resolveMapCoordinates(null, null, "", () => null),
    null,
  );
});
