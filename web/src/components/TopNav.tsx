import type { HubHealthResponse } from "../api/health";

export type NavTab = "library" | "queue" | "workers";

interface TopNavProps {
  activeTab: NavTab;
  onSelectTab: (tab: NavTab) => void;
  healthState: "loading" | "online" | "offline";
  health: HubHealthResponse | null;
}

const NAV_ITEMS: { id: NavTab; label: string }[] = [
  { id: "library", label: "Library" },
  { id: "queue", label: "Active Queue" },
  { id: "workers", label: "Workers" },
];

export function TopNav({ activeTab, onSelectTab, healthState, health }: TopNavProps) {
  const badgeClasses =
    healthState === "online"
      ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/30"
      : healthState === "offline"
        ? "bg-rose-500/15 text-rose-300 border-rose-500/30"
        : "bg-slate-800 text-slate-300 border-slate-700";

  const dotClasses =
    healthState === "online"
      ? "bg-emerald-400"
      : healthState === "offline"
        ? "bg-rose-400"
        : "bg-slate-400 animate-pulse";

  const statusLabel =
    healthState === "online"
      ? `Hub Online${health?.version ? ` v${health.version}` : ""}`
      : healthState === "offline"
        ? "Hub Offline"
        : "Checking Hub...";

  return (
    <header className="border-b border-slate-800 bg-slate-900/80 backdrop-blur">
      <div className="mx-auto flex max-w-6xl items-center justify-between px-6 py-4">
        <div className="flex items-center gap-8">
          <div className="flex items-center gap-2.5">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-500/20 text-sm font-bold text-indigo-300 ring-1 ring-indigo-500/40">
              H
            </span>
            <span className="text-lg font-semibold tracking-tight text-slate-100">
              Homeros Project
            </span>
          </div>

          <nav aria-label="Primary navigation" className="flex items-center gap-1">
            {NAV_ITEMS.map((item) => {
              const isActive = activeTab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => onSelectTab(item.id)}
                  className={`rounded-md px-3.5 py-2 text-sm font-medium transition ${
                    isActive
                      ? "bg-slate-800 text-white"
                      : "text-slate-400 hover:bg-slate-800/50 hover:text-slate-200"
                  }`}
                >
                  {item.label}
                </button>
              );
            })}
          </nav>
        </div>

        <div
          role="status"
          aria-live="polite"
          className={`inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium ${badgeClasses}`}
        >
          <span className={`h-2 w-2 rounded-full ${dotClasses}`} />
          <span>{statusLabel}</span>
        </div>
      </div>
    </header>
  );
}
