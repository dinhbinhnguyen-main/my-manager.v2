import { useEffect, useState } from "react";
import { RefreshCw, Search, Sparkles, Send } from "lucide-react";
import { apiFetch } from "../lib/api";
import { Modal } from "../components/Modal";

interface ProductItem {
  id: string;
  pid: string;
  title: string;
  transaction_type: string;
  property_type: string;
  price_vnd: number;
  area: number;
  ward: string;
  full_address: string;
  description: string;
  images: string[];
  thumbnail_url: string | null;
}

interface ProductsPageProps {
  baseUrl: string | null;
  sidecarOnline: boolean;
  onUseForPosting: (propertyId: string) => void;
}

function formatVnd(price: number): string {
  if (!price) return "Negotiable";
  if (price >= 1_000_000_000) return `${(price / 1_000_000_000).toFixed(2)}B`;
  if (price >= 1_000_000) return `${(price / 1_000_000).toFixed(1)}M`;
  return `${price.toLocaleString("en-US")} VND`;
}

export function ProductsPage({
  baseUrl,
  sidecarOnline,
  onUseForPosting,
}: ProductsPageProps) {
  const [items, setItems] = useState<ProductItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [q, setQ] = useState("");
  const [transFilter, setTransFilter] = useState("");
  const [wardFilter, setWardFilter] = useState("");
  const [syncing, setSyncing] = useState(false);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const [aiTarget, setAiTarget] = useState<ProductItem | null>(null);
  const [aiLoading, setAiLoading] = useState(false);
  const [aiResult, setAiResult] = useState<{
    rewritten_title: string;
    rewritten_body: string;
  } | null>(null);

  const loadProducts = async () => {
    if (!baseUrl || !sidecarOnline) return;
    setLoading(true);
    try {
      const qs = new URLSearchParams({ page: String(page), page_size: "24" });
      if (q.trim()) qs.set("q", q.trim());
      if (transFilter) qs.set("transaction_type", transFilter);
      if (wardFilter.trim()) qs.set("ward", wardFilter.trim());
      const data = await apiFetch<{ items: ProductItem[]; total: number }>(
        baseUrl,
        `/api/products?${qs.toString()}`
      );
      setItems(data.items);
      setTotal(data.total);
    } catch (e) {
      setNotice(String(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadProducts();
  }, [baseUrl, sidecarOnline, page, transFilter]);

  const handleSync = async () => {
    if (!baseUrl) return;
    setSyncing(true);
    setNotice(null);
    try {
      const res = await apiFetch<{ synced: boolean }>(
        baseUrl,
        "/api/products/sync?force=true",
        { method: "POST" }
      );
      setNotice(res.synced ? "Synced latest CRM database." : "Could not connect to CRM server.");
      loadProducts();
    } catch (e) {
      setNotice(String(e));
    } finally {
      setSyncing(false);
    }
  };

  const handleAiPreview = async (item: ProductItem) => {
    if (!baseUrl) return;
    setAiTarget(item);
    setAiResult(null);
    setAiLoading(true);
    try {
      const res = await apiFetch<{
        rewritten_title: string;
        rewritten_body: string;
      }>(baseUrl, `/api/products/${encodeURIComponent(item.pid)}/ai-preview`, {
        method: "POST",
        body: JSON.stringify({ transaction_type: item.transaction_type }),
      });
      setAiResult(res);
    } catch (e) {
      setNotice(String(e));
      setAiTarget(null);
    } finally {
      setAiLoading(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative">
            <Search size={14} className="absolute left-2.5 top-2 text-slate-400" />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && loadProducts()}
              placeholder="Search code, title, street..."
              className="w-60 rounded-lg border border-slate-700 bg-slate-900 py-1.5 pl-8 pr-3 text-xs text-slate-100"
            />
          </div>
          <select
            value={transFilter}
            onChange={(e) => {
              setPage(1);
              setTransFilter(e.target.value);
            }}
            className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-100"
          >
            <option value="">All transactions</option>
            <option value="rental">Rental</option>
            <option value="sale">Sale</option>
            <option value="transfer">Transfer</option>
          </select>
          <input
            value={wardFilter}
            onChange={(e) => setWardFilter(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && loadProducts()}
            placeholder="Ward (e.g. 8)"
            className="w-28 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-100"
          />
          <button
            onClick={loadProducts}
            className="rounded-lg border border-slate-700 bg-slate-900 p-1.5 text-slate-300 hover:bg-slate-800"
          >
            <RefreshCw size={14} className={loading ? "animate-spin" : ""} />
          </button>
        </div>

        <button
          disabled={syncing || !sidecarOnline}
          onClick={handleSync}
          className="flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-500 disabled:opacity-50"
        >
          <RefreshCw size={13} className={syncing ? "animate-spin" : ""} />
          Sync CRM
        </button>
      </div>

      {notice && (
        <div className="rounded-lg border border-blue-500/30 bg-blue-950/30 px-3 py-2 text-xs text-blue-300">
          {notice}
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {items.map((item) => (
          <div
            key={item.id}
            className="flex flex-col justify-between rounded-xl border border-slate-800 bg-slate-900/70 p-4"
          >
            <div>
              <div className="flex items-center justify-between gap-2">
                <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-sky-300">
                  {item.pid}
                </span>
                <span className="text-xs font-semibold text-emerald-400">
                  {formatVnd(item.price_vnd)}
                </span>
              </div>
              <h3 className="mt-2 line-clamp-2 text-sm font-medium text-slate-100">
                {item.title}
              </h3>
              <p className="mt-1 text-xs text-slate-400">
                {item.ward || "Đà Lạt"} · {item.area || 0} m² · {item.transaction_type}
              </p>
              <p className="mt-2 line-clamp-3 text-xs text-slate-400">
                {item.description || item.full_address}
              </p>
            </div>

            <div className="mt-4 flex gap-2">
              <button
                onClick={() => handleAiPreview(item)}
                className="flex flex-1 items-center justify-center gap-1 rounded-lg border border-slate-700 bg-slate-800 py-1.5 text-xs text-slate-200 hover:bg-slate-700"
              >
                <Sparkles size={13} className="text-amber-400" />
                AI Rewrite
              </button>
              <button
                onClick={() => onUseForPosting(item.pid)}
                className="flex flex-1 items-center justify-center gap-1 rounded-lg bg-blue-600 py-1.5 text-xs font-medium text-white hover:bg-blue-500"
              >
                <Send size={13} />
                Post Now
              </button>
            </div>
          </div>
        ))}
        {items.length === 0 && (
          <div className="col-span-full rounded-xl border border-dashed border-slate-800 p-8 text-center text-xs text-slate-500">
            No property data yet. Click "Sync CRM" to download snapshot from CRM server.
          </div>
        )}
      </div>

      <div className="flex items-center justify-between text-xs text-slate-400">
        <span>Total: {total} properties</span>
        <div className="flex items-center gap-2">
          <button
            disabled={page <= 1}
            onClick={() => setPage((p) => Math.max(1, p - 1))}
            className="rounded border border-slate-700 px-2 py-1 disabled:opacity-40"
          >
            Prev
          </button>
          <span>Page {page}</span>
          <button
            disabled={page * 24 >= total}
            onClick={() => setPage((p) => p + 1)}
            className="rounded border border-slate-700 px-2 py-1 disabled:opacity-40"
          >
            Next
          </button>
        </div>
      </div>

      <Modal
        open={Boolean(aiTarget)}
        title={`Gemini AI Preview — ${aiTarget?.pid ?? ""}`}
        onClose={() => setAiTarget(null)}
        maxWidth="max-w-2xl"
      >
        {aiLoading ? (
          <div className="py-8 text-center text-xs text-slate-400">
            Calling Gemini AI to rewrite listing...
          </div>
        ) : aiResult ? (
          <div className="space-y-3 text-xs">
            <div>
              <div className="text-slate-400">Suggested Title</div>
              <div className="mt-1 rounded border border-slate-800 bg-slate-950 p-2.5 font-semibold text-white">
                {aiResult.rewritten_title}
              </div>
            </div>
            <div>
              <div className="text-slate-400">Content</div>
              <pre className="mt-1 whitespace-pre-wrap rounded border border-slate-800 bg-slate-950 p-3 font-sans text-slate-200">
                {aiResult.rewritten_body}
              </pre>
            </div>
            <div className="flex justify-end gap-2">
              <button
                onClick={() => {
                  if (aiTarget) onUseForPosting(aiTarget.pid);
                  setAiTarget(null);
                }}
                className="rounded-lg bg-blue-600 px-3 py-1.5 font-medium text-white hover:bg-blue-500"
              >
                Use for Posting Now
              </button>
            </div>
          </div>
        ) : null}
      </Modal>
    </div>
  );
}
