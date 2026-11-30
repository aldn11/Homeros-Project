import { useEffect, useState } from "react";

import { fetchHubHealth, type HubHealthResponse } from "./api/health";
import { TopNav, type NavTab } from "./components/TopNav";
import { ActiveQueuePage } from "./pages/ActiveQueuePage";
import { LibraryPage } from "./pages/LibraryPage";
import { WorkersPage } from "./pages/WorkersPage";

const HEALTH_POLL_INTERVAL_MS = 10_000;

export function App() {
  const [activeTab, setActiveTab] = useState<NavTab>("library");
  const [healthState, setHealthState] = useState<"loading" | "online" | "offline">("loading");
  const [health, setHealth] = useState<HubHealthResponse | null>(null);

  useEffect(() => {
    let active = true;

    const checkHealth = async () => {
      const controller = new AbortController();
      try {
        const data = await fetchHubHealth(controller.signal);
        if (active) {
          setHealth(data);
          setHealthState(data.status === "ok" ? "online" : "offline");
        }
      } catch {
        if (active) {
          setHealth(null);
          setHealthState("offline");
        }
      }
    };

    void checkHealth();
    const timer = window.setInterval(() => {
      void checkHealth();
    }, HEALTH_POLL_INTERVAL_MS);

    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, []);

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <TopNav
        activeTab={activeTab}
        onSelectTab={setActiveTab}
        healthState={healthState}
        health={health}
      />

      <main className="mx-auto max-w-6xl px-6 py-8">
        {activeTab === "library" && <LibraryPage />}
        {activeTab === "queue" && <ActiveQueuePage />}
        {activeTab === "workers" && <WorkersPage />}
      </main>
    </div>
  );
}
