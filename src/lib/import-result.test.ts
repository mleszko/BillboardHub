import { strict as assert } from "node:assert";
import { test } from "node:test";
import {
  batchImportResult,
  type ImportExecuteBatchResponse,
  type ServiceSummary,
} from "./import-result.ts";

const summary: ServiceSummary = {
  matched: 2,
  unmatched: 1,
  ambiguous: 3,
  invalid: 4,
  conflicts: 5,
  issues: [{ sheet: "Serwis A", row: null, reason: "Brak kodu" }],
};

function batch(): ImportExecuteBatchResponse {
  return {
    owner_user_id: "synthetic",
    total_rows: 10,
    valid_rows: 9,
    invalid_rows: 1,
    imported_rows: 8,
    sheets: [],
    errors_preview: [],
  };
}

test("ordinary batch keeps no service summary", () => {
  assert.equal(batchImportResult(batch()).service_summary, undefined);
});

test("batch combines sheet summaries including issue locations", () => {
  const data = batch();
  const result = {
    session_id: "session",
    status: "completed",
    total_rows: 1,
    valid_rows: 1,
    invalid_rows: 0,
    imported_rows: 1,
    service_summary: summary,
  };
  data.sheets = [
    { sheet_name: "Serwis A", result },
    {
      sheet_name: "Serwis B",
      result: {
        ...result,
        service_summary: {
          ...summary,
          issues: [{ sheet: "Serwis B", row: 7, reason: "Konflikt" }],
        },
      },
    },
  ];
  assert.deepEqual(batchImportResult(data).service_summary, {
    matched: 4,
    unmatched: 2,
    ambiguous: 6,
    invalid: 8,
    conflicts: 10,
    issues: [summary.issues[0], { sheet: "Serwis B", row: 7, reason: "Konflikt" }],
  });
});

test("batch-level summary takes precedence without double counting", () => {
  const data = batch();
  data.service_summary = summary;
  data.sheets = [
    {
      sheet_name: "Serwis A",
      result: {
        session_id: "s",
        status: "completed",
        total_rows: 0,
        valid_rows: 0,
        invalid_rows: 0,
        imported_rows: 0,
        service_summary: summary,
      },
    },
  ];
  assert.deepEqual(batchImportResult(data).service_summary, summary);
});

test("batch reports failure when every sheet failed", () => {
  const data = batch();
  data.sheets = [
    {
      sheet_name: "Serwis",
      result: {
        session_id: "s",
        status: "failed",
        total_rows: 1,
        valid_rows: 0,
        invalid_rows: 1,
        imported_rows: 0,
        service_summary: summary,
      },
    },
  ];
  assert.equal(batchImportResult(data).status, "failed");
});
