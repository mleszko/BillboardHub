import type { CoordinateSource } from "./map-coordinates";

export function streetViewUrl(
  lat: number,
  lng: number,
  source: CoordinateSource | undefined,
): string | null {
  if (
    (source !== "stored" && source !== "parsed") ||
    !Number.isFinite(lat) ||
    !Number.isFinite(lng) ||
    Math.abs(lat) > 90 ||
    Math.abs(lng) > 180
  ) {
    return null;
  }
  const url = new URL("https://www.google.com/maps/@");
  url.searchParams.set("api", "1");
  url.searchParams.set("map_action", "pano");
  url.searchParams.set("viewpoint", `${lat},${lng}`);
  return url.toString();
}
