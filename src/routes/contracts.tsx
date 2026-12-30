import { createFileRoute, Link } from "@tanstack/react-router";
import {
  ContractFormDialog,
  apiContractToFormValues,
  billboardToFormValues,
  type ContractFormValues,
} from "@/components/ContractFormDialog";
import { AppShell } from "@/components/AppShell";
import { Card, CardContent } from "@/components/ui/card";
import { formatPLN, type Billboard } from "@/lib/mock-data";
import { StatusBadge } from "@/components/StatusBadge";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Search, FileSignature, Send, Eye, Trash2, Plus, Pencil } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { Progress } from "@/components/ui/progress";
import { format } from "date-fns";
import { isDemoMode } from "@/lib/demo";
import { getBillboards, useBillboards } from "@/lib/data-store";
import { requireSessionForAppRoute } from "@/lib/require-session";
import { getBackendAuthHeaders } from "@/lib/backend-auth";
import { useOrgMembership } from "@/hooks/use-org-membership";
import { apiErrorMessage } from "@/lib/api-errors";
import { useProtectedApiReady } from "@/hooks/use-protected-api-ready";
import {
  billingMonthsCount,
  buildPaymentSchedule,
  estimatedPeriodValue,
  formatDurationPl,
} from "@/lib/contract-utils";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ScrollArea } from "@/components/ui/scroll-area";

export const Route = createFileRoute("/contracts")({
  beforeLoad: () => requireSessionForAppRoute(),
  head: () => ({
    meta: [
      { title: "Contracts — BillboardHub" },
      {
        name: "description",
        content: "Smart contract management with renewals, payments, and invoicing.",
      },
    ],
  }),
  component: ContractsPage,
});

type BackendContract = {
  id: string;
  contract_number: string | null;
  billboard_code: string | null;
  asset_name?: string | null;
  billboard_type: string | null;
  advertiser_name: string;
  investment_name?: string | null;
  property_owner_name?: string | null;
  city: string | null;
  location_address: string | null;
  latitude?: number | null;
  longitude?: number | null;
  gps_coordinates_raw?: string | null;
  surface_size?: string | null;
  start_date: string | null;
  expiry_date: string;
  expiry_unknown?: boolean;
  contract_status: string;
  monthly_rent_net: number | null;
  total_contract_value_net?: number | null;
  contact_person?: string | null;
  contact_phone?: string | null;
  contact_email?: string | null;
  notes?: string | null;
  service_provider?: string | null;
  service_date_text?: string | null;
  photo_url?: string | null;
  custom_values?: Record<string, ContractCustomValue>;
};

type ContractsResponse = {
  items: BackendContract[];
  custom_columns?: ContractCustomColumn[];
};

type ContractCustomColumn = {
  id: string;
  name: string;
  prompt_template: string;
  output_type: "text" | "number";
  is_active: boolean;
};

type ContractCustomValue = {
  status: "pending" | "computed" | "failed";
  value_text?: string | null;
  value_number?: number | null;
  error_message?: string | null;
  computed_at?: string | null;
};

type ContractRow = {
  id: string;
  code: string;
  assetName: string | null;
  client: string;
  investmentName: string | null;
  city: string;
  address: string;
  latitude: number | null;
  longitude: number | null;
  gpsCoordinatesRaw: string | null;
  size: string;
  monthlyPrice: number;
  status: "active" | "expiring_soon" | "critical" | "vacant";
  contractStart: string | null;
  contractEnd: string;
  expiryUnknown: boolean;
  lessor: string | null;
  contactPerson: string | null;
  contactPhone: string | null;
  contactEmail: string | null;
  notes: string | null;
  serviceProvider: string | null;
  serviceDateText: string | null;
  photoUrl: string | null;
  totalContractValue: number | null;
  periodEstimate: number;
  customValues: Record<string, ContractCustomValue>;
};

const API_BASE_URL =
  (import.meta.env.VITE_BACKEND_URL as string | undefined)?.replace(/\/$/, "") ||
  "http://localhost:8000";
const GLOBAL_SEARCH_KEY = "bbhub:global-search-value";

function statusFromBackend(
  contractStatus: string,
  expiryDate: string,
  expiryUnknown?: boolean,
): ContractRow["status"] {
  if (contractStatus === "terminated") return "vacant";
  if (contractStatus === "expired") return "critical";
  if (expiryUnknown) return "active";
  const d = Math.ceil((new Date(expiryDate).getTime() - Date.now()) / (1000 * 60 * 60 * 24));
  if (d <= 30) return "critical";
  if (d <= 60) return "expiring_soon";
  return "active";
}

function rowMatchesQuery(row: ContractRow, ql: string): boolean {
  if (!ql) return true;
  const customHay = Object.values(row.customValues)
    .map((value) => {
      if (value.status === "computed") {
        if (typeof value.value_number === "number") return value.value_number.toString();
        return value.value_text || "";
      }
      return value.error_message || value.status;
    })
    .join(" ");
  const hay = [
    row.code,
    row.assetName,
    row.client,
    row.investmentName,
    row.city,
    row.address,
    row.gpsCoordinatesRaw,
    row.size,
    row.lessor,
    row.contactPerson,
    row.contactPhone,
    row.contactEmail,
    row.notes,
    row.serviceProvider,
    row.serviceDateText,
    customHay,
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  return hay.includes(ql);
}

function ContractDetailDialog({
  row,
  open,
  onOpenChange,
  canEdit,
  onEditRequest,
  onDeletePhoto,
  deletingPhoto,
}: {
  row: ContractRow | null;
  open: boolean;
  onOpenChange: (v: boolean) => void;
  canEdit?: boolean;
  onEditRequest?: () => void;
  onDeletePhoto?: () => void;
  deletingPhoto?: boolean;
}) {
  if (!row) return null;
  const months = row.expiryUnknown ? 0 : billingMonthsCount(row.contractStart, row.contractEnd);
  const schedule = buildPaymentSchedule(row.contractStart, row.contractEnd, row.monthlyPrice);
  const scheduleTotal = schedule.reduce((s, m) => s + m.amount, 0);
  const usesStoredTotal = row.totalContractValue != null && row.totalContractValue > 0;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[min(90vh,720px)] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="font-mono text-base">{row.code}</DialogTitle>
          <p className="text-sm text-muted-foreground">{row.client}</p>
        </DialogHeader>
        <div className="space-y-4 text-sm">
          <dl className="grid grid-cols-[8.5rem_1fr] gap-x-2 gap-y-2">
            <dt className="text-muted-foreground">Lokalizacja</dt>
            <dd>
              {row.city} · {row.address}
            </dd>
            <dt className="text-muted-foreground">Nazwa nośnika</dt>
            <dd>{row.assetName || "—"}</dd>
            <dt className="text-muted-foreground">Inwestycja</dt>
            <dd>{row.investmentName || "—"}</dd>
            <dt className="text-muted-foreground">GPS</dt>
            <dd className="space-y-0.5">
              <div>
                {row.latitude != null && row.longitude != null
                  ? `${row.latitude.toFixed(6)}, ${row.longitude.toFixed(6)}`
                  : "—"}
              </div>
              {row.gpsCoordinatesRaw ? (
                <a
                  href={row.gpsCoordinatesRaw}
                  target="_blank"
                  rel="noreferrer"
                  className="text-xs text-primary underline underline-offset-2"
                >
                  Otwórz link maps.app.goo.gl
                </a>
              ) : null}
            </dd>
            <dt className="text-muted-foreground">Powierzchnia</dt>
            <dd>{row.size}</dd>
            <dt className="text-muted-foreground">Wynajmujący</dt>
            <dd>{row.lessor || "—"}</dd>
            <dt className="text-muted-foreground">Firma przeklejająca</dt>
            <dd className="whitespace-pre-wrap">{row.serviceProvider || "—"}</dd>
            <dt className="text-muted-foreground">Data przeklejenia</dt>
            <dd className="whitespace-pre-wrap">{row.serviceDateText || "—"}</dd>
            <dt className="text-muted-foreground">Kontakt</dt>
            <dd className="space-y-0.5">
              {row.contactPerson && <div>{row.contactPerson}</div>}
              {row.contactPhone && <div>{row.contactPhone}</div>}
              {row.contactEmail && <div>{row.contactEmail}</div>}
              {!row.contactPerson && !row.contactPhone && !row.contactEmail ? "—" : null}
            </dd>
            <dt className="text-muted-foreground">Okres umowy</dt>
            <dd>
              {row.expiryUnknown ? (
                <span className="text-muted-foreground">
                  Brak daty wygaśnięcia w pliku źródłowym — dodaj kolumnę z datą w imporcie lub
                  uzupełnij ręcznie.
                </span>
              ) : row.contractStart ? (
                <>
                  {format(new Date(row.contractStart), "dd.MM.yyyy")} –{" "}
                  {format(new Date(row.contractEnd), "dd.MM.yyyy")}
                  <span className="text-muted-foreground"> · {formatDurationPl(months)}</span>
                </>
              ) : (
                <>
                  do {format(new Date(row.contractEnd), "dd.MM.yyyy")}
                  <span className="text-muted-foreground"> · {formatDurationPl(months)}</span>
                </>
              )}
            </dd>
            <dt className="text-muted-foreground">Czynsz / mc</dt>
            <dd className="font-semibold tabular-nums">{formatPLN(row.monthlyPrice)}</dd>
            <dt className="text-muted-foreground">Wartość okresu</dt>
            <dd className="font-semibold tabular-nums">
              {formatPLN(row.periodEstimate)}
              {usesStoredTotal ? (
                <span className="ml-1 text-xs font-normal text-muted-foreground">(z umowy)</span>
              ) : row.contractStart ? (
                <span className="ml-1 text-xs font-normal text-muted-foreground">
                  (szac. z miesięcy × czynsz)
                </span>
              ) : (
                <span className="ml-1 text-xs font-normal text-muted-foreground">
                  (brak daty startu — uzupełnij w imporcie)
                </span>
              )}
            </dd>
            <dt className="text-muted-foreground">Uwagi</dt>
            <dd className="whitespace-pre-wrap text-muted-foreground">{row.notes || "—"}</dd>
          </dl>
          {row.photoUrl ? (
            <div className="space-y-2">
              <div className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                Zdjęcie nośnika
              </div>
              <img
                src={row.photoUrl}
                alt={`Zdjęcie billboardu ${row.code}`}
                className="max-h-56 rounded-md border object-cover"
              />
              {onDeletePhoto ? (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="gap-1.5 text-destructive hover:bg-destructive/10 hover:text-destructive"
                  onClick={onDeletePhoto}
                  disabled={deletingPhoto}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  {deletingPhoto ? "Usuwanie zdjęcia..." : "Usuń zdjęcie"}
                </Button>
              ) : null}
            </div>
          ) : null}

          <div>
            <div className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
              Harmonogram płatności (równy czynsz miesięczny)
            </div>
            {schedule.length === 0 ? (
              <p className="text-xs text-muted-foreground">
                Uzupełnij datę rozpoczęcia i czynsz, aby zobaczyć podział na miesiące.
              </p>
            ) : (
              <>
                <ScrollArea className="h-48 rounded-md border">
                  <div className="grid grid-cols-2 gap-x-3 gap-y-1 p-3 text-xs sm:grid-cols-3">
                    {schedule.map((m) => (
                      <div key={m.key} className="flex flex-col rounded bg-muted/40 px-2 py-1.5">
                        <span className="capitalize text-muted-foreground">{m.label}</span>
                        <span className="font-semibold tabular-nums">{formatPLN(m.amount)}</span>
                      </div>
                    ))}
                  </div>
                </ScrollArea>
                <p className="mt-1 text-[11px] text-muted-foreground">
                  Suma z siatki: {formatPLN(scheduleTotal)}
                  {usesStoredTotal &&
                  Math.abs(scheduleTotal - (row.totalContractValue ?? 0)) > 1 ? (
                    <span>
                      {" "}
                      — różni się od wartości z umowy ({formatPLN(row.totalContractValue ?? 0)}).
                    </span>
                  ) : null}
                </p>
              </>
            )}
          </div>

          {canEdit && onEditRequest ? (
            <div className="flex flex-wrap justify-end gap-2 border-t pt-4">
              <Button
                type="button"
                variant="outline"
                className="gap-1.5"
                onClick={() => {
                  onOpenChange(false);
                  onEditRequest();
                }}
              >
                <Pencil className="h-3.5 w-3.5" />
                Edytuj umowę
              </Button>
            </div>
          ) : null}
        </div>
      </DialogContent>
    </Dialog>
  );
}

function ContractsPage() {
  const [demo, setDemo] = useState(false);
  const [backendRows, setBackendRows] = useState<ContractRow[]>([]);
  const [backendRawItems, setBackendRawItems] = useState<BackendContract[]>([]);
  const [customColumns, setCustomColumns] = useState<ContractCustomColumn[]>([]);
  const [ready, setReady] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [city, setCity] = useState<string>("all");
  const [client, setClient] = useState<string>("all");
  const [status, setStatus] = useState<string>("all");
  const [detailRow, setDetailRow] = useState<ContractRow | null>(null);
  const [deleteRow, setDeleteRow] = useState<ContractRow | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteAllOpen, setDeleteAllOpen] = useState(false);
  const [deleteAllBusy, setDeleteAllBusy] = useState(false);
  const [deletePhotoBusy, setDeletePhotoBusy] = useState(false);
  const [contractDialogOpen, setContractDialogOpen] = useState(false);
  const [contractDialogMode, setContractDialogMode] = useState<"create" | "edit">("create");
  const [contractDialogInitial, setContractDialogInitial] = useState<ContractFormValues | null>(
    null,
  );
  const [customDialogOpen, setCustomDialogOpen] = useState(false);
  const [customCreateBusy, setCustomCreateBusy] = useState(false);
  const [customName, setCustomName] = useState("");
  const [customPrompt, setCustomPrompt] = useState("");
  const [customOutputType, setCustomOutputType] = useState<"text" | "number">("text");
  const { data: demoBillboardRows } = useBillboards();
  const { canWrite, isAdmin } = useOrgMembership();
  const protectedApiReady = useProtectedApiReady();

  useEffect(() => {
    setDemo(isDemoMode());
  }, []);

  useEffect(() => {
    if (typeof window !== "undefined") {
      setQ(window.sessionStorage.getItem(GLOBAL_SEARCH_KEY) || "");
    }
    const handler = (event: Event) => {
      const custom = event as CustomEvent<string>;
      setQ(custom.detail || "");
    };
    window.addEventListener("bbhub:global-search", handler as EventListener);
    return () => window.removeEventListener("bbhub:global-search", handler as EventListener);
  }, []);

  const reloadBackendRows = useCallback(async () => {
    if (demo || !protectedApiReady) return;
    try {
      setLoadError(null);
      const response = await fetch(`${API_BASE_URL}/contracts`, {
        headers: await getBackendAuthHeaders(),
      });
      if (!response.ok) {
        throw new Error(await apiErrorMessage(response, "Nie udało się pobrać kontraktów."));
      }
      const payload = (await response.json()) as ContractsResponse;
      const items = payload.items ?? [];
      const columns = (payload.custom_columns ?? []).filter((column) => column.is_active);
      setBackendRawItems(items);
      setCustomColumns(columns);
      const monthly = (item: BackendContract) => item.monthly_rent_net || 0;
      const mapped: ContractRow[] = items.map((item) => ({
        id: item.id,
        code:
          item.asset_name ||
          item.billboard_code ||
          item.contract_number ||
          `CTR-${item.id.slice(0, 8).toUpperCase()}`,
        assetName: item.asset_name?.trim() || null,
        client: item.advertiser_name,
        investmentName: item.investment_name?.trim() || null,
        city: item.city || "—",
        address: item.location_address || "—",
        latitude: typeof item.latitude === "number" ? item.latitude : null,
        longitude: typeof item.longitude === "number" ? item.longitude : null,
        gpsCoordinatesRaw: item.gps_coordinates_raw?.trim() || null,
        size: item.surface_size?.trim() || "—",
        monthlyPrice: monthly(item),
        status: statusFromBackend(item.contract_status, item.expiry_date, item.expiry_unknown),
        contractStart: item.start_date,
        contractEnd: item.expiry_date,
        expiryUnknown: Boolean(item.expiry_unknown),
        lessor: item.property_owner_name?.trim() || null,
        contactPerson: item.contact_person?.trim() || null,
        contactPhone: item.contact_phone?.trim() || null,
        contactEmail: item.contact_email?.trim() || null,
        notes: item.notes?.trim() || null,
        serviceProvider: item.service_provider ?? null,
        serviceDateText: item.service_date_text ?? null,
        photoUrl: item.photo_url?.trim() || null,
        totalContractValue: item.total_contract_value_net ?? null,
        customValues: item.custom_values ?? {},
        periodEstimate: estimatedPeriodValue(
          monthly(item),
          item.start_date,
          item.expiry_date,
          item.total_contract_value_net,
          item.expiry_unknown,
        ),
      }));
      setBackendRows(mapped);
    } catch (err) {
      setBackendRows([]);
      setBackendRawItems([]);
      setCustomColumns([]);
      setLoadError(err instanceof Error ? err.message : "Błąd ładowania kontraktów.");
    } finally {
      setReady(true);
    }
  }, [demo, protectedApiReady]);

  useEffect(() => {
    if (demo) {
      setReady(true);
      return;
    }
    if (!protectedApiReady) {
      setReady(false);
      return;
    }
    void reloadBackendRows();
  }, [demo, protectedApiReady, reloadBackendRows]);

  const confirmDeleteContract = useCallback(async () => {
    if (!deleteRow || demo) return;
    setDeleteBusy(true);
    try {
      const response = await fetch(`${API_BASE_URL}/contracts/${deleteRow.id}`, {
        method: "DELETE",
        headers: await getBackendAuthHeaders(),
      });
      if (!response.ok) {
        throw new Error(await apiErrorMessage(response, "Nie udało się usunąć umowy."));
      }
      toast.success("Umowa została usunięta.");
      const removedId = deleteRow.id;
      setDeleteRow(null);
      setDetailRow((r) => (r?.id === removedId ? null : r));
      await reloadBackendRows();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Błąd usuwania.");
    } finally {
      setDeleteBusy(false);
    }
  }, [deleteRow, demo, reloadBackendRows]);

  const confirmDeleteAllContracts = useCallback(async () => {
    if (demo) return;
    setDeleteAllBusy(true);
    try {
      const response = await fetch(`${API_BASE_URL}/contracts`, {
        method: "DELETE",
        headers: await getBackendAuthHeaders(),
      });
      if (!response.ok) {
        throw new Error(
          await apiErrorMessage(response, "Nie udało się usunąć wszystkich billboardów."),
        );
      }
      toast.success("Usunięto wszystkie billboardy.");
      setDeleteAllOpen(false);
      setDetailRow(null);
      setDeleteRow(null);
      await reloadBackendRows();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Błąd usuwania.");
    } finally {
      setDeleteAllBusy(false);
    }
  }, [demo, reloadBackendRows]);

  const deletePhotoFromContract = useCallback(async () => {
    if (demo || !detailRow || !detailRow.photoUrl) return;
    setDeletePhotoBusy(true);
    try {
      const response = await fetch(`${API_BASE_URL}/contracts/${detailRow.id}/photo`, {
        method: "DELETE",
        headers: await getBackendAuthHeaders(),
      });
      if (!response.ok) {
        throw new Error(await apiErrorMessage(response, "Nie udało się usunąć zdjęcia."));
      }
      toast.success("Zdjęcie zostało usunięte.");
      setDetailRow((current) => (current ? { ...current, photoUrl: null } : null));
      await reloadBackendRows();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Błąd usuwania zdjęcia.");
    } finally {
      setDeletePhotoBusy(false);
    }
  }, [demo, detailRow, reloadBackendRows]);

  const openNewContract = () => {
    setContractDialogMode("create");
    setContractDialogInitial(null);
    setContractDialogOpen(true);
  };

  // Demo: only locally added rows. Backend: organization members/admins (viewer is read-only).
  const rowIsEditable = (row: ContractRow) => (demo ? row.id.startsWith("local-") : canWrite);

  const openEditContract = (row: ContractRow) => {
    if (!rowIsEditable(row)) {
      toast.info("W trybie demo edycja dotyczy tylko wpisów dodanych ręcznie (Nowy billboard).");
      return;
    }
    if (demo) {
      const b = getBillboards().find((x) => x.id === row.id);
      if (!b) return;
      setContractDialogMode("edit");
      setContractDialogInitial(billboardToFormValues(b));
      setContractDialogOpen(true);
      setDetailRow(null);
      return;
    }
    const raw = backendRawItems.find((x) => x.id === row.id);
    if (!raw) return;
    setContractDialogMode("edit");
    setContractDialogInitial(apiContractToFormValues(raw));
    setContractDialogOpen(true);
    setDetailRow(null);
  };

  const sourceRows = useMemo<ContractRow[]>(
    () =>
      demo
        ? demoBillboardRows
            .filter((b: Billboard) => Boolean(b.client && b.contractEnd))
            .map((b) => {
              const end = b.contractEnd || new Date().toISOString();
              const start = b.contractStart ?? null;
              return {
                id: b.id,
                code: b.code,
                assetName: null,
                client: b.client || "—",
                investmentName: null,
                city: b.city,
                address: b.address,
                latitude: b.lat,
                longitude: b.lng,
                gpsCoordinatesRaw: null,
                size: b.size,
                monthlyPrice: b.monthlyPrice,
                status: b.status,
                contractStart: start,
                contractEnd: end,
                expiryUnknown: Boolean(b.expiryUnknown),
                lessor: null,
                contactPerson: null,
                contactPhone: null,
                contactEmail: null,
                notes: null,
                serviceProvider: null,
                serviceDateText: null,
                photoUrl: b.creativePhoto || null,
                totalContractValue: null,
                customValues: {},
                periodEstimate: estimatedPeriodValue(
                  b.monthlyPrice,
                  start,
                  end,
                  null,
                  Boolean(b.expiryUnknown),
                ),
              };
            })
        : backendRows,
    [demo, backendRows, demoBillboardRows],
  );

  const cityOptions = useMemo(
    () => Array.from(new Set(sourceRows.map((r) => r.city))).sort(),
    [sourceRows],
  );
  const clientOptions = useMemo(
    () => Array.from(new Set(sourceRows.map((r) => r.client))).sort(),
    [sourceRows],
  );

  const rows = useMemo(() => {
    const ql = q.toLowerCase().trim();
    return sourceRows.filter((b) => {
      if (city !== "all" && b.city !== city) return false;
      if (client !== "all" && b.client !== client) return false;
      if (status !== "all" && b.status !== status) return false;
      return rowMatchesQuery(b, ql);
    });
  }, [sourceRows, q, city, client, status]);

  const renderCustomValue = useCallback((row: ContractRow, column: ContractCustomColumn) => {
    const value = row.customValues[column.id];
    if (!value) {
      return <span className="text-muted-foreground">—</span>;
    }
    if (value.status === "pending") {
      return <span className="text-muted-foreground">w trakcie</span>;
    }
    if (value.status === "failed") {
      return (
        <span className="text-destructive" title={value.error_message || "Błąd obliczania"}>
          błąd
        </span>
      );
    }
    if (typeof value.value_number === "number") {
      return <span className="tabular-nums">{value.value_number.toLocaleString("pl-PL")}</span>;
    }
    return <span>{value.value_text || "—"}</span>;
  }, []);

  const openCustomColumnDialog = () => {
    setCustomName("");
    setCustomPrompt("");
    setCustomOutputType("text");
    setCustomDialogOpen(true);
  };

  const createCustomColumn = useCallback(async () => {
    if (demo) return;
    const headers = await getBackendAuthHeaders();
    const name = customName.trim();
    const prompt = customPrompt.trim();
    if (!name || !prompt) {
      toast.error("Uzupełnij nazwę kolumny i prompt.");
      return;
    }
    setCustomCreateBusy(true);
    try {
      const response = await fetch(`${API_BASE_URL}/contracts/custom-columns`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...headers,
        },
        body: JSON.stringify({
          name,
          prompt_template: prompt,
          output_type: customOutputType,
        }),
      });
      if (!response.ok) {
        throw new Error(await apiErrorMessage(response, "Nie udało się utworzyć kolumny AI."));
      }
      toast.success("Kolumna AI została utworzona. Trwa obliczanie wartości.");
      setCustomDialogOpen(false);
      await reloadBackendRows();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Błąd tworzenia kolumny AI.");
    } finally {
      setCustomCreateBusy(false);
    }
  }, [customName, customOutputType, customPrompt, demo, reloadBackendRows]);

  const viewTotals = useMemo(() => {
    const sumMonthly = rows.reduce((s, r) => s + r.monthlyPrice, 0);
    const sumPeriod = rows.reduce((s, r) => s + r.periodEstimate, 0);
    return { sumMonthly, sumPeriod, count: rows.length };
  }, [rows]);

  return (
    <AppShell
      title="Contracts"
      subtitle={`${viewTotals.count} w widoku · ${sourceRows.length} łącznie w portfelu`}
      actions={
        <div className="flex flex-wrap items-center gap-2">
          {(demo || canWrite) && (
            <Button size="sm" className="gap-1.5" onClick={openNewContract}>
              <Plus className="h-4 w-4" />
              <span className="hidden sm:inline">Nowy billboard</span>
            </Button>
          )}
          {(demo || canWrite) && (
            <Button asChild size="sm" variant="outline" className="gap-1.5">
              <Link to="/import">
                <span className="hidden sm:inline">Importuj Excel</span>
                <span className="sm:hidden">Import</span>
              </Link>
            </Button>
          )}
          {!demo && canWrite && (
            <Button
              size="sm"
              variant="outline"
              className="gap-1.5"
              onClick={openCustomColumnDialog}
            >
              <Plus className="h-4 w-4" />
              <span className="hidden sm:inline">Nowa kolumna AI</span>
              <span className="sm:hidden">Kolumna AI</span>
            </Button>
          )}
          {!demo && isAdmin && (
            <Button
              size="sm"
              variant="destructive"
              className="gap-1.5"
              onClick={() => setDeleteAllOpen(true)}
            >
              <Trash2 className="h-4 w-4" />
              <span className="hidden sm:inline">Usuń wszystkie billboardy</span>
              <span className="sm:hidden">Usuń wszystkie</span>
            </Button>
          )}
        </div>
      }
    >
      <div className="space-y-4 p-3 md:p-6">
        <ContractDetailDialog
          row={detailRow}
          open={detailRow != null}
          onOpenChange={(o) => {
            if (!o) setDetailRow(null);
          }}
          canEdit={detailRow != null && rowIsEditable(detailRow)}
          onEditRequest={detailRow ? () => openEditContract(detailRow) : undefined}
          onDeletePhoto={
            !demo && canWrite && detailRow?.photoUrl
              ? () => void deletePhotoFromContract()
              : undefined
          }
          deletingPhoto={deletePhotoBusy}
        />

        <ContractFormDialog
          open={contractDialogOpen}
          onOpenChange={setContractDialogOpen}
          mode={contractDialogMode}
          demo={demo}
          apiBaseUrl={API_BASE_URL}
          initial={contractDialogInitial}
          onSaved={() => void reloadBackendRows()}
        />

        <Dialog
          open={customDialogOpen}
          onOpenChange={(open) => {
            if (!open && !customCreateBusy) setCustomDialogOpen(false);
          }}
        >
          <DialogContent className="sm:max-w-lg">
            <DialogHeader>
              <DialogTitle>Nowa kolumna AI</DialogTitle>
              <p className="text-sm text-muted-foreground">
                Wynik będzie obliczany dla każdej umowy i widoczny tylko na liście contracts.
              </p>
            </DialogHeader>
            <div className="space-y-3">
              <div className="space-y-1.5">
                <label className="text-sm font-medium text-foreground" htmlFor="custom-column-name">
                  Nazwa kolumny
                </label>
                <Input
                  id="custom-column-name"
                  value={customName}
                  onChange={(e) => setCustomName(e.target.value)}
                  placeholder="np. Potencjał widoczności"
                  disabled={customCreateBusy}
                />
              </div>
              <div className="space-y-1.5">
                <label
                  className="text-sm font-medium text-foreground"
                  htmlFor="custom-column-output-type"
                >
                  Typ wyniku
                </label>
                <Select
                  value={customOutputType}
                  onValueChange={(value) => setCustomOutputType(value as "text" | "number")}
                >
                  <SelectTrigger id="custom-column-output-type">
                    <SelectValue placeholder="Typ wyniku" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="text">Tekst</SelectItem>
                    <SelectItem value="number">Liczba</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-1.5">
                <label
                  className="text-sm font-medium text-foreground"
                  htmlFor="custom-column-prompt"
                >
                  Instrukcja dla AI
                </label>
                <textarea
                  id="custom-column-prompt"
                  className="min-h-28 w-full rounded-md border bg-background px-3 py-2 text-sm"
                  value={customPrompt}
                  onChange={(e) => setCustomPrompt(e.target.value)}
                  placeholder="np. Oceń wartość lokalizacji w skali 1-10 na bazie miasta, typu nośnika i czynszu."
                  disabled={customCreateBusy}
                />
              </div>
              <div className="flex justify-end gap-2 border-t pt-3">
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => setCustomDialogOpen(false)}
                  disabled={customCreateBusy}
                >
                  Anuluj
                </Button>
                <Button
                  type="button"
                  onClick={() => void createCustomColumn()}
                  disabled={customCreateBusy}
                >
                  {customCreateBusy ? "Tworzenie…" : "Utwórz kolumnę"}
                </Button>
              </div>
            </div>
          </DialogContent>
        </Dialog>

        <AlertDialog
          open={deleteRow != null}
          onOpenChange={(open) => {
            if (!open && !deleteBusy) setDeleteRow(null);
          }}
        >
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>Usunąć umowę z portfela?</AlertDialogTitle>
              <AlertDialogDescription>
                {deleteRow ? (
                  <>
                    <span className="font-medium text-foreground">{deleteRow.code}</span> —{" "}
                    {deleteRow.client}. Tej operacji nie można cofnąć.
                  </>
                ) : null}
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel disabled={deleteBusy}>Anuluj</AlertDialogCancel>
              <Button
                variant="destructive"
                disabled={deleteBusy}
                onClick={() => void confirmDeleteContract()}
              >
                {deleteBusy ? "Usuwanie…" : "Usuń"}
              </Button>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>

        <AlertDialog
          open={deleteAllOpen}
          onOpenChange={(open) => {
            if (!open && !deleteAllBusy) setDeleteAllOpen(false);
          }}
        >
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>Usunąć wszystkie billboardy?</AlertDialogTitle>
              <AlertDialogDescription>
                Ta operacja usunie wszystkie kontrakty z Twojego portfela i nie można jej cofnąć.
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel disabled={deleteAllBusy}>Anuluj</AlertDialogCancel>
              <Button
                variant="destructive"
                disabled={deleteAllBusy}
                onClick={() => void confirmDeleteAllContracts()}
              >
                {deleteAllBusy ? "Usuwanie…" : "Usuń wszystko"}
              </Button>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>

        {!demo && loadError && (
          <Card className="border-destructive/30 bg-destructive/5">
            <CardContent className="p-4 text-sm text-destructive">{loadError}</CardContent>
          </Card>
        )}
        {!ready && (
          <Card>
            <CardContent className="p-4 text-sm text-muted-foreground">
              Ładowanie kontraktów...
            </CardContent>
          </Card>
        )}

        <Card>
          <CardContent className="flex flex-col gap-3 p-4 lg:flex-row lg:items-center">
            <div className="relative max-w-sm flex-1">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
              <Input
                placeholder="Szukaj: kod, klient, miasto, wynajmujący, kontakt, uwagi…"
                className="pl-9"
                value={q}
                onChange={(e) => {
                  const value = e.target.value;
                  setQ(value);
                  window.sessionStorage.setItem(GLOBAL_SEARCH_KEY, value);
                }}
              />
            </div>
            <div className="grid grid-cols-3 gap-2 lg:flex lg:flex-1 lg:justify-end">
              <Select value={city} onValueChange={setCity}>
                <SelectTrigger className="w-full lg:w-40">
                  <SelectValue placeholder="Miasto" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">Wszystkie miasta</SelectItem>
                  {cityOptions.map((c) => (
                    <SelectItem key={c} value={c}>
                      {c}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Select value={client} onValueChange={setClient}>
                <SelectTrigger className="w-full lg:w-44">
                  <SelectValue placeholder="Klient" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">Wszyscy klienci</SelectItem>
                  {clientOptions.map((c) => (
                    <SelectItem key={c} value={c}>
                      {c}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Select value={status} onValueChange={setStatus}>
                <SelectTrigger className="w-full lg:w-44">
                  <SelectValue placeholder="Status" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">Wszystkie statusy</SelectItem>
                  <SelectItem value="active">Aktywne</SelectItem>
                  <SelectItem value="expiring_soon">Wygasające &lt; 60d</SelectItem>
                  <SelectItem value="critical">Krytyczne</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </CardContent>
        </Card>

        <Card className="border-primary/20 bg-primary/5">
          <CardContent className="flex flex-col gap-1 p-4 text-sm sm:flex-row sm:flex-wrap sm:items-center sm:gap-6">
            <div>
              <span className="text-muted-foreground">Umowy w widoku:</span>{" "}
              <strong>{viewTotals.count}</strong>
            </div>
            <div>
              <span className="text-muted-foreground">Suma czynszu mies.:</span>{" "}
              <strong className="tabular-nums">{formatPLN(viewTotals.sumMonthly)}</strong>
            </div>
            <div>
              <span className="text-muted-foreground">Suma wartości okresu:</span>{" "}
              <strong className="tabular-nums">{formatPLN(viewTotals.sumPeriod)}</strong>
              <span className="ml-1 text-xs text-muted-foreground">
                (z umowy lub miesiące × czynsz)
              </span>
            </div>
          </CardContent>
        </Card>

        <div className="space-y-2 md:hidden">
          {rows.map((b) => {
            const d = b.expiryUnknown
              ? null
              : Math.ceil((new Date(b.contractEnd).getTime() - Date.now()) / (1000 * 60 * 60 * 24));
            const total = 365;
            const progress = d == null ? 0 : Math.max(0, Math.min(100, (d / total) * 100));
            return (
              <Card key={b.id}>
                <CardContent className="space-y-3 p-4">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="font-mono text-[11px] text-muted-foreground">{b.code}</div>
                      <div className="font-semibold leading-tight">{b.client}</div>
                      <div className="truncate text-xs text-muted-foreground">
                        {b.city} · {b.address}
                      </div>
                      <div className="text-[11px] text-muted-foreground">Format: {b.size}</div>
                    </div>
                    <StatusBadge status={b.status} />
                  </div>
                  <div>
                    {!demo && (
                      <div className="space-y-1 text-xs">
                        <div>
                          Firma przeklejająca:{" "}
                          <span className="whitespace-pre-wrap">{b.serviceProvider || "—"}</span>
                        </div>
                        <div>
                          Data przeklejenia:{" "}
                          <span className="whitespace-pre-wrap">{b.serviceDateText || "—"}</span>
                        </div>
                      </div>
                    )}
                    <div className="mb-1 flex justify-between text-xs">
                      <span className="text-muted-foreground">Pozostało</span>
                      <span className="font-semibold">
                        {b.expiryUnknown
                          ? "brak daty końca"
                          : d != null && d < 0
                            ? "wygasła"
                            : `${d} dni`}
                      </span>
                    </div>
                    {!b.expiryUnknown ? <Progress value={progress} className="h-1.5" /> : null}
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-3">
                    <div className="text-sm font-semibold tabular-nums">
                      {formatPLN(b.monthlyPrice)}/mc
                    </div>
                    <div className="text-xs text-muted-foreground tabular-nums">
                      okres: {formatPLN(b.periodEstimate)}
                    </div>
                    <Button
                      size="sm"
                      variant="outline"
                      className="gap-1"
                      onClick={() => setDetailRow(b)}
                    >
                      <Eye className="h-3.5 w-3.5" /> Szczegóły
                    </Button>
                    {rowIsEditable(b) && (
                      <Button
                        size="sm"
                        variant="outline"
                        className="gap-1"
                        onClick={() => openEditContract(b)}
                      >
                        <Pencil className="h-3.5 w-3.5" /> Edytuj
                      </Button>
                    )}
                    {!demo && canWrite && (
                      <Button
                        size="sm"
                        variant="outline"
                        className="gap-1 text-destructive hover:bg-destructive/10 hover:text-destructive"
                        onClick={() => setDeleteRow(b)}
                      >
                        <Trash2 className="h-3.5 w-3.5" /> Usuń
                      </Button>
                    )}
                  </div>
                </CardContent>
              </Card>
            );
          })}
        </div>

        <Card className="hidden md:block">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-muted/40 text-left text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                <tr>
                  <th className="px-4 py-3">Kod</th>
                  <th className="px-4 py-3">Klient</th>
                  <th className="px-4 py-3">Lokalizacja</th>
                  <th className="px-4 py-3">Format</th>
                  <th className="px-4 py-3">Status</th>
                  <th className="px-4 py-3 w-48">Termin</th>
                  <th className="px-4 py-3 text-right">/mc</th>
                  <th className="px-4 py-3 text-right">Okres</th>
                  {!demo && <th className="px-4 py-3">Firma przeklejająca</th>}
                  {!demo && <th className="px-4 py-3">Data przeklejenia</th>}
                  {customColumns.map((column) => (
                    <th key={column.id} className="px-4 py-3">
                      {column.name}
                    </th>
                  ))}
                  <th className="px-4 py-3 text-right">Akcje</th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {rows.map((b) => {
                  const d = b.expiryUnknown
                    ? null
                    : Math.ceil(
                        (new Date(b.contractEnd).getTime() - Date.now()) / (1000 * 60 * 60 * 24),
                      );
                  const total = 365;
                  const progress = d == null ? 0 : Math.max(0, Math.min(100, (d / total) * 100));
                  return (
                    <tr key={b.id} className="transition-colors hover:bg-accent/40">
                      <td className="px-4 py-3 font-mono text-xs font-semibold">{b.code}</td>
                      <td className="px-4 py-3">
                        <div className="font-medium">{b.client}</div>
                        <div className="text-xs text-muted-foreground">
                          {b.expiryUnknown
                            ? "brak daty końca w pliku"
                            : `do ${format(new Date(b.contractEnd), "dd.MM.yyyy")}`}
                        </div>
                      </td>
                      <td className="px-4 py-3">
                        <div className="font-medium">{b.city}</div>
                        <div className="text-xs text-muted-foreground">{b.address}</div>
                      </td>
                      <td className="px-4 py-3 text-xs text-muted-foreground">{b.size}</td>
                      <td className="px-4 py-3">
                        <StatusBadge status={b.status} />
                      </td>
                      <td className="px-4 py-3">
                        <div className="mb-1 flex justify-between text-[11px]">
                          <span className="text-muted-foreground">
                            {b.expiryUnknown ? "—" : d != null && d < 0 ? "wygasła" : `${d} dni`}
                          </span>
                        </div>
                        {!b.expiryUnknown ? <Progress value={progress} className="h-1.5" /> : null}
                      </td>
                      <td className="px-4 py-3 text-right font-semibold tabular-nums">
                        {formatPLN(b.monthlyPrice)}
                      </td>
                      <td className="px-4 py-3 text-right text-xs tabular-nums text-muted-foreground">
                        {formatPLN(b.periodEstimate)}
                      </td>
                      {!demo && (
                        <td className="whitespace-pre-wrap px-4 py-3">
                          {b.serviceProvider || "—"}
                        </td>
                      )}
                      {!demo && (
                        <td className="whitespace-pre-wrap px-4 py-3">
                          {b.serviceDateText || "—"}
                        </td>
                      )}
                      {customColumns.map((column) => (
                        <td key={column.id} className="px-4 py-3 text-xs">
                          {renderCustomValue(b, column)}
                        </td>
                      ))}
                      <td className="px-4 py-3">
                        <div className="flex justify-end gap-1">
                          <Button
                            size="sm"
                            variant="outline"
                            className="h-8 gap-1"
                            onClick={() => setDetailRow(b)}
                          >
                            <Eye className="h-3.5 w-3.5" /> Szczegóły
                          </Button>
                          {rowIsEditable(b) && (
                            <Button
                              size="sm"
                              variant="outline"
                              className="h-8 gap-1"
                              onClick={() => openEditContract(b)}
                            >
                              <Pencil className="h-3.5 w-3.5" /> Edytuj
                            </Button>
                          )}
                          {!demo && canWrite && (
                            <Button
                              size="sm"
                              variant="outline"
                              className="h-8 gap-1 text-destructive hover:bg-destructive/10 hover:text-destructive"
                              onClick={() => setDeleteRow(b)}
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </Button>
                          )}
                          <Button
                            size="sm"
                            variant="ghost"
                            className="h-8 gap-1.5"
                            disabled
                            title="Wkrótce"
                          >
                            <FileSignature className="h-3.5 w-3.5" />
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            className="h-8 gap-1.5"
                            disabled
                            title="Wkrótce"
                          >
                            <Send className="h-3.5 w-3.5" />
                          </Button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </Card>
      </div>
    </AppShell>
  );
}
