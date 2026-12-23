import React, { useEffect, useState } from "react";
import { api } from "./api.js";
import GanttChart from "./components/GanttChart.jsx";

const TABS = [
  { id: "schedule", label: "Schedule" },
  { id: "disruptions", label: "Disruptions" },
  { id: "assistant", label: "Assistant" },
  { id: "data", label: "Data & History" },
];

function BottleneckTable({ ranking, current }) {
  if (!ranking?.length) return null;
  const best = ranking[0].improvement_days;
  return (
    <div style={{ marginTop: "16px" }}>
      <h3 className="sub-heading">Bottleneck ranking: what if we had one more engineer like…</h3>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Engineer</th>
              <th>Primary skills</th>
              <th>Weighted tardiness (now {current}d)</th>
              <th>Improvement</th>
            </tr>
          </thead>
          <tbody>
            {ranking.map((r) => (
              <tr key={r.engineer_id}>
                <td>
                  <strong>{r.engineer_id}</strong> — {r.name}{" "}
                  {best > 0 && r.improvement_days === best && (
                    <span className="badge badge-slipped">Primary bottleneck</span>
                  )}
                </td>
                <td>{r.primary_skills.join(", ")}</td>
                <td>{r.weighted_tardiness_with_extra}d</td>
                <td>{r.improvement_days}d</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function describeAssistantContext(eventJson) {
  try {
    const parsed = JSON.parse(eventJson);
    if (Array.isArray(parsed?.events) && parsed.events.length > 0) {
      const types = parsed.events.map((e) => e.event_type).join(", ");
      return `Answers include the ${parsed.events.length} event(s) in the Disruptions tab: ${types}.`;
    }
  } catch {
    // Invalid editor JSON is ignored, so answers fall back to the baseline.
  }
  return "Answers use the baseline schedule (no disruption events loaded).";
}

export default function App() {
  const [tab, setTab] = useState("schedule");
  const [health, setHealth] = useState(null);
  const [skills, setSkills] = useState([]);
  const [orders, setOrders] = useState([]);
  const [engineers, setEngineers] = useState([]);
  const [secondaryMultiplier, setSecondaryMultiplier] = useState(null);
  const [baseline, setBaseline] = useState(null);
  const [activeSchedule, setActiveSchedule] = useState(null);
  const [scheduleView, setScheduleView] = useState("draft");
  const [approverName, setApproverName] = useState("Manager");
  const [notice, setNotice] = useState("");
  const [disruptionResult, setDisruptionResult] = useState(null);
  const [eventJson, setEventJson] = useState("");
  const [nlText, setNlText] = useState("");
  const [nlCutoffDay, setNlCutoffDay] = useState(3);
  const [runSims, setRunSims] = useState(true);
  const [assistantQuestion, setAssistantQuestion] = useState("");
  const [assistantReply, setAssistantReply] = useState(null);
  const [runs, setRuns] = useState([]);
  const [auditLogs, setAuditLogs] = useState([]);
  const [showAddOrder, setShowAddOrder] = useState(false);
  const [showAddEngineer, setShowAddEngineer] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const [newOrder, setNewOrder] = useState({
    order_id: "",
    chiller_type: "",
    capacity_tr: 100,
    priority_weight: 2,
    due_day: 14,
    task_durations_days: {},
  });

  const [newEngineer, setNewEngineer] = useState({
    engineer_id: "",
    name: "",
    primary_skills: "",
    secondary_skills: "",
  });

  async function refreshCore() {
    const [h, sk, ord, eng] = await Promise.all([
      api.health(),
      api.getSkills(),
      api.getOrders(),
      api.getEngineers(),
    ]);
    setHealth(h);
    setSkills(sk.skills);
    setOrders(ord.orders);
    setEngineers(eng.engineers);
    setSecondaryMultiplier(eng.secondary_skill_multiplier);
    setNewOrder((prev) => {
      if (Object.keys(prev.task_durations_days).length) return prev;
      const initial = {};
      sk.skills.forEach((s) => {
        initial[s] = 1;
      });
      return { ...prev, task_durations_days: initial };
    });
  }

  async function refreshHistory() {
    const [r, a] = await Promise.all([api.getRuns(), api.getAuditLogs()]);
    setRuns(r.runs || []);
    setAuditLogs(a.audit_logs || []);
  }

  async function refreshPreview({ initial = false } = {}) {
    const [activeRes, previewRes] = await Promise.all([
      api.getActiveSchedule(),
      api.getAutoPreview(),
    ]);
    setActiveSchedule(activeRes.active || null);
    setBaseline(previewRes);
    // An approved disruption plan differs from the baseline draft, so open on it.
    if (initial && activeRes.active?.run_type === "disruption") setScheduleView("active");
  }

  useEffect(() => {
    (async () => {
      try {
        await refreshCore();
        await refreshPreview({ initial: true });
        const preset = await api.getScenario2Preset();
        setEventJson(JSON.stringify(preset, null, 2));
      } catch (err) {
        setError(`Cannot reach API: ${err.message}`);
      }
    })();
  }, []);

  function switchTab(nextTab) {
    setError("");
    setNotice("");
    setTab(nextTab);
    if (nextTab === "data") {
      refreshHistory().catch(() => {});
    }
  }

  async function handleRefreshPreview() {
    setError("");
    setNotice("");
    setLoading(true);
    try {
      await refreshPreview();
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  async function handleApproveSchedule(candidate) {
    if (!candidate?.tasks?.length) return;
    setError("");
    setNotice("");
    setLoading(true);
    try {
      const res = await api.approveSchedule({
        scenario_id: candidate.scenario_id,
        run_type: candidate.run_type || "baseline",
        status: candidate.status,
        horizon_days: candidate.horizon_days,
        objective_weighted_tardiness_days: candidate.objective_weighted_tardiness_days,
        secondary_skill_multiplier: candidate.secondary_skill_multiplier,
        tasks: candidate.tasks,
        order_summaries: candidate.order_summaries || [],
        engineers: candidate.engineers || engineers,
        orders: candidate.orders || orders,
        leave_windows: candidate.leave_windows || [],
        cutoff_day: candidate.cutoff_day ?? null,
        approved_by: approverName.trim() || "Manager",
      });
      setActiveSchedule(res.active);
      setNotice(`Schedule v${res.active.version} approved and assigned.`);
      setScheduleView("active");
      setTab("schedule");
      await refreshPreview();
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  async function handleRunDisruption() {
    setError("");
    setNotice("");
    let parsed;
    try {
      parsed = JSON.parse(eventJson);
    } catch (err) {
      setError(`Invalid JSON: ${err.message}`);
      return;
    }
    setLoading(true);
    try {
      const res = await api.runDisruption({
        ...parsed,
        run_mitigation_simulations: runSims,
      });
      setDisruptionResult(res);
      if (!res.has_solution) {
        setError(`Solver returned ${res.status}: ${res.message || "No valid schedule."}`);
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  async function handleParseText() {
    setError("");
    if (!nlText.trim()) return;
    setLoading(true);
    try {
      const res = await api.parseDisruptionText({
        text: nlText,
        cutoff_day: Number(nlCutoffDay) || 3,
      });
      setEventJson(JSON.stringify(res.batch, null, 2));
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  async function handleLoadPreset() {
    setError("");
    try {
      const preset = await api.getScenario2Preset();
      setEventJson(JSON.stringify(preset, null, 2));
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleAskAssistant(e) {
    e.preventDefault();
    if (!assistantQuestion.trim()) return;
    setError("");
    setLoading(true);
    try {
      let events = null;
      let cutoffDay = 3;
      try {
        const parsed = JSON.parse(eventJson);
        if (Array.isArray(parsed?.events) && parsed.events.length > 0) {
          events = parsed.events;
          cutoffDay = Number(parsed.cutoff_day) || 3;
        }
      } catch {
        // Ignore invalid editor JSON and query baseline context
      }
      const res = await api.askAssistant({
        question: assistantQuestion,
        cutoff_day: cutoffDay,
        events,
        run_simulations: runSims,
      });
      setAssistantReply(res);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  async function handleAddOrder(e) {
    e.preventDefault();
    setError("");
    try {
      await api.createOrder({
        ...newOrder,
        capacity_tr: Number(newOrder.capacity_tr),
        priority_weight: Number(newOrder.priority_weight),
        due_day: Number(newOrder.due_day),
      });
      await refreshCore();
      await refreshPreview();
      setNewOrder((prev) => ({ ...prev, order_id: "", chiller_type: "" }));
      setShowAddOrder(false);
      setNotice("Order added — draft schedule preview updated.");
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleAddEngineer(e) {
    e.preventDefault();
    setError("");
    try {
      await api.createEngineer({
        engineer_id: newEngineer.engineer_id,
        name: newEngineer.name,
        primary_skills: newEngineer.primary_skills
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean),
        secondary_skills: newEngineer.secondary_skills
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean),
      });
      await refreshCore();
      await refreshPreview();
      setNewEngineer({ engineer_id: "", name: "", primary_skills: "", secondary_skills: "" });
      setShowAddEngineer(false);
      setNotice("Engineer added — draft schedule preview updated.");
    } catch (err) {
      setError(err.message);
    }
  }

  const showActive = scheduleView === "active" && Boolean(activeSchedule);
  const shown = showActive ? activeSchedule : baseline;

  return (
    <div className="app-shell">
      <header className="topbar">
        <h1>Chiller Resource Allocation Optimizer</h1>
        <div className="status-pills">
          <span className={`pill ${health ? "pill-ok" : "pill-warn"}`}>
            API: {health ? `v${health.version}` : "offline"}
          </span>
          <span className={`pill ${health?.mongodb === "connected" ? "pill-ok" : "pill-warn"}`}>
            DB: {health?.mongodb || "unknown"}
          </span>
        </div>
      </header>

      <nav className="tabs" aria-label="Main navigation">
        {TABS.map((t) => (
          <button
            key={t.id}
            className={`tab-btn ${tab === t.id ? "active" : ""}`}
            onClick={() => switchTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </nav>

      {error && <div className="banner banner-error">{error}</div>}
      {notice && <div className="banner banner-ok">{notice}</div>}

      {/* SCHEDULE */}
      {tab === "schedule" && (
        <>
          <div
            className={`approval-bar ${
              showActive || (baseline?.diff_vs_active?.has_active && baseline.diff_vs_active.changed_task_count === 0)
                ? "approval-active"
                : "approval-draft"
            }`}
          >
            <div>
              <strong>
                {showActive || (baseline?.diff_vs_active?.has_active && baseline.diff_vs_active.changed_task_count === 0)
                  ? `Active Schedule (v${activeSchedule?.version})`
                  : activeSchedule
                  ? `Draft Preview (changes vs. Active v${activeSchedule.version}: ${baseline?.diff_vs_active?.changed_task_count ?? 0} task(s))`
                  : "Draft Preview — Not Yet Approved"}
              </strong>
              <div className="muted">
                {activeSchedule
                  ? `Last approved by ${activeSchedule.approved_by} (v${activeSchedule.version}, tardiness ${activeSchedule.objective_weighted_tardiness_days}d)`
                  : "Automatically computed by CP-SAT. Review below and click Approve & Assign."}
              </div>
            </div>
            <div className="approval-actions">
              <input
                style={{ width: "130px" }}
                placeholder="Approved by"
                value={approverName}
                onChange={(e) => setApproverName(e.target.value)}
              />
              <button
                className="btn"
                onClick={() => handleApproveSchedule(baseline)}
                disabled={loading || showActive || !baseline?.has_solution}
                title={showActive ? "Switch to the baseline draft to approve it" : undefined}
              >
                Approve & Assign
              </button>
              <button className="btn btn-secondary" onClick={handleRefreshPreview} disabled={loading}>
                {loading ? "Updating..." : "Refresh Preview"}
              </button>
              <a className="btn btn-secondary" href={api.exportCsvUrl()} style={{ textDecoration: "none" }}>
                {activeSchedule ? `Export Approved v${activeSchedule.version} CSV` : "Export Draft CSV"}
              </a>
            </div>
          </div>

          {activeSchedule && (
            <div className="view-toggle" role="group" aria-label="Schedule version">
              <button
                className={`tab-btn ${showActive ? "" : "active"}`}
                aria-pressed={!showActive}
                onClick={() => setScheduleView("draft")}
              >
                Baseline draft
              </button>
              <button
                className={`tab-btn ${showActive ? "active" : ""}`}
                aria-pressed={showActive}
                onClick={() => setScheduleView("active")}
              >
                Approved v{activeSchedule.version}
                {activeSchedule.run_type === "disruption" ? " (disruption plan)" : ""}
              </button>
            </div>
          )}

          <div className="kpi-grid">
            <div className="kpi">
              <div className="kpi-label">Orders</div>
              <div className="kpi-value">{shown?.orders?.length ?? orders.length}</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Engineers</div>
              <div className="kpi-value">{engineers.length}</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Solver Status</div>
              <div className="kpi-value">{shown?.status || "Solving…"}</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Weighted Tardiness</div>
              <div className="kpi-value">
                {shown?.objective_weighted_tardiness_days != null
                  ? `${shown.objective_weighted_tardiness_days}d`
                  : "—"}
              </div>
            </div>
          </div>

          {!showActive && baseline?.diff_vs_active?.has_active && baseline.diff_vs_active.changed_task_count > 0 && (
            <section className="card">
              <h2>
                Draft vs. Active v{baseline.diff_vs_active.active_version} Diff
              </h2>
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Order</th>
                      <th>Active Done</th>
                      <th>Draft Done</th>
                      <th>Change</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {baseline.diff_vs_active.order_diffs.map((d) => (
                      <tr key={d.order_id}>
                        <td>{d.order_id}</td>
                        <td>{d.active_completion_day ?? "—"}</td>
                        <td>{d.draft_completion_day}</td>
                        <td>
                          {d.delta_days != null ? `${d.delta_days > 0 ? "+" : ""}${d.delta_days}d` : "—"}
                        </td>
                        <td>
                          <span className={`badge badge-${d.status.toLowerCase()}`}>{d.status}</span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          <section className="card">
            <div className="card-header">
              <h2>Schedule Gantt ({showActive ? `Approved v${activeSchedule.version}` : "Baseline Draft"})</h2>
            </div>
            <GanttChart
              tasks={shown?.tasks || []}
              engineers={shown?.engineers || engineers}
              orders={shown?.orders || orders}
              leaveWindows={shown?.leave_windows || []}
              replanBoundaryDay={shown?.cutoff_day != null ? shown.cutoff_day - 1 : null}
              secondaryMultiplier={shown?.secondary_skill_multiplier ?? secondaryMultiplier}
            />
          </section>

          {!showActive && baseline?.analytics && (
            <section className="card">
              <h2>
                Utilization & Bottleneck Analysis ({baseline.analytics.measurement_window_days}d window)
              </h2>
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Engineer</th>
                      <th>Assigned</th>
                      <th>Available</th>
                      <th>Utilization</th>
                      <th style={{ width: "200px" }}>Load</th>
                    </tr>
                  </thead>
                  <tbody>
                    {baseline.analytics.engineer_utilization.map((u) => (
                      <tr key={u.engineer_id}>
                        <td>
                          <strong>{u.engineer_id}</strong> — {u.name}
                        </td>
                        <td>{u.assigned_days}d</td>
                        <td>{u.available_days}d</td>
                        <td>{u.utilization_pct}%</td>
                        <td>
                          <div className="util-bar-track">
                            <div
                              className={`util-bar-fill ${u.utilization_pct >= 80 ? "util-bar-high" : ""}`}
                              style={{ width: `${Math.min(u.utilization_pct, 100)}%` }}
                            />
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <BottleneckTable
                ranking={baseline.analytics.bottleneck_ranking}
                current={baseline.objective_weighted_tardiness_days}
              />
              {baseline.analytics.single_point_of_failure_tasks?.length > 0 && (
                <div style={{ marginTop: "12px" }}>
                  <strong style={{ fontSize: "0.86rem" }}>Single-Point-of-Failure Tasks (1 eligible engineer):</strong>
                  <div className="spof-list">
                    {baseline.analytics.single_point_of_failure_tasks.map((s) => (
                      <span key={`${s.order_id}-${s.skill}`} className="spof-chip">
                        {s.order_id} · {s.skill} → {s.only_engineer_id} ({s.only_engineer_name})
                      </span>
                    ))}
                  </div>
                </div>
              )}
            </section>
          )}

          {shown?.order_summaries?.length > 0 && (
            <section className="card">
              <h2>Order Summary</h2>
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Order</th>
                      <th>Chiller</th>
                      <th>Weight</th>
                      <th>Due Day</th>
                      <th>Completion</th>
                      <th>Tardiness</th>
                      <th>Weighted</th>
                    </tr>
                  </thead>
                  <tbody>
                    {shown.order_summaries.map((s) => (
                      <tr key={s.order_id}>
                        <td>{s.order_id}</td>
                        <td>{s.chiller_type}</td>
                        <td>{s.priority_weight}</td>
                        <td>{s.due_day}</td>
                        <td>{s.completion_day}</td>
                        <td>{s.tardiness_days}d</td>
                        <td>{s.weighted_tardiness_days}d</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </>
      )}

      {/* DISRUPTIONS */}
      {tab === "disruptions" && (
        <>
          <section className="card">
            <div className="card-header">
              <h2>Disruption Events</h2>
              <button className="btn btn-secondary" onClick={handleLoadPreset}>
                Load Scenario 2
              </button>
            </div>

            <div className="inline-row">
              <input
                placeholder="e.g. Anil is on leave Days 3-5 and cancel ORD-104"
                value={nlText}
                onChange={(e) => setNlText(e.target.value)}
              />
              <input
                className="cutoff-input"
                type="number"
                min="1"
                title="Cutoff Day"
                value={nlCutoffDay}
                onChange={(e) => setNlCutoffDay(e.target.value)}
              />
              <button className="btn btn-secondary" onClick={handleParseText} disabled={loading}>
                Parse
              </button>
            </div>

            <textarea
              className="json-editor"
              value={eventJson}
              onChange={(e) => setEventJson(e.target.value)}
            />

            <div className="actions-row">
              <button className="btn" onClick={handleRunDisruption} disabled={loading}>
                {loading ? "Re-optimizing..." : "Re-Optimize"}
              </button>
              <label className="checkbox-row">
                <input
                  type="checkbox"
                  checked={runSims}
                  onChange={(e) => setRunSims(e.target.checked)}
                />
                Run mitigation simulations
              </label>
            </div>
          </section>

          {disruptionResult?.has_solution && (
            <>
              <div className="kpi-grid">
                <div className="kpi">
                  <div className="kpi-label">Status</div>
                  <div className="kpi-value">{disruptionResult.status}</div>
                </div>
                <div className="kpi">
                  <div className="kpi-label">Baseline Tardiness</div>
                  <div className="kpi-value">{disruptionResult.baseline_weighted_tardiness_days}d</div>
                </div>
                <div className="kpi">
                  <div className="kpi-label">Disruption Tardiness</div>
                  <div className="kpi-value">{disruptionResult.objective_weighted_tardiness_days}d</div>
                </div>
                <div className="kpi">
                  <div className="kpi-label">Delta</div>
                  <div className="kpi-value">
                    {disruptionResult.comparison?.weighted_tardiness_delta != null
                      ? `${disruptionResult.comparison.weighted_tardiness_delta > 0 ? "+" : ""}${disruptionResult.comparison.weighted_tardiness_delta}d`
                      : "—"}
                  </div>
                </div>
              </div>

              <section className="card">
                <div className="card-header">
                  <h2>Updated Schedule (Draft)</h2>
                  <button
                    className="btn"
                    onClick={() => handleApproveSchedule(disruptionResult)}
                    disabled={loading}
                  >
                    Approve & Assign
                  </button>
                </div>
                <GanttChart
                  tasks={disruptionResult.tasks}
                  engineers={disruptionResult.engineers}
                  orders={disruptionResult.orders}
                  leaveWindows={disruptionResult.leave_windows}
                  replanBoundaryDay={disruptionResult.cutoff_day - 1}
                  secondaryMultiplier={disruptionResult.secondary_skill_multiplier}
                />
              </section>

              <section className="card">
                <h2>Order Comparison</h2>
                <div className="table-scroll">
                  <table>
                    <thead>
                      <tr>
                        <th>Order</th>
                        <th>Weight</th>
                        <th>Due</th>
                        <th>Before</th>
                        <th>After</th>
                        <th>Slippage</th>
                        <th>Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(disruptionResult.comparison?.order_comparisons || []).map((c) => (
                        <tr key={c.order_id}>
                          <td>{c.order_id}</td>
                          <td>{c.priority_weight}</td>
                          <td>{c.due_day}</td>
                          <td>{c.baseline_completion_day ?? "—"}</td>
                          <td>{c.disruption_completion_day}</td>
                          <td>
                            {c.slippage_days != null
                              ? `${c.slippage_days > 0 ? "+" : ""}${c.slippage_days}d`
                              : "—"}
                          </td>
                          <td>
                            <span className={`badge badge-${c.status.toLowerCase()}`}>{c.status}</span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>

              <section className="card">
                <h2>Engineer Utilization</h2>
                <div className="table-scroll">
                  <table>
                    <thead>
                      <tr>
                        <th>Engineer</th>
                        <th>Name</th>
                        <th>Before Days</th>
                        <th>After Days</th>
                        <th>Available Before</th>
                        <th>Available After</th>
                        <th>Before %</th>
                        <th>After %</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(disruptionResult.comparison?.engineer_utilization || []).map((u) => (
                        <tr key={u.engineer_id}>
                          <td>{u.engineer_id}</td>
                          <td>{u.name}</td>
                          <td>{u.baseline_assigned_days}</td>
                          <td>{u.disruption_assigned_days}</td>
                          <td>{u.baseline_available_days}</td>
                          <td>{u.available_days}</td>
                          <td>{u.utilization_before_pct}%</td>
                          <td>{u.utilization_after_pct}%</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <BottleneckTable
                  ranking={disruptionResult.bottleneck_ranking}
                  current={disruptionResult.objective_weighted_tardiness_days}
                />
              </section>

              <section className="card">
                <h2>Mitigation Recommendations</h2>
                <div className="rec-grid">
                  {(disruptionResult.recommendations || []).map((rec) => (
                    <div key={rec.recommendation_id} className="rec-card">
                      <div className="rec-head">
                        <h3>{rec.proposed_action}</h3>
                        <span className="badge badge-pending">
                          {rec.approval_status || "PENDING_APPROVAL"}
                        </span>
                      </div>
                      <p><strong>Category:</strong> {rec.category || "—"}</p>
                      <p><strong>Target:</strong> {rec.affected_target}</p>
                      <p><strong>Benefit:</strong> {rec.expected_benefit}</p>
                      <p><strong>Downside:</strong> {rec.potential_downside}</p>
                      <p><strong>Cost:</strong> {rec.additional_cost}</p>
                      <p><strong>Simulation:</strong> <code>{rec.simulation_status}</code></p>
                    </div>
                  ))}
                </div>
              </section>
            </>
          )}
        </>
      )}

      {/* ASSISTANT */}
      {tab === "assistant" && (
        <section className="card">
          <h2>Management Assistant</h2>
          <p className="muted">{describeAssistantContext(eventJson)}</p>
          <form onSubmit={handleAskAssistant} className="inline-row" style={{ marginBottom: "14px" }}>
            <input
              placeholder="Ask e.g. What is the bottleneck? / Why is ORD-103 delayed? / Summarize engineer workload / Compare mitigation alternatives"
              value={assistantQuestion}
              onChange={(e) => setAssistantQuestion(e.target.value)}
            />
            <button className="btn" type="submit" disabled={loading}>
              {loading ? "Thinking..." : "Ask"}
            </button>
          </form>

          {assistantReply && (
            <div className="assistant-reply">
              <div className="reply-meta">
                <span className="badge badge-unchanged">Tool: {assistantReply.tool_name}</span>
                <span className="badge badge-new_order">Mode: {assistantReply.assistant_mode}</span>
              </div>
              <p>{assistantReply.answer}</p>
            </div>
          )}
        </section>
      )}

      {/* DATA & HISTORY */}
      {tab === "data" && (
        <>
          <section className="card">
            <div className="card-header">
              <h2>Orders ({orders.length})</h2>
              <button
                className="btn btn-secondary"
                type="button"
                onClick={() => setShowAddOrder((prev) => !prev)}
              >
                {showAddOrder ? "Cancel" : "+ Add Order"}
              </button>
            </div>
            {showAddOrder && (
              <form onSubmit={handleAddOrder} style={{ marginBottom: "16px" }}>
                <div className="form-grid">
                  <label>
                    Order ID
                    <input
                      required
                      value={newOrder.order_id}
                      onChange={(e) => setNewOrder({ ...newOrder, order_id: e.target.value })}
                    />
                  </label>
                  <label>
                    Chiller Type
                    <input
                      required
                      value={newOrder.chiller_type}
                      onChange={(e) => setNewOrder({ ...newOrder, chiller_type: e.target.value })}
                    />
                  </label>
                  <label>
                    Capacity (TR)
                    <input
                      type="number"
                      min="1"
                      required
                      value={newOrder.capacity_tr}
                      onChange={(e) => setNewOrder({ ...newOrder, capacity_tr: e.target.value })}
                    />
                  </label>
                  <label>
                    Weight
                    <input
                      type="number"
                      min="1"
                      required
                      value={newOrder.priority_weight}
                      onChange={(e) => setNewOrder({ ...newOrder, priority_weight: e.target.value })}
                    />
                  </label>
                  <label>
                    Due Day
                    <input
                      type="number"
                      min="1"
                      required
                      value={newOrder.due_day}
                      onChange={(e) => setNewOrder({ ...newOrder, due_day: e.target.value })}
                    />
                  </label>
                </div>
                <div className="form-grid">
                  {skills.map((skill) => (
                    <label key={skill}>
                      {skill} (days)
                      <input
                        type="number"
                        step="0.5"
                        min="0.5"
                        required
                        value={newOrder.task_durations_days[skill] ?? 1}
                        onChange={(e) =>
                          setNewOrder({
                            ...newOrder,
                            task_durations_days: {
                              ...newOrder.task_durations_days,
                              [skill]: Number(e.target.value),
                            },
                          })
                        }
                      />
                    </label>
                  ))}
                </div>
                <button className="btn" type="submit">Save Order</button>
              </form>
            )}
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>Order ID</th>
                    <th>Type</th>
                    <th>TR</th>
                    <th>Weight</th>
                    <th>Due</th>
                    {skills.map((s) => (
                      <th key={s}>{s}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {orders.map((o) => (
                    <tr key={o.order_id}>
                      <td>{o.order_id}</td>
                      <td>{o.chiller_type}</td>
                      <td>{o.capacity_tr}</td>
                      <td>{o.priority_weight}</td>
                      <td>{o.due_day}</td>
                      {skills.map((s) => (
                        <td key={s}>{o.task_durations_days?.[s]}d</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="card">
            <div className="card-header">
              <h2>Engineers ({engineers.length})</h2>
              <button
                className="btn btn-secondary"
                type="button"
                onClick={() => setShowAddEngineer((prev) => !prev)}
              >
                {showAddEngineer ? "Cancel" : "+ Add Engineer"}
              </button>
            </div>
            {showAddEngineer && (
              <form onSubmit={handleAddEngineer} style={{ marginBottom: "16px" }}>
                <div className="form-grid">
                  <label>
                    Engineer ID
                    <input
                      required
                      value={newEngineer.engineer_id}
                      onChange={(e) => setNewEngineer({ ...newEngineer, engineer_id: e.target.value })}
                    />
                  </label>
                  <label>
                    Name
                    <input
                      required
                      value={newEngineer.name}
                      onChange={(e) => setNewEngineer({ ...newEngineer, name: e.target.value })}
                    />
                  </label>
                  <label>
                    Primary Skills
                    <input
                      placeholder="Comma-separated"
                      value={newEngineer.primary_skills}
                      onChange={(e) => setNewEngineer({ ...newEngineer, primary_skills: e.target.value })}
                    />
                  </label>
                  <label>
                    Secondary Skills
                    <input
                      placeholder="Comma-separated"
                      value={newEngineer.secondary_skills}
                      onChange={(e) => setNewEngineer({ ...newEngineer, secondary_skills: e.target.value })}
                    />
                  </label>
                </div>
                <button className="btn" type="submit">Save Engineer</button>
              </form>
            )}
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>Name</th>
                    <th>Primary Skills</th>
                    <th>Secondary Skills</th>
                    <th>Notes</th>
                  </tr>
                </thead>
                <tbody>
                  {engineers.map((eng) => (
                    <tr key={eng.engineer_id}>
                      <td>{eng.engineer_id}</td>
                      <td>{eng.name}</td>
                      <td>{(eng.primary_skills || []).join(", ")}</td>
                      <td>{(eng.secondary_skills || []).join(", ") || "—"}</td>
                      <td>{eng.notes || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="card">
            <div className="card-header">
              <h2>Run History</h2>
              <button className="btn btn-secondary" onClick={() => refreshHistory()}>
                Refresh
              </button>
            </div>
            {runs.length === 0 ? (
              <p className="muted">No saved runs.</p>
            ) : (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Scenario</th>
                      <th>Type</th>
                      <th>Status</th>
                      <th>Tardiness</th>
                      <th>Tasks</th>
                      <th>Horizon</th>
                      <th>Created</th>
                    </tr>
                  </thead>
                  <tbody>
                    {runs.map((r, i) => (
                      <tr key={i}>
                        <td>{r.scenario_id}</td>
                        <td>{r.run_type}</td>
                        <td>{r.status}</td>
                        <td>{r.weighted_tardiness_days ?? "N/A"}d</td>
                        <td>{r.task_count}</td>
                        <td>{r.horizon_days}d</td>
                        <td>{r.created_at || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="card">
            <h2>Audit Logs</h2>
            {auditLogs.length === 0 ? (
              <p className="muted">No audit logs.</p>
            ) : (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Scenario</th>
                      <th>Event ID</th>
                      <th>Type</th>
                      <th>Status</th>
                      <th>Message</th>
                    </tr>
                  </thead>
                  <tbody>
                    {auditLogs.map((a, i) => (
                      <tr key={i}>
                        <td>{a.scenario_id}</td>
                        <td>{a.event_id}</td>
                        <td>{a.event_type}</td>
                        <td>{a.status}</td>
                        <td>{a.message}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
