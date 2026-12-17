import { useEffect, useState } from "react";
import {
  Search,
  Upload,
  Plus,
  Trash2,
  FolderInput,
  Play,
  ShieldCheck,
  Monitor,
  RefreshCw,
  Copy,
  Check,
  Eye,
  EyeOff,
  Pencil,
  Save,
} from "lucide-react";
import { apiFetch } from "../lib/api";
import { TotpBadge } from "../components/TotpBadge";
import { Modal } from "../components/Modal";

interface AccountRow {
  id?: number | null;
  uid: string;
  username: string | null;
  password?: string;
  two_fa: string | null;
  email: string | null;
  email_password?: string | null;
  status: string;
  group_id: number;
  rotation_day?: number | null;
  category: string;
  transaction_type: string;
  note: string | null;
  proxy_id?: number | null;
  container_id?: string | null;
  device_profile_id?: string | null;
  created_at?: string;
  updated_at?: string;
}

const WEEKDAY_NAMES = [
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
  "Sunday",
];

interface AccountsPageProps {
  baseUrl: string | null;
  sidecarOnline: boolean;
  onRunStarted: () => void;
}

const STATUS_COLORS: Record<string, string> = {
  live: "bg-emerald-500/20 text-emerald-300 border-emerald-500/30",
  idle: "bg-slate-700/40 text-slate-300 border-slate-600/40",
  warmup: "bg-sky-500/20 text-sky-300 border-sky-500/30",
  checkpoint: "bg-amber-500/20 text-amber-300 border-amber-500/30",
  limited: "bg-orange-500/20 text-orange-300 border-orange-500/30",
  banned: "bg-rose-500/20 text-rose-300 border-rose-500/30",
  error: "bg-rose-500/20 text-rose-300 border-rose-500/30",
  disabled: "bg-rose-500/20 text-rose-300 border-rose-500/30",
};

const ACCOUNT_STATUSES = [
  "live",
  "idle",
  "warmup",
  "checkpoint",
  "limited",
  "banned",
  "error",
];

export function AccountsPage({
  baseUrl,
  sidecarOnline,
  onRunStarted,
}: AccountsPageProps) {
  const [items, setItems] = useState<AccountRow[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [q, setQ] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [groupFilter, setGroupFilter] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState(false);

  const [importOpen, setImportOpen] = useState(false);
  const [importText, setImportText] = useState("");
  const [importGroup, setImportGroup] = useState(0);
  const [importTrans, setImportTrans] = useState("rental");

  const [addOpen, setAddOpen] = useState(false);
  const [newUid, setNewUid] = useState("");
  const [newPass, setNewPass] = useState("");
  const [newTwoFa, setNewTwoFa] = useState("");
  const [newNote, setNewNote] = useState("");

  const [groupModalOpen, setGroupModalOpen] = useState(false);
  const [targetGroup, setTargetGroup] = useState(0);
  const [detailAccount, setDetailAccount] = useState<AccountRow | null>(null);
  const [showSecrets, setShowSecrets] = useState(false);
  const [copiedField, setCopiedField] = useState<string | null>(null);
  const [isEditing, setIsEditing] = useState(false);
  const [savingDetail, setSavingDetail] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);
  const [editForm, setEditForm] = useState({
    username: "",
    password: "",
    two_fa: "",
    email: "",
    email_password: "",
    status: "idle",
    group_id: 0,
    rotation_day: "",
    category: "real_estate",
    transaction_type: "rental",
    note: "",
  });
  const [notice, setNotice] = useState<string | null>(null);

  const openDetailModal = (acc: AccountRow) => {
    setShowSecrets(false);
    setIsEditing(false);
    setEditError(null);
    setDetailAccount(acc);
  };

  const startEditing = (acc: AccountRow) => {
    setEditForm({
      username: acc.username ?? "",
      password: acc.password ?? "",
      two_fa: acc.two_fa ?? "",
      email: acc.email ?? "",
      email_password: acc.email_password ?? "",
      status: acc.status || "idle",
      group_id: acc.group_id ?? 0,
      rotation_day: acc.rotation_day != null ? String(acc.rotation_day % 7) : "",
      category: acc.category || "real_estate",
      transaction_type: acc.transaction_type || "rental",
      note: acc.note ?? "",
    });
    setEditError(null);
    setIsEditing(true);
  };

  const handleSaveDetail = async () => {
    if (!baseUrl || !detailAccount) return;
    setSavingDetail(true);
    setEditError(null);
    try {
      const payload: Record<string, unknown> = {
        username: editForm.username.trim() || null,
        password: editForm.password,
        two_fa: editForm.two_fa.trim() || null,
        email: editForm.email.trim() || null,
        email_password: editForm.email_password || null,
        status: editForm.status,
        group_id: Number(editForm.group_id) || 0,
        category: editForm.category.trim() || "real_estate",
        transaction_type: editForm.transaction_type,
        note: editForm.note.trim() || null,
      };
      if (editForm.rotation_day !== "") {
        payload.rotation_day = Number(editForm.rotation_day);
      }

      const updated = await apiFetch<AccountRow>(
        baseUrl,
        `/api/accounts/${encodeURIComponent(detailAccount.uid)}`,
        {
          method: "PUT",
          body: JSON.stringify(payload),
        }
      );
      setDetailAccount(updated);
      setItems((prev) => prev.map((a) => (a.uid === updated.uid ? updated : a)));
      setIsEditing(false);
      setNotice(`Updated account ${updated.uid}.`);
    } catch (e) {
      setEditError(String(e));
    } finally {
      setSavingDetail(false);
    }
  };

  const copyText = (field: string, value: string | null | undefined) => {
    if (!value) return;
    navigator.clipboard.writeText(value);
    setCopiedField(field);
    setTimeout(() => setCopiedField(null), 1500);
  };

  const loadAccounts = async () => {
    if (!baseUrl || !sidecarOnline) return;
    setLoading(true);
    try {
      const qs = new URLSearchParams({ page: String(page), page_size: "50" });
      if (q.trim()) qs.set("q", q.trim());
      if (statusFilter) qs.set("status", statusFilter);
      if (groupFilter !== "") qs.set("group_id", groupFilter);
      const data = await apiFetch<{ items: AccountRow[]; total: number }>(
        baseUrl,
        `/api/accounts?${qs.toString()}`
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
    loadAccounts();
  }, [baseUrl, sidecarOnline, page, statusFilter, groupFilter]);

  const toggleAll = () => {
    if (selected.size === items.length && items.length > 0) {
      setSelected(new Set());
    } else {
      setSelected(new Set(items.map((a) => a.uid)));
    }
  };

  const toggleOne = (uid: string) => {
    const next = new Set(selected);
    if (next.has(uid)) next.delete(uid);
    else next.add(uid);
    setSelected(next);
  };

  const handleBulkImport = async () => {
    if (!baseUrl || !importText.trim()) return;
    try {
      const res = await apiFetch<{ imported: number; skipped: number }>(
        baseUrl,
        "/api/accounts/bulk-import",
        {
          method: "POST",
          body: JSON.stringify({
            raw_text: importText,
            group_id: importGroup,
            transaction_type: importTrans,
          }),
        }
      );
      setNotice(`Imported ${res.imported} accounts (skipped ${res.skipped}).`);
      setImportOpen(false);
      setImportText("");
      loadAccounts();
    } catch (e) {
      setNotice(String(e));
    }
  };

  const handleAddSingle = async () => {
    if (!baseUrl || !newUid.trim()) return;
    try {
      await apiFetch(baseUrl, "/api/accounts", {
        method: "POST",
        body: JSON.stringify({
          uid: newUid.trim(),
          password: newPass,
          two_fa: newTwoFa.trim() || null,
          note: newNote.trim() || null,
        }),
      });
      setAddOpen(false);
      setNewUid("");
      setNewPass("");
      setNewTwoFa("");
      setNewNote("");
      loadAccounts();
    } catch (e) {
      setNotice(String(e));
    }
  };

  const handleBulkGroup = async () => {
    if (!baseUrl || selected.size === 0) return;
    try {
      const res = await apiFetch<{ updated: number }>(
        baseUrl,
        "/api/accounts/bulk-group",
        {
          method: "POST",
          body: JSON.stringify({
            target_group_id: targetGroup,
            uids: Array.from(selected),
          }),
        }
      );
      setNotice(`Moved ${res.updated} accounts to group ${targetGroup}.`);
      setGroupModalOpen(false);
      setSelected(new Set());
      loadAccounts();
    } catch (e) {
      setNotice(String(e));
    }
  };

  const handleQuickAction = async (uid: string, action: string) => {
    if (!baseUrl) return;
    try {
      await apiFetch(baseUrl, "/api/automation/quick-run", {
        method: "POST",
        body: JSON.stringify({ action, uids: [uid], auto_stop: action !== "open_facebook_scrcpy" }),
      });
      setNotice(`Started '${action}' for ${uid}.`);
      onRunStarted();
    } catch (e) {
      setNotice(String(e));
    }
  };

  const handleDelete = async (uid: string) => {
    if (!baseUrl) return;
    try {
      await apiFetch(baseUrl, `/api/accounts/${uid}?purge_container=true`, {
        method: "DELETE",
      });
      loadAccounts();
    } catch (e) {
      setNotice(String(e));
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
              onKeyDown={(e) => e.key === "Enter" && loadAccounts()}
              placeholder="Search UID, username, note..."
              className="w-60 rounded-lg border border-slate-700 bg-slate-900 py-1.5 pl-8 pr-3 text-xs text-slate-100 focus:border-blue-500 focus:outline-none"
            />
          </div>
          <select
            value={statusFilter}
            onChange={(e) => {
              setPage(1);
              setStatusFilter(e.target.value);
            }}
            className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-100"
          >
            <option value="">All statuses</option>
            <option value="live">live</option>
            <option value="idle">idle</option>
            <option value="checkpoint">checkpoint</option>
            <option value="disabled">disabled</option>
          </select>
          <input
            value={groupFilter}
            onChange={(e) => {
              setPage(1);
              setGroupFilter(e.target.value);
            }}
            placeholder="Group ID"
            className="w-24 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-100"
          />
          <button
            onClick={loadAccounts}
            className="rounded-lg border border-slate-700 bg-slate-900 p-1.5 text-slate-300 hover:bg-slate-800"
          >
            <RefreshCw size={14} className={loading ? "animate-spin" : ""} />
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {selected.size > 0 && (
            <button
              onClick={() => setGroupModalOpen(true)}
              className="flex items-center gap-1.5 rounded-lg bg-amber-600/20 px-3 py-1.5 text-xs font-medium text-amber-300 hover:bg-amber-600/30"
            >
              <FolderInput size={14} />
              Move Group ({selected.size})
            </button>
          )}
          <button
            onClick={() => setImportOpen(true)}
            className="flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800"
          >
            <Upload size={14} />
            Bulk Import
          </button>
          <button
            onClick={() => setAddOpen(true)}
            className="flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-500"
          >
            <Plus size={14} />
            Add Account
          </button>
        </div>
      </div>

      {notice && (
        <div className="rounded-lg border border-blue-500/30 bg-blue-950/30 px-3 py-2 text-xs text-blue-300">
          {notice}
        </div>
      )}

      <div className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-900/60">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-800 bg-slate-900 text-slate-400">
            <tr>
              <th className="p-2.5 w-8">
                <input
                  type="checkbox"
                  checked={items.length > 0 && selected.size === items.length}
                  onChange={toggleAll}
                />
              </th>
              <th className="p-2.5">UID</th>
              <th className="p-2.5">Status</th>
              <th className="p-2.5">Group</th>
              <th className="p-2.5">Type</th>
              <th className="p-2.5">2FA Code</th>
              <th className="p-2.5">Note</th>
              <th className="p-2.5 text-right">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/70">
            {items.map((acc) => (
              <tr
                key={acc.uid}
                onClick={() => openDetailModal(acc)}
                className="cursor-pointer hover:bg-slate-800/40"
              >
                <td className="p-2.5" onClick={(e) => e.stopPropagation()}>
                  <input
                    type="checkbox"
                    checked={selected.has(acc.uid)}
                    onChange={() => toggleOne(acc.uid)}
                  />
                </td>
                <td className="p-2.5 font-mono text-slate-100">{acc.uid}</td>
                <td className="p-2.5">
                  <span
                    className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${
                      STATUS_COLORS[acc.status] || STATUS_COLORS.idle
                    }`}
                  >
                    {acc.status}
                  </span>
                </td>
                <td className="p-2.5 text-slate-300">{acc.group_id}</td>
                <td className="p-2.5 text-slate-300">{acc.transaction_type}</td>
                <td className="p-2.5" onClick={(e) => e.stopPropagation()}>
                  {baseUrl && (
                    <TotpBadge
                      baseUrl={baseUrl}
                      uid={acc.uid}
                      hasTwoFa={Boolean(acc.two_fa)}
                    />
                  )}
                </td>
                <td className="p-2.5 max-w-[180px] truncate text-slate-400">
                  {acc.note || "—"}
                </td>
                <td className="p-2.5 text-right" onClick={(e) => e.stopPropagation()}>
                  <div className="inline-flex items-center gap-1">
                    <button
                      onClick={() => handleQuickAction(acc.uid, "login")}
                      title="Login"
                      className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-emerald-400"
                    >
                      <Play size={13} />
                    </button>
                    <button
                      onClick={() => handleQuickAction(acc.uid, "check_login")}
                      title="Check Login"
                      className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-sky-400"
                    >
                      <ShieldCheck size={13} />
                    </button>
                    <button
                      onClick={() =>
                        handleQuickAction(acc.uid, "open_facebook_scrcpy")
                      }
                      title="Open Scrcpy"
                      className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-blue-400"
                    >
                      <Monitor size={13} />
                    </button>
                    <button
                      onClick={() => handleDelete(acc.uid)}
                      title="Delete account"
                      className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-rose-400"
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                </td>
              </tr>
            ))}
            {items.length === 0 && (
              <tr>
                <td colSpan={8} className="p-6 text-center text-slate-500">
                  No matching accounts found.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="flex items-center justify-between text-xs text-slate-400">
        <span>Total: {total} accounts</span>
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
            disabled={page * 50 >= total}
            onClick={() => setPage((p) => p + 1)}
            className="rounded border border-slate-700 px-2 py-1 disabled:opacity-40"
          >
            Next
          </button>
        </div>
      </div>

      <Modal
        open={importOpen}
        title="Bulk Import Accounts"
        onClose={() => setImportOpen(false)}
      >
        <div className="space-y-3 text-xs">
          <p className="text-slate-400">
            One line per account in format: <code>UID|PASS|2FA|EMAIL|EMAIL_PASS|NOTE</code>
          </p>
          <textarea
            rows={7}
            value={importText}
            onChange={(e) => setImportText(e.target.value)}
            placeholder="61599900011122|Pass123|JBSWY3DPEHPK3PXP|||Account 1"
            className="w-full rounded-lg border border-slate-700 bg-slate-950 p-2.5 font-mono text-xs text-slate-100"
          />
          <div className="flex gap-3">
            <label className="flex-1 text-slate-400">
              Group ID
              <input
                type="number"
                value={importGroup}
                onChange={(e) => setImportGroup(Number(e.target.value))}
                className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-slate-100"
              />
            </label>
            <label className="flex-1 text-slate-400">
              Transaction Type
              <select
                value={importTrans}
                onChange={(e) => setImportTrans(e.target.value)}
                className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-slate-100"
              >
                <option value="rental">rental</option>
                <option value="sale">sale</option>
                <option value="transfer">transfer</option>
              </select>
            </label>
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <button
              onClick={() => setImportOpen(false)}
              className="rounded-lg border border-slate-700 px-3 py-1.5 text-slate-300"
            >
              Cancel
            </button>
            <button
              onClick={handleBulkImport}
              className="rounded-lg bg-blue-600 px-3 py-1.5 font-medium text-white hover:bg-blue-500"
            >
              Import
            </button>
          </div>
        </div>
      </Modal>

      <Modal open={addOpen} title="Add New Account" onClose={() => setAddOpen(false)}>
        <div className="space-y-3 text-xs">
          <input
            value={newUid}
            onChange={(e) => setNewUid(e.target.value)}
            placeholder="Facebook UID *"
            className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
          />
          <input
            value={newPass}
            onChange={(e) => setNewPass(e.target.value)}
            placeholder="Password"
            className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
          />
          <input
            value={newTwoFa}
            onChange={(e) => setNewTwoFa(e.target.value)}
            placeholder="2FA Secret Key (TOTP)"
            className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
          />
          <input
            value={newNote}
            onChange={(e) => setNewNote(e.target.value)}
            placeholder="Note"
            className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
          />
          <div className="flex justify-end gap-2 pt-2">
            <button
              onClick={() => setAddOpen(false)}
              className="rounded-lg border border-slate-700 px-3 py-1.5 text-slate-300"
            >
              Cancel
            </button>
            <button
              onClick={handleAddSingle}
              className="rounded-lg bg-blue-600 px-3 py-1.5 font-medium text-white"
            >
              Save
            </button>
          </div>
        </div>
      </Modal>

      <Modal
        open={groupModalOpen}
        title="Bulk Move Group"
        onClose={() => setGroupModalOpen(false)}
      >
        <div className="space-y-3 text-xs">
          <p className="text-slate-300">
            Move <strong>{selected.size}</strong> selected accounts to Group ID:
          </p>
          <input
            type="number"
            value={targetGroup}
            onChange={(e) => setTargetGroup(Number(e.target.value))}
            className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
          />
          <div className="flex justify-end gap-2 pt-2">
            <button
              onClick={() => setGroupModalOpen(false)}
              className="rounded-lg border border-slate-700 px-3 py-1.5 text-slate-300"
            >
              Cancel
            </button>
            <button
              onClick={handleBulkGroup}
              className="rounded-lg bg-blue-600 px-3 py-1.5 font-medium text-white"
            >
              Confirm
            </button>
          </div>
        </div>
      </Modal>

      <Modal
        open={Boolean(detailAccount)}
        title={`Account Details — ${detailAccount?.uid || ""}`}
        onClose={() => {
          setIsEditing(false);
          setEditError(null);
          setDetailAccount(null);
        }}
      >
        {detailAccount && (
          <div className="space-y-4 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2">
              <div className="flex items-center gap-2">
                <span
                  className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${
                    STATUS_COLORS[detailAccount.status] || STATUS_COLORS.idle
                  }`}
                >
                  {detailAccount.status}
                </span>
                <span className="text-slate-400">
                  Group <strong className="text-slate-200">{detailAccount.group_id}</strong>
                  {detailAccount.rotation_day != null && (
                    <>
                      {" "}
                      · Rotation:{" "}
                      <strong className="text-blue-300">
                        {WEEKDAY_NAMES[detailAccount.rotation_day % 7] ?? detailAccount.rotation_day}
                      </strong>
                    </>
                  )}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <button
                  onClick={() => setShowSecrets((s) => !s)}
                  className="flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
                >
                  {showSecrets ? <EyeOff size={12} /> : <Eye size={12} />}
                  {showSecrets ? "Hide Passwords" : "Show Passwords"}
                </button>
                {!isEditing && (
                  <button
                    onClick={() => startEditing(detailAccount)}
                    className="flex items-center gap-1 rounded border border-blue-500/40 bg-blue-600/20 px-2 py-1 text-[11px] font-medium text-blue-300 hover:bg-blue-600/30"
                  >
                    <Pencil size={12} />
                    Edit
                  </button>
                )}
              </div>
            </div>

            {isEditing ? (
              <>
                {editError && (
                  <div className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-rose-300">
                    {editError}
                  </div>
                )}

                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                  <div className="rounded-lg border border-slate-800 bg-slate-950/60 px-2.5 py-2">
                    <div className="text-[10px] uppercase tracking-wide text-slate-500">UID</div>
                    <div className="mt-1 font-mono text-slate-300">{detailAccount.uid}</div>
                  </div>

                  <label className="block rounded-lg border border-slate-800 bg-slate-950/60 px-2.5 py-2">
                    <span className="text-[10px] uppercase tracking-wide text-slate-500">
                      Status
                    </span>
                    <select
                      value={editForm.status}
                      onChange={(e) => setEditForm((f) => ({ ...f, status: e.target.value }))}
                      className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100 focus:border-blue-500 focus:outline-none"
                    >
                      {ACCOUNT_STATUSES.map((s) => (
                        <option key={s} value={s}>
                          {s}
                        </option>
                      ))}
                    </select>
                  </label>

                  <label className="block rounded-lg border border-slate-800 bg-slate-950/60 px-2.5 py-2">
                    <span className="text-[10px] uppercase tracking-wide text-slate-500">
                      Username
                    </span>
                    <input
                      value={editForm.username}
                      onChange={(e) => setEditForm((f) => ({ ...f, username: e.target.value }))}
                      placeholder="Optional"
                      className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100 focus:border-blue-500 focus:outline-none"
                    />
                  </label>

                  <label className="block rounded-lg border border-slate-800 bg-slate-950/60 px-2.5 py-2">
                    <span className="text-[10px] uppercase tracking-wide text-slate-500">
                      Password
                    </span>
                    <input
                      type={showSecrets ? "text" : "password"}
                      value={editForm.password}
                      onChange={(e) => setEditForm((f) => ({ ...f, password: e.target.value }))}
                      className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100 focus:border-blue-500 focus:outline-none"
                    />
                  </label>

                  <label className="block rounded-lg border border-slate-800 bg-slate-950/60 px-2.5 py-2">
                    <span className="text-[10px] uppercase tracking-wide text-slate-500">
                      2FA Secret
                    </span>
                    <input
                      value={editForm.two_fa}
                      onChange={(e) => setEditForm((f) => ({ ...f, two_fa: e.target.value }))}
                      placeholder="Optional TOTP secret"
                      className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100 focus:border-blue-500 focus:outline-none"
                    />
                  </label>

                  <label className="block rounded-lg border border-slate-800 bg-slate-950/60 px-2.5 py-2">
                    <span className="text-[10px] uppercase tracking-wide text-slate-500">
                      Email
                    </span>
                    <input
                      value={editForm.email}
                      onChange={(e) => setEditForm((f) => ({ ...f, email: e.target.value }))}
                      placeholder="Optional"
                      className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100 focus:border-blue-500 focus:outline-none"
                    />
                  </label>

                  <label className="block rounded-lg border border-slate-800 bg-slate-950/60 px-2.5 py-2">
                    <span className="text-[10px] uppercase tracking-wide text-slate-500">
                      Email Password
                    </span>
                    <input
                      type={showSecrets ? "text" : "password"}
                      value={editForm.email_password}
                      onChange={(e) =>
                        setEditForm((f) => ({ ...f, email_password: e.target.value }))
                      }
                      placeholder="Optional"
                      className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100 focus:border-blue-500 focus:outline-none"
                    />
                  </label>

                  <label className="block rounded-lg border border-slate-800 bg-slate-950/60 px-2.5 py-2">
                    <span className="text-[10px] uppercase tracking-wide text-slate-500">
                      Group ID
                    </span>
                    <input
                      type="number"
                      value={editForm.group_id}
                      onChange={(e) =>
                        setEditForm((f) => ({ ...f, group_id: Number(e.target.value) }))
                      }
                      className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100 focus:border-blue-500 focus:outline-none"
                    />
                  </label>

                  <label className="block rounded-lg border border-slate-800 bg-slate-950/60 px-2.5 py-2">
                    <span className="text-[10px] uppercase tracking-wide text-slate-500">
                      Rotation Day
                    </span>
                    <select
                      value={editForm.rotation_day}
                      onChange={(e) =>
                        setEditForm((f) => ({ ...f, rotation_day: e.target.value }))
                      }
                      className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100 focus:border-blue-500 focus:outline-none"
                    >
                      {WEEKDAY_NAMES.map((day, idx) => (
                        <option key={day} value={String(idx)}>
                          {day}
                        </option>
                      ))}
                    </select>
                  </label>

                  <label className="block rounded-lg border border-slate-800 bg-slate-950/60 px-2.5 py-2">
                    <span className="text-[10px] uppercase tracking-wide text-slate-500">
                      Category
                    </span>
                    <input
                      value={editForm.category}
                      onChange={(e) => setEditForm((f) => ({ ...f, category: e.target.value }))}
                      placeholder="real_estate"
                      className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100 focus:border-blue-500 focus:outline-none"
                    />
                  </label>

                  <label className="block rounded-lg border border-slate-800 bg-slate-950/60 px-2.5 py-2">
                    <span className="text-[10px] uppercase tracking-wide text-slate-500">
                      Transaction Type
                    </span>
                    <select
                      value={editForm.transaction_type}
                      onChange={(e) =>
                        setEditForm((f) => ({ ...f, transaction_type: e.target.value }))
                      }
                      className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100 focus:border-blue-500 focus:outline-none"
                    >
                      <option value="rental">rental</option>
                      <option value="sale">sale</option>
                    </select>
                  </label>
                </div>

                <label className="block rounded-lg border border-slate-800 bg-slate-950/60 p-2.5">
                  <span className="text-[10px] uppercase tracking-wide text-slate-500">Note</span>
                  <textarea
                    rows={3}
                    value={editForm.note}
                    onChange={(e) => setEditForm((f) => ({ ...f, note: e.target.value }))}
                    placeholder="Optional note..."
                    className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-slate-100 focus:border-blue-500 focus:outline-none"
                  />
                </label>

                <div className="flex justify-end gap-2 pt-1">
                  <button
                    disabled={savingDetail}
                    onClick={() => {
                      setIsEditing(false);
                      setEditError(null);
                    }}
                    className="rounded-lg border border-slate-700 px-3 py-1.5 text-slate-300 hover:bg-slate-800 disabled:opacity-50"
                  >
                    Cancel
                  </button>
                  <button
                    disabled={savingDetail}
                    onClick={handleSaveDetail}
                    className="flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-1.5 font-medium text-white hover:bg-blue-500 disabled:opacity-50"
                  >
                    <Save size={12} />
                    {savingDetail ? "Saving..." : "Save Changes"}
                  </button>
                </div>
              </>
            ) : (
              <>
                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                  {[
                    { key: "uid", label: "UID", value: detailAccount.uid, mono: true },
                    { key: "username", label: "Username", value: detailAccount.username || "—", copyVal: detailAccount.username },
                    {
                      key: "password",
                      label: "Password",
                      value: detailAccount.password
                        ? showSecrets
                          ? detailAccount.password
                          : "••••••••"
                        : "—",
                      copyVal: detailAccount.password,
                      mono: true,
                    },
                    {
                      key: "two_fa",
                      label: "2FA Secret",
                      value: detailAccount.two_fa || "—",
                      copyVal: detailAccount.two_fa,
                      mono: true,
                    },
                    { key: "email", label: "Email", value: detailAccount.email || "—", copyVal: detailAccount.email },
                    {
                      key: "email_password",
                      label: "Email Password",
                      value: detailAccount.email_password
                        ? showSecrets
                          ? detailAccount.email_password
                          : "••••••••"
                        : "—",
                      copyVal: detailAccount.email_password,
                      mono: true,
                    },
                    { key: "category", label: "Category", value: detailAccount.category || "—" },
                    { key: "transaction_type", label: "Transaction Type", value: detailAccount.transaction_type || "—" },
                    { key: "container_id", label: "Container ID", value: detailAccount.container_id || "—", copyVal: detailAccount.container_id, mono: true },
                    { key: "device_profile_id", label: "Device Profile ID", value: detailAccount.device_profile_id || "—", copyVal: detailAccount.device_profile_id, mono: true },
                    { key: "proxy_id", label: "Proxy ID", value: detailAccount.proxy_id != null ? String(detailAccount.proxy_id) : "—" },
                    { key: "updated_at", label: "Updated At", value: detailAccount.updated_at || detailAccount.created_at || "—" },
                  ].map((f) => (
                    <div
                      key={f.key}
                      className="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/60 px-2.5 py-2"
                    >
                      <div className="min-w-0">
                        <div className="text-[10px] uppercase tracking-wide text-slate-500">
                          {f.label}
                        </div>
                        <div
                          className={`mt-0.5 truncate text-slate-200 ${
                            f.mono ? "font-mono" : ""
                          }`}
                          title={String(f.value)}
                        >
                          {f.value}
                        </div>
                      </div>
                      {(f.copyVal ?? (f.value !== "—" ? f.value : null)) && (
                        <button
                          onClick={() => copyText(f.key, f.copyVal ?? f.value)}
                          title={`Copy ${f.label}`}
                          className="shrink-0 rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
                        >
                          {copiedField === f.key ? (
                            <Check size={12} className="text-emerald-400" />
                          ) : (
                            <Copy size={12} />
                          )}
                        </button>
                      )}
                    </div>
                  ))}
                </div>

                {baseUrl && detailAccount.two_fa && (
                  <div className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2">
                    <span className="text-slate-400">Live 2FA Code (TOTP):</span>
                    <TotpBadge baseUrl={baseUrl} uid={detailAccount.uid} hasTwoFa={true} />
                  </div>
                )}

                <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5">
                  <div className="text-[10px] uppercase tracking-wide text-slate-500">
                    Note
                  </div>
                  <div className="mt-1 whitespace-pre-wrap text-slate-200">
                    {detailAccount.note || "—"}
                  </div>
                </div>

                <div className="flex flex-wrap justify-between gap-2 pt-1">
                  <div className="flex flex-wrap gap-2">
                    <button
                      onClick={() => handleQuickAction(detailAccount.uid, "login")}
                      className="flex items-center gap-1 rounded-lg border border-emerald-500/30 bg-emerald-950/30 px-2.5 py-1.5 text-emerald-300 hover:bg-emerald-900/40"
                    >
                      <Play size={12} /> Login
                    </button>
                    <button
                      onClick={() => handleQuickAction(detailAccount.uid, "check_login")}
                      className="flex items-center gap-1 rounded-lg border border-sky-500/30 bg-sky-950/30 px-2.5 py-1.5 text-sky-300 hover:bg-sky-900/40"
                    >
                      <ShieldCheck size={12} /> Check Login
                    </button>
                    <button
                      onClick={() => handleQuickAction(detailAccount.uid, "open_facebook_scrcpy")}
                      className="flex items-center gap-1 rounded-lg border border-blue-500/30 bg-blue-950/30 px-2.5 py-1.5 text-blue-300 hover:bg-blue-900/40"
                    >
                      <Monitor size={12} /> Open Scrcpy
                    </button>
                  </div>
                  <button
                    onClick={() => setDetailAccount(null)}
                    className="rounded-lg border border-slate-700 px-3 py-1.5 text-slate-300 hover:bg-slate-800"
                  >
                    Close
                  </button>
                </div>
              </>
            )}
          </div>
        )}
      </Modal>
    </div>
  );
}
