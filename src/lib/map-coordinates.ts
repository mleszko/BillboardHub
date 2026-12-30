type Coordinates = { lat: number; lng: number };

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

export function resolveMapCoordinates(
  latitude: number | null,
  longitude: number | null,
  raw: string | null | undefined,
  fallback: () => Coordinates | null,
): Coordinates | null {
  if (
    typeof latitude === "number" &&
    typeof longitude === "number" &&
    validCoordinates(latitude, longitude)
  ) {
    return { lat: latitude, lng: longitude };
  }

  const match = raw?.match(/^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$/);
  if (match) {
    const lat = Number(match[1]);
    const lng = Number(match[2]);
    if (validCoordinates(lat, lng)) return { lat, lng };
  }

  return fallback();
}
