import { useEffect, useState } from "react";

export interface LogLineEvent {
  run_id: string | null;
  level: string;
  uid: string | null;
  message: string;
  timestamp: string;
}

export interface ManagedRun {
  run_id: string;
  run_type: string;
  title: string;
  status: string;
  started_at: string;
  finished_at: string | null;
  progress: {
    total: number;
    completed: number;
    failed: number;
    active_uids: string[];
  };
  error: string | null;
}

export function useSidecarSSE(baseUrl: string | null, enabled: boolean) {
  const [connected, setConnected] = useState(false);
  const [runs, setRuns] = useState<ManagedRun[]>([]);
  const [logs, setLogs] = useState<LogLineEvent[]>([]);

  useEffect(() => {
    if (!baseUrl || !enabled) {
      setConnected(false);
      return;
    }

    const es = new EventSource(`${baseUrl}/api/events/stream`);

    es.addEventListener("connected", (ev) => {
      setConnected(true);
      try {
        const parsed = JSON.parse((ev as MessageEvent).data);
        if (Array.isArray(parsed.runs)) {
          setRuns(parsed.runs);
        }
      } catch {
        // ignore parse errors
      }
    });

    es.addEventListener("task_update", (ev) => {
      try {
        const run: ManagedRun = JSON.parse((ev as MessageEvent).data);
        setRuns((prev) => {
          const idx = prev.findIndex((r) => r.run_id === run.run_id);
          if (idx === -1) return [run, ...prev].slice(0, 50);
          const next = [...prev];
          next[idx] = run;
          return next;
        });
      } catch {
        // ignore
      }
    });

    es.addEventListener("log_line", (ev) => {
      try {
        const line: LogLineEvent = JSON.parse((ev as MessageEvent).data);
        setLogs((prev) => [line, ...prev].slice(0, 200));
      } catch {
        // ignore
      }
    });

    es.onerror = () => {
      setConnected(false);
    };

    return () => {
      es.close();
      setConnected(false);
    };
  }, [baseUrl, enabled]);

  return { connected, runs, logs, clearLogs: () => setLogs([]) };
}
