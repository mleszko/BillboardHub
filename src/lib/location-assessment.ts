import { z } from "zod";

export const locationAssessmentSchema = z
  .object({
    status: z.enum(["not_generated", "pending", "ready", "failed"]),
    stale: z.boolean(),
    generated_at: z.string().nullable(),
    model: z.string().nullable(),
    method_version: z.string().nullable(),
    daily_impressions_low: z.number().finite().nonnegative().nullable(),
    daily_impressions_high: z.number().finite().nonnegative().nullable(),
    location_score: z.number().finite().min(0).max(100).nullable(),
    reasoning: z.string().nullable(),
    assumptions: z.array(z.string()),
    missing_data: z.array(z.string()),
    error_message: z.string().nullable(),
    currency: z.string(),
    monthly_rent_net: z.number().finite().nullable(),
    rent_per_thousand_low: z.number().finite().nonnegative().nullable(),
    rent_per_thousand_high: z.number().finite().nonnegative().nullable(),
  })
  .superRefine((value, ctx) => {
    const { daily_impressions_low: low, daily_impressions_high: high } = value;
    if ((low === null) !== (high === null) || (low !== null && high !== null && low > high)) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        message: "Nieprawidłowy zakres oceny lokalizacji.",
      });
    }
    if (
      value.rent_per_thousand_low !== null &&
      value.rent_per_thousand_high !== null &&
      value.rent_per_thousand_low > value.rent_per_thousand_high
    ) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        message: "Nieprawidłowy zakres kosztu najmu.",
      });
    }
  });

export type LocationAssessment = z.infer<typeof locationAssessmentSchema>;

export type LocationAssessmentSummary = Pick<
  LocationAssessment,
  "status" | "stale" | "daily_impressions_low" | "daily_impressions_high" | "location_score"
>;

export function impressionScenarioPoint(low: number | null, high: number | null): number | null {
  if (low === null || high === null) return null;
  return Math.round(low / 2 + high / 2);
}

export function formatRent(value: number, currency: string | undefined): string {
  const resolvedCurrency = currency?.trim() || "PLN";
  if (!/^[A-Z]{3}$/.test(resolvedCurrency)) {
    return `${value.toLocaleString("pl-PL")} (waluta nieznana)`;
  }
  return new Intl.NumberFormat("pl-PL", {
    style: "currency",
    currency: resolvedCurrency,
    maximumFractionDigits: 2,
  }).format(value);
}

export function formatRentRange(low: number | null, high: number | null, currency: string): string {
  if (low !== null && high !== null) {
    return `${formatRent(low, currency)} – ${formatRent(high, currency)}`;
  }
  if (low !== null) return `Co najmniej ${formatRent(low, currency)}`;
  if (high !== null) return `Co najwyżej ${formatRent(high, currency)}`;
  return "Za mało danych";
}
