import { useEffect, useState } from "react";
import { useAuth } from "@/contexts/AuthContext";
import { getBackendAuthHeaders } from "@/lib/backend-auth";
import { isDemoMode } from "@/lib/demo";
import { useProtectedApiReady } from "@/hooks/use-protected-api-ready";

const API_BASE_URL =
  (import.meta.env.VITE_BACKEND_URL as string | undefined)?.replace(/\/$/, "") ||
  "http://localhost:8000";

export type OrgRole = "admin" | "member" | "viewer";

export type OrgMembership = {
  /** demo = mock data only, no backend call; error = /org/me failed (backend still enforces roles). */
  status: "demo" | "loading" | "member" | "no_membership" | "error";
  role: OrgRole | null;
  organizationName: string | null;
  /** Create/edit/delete/import allowed (admin, member). */
  canWrite: boolean;
  /** Organization-wide destructive actions (e.g. delete all contracts). */
  isAdmin: boolean;
};

type OrgMeResponse = { role: OrgRole; organization: { id: string; name: string } };
type FetchResult = Pick<OrgMembership, "status" | "role" | "organizationName">;

// One /org/me request per signed-in user, shared by all components on the page.
const cache = new Map<string, Promise<FetchResult>>();

async function fetchMembership(): Promise<FetchResult> {
  try {
    const response = await fetch(`${API_BASE_URL}/org/me`, {
      headers: await getBackendAuthHeaders(),
    });
    if (response.status === 404) {
      return { status: "no_membership", role: null, organizationName: null };
    }
    if (!response.ok) throw new Error(String(response.status));
    const body = (await response.json()) as OrgMeResponse;
    return { status: "member", role: body.role, organizationName: body.organization.name };
  } catch {
    return { status: "error", role: null, organizationName: null };
  }
}

function toMembership(result: FetchResult): OrgMembership {
  return {
    ...result,
    // On a transient error keep the UI usable; the backend rejects forbidden writes anyway.
    canWrite: result.role === "admin" || result.role === "member" || result.status === "error",
    isAdmin: result.role === "admin",
  };
}

const DEMO: OrgMembership = {
  status: "demo",
  role: null,
  organizationName: null,
  canWrite: true,
  isAdmin: true,
};
const LOADING: OrgMembership = {
  status: "loading",
  role: null,
  organizationName: null,
  canWrite: false,
  isAdmin: false,
};

export function useOrgMembership(): OrgMembership {
  const apiReady = useProtectedApiReady();
  const { user } = useAuth();
  const [state, setState] = useState<OrgMembership>(LOADING);
  const cacheKey = user?.id ?? "dev";

  useEffect(() => {
    // Demo mode never talks to the backend; it keeps its local (mock) editing as before.
    if (isDemoMode()) {
      setState(DEMO);
      return;
    }
    if (!apiReady) {
      setState(LOADING);
      return;
    }
    let alive = true;
    let pending = cache.get(cacheKey);
    if (!pending) {
      pending = fetchMembership();
      cache.set(cacheKey, pending);
    }
    void pending.then((result) => {
      // Do not pin failures: the next mount retries.
      if (result.status === "error") cache.delete(cacheKey);
      if (alive) setState(toMembership(result));
    });
    return () => {
      alive = false;
    };
  }, [apiReady, cacheKey]);

  return state;
}
