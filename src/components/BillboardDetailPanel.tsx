import type { Billboard } from "@/lib/mock-data";
import { Link } from "@tanstack/react-router";
import { StatusBadge } from "./StatusBadge";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { MapPin, Ruler, Calendar, ExternalLink, FileText, Camera } from "lucide-react";
import { Progress } from "@/components/ui/progress";
import { format } from "date-fns";
import { useEffect, useState } from "react";
import { streetViewUrl } from "@/lib/street-view";
import { LocationAssessmentPanel } from "./LocationAssessmentPanel";
import { formatRent } from "@/lib/location-assessment";
import { isDemoMode } from "@/lib/demo";

interface Props {
  billboard: Billboard | null;
  open: boolean;
  onOpenChange: (v: boolean) => void;
  variant?: "sheet" | "dialog";
}

function DetailImage({ billboard }: { billboard: Billboard }) {
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
  }, [billboard.creativePhoto]);

  if (!billboard.creativePhoto || failed) {
    return (
      <div className="absolute inset-0 flex items-center justify-center bg-muted text-sm text-muted-foreground">
        Brak zdjęcia nośnika
      </div>
    );
  }

  return (
    <img
      src={billboard.creativePhoto}
      alt={billboard.client ?? "Nośnik bez umowy"}
      className="h-full w-full object-cover"
      onError={() => setFailed(true)}
    />
  );
}

export function BillboardDetailPanel({ billboard, open, onOpenChange, variant = "sheet" }: Props) {
  if (!billboard) return null;
  const expiryTime = billboard.contractEnd ? new Date(billboard.contractEnd).getTime() : NaN;
  const days =
    Number.isFinite(expiryTime) && !billboard.expiryUnknown
      ? Math.ceil((expiryTime - Date.now()) / (1000 * 60 * 60 * 24))
      : null;
  const totalDays =
    billboard.contractStart && billboard.contractEnd
      ? Math.max(
          1,
          Math.ceil(
            (new Date(billboard.contractEnd).getTime() -
              new Date(billboard.contractStart).getTime()) /
              (1000 * 60 * 60 * 24),
          ),
        )
      : 365;
  const progress = days !== null ? Math.max(0, Math.min(100, (days / totalDays) * 100)) : 0;
  const panoramaUrl = streetViewUrl(billboard.lat, billboard.lng, billboard.coordinateSource);

  const content = (
    <div className="flex h-full flex-col">
      <div className="relative h-44 w-full overflow-hidden bg-muted">
        <DetailImage billboard={billboard} />
        {billboard.creativePhoto && (
          <div className="absolute inset-0 bg-gradient-to-t from-black/70 via-black/20 to-transparent" />
        )}
        <div className="absolute bottom-3 left-4 right-4 rounded-md bg-black/60 px-3 py-2">
          <StatusBadge status={billboard.status} className="bg-white/90 backdrop-blur" />
          <h2 className="mt-2 text-lg font-semibold text-white">
            {billboard.code} · {billboard.type}
          </h2>
          <p className="text-sm text-white/85">{billboard.client ?? "Brak klienta"}</p>
        </div>
      </div>

      <div className="flex-1 space-y-5 overflow-y-auto p-5">
        <div className="grid grid-cols-2 gap-3">
          <Stat
            icon={MapPin}
            label="Lokalizacja"
            value={`${billboard.city}`}
            sub={`${billboard.address}${billboard.coordinateSource === "approximate" ? " · Pozycja przybliżona" : ""}`}
          />
          <Stat icon={Ruler} label="Format" value={billboard.size} sub={billboard.type} />
          <Stat
            icon={Calendar}
            label="Najem netto / mies."
            value={
              billboard.monthlyPriceKnown === false
                ? "Niedostępna"
                : formatRent(
                    billboard.monthlyPrice,
                    billboard.currency ?? (isDemoMode() ? "PLN" : undefined),
                  )
            }
          />
        </div>

        {billboard.expiryUnknown ? (
          <div className="rounded-lg border border-dashed bg-muted/30 p-4 text-sm text-muted-foreground">
            Brak daty wygaśnięcia w pliku źródłowym — uzupełnij w imporcie lub edycji rekordu.
          </div>
        ) : billboard.contractEnd ? (
          <div className="rounded-lg border bg-card p-4">
            <div className="mb-2 flex items-center justify-between">
              <span className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
                Pozostały czas umowy
              </span>
              <span className="text-sm font-semibold tabular-nums">
                {days !== null ? (days < 0 ? "Wygasła" : `${days} dni`) : "—"}
              </span>
            </div>
            <Progress value={progress} className="h-2" />
            <div className="mt-2 flex justify-between text-[11px] text-muted-foreground">
              <span>
                {billboard.contractStart && format(new Date(billboard.contractStart), "dd.MM.yyyy")}
              </span>
              <span>{format(new Date(billboard.contractEnd), "dd.MM.yyyy")}</span>
            </div>
          </div>
        ) : null}

        {open && (
          <LocationAssessmentPanel
            key={`${billboard.id}:${billboard.lat}:${billboard.lng}`}
            contractId={billboard.id}
            exactLocation={panoramaUrl !== null}
          />
        )}

        <div className="space-y-2 rounded-lg border bg-card p-4">
          <div className="flex items-center gap-2 text-sm font-medium">
            <Camera className="h-4 w-4" />
            Street View
          </div>
          {panoramaUrl ? (
            <>
              <Button asChild variant="outline" className="w-full gap-2">
                <a href={panoramaUrl} target="_blank" rel="noopener noreferrer">
                  Otwórz w Google Street View
                  <ExternalLink className="h-4 w-4" />
                </a>
              </Button>
              <p className="text-xs text-muted-foreground">
                Link przekazuje współrzędne do Google. Dostępność i data panoramy zależą od Google;
                zdjęcie nie potwierdza aktualnej widoczności nośnika.
              </p>
            </>
          ) : (
            <p className="text-xs text-muted-foreground">
              Uzupełnij dokładne współrzędne nośnika. Przybliżona pozycja na mapie nie wystarcza do
              Street View.
            </p>
          )}
        </div>

        <div className="grid grid-cols-1 gap-2">
          <Button asChild className="w-full justify-start gap-2" variant="default">
            <Link to="/contracts">
              <FileText className="h-4 w-4" />
              Otwórz umowy
              <ExternalLink className="ml-auto h-4 w-4" />
            </Link>
          </Button>
        </div>
      </div>
    </div>
  );

  if (variant === "dialog") {
    return (
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent className="z-[1200] max-h-[90vh] overflow-y-auto p-0 sm:max-w-xl">
          <DialogHeader className="sr-only">
            <DialogTitle>{billboard.code}</DialogTitle>
          </DialogHeader>
          {content}
        </DialogContent>
      </Dialog>
    );
  }

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="right" className="w-full p-0 sm:max-w-md">
        <SheetHeader className="sr-only">
          <SheetTitle>{billboard.code}</SheetTitle>
        </SheetHeader>
        {content}
      </SheetContent>
    </Sheet>
  );
}

function Stat({
  icon: Icon,
  label,
  value,
  sub,
}: {
  icon: React.ComponentType<{ className?: string }>;
  label: string;
  value: string;
  sub?: string;
}) {
  return (
    <div className="rounded-lg border bg-card p-3">
      <div className="flex items-center gap-1.5 text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
        <Icon className="h-3.5 w-3.5" />
        {label}
      </div>
      <div className="mt-1 text-sm font-semibold leading-tight">{value}</div>
      {sub && <div className="text-[11px] text-muted-foreground">{sub}</div>}
    </div>
  );
}
