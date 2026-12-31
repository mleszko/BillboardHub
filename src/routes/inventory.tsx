import { createFileRoute } from "@tanstack/react-router";
import { AppShell } from "@/components/AppShell";
import { Card, CardContent } from "@/components/ui/card";
import { billboards } from "@/lib/mock-data";
import { StatusBadge } from "@/components/StatusBadge";
import { Input } from "@/components/ui/input";
import { Search, MapPin, LoaderCircle, TriangleAlert, ImageOff } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { BillboardDetailPanel } from "@/components/BillboardDetailPanel";
import { requireSessionForAppRoute } from "@/lib/require-session";
import { isDemoMode } from "@/lib/demo";
import { useProtectedApiReady } from "@/hooks/use-protected-api-ready";
import { getBackendAuthHeaders } from "@/lib/backend-auth";
import { billboardTypeFromBackend, contractStatusFromBackend } from "@/lib/contract-utils";
import { resolveBillboardCoordinates } from "@/lib/map-coordinates";
import type { Billboard } from "@/lib/mock-data";
import {
  formatRent,
  impressionScenarioPoint,
  type LocationAssessmentSummary,
} from "@/lib/location-assessment";

type BackendContract = {
  id: string;
  contract_number?: string | null;
  billboard_code?: string | null;
  asset_name?: string | null;
  billboard_type?: string | null;
  advertiser_name?: string | null;
  city?: string | null;
  location_address?: string | null;
  surface_size?: string | null;
  start_date?: string | null;
  expiry_date?: string | null;
  expiry_unknown?: boolean;
  contract_status?: string | null;
  monthly_rent_net?: number | null;
  photo_url?: string | null;
  latitude?: number | null;
  longitude?: number | null;
  gps_coordinates_raw?: string | null;
  currency?: string;
  location_assessment?: LocationAssessmentSummary;
};

type ContractsResponse = {
  items?: BackendContract[];
};

const API_BASE_URL =
  (import.meta.env.VITE_BACKEND_URL as string | undefined)?.replace(/\/$/, "") ||
  "http://localhost:8000";

export const Route = createFileRoute("/inventory")({
  beforeLoad: () => requireSessionForAppRoute(),
  head: () => ({
    meta: [
      { title: "Inventory — BillboardHub" },
      {
        name: "description",
        content: "Complete billboard inventory with status, format, and pricing.",
      },
    ],
  }),
  component: InventoryPage,
});

function InventoryImage({ billboard }: { billboard: Billboard }) {
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
  }, [billboard.creativePhoto]);

  if (!billboard.creativePhoto || failed) {
    return (
      <div className="flex h-full items-center justify-center gap-2 bg-muted text-xs text-muted-foreground">
        <ImageOff className="h-4 w-4" />
        Brak zdjęcia
      </div>
    );
  }

  return (
    <img
      src={billboard.creativePhoto}
      alt={billboard.client ?? "Nośnik bez umowy"}
      loading="lazy"
      className="h-full w-full object-cover transition-transform duration-500 group-hover:scale-105"
      onError={() => setFailed(true)}
    />
  );
}

function InventoryAssessmentMetrics({ assessment }: { assessment?: LocationAssessmentSummary }) {
  const impressionPoint =
    assessment?.status === "ready" && !assessment.stale
      ? impressionScenarioPoint(assessment.daily_impressions_low, assessment.daily_impressions_high)
      : null;
  const unavailable = assessment?.stale ? "Nieaktualne" : "Brak oszacowania";
  const score =
    assessment?.status === "ready" && !assessment.stale && assessment.location_score !== null
      ? `${assessment.location_score} / 100`
      : assessment?.stale
        ? "Nieaktualne"
        : "Brak oceny";

  return (
    <dl className="space-y-1 border-t pt-2 text-[11px]">
      <div className="flex items-center justify-between gap-2">
        <dt className="min-w-0 text-muted-foreground">Hipotetyczne odsłony / dzień (AI)</dt>
        <dd className="shrink-0 font-semibold tabular-nums">
          {impressionPoint !== null ? `≈ ${impressionPoint.toLocaleString("pl-PL")}` : unavailable}
        </dd>
      </div>
      <div className="flex items-center justify-between gap-2">
        <dt className="min-w-0 text-muted-foreground">Potencjał lokalizacji (AI)</dt>
        <dd className="shrink-0 font-semibold tabular-nums">{score}</dd>
      </div>
    </dl>
  );
}

function InventoryPage() {
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<"all" | "active" | "vacant" | "critical">("all");
  const [demo, setDemo] = useState(false);
  const [backendRows, setBackendRows] = useState<Billboard[]>([]);
  const [ready, setReady] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Billboard | null>(null);
  const [open, setOpen] = useState(false);
  const apiReady = useProtectedApiReady();

  useEffect(() => {
    setDemo(isDemoMode());
  }, []);

  useEffect(() => {
    if (demo) {
      setReady(true);
      setLoadError(null);
      return;
    }
    if (!apiReady) {
      setReady(false);
      return;
    }

    let alive = true;
    const load = async () => {
      try {
        setLoadError(null);
        const response = await fetch(`${API_BASE_URL}/contracts`, {
          headers: await getBackendAuthHeaders(),
        });
        if (!response.ok) {
          throw new Error(`Nie udało się pobrać umów (${response.status}).`);
        }
        const payload = (await response.json()) as ContractsResponse;
        if (!alive) return;

        const rows = (payload.items ?? []).map<Billboard>((item) => {
          const coords = resolveBillboardCoordinates(
            item.latitude ?? null,
            item.longitude ?? null,
            item.gps_coordinates_raw,
            () => null,
          );

          return {
            id: item.id,
            code:
              item.asset_name?.trim() ||
              item.billboard_code?.trim() ||
              item.contract_number?.trim() ||
              `CTR-${item.id.slice(0, 8).toUpperCase()}`,
            city: item.city?.trim() || "—",
            address: item.location_address?.trim() || "—",
            lat: coords?.lat ?? 0,
            lng: coords?.lng ?? 0,
            coordinateSource: coords?.source ?? "unknown",
            type: billboardTypeFromBackend(item.billboard_type),
            size: item.surface_size?.trim() || "—",
            monthlyPrice: typeof item.monthly_rent_net === "number" ? item.monthly_rent_net : 0,
            monthlyPriceKnown: typeof item.monthly_rent_net === "number",
            currency: item.currency,
            locationAssessment: item.location_assessment,
            status: contractStatusFromBackend(
              item.contract_status || "",
              item.expiry_date,
              item.expiry_unknown,
            ),
            client: item.advertiser_name?.trim() || undefined,
            contractStart: item.start_date || undefined,
            contractEnd: item.expiry_unknown ? undefined : item.expiry_date || undefined,
            expiryUnknown: Boolean(item.expiry_unknown),
            creativePhoto: item.photo_url?.trim() || "",
          };
        });
        setBackendRows(rows);
      } catch (err) {
        if (!alive) return;
        setBackendRows([]);
        setLoadError(err instanceof Error ? err.message : "Nie udało się pobrać umów.");
      } finally {
        if (alive) setReady(true);
      }
    };
    void load();
    return () => {
      alive = false;
    };
  }, [apiReady, demo]);

  const sourceRows = demo ? billboards : backendRows;

  const items = useMemo(() => {
    return sourceRows.filter((b) => {
      if (filter === "active" && b.status !== "active" && b.status !== "expiring_soon")
        return false;
      if (filter === "vacant" && b.status !== "vacant") return false;
      if (filter === "critical" && b.status !== "critical") return false;
      const ql = q.toLowerCase().trim();
      return (
        !ql ||
        b.code.toLowerCase().includes(ql) ||
        b.city.toLowerCase().includes(ql) ||
        b.address.toLowerCase().includes(ql) ||
        b.client?.toLowerCase().includes(ql)
      );
    });
  }, [sourceRows, q, filter]);

  return (
    <AppShell
      title="Inventory"
      subtitle={`${items.length} w widoku · ${sourceRows.length} łącznie w portfelu`}
    >
      <div className="space-y-4 p-3 md:space-y-5 md:p-6">
        {demo && (
          <div className="rounded-lg border border-dashed bg-muted/30 px-4 py-3 text-sm text-muted-foreground">
            Tryb demonstracyjny — dane są przykładowe.
          </div>
        )}
        {loadError && (
          <div className="flex items-center gap-2 rounded-lg border border-destructive/30 bg-destructive/5 px-4 py-3 text-sm text-destructive">
            <TriangleAlert className="h-4 w-4" />
            {loadError}
          </div>
        )}
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="relative max-w-md flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              placeholder="Szukaj po kodzie, mieście, kliencie…"
              className="pl-9"
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          </div>
          <Tabs value={filter} onValueChange={(v) => setFilter(v as typeof filter)}>
            <TabsList>
              <TabsTrigger value="all">Wszystkie</TabsTrigger>
              <TabsTrigger value="active">Aktywne</TabsTrigger>
              <TabsTrigger value="vacant">Wolne</TabsTrigger>
              <TabsTrigger value="critical">Krytyczne</TabsTrigger>
            </TabsList>
          </Tabs>
        </div>

        {!ready && !demo ? (
          <div className="flex min-h-48 items-center justify-center gap-2 text-sm text-muted-foreground">
            <LoaderCircle className="h-4 w-4 animate-spin" />
            Ładowanie portfela…
          </div>
        ) : items.length === 0 ? (
          <div className="flex min-h-48 flex-col items-center justify-center rounded-lg border border-dashed text-sm text-muted-foreground">
            <span>Brak nośników dla wybranych filtrów.</span>
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
            {items.map((b) => (
              <Card
                key={b.id}
                role="button"
                tabIndex={0}
                aria-label={`Pokaż szczegóły: ${b.code}`}
                className="group cursor-pointer overflow-hidden p-0 transition-all hover:-translate-y-0.5 hover:shadow-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                onClick={() => {
                  setSelected(b);
                  setOpen(true);
                }}
                onKeyDown={(event) => {
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    setSelected(b);
                    setOpen(true);
                  }
                }}
              >
                <div className="relative h-32 overflow-hidden bg-muted">
                  <InventoryImage billboard={b} />
                  <div className="absolute left-2 top-2">
                    <StatusBadge status={b.status} className="bg-white/90 backdrop-blur" />
                  </div>
                  <div className="absolute right-2 top-2 rounded-md bg-black/60 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-white">
                    {b.code}
                  </div>
                </div>
                <CardContent className="space-y-2 p-3">
                  <div>
                    <div className="truncate text-sm font-semibold">
                      {b.client ?? "Wolny nośnik"}
                    </div>
                    <div className="flex items-center gap-1 truncate text-xs text-muted-foreground">
                      <MapPin className="h-3 w-3 shrink-0" /> {b.city} · {b.address}
                    </div>
                  </div>
                  <div className="flex items-center justify-between text-xs">
                    <span className="rounded-md bg-muted px-1.5 py-0.5 font-medium">{b.type}</span>
                    <span className="text-muted-foreground">{b.size}</span>
                  </div>
                  <div className="flex items-center justify-between border-t pt-2">
                    <div className="text-sm font-semibold tabular-nums">
                      {b.monthlyPriceKnown === false
                        ? "Cena niedostępna"
                        : formatRent(b.monthlyPrice, b.currency)}
                    </div>
                  </div>
                  <InventoryAssessmentMetrics assessment={b.locationAssessment} />
                  <p className="text-xs text-muted-foreground">
                    Ocena lokalizacji i odsłony (AI) — otwórz szczegóły
                  </p>
                </CardContent>
              </Card>
            ))}
          </div>
        )}
      </div>

      <BillboardDetailPanel
        billboard={selected}
        open={open}
        onOpenChange={setOpen}
        onCoordinatesSaved={(id, coordinates) => {
          setBackendRows((rows) =>
            rows.map((row) =>
              row.id === id ? { ...row, ...coordinates, coordinateSource: "stored" } : row,
            ),
          );
          setSelected((row) =>
            row?.id === id ? { ...row, ...coordinates, coordinateSource: "stored" } : row,
          );
        }}
      />
    </AppShell>
  );
}
