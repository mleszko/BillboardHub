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
    for (const [low, high] of [
      [value.daily_impressions_low, value.daily_impressions_high],
      [value.rent_per_thousand_low, value.rent_per_thousand_high],
    ]) {
      if ((low === null) !== (high === null) || (low !== null && high !== null && low > high)) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          message: "Nieprawidłowy zakres oceny lokalizacji.",
        });
      }
    }
  });

export type LocationAssessment = z.infer<typeof locationAssessmentSchema>;

export function formatRent(value: number, currency: string | undefined): string {
  if (!currency || !/^[A-Z]{3}$/.test(currency)) {
    return `${value.toLocaleString("pl-PL")} (waluta nieznana)`;
  }
  return new Intl.NumberFormat("pl-PL", {
    style: "currency",
    currency,
    maximumFractionDigits: 2,
  }).format(value);
}
