import { useState } from "react";
import { LoaderCircle, MapPin } from "lucide-react";
import { z } from "zod";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { useOrgMembership } from "@/hooks/use-org-membership";
import { apiErrorMessage } from "@/lib/api-errors";
import { getBackendAuthHeadersOrThrow } from "@/lib/backend-auth";
import { isDemoMode } from "@/lib/demo";

const API_BASE_URL =
  (import.meta.env.VITE_BACKEND_URL as string | undefined)?.replace(/\/$/, "") ||
  "http://localhost:8000";

const candidateSchema = z.object({
  latitude: z.number().finite().min(-90).max(90),
  longitude: z.number().finite().min(-180).max(180),
  label: z.string(),
});

const resultSchema = z.object({
  city: z.string(),
  address: z.string(),
  candidates: z.array(candidateSchema),
});

const savedSchema = z.object({
  latitude: z.number().finite().min(-90).max(90),
  longitude: z.number().finite().min(-180).max(180),
});

export function AddressGeocodingPanel({
  contractId,
  city,
  address,
  onSaved,
}: {
  contractId: string;
  city: string;
  address: string;
  onSaved: (coordinates: { lat: number; lng: number }) => void;
}) {
  const { canWrite, status } = useOrgMembership();
  const [sendConsent, setSendConsent] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [result, setResult] = useState<z.infer<typeof resultSchema> | null>(null);
  const [selected, setSelected] = useState(0);
  const [latitude, setLatitude] = useState("");
  const [longitude, setLongitude] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const lat = Number(latitude.trim().replace(",", "."));
  const lng = Number(longitude.trim().replace(",", "."));
  const validCoordinates =
    Boolean(latitude.trim()) &&
    Boolean(longitude.trim()) &&
    Number.isFinite(lat) &&
    Number.isFinite(lng) &&
    Math.abs(lat) <= 90 &&
    Math.abs(lng) <= 180;

  if (isDemoMode() || status === "loading" || !canWrite) return null;

  const search = async () => {
    if (!sendConsent || busy) return;
    setBusy(true);
    setError(null);
    setResult(null);
    setConfirmed(false);
    try {
      const response = await fetch(`${API_BASE_URL}/contracts/${contractId}/geocode`, {
        method: "POST",
        headers: { ...(await getBackendAuthHeadersOrThrow()), "Content-Type": "application/json" },
        body: JSON.stringify({ consent: true }),
      });
      if (!response.ok) {
        throw new Error(await apiErrorMessage(response, "Nie udało się wyszukać adresu."));
      }
      const parsed = resultSchema.safeParse(await response.json());
      if (!parsed.success) throw new Error("Backend zwrócił nieprawidłowy wynik wyszukiwania.");
      setResult(parsed.data);
      setSelected(0);
      setLatitude(parsed.data.candidates[0]?.latitude.toString() ?? "");
      setLongitude(parsed.data.candidates[0]?.longitude.toString() ?? "");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Nie udało się wyszukać adresu.");
    } finally {
      setBusy(false);
    }
  };

  const save = async () => {
    if (!result || !confirmed || busy) return;
    if (!validCoordinates) {
      setError("Podaj poprawną szerokość i długość geograficzną.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const response = await fetch(`${API_BASE_URL}/contracts/${contractId}/geocode/confirm`, {
        method: "POST",
        headers: { ...(await getBackendAuthHeadersOrThrow()), "Content-Type": "application/json" },
        body: JSON.stringify({
          city: result.city,
          address: result.address,
          latitude: lat,
          longitude: lng,
        }),
      });
      if (!response.ok) {
        throw new Error(await apiErrorMessage(response, "Nie udało się zapisać współrzędnych."));
      }
      const parsed = savedSchema.safeParse(await response.json());
      if (!parsed.success) throw new Error("Backend zwrócił nieprawidłowe współrzędne.");
      onSaved({ lat: parsed.data.latitude, lng: parsed.data.longitude });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Nie udało się zapisać współrzędnych.");
    } finally {
      setBusy(false);
    }
  };

  const chooseCandidate = (index: number) => {
    const candidate = result?.candidates[index];
    if (!candidate) return;
    setSelected(index);
    setLatitude(candidate.latitude.toString());
    setLongitude(candidate.longitude.toString());
    setConfirmed(false);
  };

  return (
    <section className="space-y-3 rounded-lg border bg-card p-4" aria-label="Wyszukaj lokalizację">
      <h3 className="flex items-center gap-2 text-sm font-medium">
        <MapPin className="h-4 w-4" /> Współrzędne z adresu
      </h3>
      <p className="text-xs text-muted-foreground">
        Wyszukiwany adres: {address}, {city}. Wynik wskazuje adres, niekoniecznie położenie nośnika.
      </p>
      <label className="flex items-start gap-2 text-xs">
        <Checkbox
          checked={sendConsent}
          onCheckedChange={(checked) => setSendConsent(checked === true)}
          disabled={busy}
        />
        Potwierdzam, że adres nie zawiera danych osobowych ani poufnych, i zezwalam na jego wysłanie
        do Nominatim / OpenStreetMap.
      </label>
      <Button
        variant="outline"
        size="sm"
        className="w-full gap-2"
        onClick={() => void search()}
        disabled={!sendConsent || busy || city === "—" || address === "—"}
      >
        {busy && <LoaderCircle className="h-4 w-4 animate-spin" />}
        Wyszukaj adres
      </Button>
      <p className="text-xs text-muted-foreground">
        Dane ©{" "}
        <a
          href="https://www.openstreetmap.org/copyright"
          target="_blank"
          rel="noopener noreferrer"
          className="underline"
        >
          OpenStreetMap contributors
        </a>
        .
      </p>
      {error && (
        <p className="text-xs text-destructive" role="alert">
          {error}
        </p>
      )}
      {result && result.candidates.length === 0 && (
        <p className="text-xs" role="status">
          Nie znaleziono adresu. Popraw adres w umowie lub wpisz współrzędne ręcznie.
        </p>
      )}
      {result && result.candidates.length > 0 && (
        <div className="space-y-3">
          <label className="block space-y-1 text-xs">
            <span>Znaleziony adres</span>
            <select
              className="w-full rounded-md border bg-background p-2 text-xs"
              value={selected}
              onChange={(event) => chooseCandidate(Number(event.target.value))}
              disabled={busy}
            >
              {result.candidates.map((candidate, index) => (
                <option key={`${candidate.latitude}:${candidate.longitude}:${index}`} value={index}>
                  {candidate.label}
                </option>
              ))}
            </select>
          </label>
          <div className="grid grid-cols-2 gap-2">
            <label className="space-y-1 text-xs">
              <span>Szerokość (lat)</span>
              <Input
                value={latitude}
                onChange={(event) => {
                  setLatitude(event.target.value);
                  setConfirmed(false);
                }}
                inputMode="decimal"
                disabled={busy}
              />
            </label>
            <label className="space-y-1 text-xs">
              <span>Długość (lng)</span>
              <Input
                value={longitude}
                onChange={(event) => {
                  setLongitude(event.target.value);
                  setConfirmed(false);
                }}
                inputMode="decimal"
                disabled={busy}
              />
            </label>
          </div>
          {validCoordinates && (
            <a
              href={`https://www.openstreetmap.org/?mlat=${lat}&mlon=${lng}#map=18/${lat}/${lng}`}
              target="_blank"
              rel="noopener noreferrer"
              className="block text-xs text-primary underline"
            >
              Sprawdź punkt na OpenStreetMap
            </a>
          )}
          <label className="flex items-start gap-2 text-xs">
            <Checkbox
              checked={confirmed}
              onCheckedChange={(checked) => setConfirmed(checked === true)}
              disabled={busy}
            />
            Sprawdziłem położenie i potwierdzam, że podane współrzędne wskazują nośnik.
          </label>
          <Button
            size="sm"
            className="w-full"
            disabled={!confirmed || busy}
            onClick={() => void save()}
          >
            Zapisz współrzędne
          </Button>
        </div>
      )}
    </section>
  );
}
