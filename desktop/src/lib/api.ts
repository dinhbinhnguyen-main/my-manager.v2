export interface DashboardSummary {
  accounts: Record<string, number>;
  proxies: {
    total: number;
    available: number;
    working: number;
    cooldown: number;
    dead: number;
  };
  containers: {
    running: number;
    max: number;
  };
  active_runs: number;
}

export interface HealthResponse {
  status: string;
  os: string;
  db: boolean;
  docker: boolean;
  redis: boolean;
  active_runs: number;
}

export async function apiFetch<T>(
  baseUrl: string,
  path: string,
  init?: RequestInit
): Promise<T> {
  const res = await fetch(`${baseUrl}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`API ${res.status}: ${text}`);
  }
  return res.json() as Promise<T>;
}
