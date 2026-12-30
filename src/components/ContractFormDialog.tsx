/* eslint-disable react-refresh/only-export-components */
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { getBackendAuthHeaders } from "@/lib/backend-auth";
import { appendImported, updateImported } from "@/lib/data-store";
import type { Billboard, ContractStatus } from "@/lib/mock-data";

const DEFAULT_PHOTO =
  "https://images.unsplash.com/photo-1551024506-0bccd828d307?auto=format&fit=crop&w=800&q=70";
const MAX_PHOTO_BYTES = 700_000;
const MAX_PHOTO_DIMENSION_PX = 1280;
const PHOTO_SOURCE_SOFT_LIMIT_BYTES = 12_000_000;

export type ContractFormValues = {
  id?: string;
  advertiser_name: string;
  billboard_code: string;
  asset_name: string;
  investment_name: string;
  city: string;
  location_address: string;
  gps_coordinates_raw: string;
  latitude: string;
  longitude: string;
  surface_size: string;
  billboard_type: string;
  start_date: string;
  expiry_date: string;
  monthly_rent_net: string;
  notes: string;
  service_provider: string | null;
  service_date_text: string | null;
  expiry_unknown: boolean;
  photo_url?: string | null;
};

export function emptyContractForm(): ContractFormValues {
  return {
    advertiser_name: "",
    billboard_code: "",
    asset_name: "",
    investment_name: "",
    city: "",
    location_address: "",
    gps_coordinates_raw: "",
    latitude: "",
    longitude: "",
    surface_size: "",
    billboard_type: "led",
    start_date: "",
    expiry_date: "",
    monthly_rent_net: "",
    notes: "",
    service_provider: null,
    service_date_text: null,
    expiry_unknown: false,
    photo_url: null,
  };
}

type ApiContract = {
  id: string;
  contract_number: string | null;
  billboard_code: string | null;
  asset_name?: string | null;
  billboard_type: string | null;
  advertiser_name: string;
  investment_name?: string | null;
  city: string | null;
  location_address: string | null;
  latitude?: number | null;
  longitude?: number | null;
  gps_coordinates_raw?: string | null;
  surface_size?: string | null;
  start_date: string | null;
  expiry_date: string;
  expiry_unknown?: boolean;
  monthly_rent_net: number | null;
  notes?: string | null;
  service_provider?: string | null;
  service_date_text?: string | null;
  photo_url?: string | null;
};

export function apiContractToFormValues(c: ApiContract): ContractFormValues {
  return {
    id: c.id,
    advertiser_name: c.advertiser_name,
    billboard_code: c.billboard_code ?? "",
    asset_name: c.asset_name ?? "",
    investment_name: c.investment_name ?? "",
    city: c.city ?? "",
    location_address: c.location_address ?? "",
    gps_coordinates_raw: c.gps_coordinates_raw ?? "",
    latitude: c.latitude != null ? String(c.latitude) : "",
    longitude: c.longitude != null ? String(c.longitude) : "",
    surface_size: c.surface_size ?? "",
    billboard_type: (c.billboard_type ?? "other").toLowerCase(),
    start_date: c.start_date ? c.start_date.slice(0, 10) : "",
    expiry_date: c.expiry_unknown ? "" : c.expiry_date.slice(0, 10),
    monthly_rent_net: c.monthly_rent_net != null ? String(c.monthly_rent_net) : "",
    notes: c.notes ?? "",
    service_provider: c.service_provider ?? null,
    service_date_text: c.service_date_text ?? null,
    expiry_unknown: Boolean(c.expiry_unknown),
    photo_url: c.photo_url ?? null,
  };
}

export function billboardToFormValues(b: Billboard): ContractFormValues {
  return {
    id: b.id,
    advertiser_name: b.client ?? "",
    billboard_code: b.code,
    asset_name: "",
    investment_name: "",
    city: b.city,
    location_address: b.address,
    gps_coordinates_raw: "",
    latitude: Number.isFinite(Number(b.lat)) ? String(b.lat) : "",
    longitude: Number.isFinite(Number(b.lng)) ? String(b.lng) : "",
    surface_size: b.size,
    billboard_type: b.type.toLowerCase().replace(/\s+/g, ""),
    start_date: b.contractStart ? b.contractStart.slice(0, 10) : "",
    expiry_date: b.expiryUnknown ? "" : b.contractEnd ? b.contractEnd.slice(0, 10) : "",
    monthly_rent_net: String(b.monthlyPrice ?? ""),
    notes: "",
    service_provider: null,
    service_date_text: null,
    expiry_unknown: Boolean(b.expiryUnknown),
    photo_url: b.creativePhoto ?? null,
  };
}

function mapFormToBillboardType(raw: string): Billboard["type"] {
  const u = raw.toLowerCase();
  if (u.includes("led")) return "LED";
  if (u.includes("city")) return "Citylight";
  if (u.includes("front")) return "Frontlight";
  return "Backlight";
}

function statusFromForm(expiryUnknown: boolean, contractEndIso: string): ContractStatus {
  if (expiryUnknown) return "active";
  const days = Math.ceil((new Date(contractEndIso).getTime() - Date.now()) / (1000 * 60 * 60 * 24));
  if (days < 0) return "critical";
  if (days <= 30) return "critical";
  if (days <= 60) return "expiring_soon";
  return "active";
}

function formToBillboard(form: ContractFormValues): Billboard {
  const id = form.id ?? `local-${crypto.randomUUID()}`;
  const expiryUnknown = form.expiry_unknown || !form.expiry_date.trim();
  const contractEnd = expiryUnknown
    ? new Date(Date.UTC(2099, 11, 31)).toISOString()
    : new Date(`${form.expiry_date}T12:00:00`).toISOString();
  const contractStart = form.start_date.trim()
    ? new Date(`${form.start_date}T12:00:00`).toISOString()
    : undefined;
  const monthlyPrice = Number(form.monthly_rent_net.replace(",", ".")) || 0;
  const type = mapFormToBillboardType(form.billboard_type);
  const status = statusFromForm(expiryUnknown, contractEnd);
  const parsedLat = Number(form.latitude.replace(",", "."));
  const parsedLng = Number(form.longitude.replace(",", "."));
  return {
    id,
    code: form.billboard_code.trim() || id.replace(/^local-/, "").slice(0, 12),
    city: form.city.trim() || "—",
    address: form.location_address.trim() || "—",
    lat: Number.isFinite(parsedLat) ? parsedLat : 53.1325,
    lng: Number.isFinite(parsedLng) ? parsedLng : 23.1633,
    type,
    size: form.surface_size.trim() || "—",
    monthlyPrice,
    status,
    client: form.advertiser_name.trim(),
    contractStart,
    contractEnd,
    expiryUnknown,
    creativePhoto: form.photo_url || DEFAULT_PHOTO,
    dailyImpressions: 25000,
  };
}

function parseOptionalDecimal(raw: string): number | undefined {
  const normalized = raw.trim().replace(",", ".");
  if (!normalized) return undefined;
  const parsed = Number(normalized);
  return Number.isFinite(parsed) ? parsed : undefined;
}

async function readImageDimensions(file: File): Promise<{ width: number; height: number }> {
  const objectUrl = URL.createObjectURL(file);
  try {
    const dimensions = await new Promise<{ width: number; height: number }>((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve({ width: img.naturalWidth, height: img.naturalHeight });
      img.onerror = () => reject(new Error("Nie udało się odczytać wymiarów zdjęcia."));
      img.src = objectUrl;
    });
    return dimensions;
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

async function loadImageFromFile(file: File): Promise<HTMLImageElement> {
  const objectUrl = URL.createObjectURL(file);
  try {
    return await new Promise<HTMLImageElement>((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error("Nie udało się odczytać zdjęcia."));
      img.src = objectUrl;
    });
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

function getScaledDimensions(
  width: number,
  height: number,
  maxDimensionPx: number,
): { width: number; height: number } {
  const maxCurrent = Math.max(width, height);
  if (maxCurrent <= maxDimensionPx) {
    return { width, height };
  }
  const scale = maxDimensionPx / maxCurrent;
  return {
    width: Math.max(1, Math.round(width * scale)),
    height: Math.max(1, Math.round(height * scale)),
  };
}

async function canvasToWebpBlob(canvas: HTMLCanvasElement, quality: number): Promise<Blob> {
  return await new Promise<Blob>((resolve, reject) => {
    canvas.toBlob(
      (blob) => {
        if (!blob) {
          reject(new Error("Nie udało się skompresować zdjęcia."));
          return;
        }
        resolve(blob);
      },
      "image/webp",
      quality,
    );
  });
}

async function optimizePhotoForUpload(
  source: File,
  maxBytes: number,
  maxDimensionPx: number,
): Promise<{ optimizedFile: File; width: number; height: number }> {
  const image = await loadImageFromFile(source);
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("2d");
  if (!context) {
    throw new Error("Przeglądarka nie wspiera kompresji zdjęć.");
  }

  const initialDims = getScaledDimensions(image.naturalWidth, image.naturalHeight, maxDimensionPx);
  let targetWidth = initialDims.width;
  let targetHeight = initialDims.height;
  const qualities = [0.82, 0.72, 0.62, 0.54, 0.46, 0.38];

  for (let resizeStep = 0; resizeStep < 5; resizeStep += 1) {
    canvas.width = targetWidth;
    canvas.height = targetHeight;
    context.clearRect(0, 0, targetWidth, targetHeight);
    context.drawImage(image, 0, 0, targetWidth, targetHeight);

    for (const quality of qualities) {
      const blob = await canvasToWebpBlob(canvas, quality);
      if (blob.size <= maxBytes) {
        return {
          optimizedFile: new File([blob], "billboard-photo.webp", {
            type: "image/webp",
          }),
          width: targetWidth,
          height: targetHeight,
        };
      }
    }

    targetWidth = Math.max(1, Math.round(targetWidth * 0.85));
    targetHeight = Math.max(1, Math.round(targetHeight * 0.85));
  }

  throw new Error(
    `Nie udało się zmniejszyć zdjęcia do ${Math.round(
      maxBytes / 1000,
    )}KB. Wybierz lżejsze zdjęcie (np. zrzut zamiast pełnej fotografii).`,
  );
}

function buildApiCreatePayload(form: ContractFormValues) {
  const monthlyRaw = form.monthly_rent_net.trim().replace(",", ".");
  return {
    advertiser_name: form.advertiser_name.trim(),
    billboard_code: form.billboard_code.trim() || undefined,
    asset_name: form.asset_name.trim() || undefined,
    investment_name: form.investment_name.trim() || undefined,
    city: form.city.trim() || undefined,
    location_address: form.location_address.trim() || undefined,
    gps_coordinates_raw: form.gps_coordinates_raw.trim() || undefined,
    latitude: parseOptionalDecimal(form.latitude),
    longitude: parseOptionalDecimal(form.longitude),
    surface_size: form.surface_size.trim() || undefined,
    billboard_type: form.billboard_type.trim() || undefined,
    start_date: form.start_date.trim() || undefined,
    expiry_unknown: form.expiry_unknown,
    expiry_date: form.expiry_unknown ? undefined : form.expiry_date.trim() || undefined,
    monthly_rent_net: monthlyRaw ? Number(monthlyRaw) : undefined,
    notes: form.notes.trim() || undefined,
  };
}

function buildApiPatchPayload(form: ContractFormValues) {
  const monthlyRaw = form.monthly_rent_net.trim().replace(",", ".");
  return {
    advertiser_name: form.advertiser_name.trim(),
    billboard_code: form.billboard_code.trim() || null,
    asset_name: form.asset_name.trim() || null,
    investment_name: form.investment_name.trim() || null,
    city: form.city.trim() || null,
    location_address: form.location_address.trim() || null,
    gps_coordinates_raw: form.gps_coordinates_raw.trim() || null,
    latitude: parseOptionalDecimal(form.latitude) ?? null,
    longitude: parseOptionalDecimal(form.longitude) ?? null,
    surface_size: form.surface_size.trim() || null,
    billboard_type: form.billboard_type.trim() || null,
    start_date: form.start_date.trim() || null,
    expiry_unknown: form.expiry_unknown,
    expiry_date: form.expiry_unknown ? null : form.expiry_date.trim() || null,
    monthly_rent_net: monthlyRaw ? Number(monthlyRaw) : null,
    notes: form.notes.trim() || null,
  };
}

type Props = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  mode: "create" | "edit";
  demo: boolean;
  apiBaseUrl: string;
  initial: ContractFormValues | null;
  onSaved: () => void;
};

export function ContractFormDialog({
  open,
  onOpenChange,
  mode,
  demo,
  apiBaseUrl,
  initial,
  onSaved,
}: Props) {
  const [form, setForm] = useState<ContractFormValues>(emptyContractForm());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedPhotoFile, setSelectedPhotoFile] = useState<File | null>(null);
  const [selectedPhotoPreviewUrl, setSelectedPhotoPreviewUrl] = useState<string | null>(null);
  const [removePhoto, setRemovePhoto] = useState(false);
  const saveSession = useRef({ active: false, busy: false, created: false, id: "" });

  useLayoutEffect(() => {
    const session = { active: open, busy: false, created: false, id: "" };
    saveSession.current = session;
    setBusy(false);
    if (!open) return;
    setError(null);
    setSelectedPhotoFile(null);
    setSelectedPhotoPreviewUrl((prev) => {
      if (prev) {
        URL.revokeObjectURL(prev);
      }
      return null;
    });
    setRemovePhoto(false);
    if (mode === "edit" && initial) {
      setForm({ ...initial });
    } else {
      setForm(emptyContractForm());
    }
    return () => {
      session.active = false;
    };
  }, [open, mode, initial, demo, apiBaseUrl]);

  const changeOpen = (nextOpen: boolean) => {
    if (!nextOpen) saveSession.current.active = false;
    onOpenChange(nextOpen);
  };

  useEffect(() => {
    return () => {
      if (selectedPhotoPreviewUrl) {
        URL.revokeObjectURL(selectedPhotoPreviewUrl);
      }
    };
  }, [selectedPhotoPreviewUrl]);

  const submit = async () => {
    const session = saveSession.current;
    if (!session.active || session.busy) return;
    if (session.created && !session.id) {
      setError(
        "Umowa została utworzona, ale odpowiedź nie zawiera poprawnego ID. Sprawdź listę umów i otwórz ją do edycji; nie ponawiaj dodawania.",
      );
      return;
    }
    if (!form.advertiser_name.trim()) {
      setError("Podaj nazwę klienta (reklamodawcy).");
      return;
    }
    if (!form.expiry_unknown && !form.expiry_date.trim()) {
      setError("Podaj datę wygaśnięcia lub zaznacz „Nie znam daty końca”.");
      return;
    }
    session.busy = true;
    setBusy(true);
    setError(null);
    let dataSaved = false;
    try {
      if (demo) {
        const row = formToBillboard(form);
        if (mode === "edit" && form.id) {
          updateImported(form.id, row);
        } else {
          appendImported([row]);
        }
        onSaved();
        changeOpen(false);
        return;
      }

      const headers = {
        "Content-Type": "application/json",
        ...(await getBackendAuthHeaders()),
      };
      if (!session.active) return;
      let contractId = session.id || form.id || "";
      if (removePhoto && !contractId) {
        throw new Error("Nie można usunąć zdjęcia przed utworzeniem umowy.");
      }
      if (mode === "create" && !session.created) {
        const res = await fetch(`${apiBaseUrl}/contracts`, {
          method: "POST",
          headers,
          body: JSON.stringify(buildApiCreatePayload(form)),
        });
        if (!session.active) return;
        if (!res.ok) {
          const t = await res.text();
          throw new Error(t || "Nie udało się utworzyć kontraktu.");
        }
        session.created = true;
        const body = (await res.json()) as { id?: unknown } | null;
        if (!session.active) return;
        contractId = typeof body?.id === "string" ? body.id.trim() : "";
        session.id = contractId;
        if (!contractId) throw new Error("Brak ID utworzonej umowy.");
        dataSaved = true;
      } else if (contractId) {
        const patchBody = buildApiPatchPayload(form);
        const res = await fetch(`${apiBaseUrl}/contracts/${contractId}`, {
          method: "PATCH",
          headers,
          body: JSON.stringify(patchBody),
        });
        if (!session.active) return;
        if (!res.ok) {
          const t = await res.text();
          throw new Error(t || "Nie udało się zapisać zmian.");
        }
        const body = (await res.json()) as { id?: string };
        if (!session.active) return;
        contractId = body.id || contractId;
        dataSaved = true;
      }

      if (removePhoto && contractId) {
        const photoHeaders = await getBackendAuthHeaders();
        if (!session.active) return;
        const res = await fetch(`${apiBaseUrl}/contracts/${contractId}/photo`, {
          method: "DELETE",
          headers: photoHeaders,
        });
        if (!session.active) return;
        if (!res.ok) {
          const t = await res.text();
          throw new Error(t || "Nie udało się usunąć zdjęcia.");
        }
      }

      if (selectedPhotoFile && contractId) {
        if (selectedPhotoFile.size > PHOTO_SOURCE_SOFT_LIMIT_BYTES) {
          throw new Error("Źródłowe zdjęcie jest zbyt duże. Użyj pliku do 12MB.");
        }
        const { optimizedFile, width, height } = await optimizePhotoForUpload(
          selectedPhotoFile,
          MAX_PHOTO_BYTES,
          MAX_PHOTO_DIMENSION_PX,
        );
        if (!session.active) return;
        const finalDims = await readImageDimensions(optimizedFile);
        if (!session.active) return;
        const data = new FormData();
        data.append("photo", optimizedFile);
        data.append("width", String(finalDims.width || width));
        data.append("height", String(finalDims.height || height));
        const photoHeaders = await getBackendAuthHeaders();
        if (!session.active) return;
        const res = await fetch(`${apiBaseUrl}/contracts/${contractId}/photo`, {
          method: "POST",
          headers: photoHeaders,
          body: data,
        });
        if (!session.active) return;
        if (!res.ok) {
          const t = await res.text();
          throw new Error(t || "Nie udało się wgrać zdjęcia.");
        }
      }
      if (!session.active) return;
      onSaved();
      changeOpen(false);
    } catch (e) {
      if (!session.active) return;
      const message = e instanceof Error ? e.message : "Błąd zapisu.";
      setError(
        session.created && !session.id
          ? "Umowa została utworzona, ale nie udało się odczytać jej ID. Sprawdź listę umów i otwórz ją do edycji; nie ponawiaj dodawania."
          : dataSaved
            ? `Dane umowy zostały zapisane, ale nie udało się zapisać zdjęcia. ${message} Możesz spróbować ponownie — bez tworzenia drugiej umowy.`
            : session.created
              ? `Umowa została wcześniej utworzona, ale nie udało się zapisać zmian. ${selectedPhotoFile ? "Zdjęcie nie zostało przesłane. " : ""}${message}`
              : message,
      );
    } finally {
      session.busy = false;
      if (session.active) setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{mode === "create" ? "Nowy billboard / umowa" : "Edytuj umowę"}</DialogTitle>
          <DialogDescription>
            Pola podstawowe jak w imporcie Excel. Datę końca możesz pominąć — zapiszemy bezpieczny
            placeholder i oznaczymy umowę jako bez znanej daty wygaśnięcia.
          </DialogDescription>
        </DialogHeader>

        <div className="grid gap-3 py-2">
          {error ? (
            <p className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
              {error}
            </p>
          ) : null}

          <div className="space-y-1.5">
            <Label htmlFor="cf-advertiser">Klient (reklamodawca) *</Label>
            <Input
              id="cf-advertiser"
              value={form.advertiser_name}
              onChange={(e) => setForm((f) => ({ ...f, advertiser_name: e.target.value }))}
              placeholder="np. Biedronka"
            />
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="cf-code">Kod nośnika</Label>
              <Input
                id="cf-code"
                value={form.billboard_code}
                onChange={(e) => setForm((f) => ({ ...f, billboard_code: e.target.value }))}
                placeholder="np. SUW-014"
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="cf-asset-name">Nazwa nośnika (lokalna)</Label>
              <Input
                id="cf-asset-name"
                value={form.asset_name}
                onChange={(e) => setForm((f) => ({ ...f, asset_name: e.target.value }))}
                placeholder='np. "u matematyka"'
              />
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="cf-city">Miasto</Label>
              <Input
                id="cf-city"
                value={form.city}
                onChange={(e) => setForm((f) => ({ ...f, city: e.target.value }))}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="cf-rent">Cena netto / mies.</Label>
              <Input
                id="cf-rent"
                inputMode="decimal"
                value={form.monthly_rent_net}
                onChange={(e) => setForm((f) => ({ ...f, monthly_rent_net: e.target.value }))}
                placeholder="np. 8400"
              />
            </div>
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="cf-investment">Inwestycja</Label>
            <Input
              id="cf-investment"
              value={form.investment_name}
              onChange={(e) => setForm((f) => ({ ...f, investment_name: e.target.value }))}
            />
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="cf-address">Adres / lokalizacja</Label>
            <Input
              id="cf-address"
              value={form.location_address}
              onChange={(e) => setForm((f) => ({ ...f, location_address: e.target.value }))}
            />
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="cf-gps-link">Koordynaty GPS (maps.app.goo.gl)</Label>
            <Input
              id="cf-gps-link"
              value={form.gps_coordinates_raw}
              onChange={(e) => setForm((f) => ({ ...f, gps_coordinates_raw: e.target.value }))}
              placeholder="https://maps.app.goo.gl/..."
            />
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="cf-lat">Szerokość geogr. (lat)</Label>
              <Input
                id="cf-lat"
                inputMode="decimal"
                value={form.latitude}
                onChange={(e) => setForm((f) => ({ ...f, latitude: e.target.value }))}
                placeholder="np. 53.1325"
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="cf-lng">Długość geogr. (lng)</Label>
              <Input
                id="cf-lng"
                inputMode="decimal"
                value={form.longitude}
                onChange={(e) => setForm((f) => ({ ...f, longitude: e.target.value }))}
                placeholder="np. 23.1688"
              />
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label>Typ nośnika</Label>
              <Select
                value={form.billboard_type}
                onValueChange={(v) => setForm((f) => ({ ...f, billboard_type: v }))}
              >
                <SelectTrigger>
                  <SelectValue placeholder="Typ" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="led">LED</SelectItem>
                  <SelectItem value="backlight">Backlight</SelectItem>
                  <SelectItem value="citylight">Citylight</SelectItem>
                  <SelectItem value="classic">Classic</SelectItem>
                  <SelectItem value="other">Inny</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="cf-size">Rozmiar (np. 12×4 m)</Label>
              <Input
                id="cf-size"
                value={form.surface_size}
                onChange={(e) => setForm((f) => ({ ...f, surface_size: e.target.value }))}
              />
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="cf-start">Data startu</Label>
              <Input
                id="cf-start"
                type="date"
                value={form.start_date}
                onChange={(e) => setForm((f) => ({ ...f, start_date: e.target.value }))}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="cf-end">Data wygaśnięcia</Label>
              <Input
                id="cf-end"
                type="date"
                value={form.expiry_date}
                disabled={form.expiry_unknown}
                onChange={(e) => setForm((f) => ({ ...f, expiry_date: e.target.value }))}
              />
            </div>
          </div>

          <div className="flex items-center gap-2">
            <Checkbox
              id="cf-unknown"
              checked={form.expiry_unknown}
              onCheckedChange={(c) =>
                setForm((f) => ({
                  ...f,
                  expiry_unknown: c === true,
                  expiry_date: c === true ? "" : f.expiry_date,
                }))
              }
            />
            <Label
              htmlFor="cf-unknown"
              className="cursor-pointer font-normal text-muted-foreground"
            >
              Nie znam daty końca umowy
            </Label>
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="cf-notes">Uwagi</Label>
            <textarea
              id="cf-notes"
              className="min-h-24 w-full rounded-md border bg-background px-3 py-2 text-sm"
              value={form.notes}
              onChange={(e) => setForm((f) => ({ ...f, notes: e.target.value }))}
              placeholder="Dodatkowe informacje o umowie, lokalizacji lub montażu."
            />
          </div>

          {!demo && mode === "edit" && (
            <div className="space-y-2 rounded-md border p-3 text-sm">
              <p className="text-xs text-muted-foreground">
                Dane z arkusza przeklejeń (tylko do odczytu).
              </p>
              <div>
                Firma przeklejająca:{" "}
                <span className="whitespace-pre-wrap">{form.service_provider || "—"}</span>
              </div>
              <div>
                Data przeklejenia:{" "}
                <span className="whitespace-pre-wrap">{form.service_date_text || "—"}</span>
              </div>
            </div>
          )}

          <div className="space-y-2 rounded-md border p-3">
            <Label htmlFor="cf-photo">Zdjęcie nośnika</Label>
            <Input
              id="cf-photo"
              type="file"
              accept="image/jpeg,image/png,image/webp"
              onChange={(e) => {
                const file = e.target.files?.[0] || null;
                setSelectedPhotoFile(file);
                setSelectedPhotoPreviewUrl((prev) => {
                  if (prev) {
                    URL.revokeObjectURL(prev);
                  }
                  return file ? URL.createObjectURL(file) : null;
                });
                if (file) setRemovePhoto(false);
              }}
            />
            <p className="text-xs text-muted-foreground">
              Auto-optymalizacja do ok. {Math.round(MAX_PHOTO_BYTES / 1000)}KB, maks.{" "}
              {MAX_PHOTO_DIMENSION_PX}px.
            </p>
            {selectedPhotoPreviewUrl ? (
              <img
                src={selectedPhotoPreviewUrl}
                alt="Podgląd nowego zdjęcia"
                className="max-h-44 rounded-md border object-cover"
              />
            ) : form.photo_url && !removePhoto ? (
              <img
                src={form.photo_url}
                alt="Aktualne zdjęcie nośnika"
                className="max-h-44 rounded-md border object-cover"
              />
            ) : null}
            {form.photo_url ? (
              <label className="inline-flex items-center gap-2 text-sm text-muted-foreground">
                <Checkbox
                  checked={removePhoto}
                  onCheckedChange={(c) => {
                    const checked = c === true;
                    setRemovePhoto(checked);
                    if (checked) {
                      setSelectedPhotoFile(null);
                      setSelectedPhotoPreviewUrl(null);
                    }
                  }}
                />
                Usuń obecne zdjęcie po zapisaniu
              </label>
            ) : null}
          </div>
        </div>

        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => changeOpen(false)}>
            Anuluj
          </Button>
          <Button type="button" onClick={() => void submit()} disabled={busy}>
            {busy ? "Zapisywanie…" : mode === "create" ? "Dodaj" : "Zapisz"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
