import { strict as assert } from "node:assert";
import { test } from "node:test";
import { streetViewUrl } from "./street-view.ts";
import { resolveBillboardCoordinates } from "./map-coordinates.ts";

test("links use only stored or parsed coordinates and the documented panorama action", () => {
  for (const source of ["stored", "parsed"] as const) {
    const url = new URL(streetViewUrl(53.2, 23.1, source)!);
    assert.equal(url.origin, "https://www.google.com");
    assert.equal(url.searchParams.get("api"), "1");
    assert.equal(url.searchParams.get("map_action"), "pano");
    assert.equal(url.searchParams.get("viewpoint"), "53.2,23.1");
  }
});

test("approximate, absent, and invalid coordinates never produce panorama links", () => {
  assert.equal(streetViewUrl(53, 23, "approximate"), null);
  assert.equal(streetViewUrl(0, 0, "unknown"), null);
  assert.equal(streetViewUrl(53, 23, undefined), null);
  assert.equal(streetViewUrl(NaN, 23, "stored"), null);
  assert.equal(streetViewUrl(91, 23, "stored"), null);
  assert.equal(streetViewUrl(53, 181, "parsed"), null);
  assert.ok(streetViewUrl(0, 0, "stored"));
});

test("coordinate resolution retains provenance and never promotes city fallback to exact", () => {
  assert.deepEqual(
    resolveBillboardCoordinates(0, 0, null, () => null),
    {
      lat: 0,
      lng: 0,
      source: "stored",
    },
  );
  assert.deepEqual(
    resolveBillboardCoordinates(null, null, "53.2, 23.1", () => null),
    {
      lat: 53.2,
      lng: 23.1,
      source: "parsed",
    },
  );
  assert.deepEqual(
    resolveBillboardCoordinates(null, null, null, () => ({ lat: 53, lng: 23 })),
    {
      lat: 53,
      lng: 23,
      source: "approximate",
    },
  );
  assert.equal(
    resolveBillboardCoordinates(null, null, null, () => ({ lat: 91, lng: 23 })),
    null,
  );
});

test("explicit plus signs in raw GPS remain exact and usable for Street View", () => {
  const coordinates = resolveBillboardCoordinates(null, null, "+52.1, +21.0", () => null);
  assert.deepEqual(coordinates, { lat: 52.1, lng: 21, source: "parsed" });
  assert.ok(coordinates && streetViewUrl(coordinates.lat, coordinates.lng, coordinates.source));
});
