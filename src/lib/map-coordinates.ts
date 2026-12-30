type Coordinates = { lat: number; lng: number };
export type CoordinateSource = "stored" | "parsed" | "approximate" | "unknown";
type LocatedCoordinates = Coordinates & { source: Exclude<CoordinateSource, "unknown"> };

function validCoordinates(lat: number, lng: number): boolean {
  return (
    Number.isFinite(lat) &&
    Number.isFinite(lng) &&
    lat >= -90 &&
    lat <= 90 &&
    lng >= -180 &&
    lng <= 180
  );
}

export function resolveBillboardCoordinates(
  latitude: number | null,
  longitude: number | null,
  raw: string | null | undefined,
  fallback: () => Coordinates | null,
): LocatedCoordinates | null {
  if (
    typeof latitude === "number" &&
    typeof longitude === "number" &&
    validCoordinates(latitude, longitude)
  ) {
    return { lat: latitude, lng: longitude, source: "stored" };
  }

  const match = raw?.match(/^\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*$/);
  if (match) {
    const lat = Number(match[1]);
    const lng = Number(match[2]);
    if (validCoordinates(lat, lng)) return { lat, lng, source: "parsed" };
  }

  const approximate = fallback();
  return approximate && validCoordinates(approximate.lat, approximate.lng)
    ? { ...approximate, source: "approximate" }
    : null;
}

export function resolveMapCoordinates(
  latitude: number | null,
  longitude: number | null,
  raw: string | null | undefined,
  fallback: () => Coordinates | null,
): Coordinates | null {
  const coords = resolveBillboardCoordinates(latitude, longitude, raw, fallback);
  return coords ? { lat: coords.lat, lng: coords.lng } : null;
}
