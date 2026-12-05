import {
  LayoutDashboard,
  Users,
  Smartphone,
  Workflow,
  Building2,
  Settings,
  ChevronLeft,
  ChevronRight,
} from "lucide-react";

export type NavTab =
  | "overview"
  | "accounts"
  | "devices"
  | "automation"
  | "products"
  | "settings";

interface SidebarProps {
  activeTab: NavTab;
  onSelect: (tab: NavTab) => void;
  collapsed: boolean;
  onToggleCollapse: () => void;
}

const NAV_ITEMS: { id: NavTab; label: string; icon: typeof LayoutDashboard }[] = [
  { id: "overview", label: "Overview & Rotation", icon: LayoutDashboard },
  { id: "accounts", label: "Accounts", icon: Users },
  { id: "devices", label: "Devices & Scrcpy", icon: Smartphone },
  { id: "automation", label: "Automation", icon: Workflow },
  { id: "products", label: "Properties & AI", icon: Building2 },
  { id: "settings", label: "Proxies & System", icon: Settings },
];

export function Sidebar({
  activeTab,
  onSelect,
  collapsed,
  onToggleCollapse,
}: SidebarProps) {
  return (
    <aside
      className={`flex flex-col border-r border-slate-800 bg-slate-900/90 transition-all duration-200 ${
        collapsed ? "w-16" : "w-60"
      }`}
    >
      <div className="flex h-14 items-center justify-between border-b border-slate-800 px-3">
        {!collapsed && (
          <div className="flex items-center gap-2 overflow-hidden">
            <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-blue-600 text-xs font-bold text-white">
              M2
            </div>
            <span className="truncate text-sm font-semibold tracking-tight text-slate-100">
              My Manager v2
            </span>
          </div>
        )}
        <button
          onClick={onToggleCollapse}
          className="rounded-md p-1.5 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
          title={collapsed ? "Expand" : "Collapse"}
        >
          {collapsed ? <ChevronRight size={16} /> : <ChevronLeft size={16} />}
        </button>
      </div>

      <nav className="flex-1 space-y-1 p-2">
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const active = activeTab === item.id;
          return (
            <button
              key={item.id}
              onClick={() => onSelect(item.id)}
              title={item.label}
              className={`flex w-full items-center gap-3 rounded-lg px-2.5 py-2 text-left text-sm transition-colors ${
                active
                  ? "bg-blue-600/20 font-medium text-blue-400"
                  : "text-slate-300 hover:bg-slate-800/70 hover:text-white"
              }`}
            >
              <Icon size={18} className="shrink-0" />
              {!collapsed && <span className="truncate">{item.label}</span>}
            </button>
          );
        })}
      </nav>
    </aside>
  );
}
