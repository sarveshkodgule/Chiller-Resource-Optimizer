import React, { useCallback, useEffect, useState } from "react";
import { api } from "./api.js";
import DataView from "./components/DataView.jsx";
import DisruptionView from "./components/DisruptionView.jsx";
import PlanView from "./components/PlanView.jsx";

const SUBTITLE = import.meta.env.VITE_SUBTITLE || "Interview demo for Kirloskar Chillers";

const TABS = [
  { id: "data", label: "1. Team & Orders" },
  { id: "plan", label: "2. Plan" },
  { id: "disruption", label: "3. Disruption" },
];

export default function App() {
  const [tab, setTab] = useState("plan");
  const [data, setData] = useState(null);
  const [plan, setPlan] = useState(null);
  const [active, setActive] = useState(null);
  const [startOnApproved, setStartOnApproved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const run = useCallback(async (action) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      return await action();
    } catch (err) {
      setError(err.message);
      return undefined;
    } finally {
      setBusy(false);
    }
  }, []);

  const refresh = useCallback(async () => {
    const [health, skills, orders, engineers] = await Promise.all([
      api.health(),
      api.getSkills(),
      api.getOrders(),
      api.getEngineers(),
    ]);
    setData({
      storage: health.mongodb,
      skills: skills.skills,
      orders: orders.orders,
      engineers: engineers.engineers,
    });
    const [approved, nextPlan] = await Promise.all([api.getActiveSchedule(), api.getPlan()]);
    setActive(approved.active);
    setPlan(nextPlan);
  }, []);

  useEffect(() => {
    run(refresh);
  }, [run, refresh]);

  const openTab = (id) => {
    setError("");
    setNotice("");
    setStartOnApproved(false);
    setTab(id);
  };

  const approve = (candidate) =>
    run(async () => {
      const res = await api.approve({ ...candidate, approved_by: "Manager" });
      setActive(res.active);
      setNotice(`Plan approved as version ${res.active.version}.`);
      return true;
    });

  return (
    <div className="app-shell">
      <header className="topbar">
        <div>
          <h1>Chiller Design Planner</h1>
          <p>{SUBTITLE}</p>
        </div>
        {data?.storage === "in-memory" && (
          <span className="muted">No database: changes are lost when the server stops</span>
        )}
      </header>

      <nav className="tabs" aria-label="Main navigation">
        {TABS.map((t) => (
          <button
            key={t.id}
            className={tab === t.id ? "active" : ""}
            aria-current={tab === t.id ? "page" : undefined}
            onClick={() => openTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </nav>

      {error && (
        <div className="banner banner-error" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="banner banner-ok" role="status">
          {notice}
        </div>
      )}

      {tab === "plan" && (
        <PlanView
          plan={plan}
          active={active}
          busy={busy}
          onApprove={approve}
          startOnApproved={startOnApproved}
        />
      )}
      {data && tab === "data" && (
        <DataView
          {...data}
          busy={busy}
          run={run}
          onChanged={async (message) => {
            await refresh();
            setNotice(message);
          }}
        />
      )}
      {data && tab === "disruption" && (
        <DisruptionView
          {...data}
          busy={busy}
          run={run}
          onApprove={async (result) => {
            if (await approve(result)) {
              setStartOnApproved(true);
              setTab("plan");
            }
          }}
        />
      )}
    </div>
  );
}
