import { useEffect, useRef, useState } from "react";
import "leaflet/dist/leaflet.css";
import { Billboard } from "@/lib/mock-data";
import type { LatLngTuple, Map as LeafletMap, Marker } from "leaflet";

interface BillboardMapProps {
  billboards: Billboard[];
  selectedId?: string;
  onSelect: (b: Billboard) => void;
}

const colorClass: Record<Billboard["status"], string> = {
  active: "bb-marker-active",
  expiring_soon: "bb-marker-soon",
  critical: "bb-marker-critical bb-marker-pulse",
  vacant: "bb-marker-vacant",
};

export function BillboardMap({ billboards, selectedId, onSelect }: BillboardMapProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [mapInstance, setMapInstance] = useState<{
    map: LeafletMap;
    L: typeof import("leaflet");
  } | null>(null);
  const markersRef = useRef<Map<string, Marker>>(new Map());

  useEffect(() => {
    if (!containerRef.current || typeof window === "undefined") return;
    let cancelled = false;
    let map: LeafletMap | null = null;
    const markers = markersRef.current;

    const init = async () => {
      const L = await import("leaflet");
      if (cancelled || !containerRef.current) return;
      map = L.map(containerRef.current, {
        zoomControl: true,
        attributionControl: false,
      }).setView([53.4, 23.0], 8);

      L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        subdomains: "abc",
      }).addTo(map);

      L.control
        .attribution({ prefix: false })
        .addAttribution("© OpenStreetMap contributors")
        .addTo(map);
      setMapInstance({ map, L });
    };

    void init();

    return () => {
      cancelled = true;
      map?.remove();
      markers.clear();
    };
  }, []);

  useEffect(() => {
    if (!mapInstance) return;
    const { map, L } = mapInstance;

    // Clear existing
    markersRef.current.forEach((m) => m.remove());
    markersRef.current.clear();

    const bounds: LatLngTuple[] = [];

    billboards.forEach((b) => {
      const lat = Number(b.lat);
      const lng = Number(b.lng);
      if (!Number.isFinite(lat) || !Number.isFinite(lng)) {
        return;
      }

      const icon = L.divIcon({
        className: "",
        html: `<div class="bb-marker ${colorClass[b.status]}"></div>`,
        iconSize: [28, 28],
        iconAnchor: [14, 28],
      });

      const marker = L.marker([lat, lng], { icon })
        .addTo(map)
        .on("click", () => onSelect(b));

      marker.bindTooltip(
        `<div style="font-family:Inter;font-size:12px"><b>${b.code}</b> · ${b.address}</div>`,
        { direction: "top", offset: [0, -22] },
      );

      markersRef.current.set(b.id, marker);
      bounds.push([lat, lng]);
    });

    if (bounds.length > 0 && !selectedId) {
      map.fitBounds(bounds, { padding: [40, 40] });
    }
  }, [billboards, onSelect, selectedId, mapInstance]);

  // Pan to selected
  useEffect(() => {
    const map = mapInstance?.map;
    if (!map || !selectedId) return;
    const b = billboards.find((x) => x.id === selectedId);
    if (!b) return;
    const lat = Number(b.lat);
    const lng = Number(b.lng);
    if (Number.isFinite(lat) && Number.isFinite(lng)) {
      map.flyTo([lat, lng], 14, { duration: 0.8 });
    }
  }, [selectedId, billboards, mapInstance]);

  return <div ref={containerRef} className="absolute inset-0" />;
}
