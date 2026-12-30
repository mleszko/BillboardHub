export type ServiceSummary = {
  matched: number;
  unmatched: number;
  ambiguous: number;
  invalid: number;
  conflicts: number;
  issues: Array<{ sheet: string; row: number | null; reason: string }>;
};

export type ImportExecuteResponse = {
  session_id: string;
  status: string;
  total_rows: number;
  valid_rows: number;
  invalid_rows: number;
  imported_rows: number;
  ambiguous_rows?: number;
  service_summary?: ServiceSummary | null;
};

export type ImportExecuteBatchResponse = {
  owner_user_id: string;
  total_rows: number;
  valid_rows: number;
  invalid_rows: number;
  imported_rows: number;
  ambiguous_rows?: number;
  service_summary?: ServiceSummary | null;
  sheets: Array<{ sheet_name: string; result: ImportExecuteResponse }>;
  errors_preview: unknown[];
};

export function batchImportResult(data: ImportExecuteBatchResponse): ImportExecuteResponse {
  const summaries = data.sheets.flatMap(({ result }) =>
    result.service_summary ? [result.service_summary] : [],
  );
  const serviceSummary =
    data.service_summary ??
    (summaries.length
      ? summaries.reduce<ServiceSummary>(
          (total, summary) => ({
            matched: total.matched + summary.matched,
            unmatched: total.unmatched + summary.unmatched,
            ambiguous: total.ambiguous + summary.ambiguous,
            invalid: total.invalid + summary.invalid,
            conflicts: total.conflicts + summary.conflicts,
            issues: [...total.issues, ...summary.issues],
          }),
          { matched: 0, unmatched: 0, ambiguous: 0, invalid: 0, conflicts: 0, issues: [] },
        )
      : undefined);
  return {
    session_id: "batch",
    status:
      data.sheets.length > 0 && data.sheets.every(({ result }) => result.status === "failed")
        ? "failed"
        : "completed",
    total_rows: data.total_rows,
    valid_rows: data.valid_rows,
    invalid_rows: data.invalid_rows,
    imported_rows: data.imported_rows,
    ambiguous_rows: data.ambiguous_rows,
    service_summary: serviceSummary,
  };
}
