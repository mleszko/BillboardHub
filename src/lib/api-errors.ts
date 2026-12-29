/**
 * Turns a failed backend response into a user-facing (Polish) message.
 * Organization access errors carry a stable prefix in `detail` (see backend app/core/membership.py).
 */
const ORG_ERROR_MESSAGES: Record<string, string> = {
  not_a_member:
    "Twoje konto nie należy jeszcze do żadnej organizacji. Poproś administratora firmy o zaproszenie na adres e-mail, którym się logujesz, a potem odśwież stronę.",
  read_only:
    "Masz dostęp tylko do odczytu (rola: przeglądający). Zmiany może wprowadzić członek lub administrator organizacji.",
  insufficient_role: "Ta operacja jest dostępna tylko dla administratora organizacji.",
};

export function friendlyApiErrorDetail(detail: string | null | undefined): string | null {
  if (!detail) return null;
  const code = detail.split(":", 1)[0]?.trim();
  return ORG_ERROR_MESSAGES[code] ?? detail;
}

export async function apiErrorMessage(response: Response, fallback: string): Promise<string> {
  const text = await response.text().catch(() => "");
  if (!text) return fallback;
  try {
    const body = JSON.parse(text) as { detail?: unknown };
    if (typeof body.detail === "string") {
      return friendlyApiErrorDetail(body.detail) ?? fallback;
    }
  } catch {
    // Not JSON: fall through to the raw text.
  }
  return text;
}
