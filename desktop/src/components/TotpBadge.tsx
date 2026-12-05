import { useEffect, useState } from "react";
import { Copy, Check, KeyRound } from "lucide-react";
import { apiFetch } from "../lib/api";

interface TotpBadgeProps {
  baseUrl: string;
  uid: string;
  hasTwoFa: boolean;
}

export function TotpBadge({ baseUrl, uid, hasTwoFa }: TotpBadgeProps) {
  const [code, setCode] = useState<string | null>(null);
  const [remaining, setRemaining] = useState<number>(30);
  const [copied, setCopied] = useState(false);

  const fetchTotp = async () => {
    try {
      const res = await apiFetch<{ code: string; remaining_seconds: number }>(
        baseUrl,
        `/api/accounts/${uid}/totp`
      );
      setCode(res.code);
      setRemaining(res.remaining_seconds);
    } catch {
      setCode(null);
    }
  };

  useEffect(() => {
    if (!code) return;
    const id = window.setInterval(() => {
      setRemaining((r) => {
        if (r <= 1) {
          fetchTotp();
          return 30;
        }
        return r - 1;
      });
    }, 1000);
    return () => window.clearInterval(id);
  }, [code]);

  if (!hasTwoFa) {
    return <span className="text-[11px] text-slate-600">—</span>;
  }

  if (!code) {
    return (
      <button
        onClick={fetchTotp}
        className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800/70 px-2 py-0.5 text-[11px] text-slate-300 hover:border-blue-500 hover:text-blue-300"
      >
        <KeyRound size={11} />
        Get 2FA
      </button>
    );
  }

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // ignore
    }
  };

  return (
    <button
      onClick={handleCopy}
      title="Click to copy 2FA code"
      className="inline-flex items-center gap-1.5 rounded border border-emerald-500/30 bg-emerald-950/40 px-2 py-0.5 font-mono text-xs text-emerald-300 hover:bg-emerald-900/50"
    >
      <span>{code}</span>
      <span className="text-[10px] text-emerald-400/80">{remaining}s</span>
      {copied ? <Check size={11} /> : <Copy size={11} />}
    </button>
  );
}
