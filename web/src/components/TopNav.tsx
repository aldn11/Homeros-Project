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
      ? "bg-parchment text-cypress border-cypress/40"
      : healthState === "offline"
        ? "bg-parchment text-crimson-clay border-crimson-clay/40"
        : "bg-parchment text-ink-muted border-sand-border";

  const dotClasses =
    healthState === "online"
      ? "bg-cypress"
      : healthState === "offline"
        ? "bg-crimson-clay"
        : "bg-ink-muted animate-pulse";

  const statusLabel =
    healthState === "online"
      ? `Hub Online${health?.version ? ` v${health.version}` : ""}`
      : healthState === "offline"
        ? "Hub Offline"
        : "Checking Hub...";

  return (
    <header className="border-b border-sand-border bg-parchment-elevated bg-halftone">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-4 px-6 py-4">
        <div className="flex flex-wrap items-center gap-8">
          <div className="flex items-center gap-3">
            <span className="inline-flex h-9 w-9 items-center justify-center border border-ink bg-terracotta font-serif text-xl font-bold text-parchment shadow-editorial-sm">
              H
            </span>
            <div className="leading-tight">
              <span className="block font-serif text-2xl font-bold tracking-tight text-ink">
                Homeros Project
              </span>
              <span className="block font-mono text-[10px] uppercase tracking-[0.18em] text-ink-muted">
                Audio Editions Studio
              </span>
            </div>
          </div>

          <nav aria-label="Primary navigation" className="flex items-center gap-1.5">
            {NAV_ITEMS.map((item) => {
              const isActive = activeTab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => onSelectTab(item.id)}
                  className={`border px-3.5 py-1.5 text-sm font-medium transition ${
                    isActive
                      ? "border-ink bg-terracotta text-parchment shadow-editorial-sm"
                      : "border-transparent text-ink-muted hover:border-sand-border hover:bg-parchment hover:text-ink"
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
          className={`inline-flex items-center gap-2 border px-3 py-1 font-mono text-xs font-medium ${badgeClasses}`}
        >
          <span className={`h-2 w-2 rounded-full ${dotClasses}`} />
          <span>{statusLabel}</span>
        </div>
      </div>
    </header>
  );
}
