import { useEffect, useState } from "react";
import { LoaderCircle, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { useOrgMembership } from "@/hooks/use-org-membership";
import { useProtectedApiReady } from "@/hooks/use-protected-api-ready";
import { getBackendAuthHeadersOrThrow } from "@/lib/backend-auth";
import { apiErrorMessage } from "@/lib/api-errors";
import { isDemoMode } from "@/lib/demo";
import {
  formatRentRange,
  impressionScenarioPoint,
  locationAssessmentSchema,
  type LocationAssessment,
} from "@/lib/location-assessment";

const API_BASE_URL =
  (import.meta.env.VITE_BACKEND_URL as string | undefined)?.replace(/\/$/, "") ||
  "http://localhost:8000";

export function LocationAssessmentPanel({
  contractId,
  exactLocation,
}: {
  contractId: string;
  exactLocation: boolean;
}) {
  const [assessment, setAssessment] = useState<LocationAssessment | null>(null);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [consent, setConsent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const apiReady = useProtectedApiReady();
  const { role } = useOrgMembership();
  const demo = isDemoMode();
  const canGenerate = role === "admin" || role === "member";
  const replaceIncomplete =
    assessment?.status === "ready" &&
    assessment.daily_impressions_low === null &&
    assessment.daily_impressions_high === null;
  const impressionPoint = assessment
    ? impressionScenarioPoint(assessment.daily_impressions_low, assessment.daily_impressions_high)
    : null;

  useEffect(() => {
    if (demo || !apiReady) return;
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    const load = async () => {
      try {
        const response = await fetch(
          `${API_BASE_URL}/contracts/${contractId}/location-assessment`,
          {
            headers: await getBackendAuthHeadersOrThrow(),
            signal: controller.signal,
          },
        );
        if (!response.ok) {
          if (response.status === 404) {
            throw new Error(
              "Nie znaleziono oceny lub backend nie obsługuje tej funkcji. Sprawdź umowę i uruchom ponownie aktualny backend.",
            );
          }
          throw new Error(
            await apiErrorMessage(response, "Nie udało się pobrać oceny lokalizacji."),
          );
        }
        const parsed = locationAssessmentSchema.safeParse(await response.json());
        if (!parsed.success) throw new Error("Backend zwrócił nieprawidłową ocenę lokalizacji.");
        if (!controller.signal.aborted) setAssessment(parsed.data);
      } catch (err) {
        if (!controller.signal.aborted) {
          setAssessment(null);
          setError(err instanceof Error ? err.message : "Błąd pobierania oceny lokalizacji.");
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    };
    void load();
    return () => controller.abort();
  }, [apiReady, contractId, demo, reload]);

  const generate = async () => {
    if (generating || !consent || !canGenerate || !exactLocation) return;
    setGenerating(true);
    setError(null);
    try {
      const response = await fetch(`${API_BASE_URL}/contracts/${contractId}/location-assessment`, {
        method: "POST",
        headers: { ...(await getBackendAuthHeadersOrThrow()), "Content-Type": "application/json" },
        body: JSON.stringify({ consent: true, replace_incomplete: replaceIncomplete }),
      });
      if (!response.ok) {
        throw new Error(
          await apiErrorMessage(response, "Nie udało się wyliczyć hipotezy lokalizacji."),
        );
      }
      const parsed = locationAssessmentSchema.safeParse(await response.json());
      if (!parsed.success) throw new Error("Backend zwrócił nieprawidłową ocenę lokalizacji.");
      setAssessment(parsed.data);
      setConsent(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Błąd wyliczania hipotezy lokalizacji.");
    } finally {
      setGenerating(false);
    }
  };

  return (
    <section
      className="space-y-3 rounded-lg border bg-card p-4"
      aria-label="Ocena lokalizacji i odsłony AI"
    >
      <h3 className="flex items-center gap-2 text-sm font-medium">
        <Sparkles className="h-4 w-4" />
        Ocena lokalizacji i odsłony (AI)
      </h3>
      <p className="text-xs text-muted-foreground">
        Scenariusz AI oparty na założeniach, niezweryfikowany pomiarami. Nie jest prognozą ruchu ani
        rzeczywistej widoczności nośnika.
      </p>
      <dl className="space-y-2 text-xs">
        <div>
          <dt className="text-muted-foreground">Hipotetyczne odsłony / dzień (AI)</dt>
          <dd className="font-semibold">
            {assessment?.status === "ready" && impressionPoint !== null
              ? `≈ ${impressionPoint.toLocaleString("pl-PL")}`
              : "Brak oszacowania"}
          </dd>
        </div>
        <div>
          <dt className="text-muted-foreground">
            Potencjał lokalizacji (AI), nie widoczność nośnika
          </dt>
          <dd className="font-semibold">
            {assessment?.status === "ready" && assessment.location_score !== null
              ? `${assessment.location_score} / 100`
              : "Brak oceny"}
          </dd>
        </div>
      </dl>
      {demo ? (
        <p className="text-xs text-muted-foreground">W demo nie wykonujemy wywołań LLM.</p>
      ) : (
        <>
          {loading && (
            <p className="flex items-center gap-2 text-xs text-muted-foreground" role="status">
              <LoaderCircle className="h-4 w-4 animate-spin" /> Pobieranie zapisanej oceny…
            </p>
          )}
          {error && (
            <p className="text-xs text-destructive" role="alert">
              {error}
            </p>
          )}
          {!loading && !assessment && (
            <Button variant="outline" size="sm" onClick={() => setReload((value) => value + 1)}>
              Ponów odczyt
            </Button>
          )}
          {assessment?.stale && (
            <p className="text-xs text-destructive" role="status">
              Lokalizacja zmieniła się od wyliczenia. Poniżej zapisano historyczną hipotezę; nie
              używamy jej do bieżącej oceny kosztu.
            </p>
          )}
          {assessment?.status === "ready" && (
            <>
              <dl className="space-y-2 text-xs">
                <div>
                  <dt className="text-muted-foreground">
                    Scenariusz kosztu najmu netto / 1000 hipotetycznych odsłon (AI)
                  </dt>
                  <dd className="font-semibold">
                    {assessment.stale
                      ? "Za mało danych"
                      : formatRentRange(
                          assessment.rent_per_thousand_low,
                          assessment.rent_per_thousand_high,
                          assessment.currency,
                        )}
                  </dd>
                </div>
              </dl>
              <details className="space-y-2 text-xs">
                <summary className="cursor-pointer font-medium">Metoda i założenia (AI)</summary>
                {impressionPoint !== null && (
                  <p>
                    Liczba powyżej to środek hipotetycznego zakresu{" "}
                    {assessment.daily_impressions_low?.toLocaleString("pl-PL")} –{" "}
                    {assessment.daily_impressions_high?.toLocaleString("pl-PL")} odsłon dziennie. To
                    nie jest pomiar ani zweryfikowany szacunek.
                  </p>
                )}
                <p className="text-muted-foreground">
                  Koszt: miesięczny najem netto ÷ 30 ÷ hipotetyczne odsłony dzienne × 1000. To koszt
                  najmu, nie cena reklamy ani ROI.
                </p>
                {assessment.reasoning && <p>{assessment.reasoning}</p>}
                {assessment.assumptions.length > 0 && (
                  <div>
                    <h4 className="font-medium">Założenia (AI)</h4>
                    <ul className="list-disc space-y-1 pl-4">
                      {assessment.assumptions.map((item, index) => (
                        <li key={index}>{item}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {assessment.missing_data.length > 0 && (
                  <div>
                    <h4 className="font-medium">Brakujące dane (AI)</h4>
                    <ul className="list-disc space-y-1 pl-4">
                      {assessment.missing_data.map((item, index) => (
                        <li key={index}>{item}</li>
                      ))}
                    </ul>
                  </div>
                )}
                <p className="text-muted-foreground">
                  Model: {assessment.model ?? "LLM"} ·{" "}
                  {assessment.method_version ?? "metoda nieznana"}
                  {assessment.generated_at &&
                    ` · ${new Date(assessment.generated_at).toLocaleString("pl-PL")}`}
                </p>
              </details>
            </>
          )}
          {assessment?.status === "pending" && (
            <>
              <p className="text-xs" role="status">
                Wyliczenie jest zapisane jako rozpoczęte. Nie uruchamiamy kolejnego wywołania.
              </p>
              <Button variant="outline" size="sm" onClick={() => setReload((value) => value + 1)}>
                Odśwież status
              </Button>
            </>
          )}
          {assessment?.status === "failed" && (
            <p className="text-xs text-destructive" role="alert">
              {assessment.error_message ||
                "Wyliczenie nie powiodło się. Kolejne wywołanie nie jest uruchamiane automatycznie."}
            </p>
          )}
          {(assessment?.status === "not_generated" || replaceIncomplete) &&
            (exactLocation && canGenerate ? (
              <>
                <p className="text-xs text-muted-foreground">
                  {replaceIncomplete
                    ? "Poprzednia ocena nie zawiera liczby odsłon. Możesz zamówić nowy scenariusz."
                    : "Ocena nie została jeszcze wyliczona."}
                </p>
                <label className="flex items-start gap-2 text-xs">
                  <Checkbox
                    checked={consent}
                    onCheckedChange={(checked) => setConsent(checked === true)}
                    disabled={generating}
                  />
                  Zezwalam na jednorazowe wysłanie współrzędnych i miasta do skonfigurowanego
                  dostawcy LLM. Wywołanie może być płatne; nazwy klientów, ceny, zdjęcia i notatki
                  nie są wysyłane.
                </label>
                <Button
                  size="sm"
                  className="w-full gap-2"
                  disabled={!consent || generating}
                  onClick={() => void generate()}
                >
                  {generating && <LoaderCircle className="h-4 w-4 animate-spin" />}
                  {replaceIncomplete ? "Wylicz nowy scenariusz" : "Wylicz jednorazową hipotezę"}
                </Button>
              </>
            ) : (
              <p className="text-xs text-muted-foreground">
                {!exactLocation
                  ? "Uzupełnij dokładne współrzędne, aby zlecić ocenę."
                  : "Wyliczenie może zlecić członek lub administrator organizacji."}
              </p>
            ))}
        </>
      )}
      <p className="text-xs text-muted-foreground">
        Rzeczywista widoczność wymaga danych o kierunku ekspozycji, przeszkodach i oględzinach
        nośnika.
      </p>
    </section>
  );
}
