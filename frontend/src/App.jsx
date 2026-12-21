import React, { useEffect, useState } from "react";
import { api } from "./api.js";
import GanttChart from "./components/GanttChart.jsx";

const STEPS = [
  { id: 1, title: "Problem & Data", subtitle: "Orders & Engineers" },
  { id: 2, title: "Baseline Plan", subtitle: "Scenario 1 (CP-SAT)" },
  { id: 3, title: "Trigger Disruption", subtitle: "Events & Rules" },
  { id: 4, title: "Impact & Mitigations", subtitle: "Before vs After" },
  { id: 5, title: "Audit & History", subtitle: "MongoDB Records" },
];

export default function App() {
  const [step, setStep] = useState(1);
  const [health, setHealth] = useState(null);
  const [skills, setSkills] = useState([]);
  const [eventTypes, setEventTypes] = useState([]);
  const [orders, setOrders] = useState([]);
  const [engineers, setEngineers] = useState([]);
  const [secondaryMultiplier, setSecondaryMultiplier] = useState(null);
  const [baseline, setBaseline] = useState(null);
  const [disruptionResult, setDisruptionResult] = useState(null);
  const [eventJson, setEventJson] = useState("");
  const [runSims, setRunSims] = useState(true);
  const [runs, setRuns] = useState([]);
  const [auditLogs, setAuditLogs] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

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
    const [h, sk, et, ord, eng] = await Promise.all([
      api.health(),
      api.getSkills(),
      api.getEventTypes(),
      api.getOrders(),
      api.getEngineers(),
    ]);
    setHealth(h);
    setSkills(sk.skills);
    setEventTypes(et.event_types);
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

  useEffect(() => {
    (async () => {
      try {
        await refreshCore();
        const preset = await api.getScenario2Preset();
        setEventJson(JSON.stringify(preset, null, 2));
      } catch (err) {
        setError(`Cannot reach FastAPI backend: ${err.message}`);
      }
    })();
  }, []);

  function goToStep(nextStep) {
    setError("");
    setStep(nextStep);
    if (nextStep === 5) {
      refreshHistory().catch(() => {});
    }
  }

  async function handleSolveBaseline() {
    setError("");
    setNotice("");
    setLoading(true);
    try {
      const res = await api.solveBaseline({});
      setBaseline(res);
      setNotice(
        `Step 2 complete: Baseline solved (${res.status}) — weighted tardiness ${res.objective_weighted_tardiness_days}d.`
      );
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
      setError(`Invalid JSON in event editor: ${err.message}`);
      return;
    }
    setLoading(true);
    try {
      const res = await api.runDisruption({
        ...parsed,
        run_mitigation_simulations: runSims,
      });
      setDisruptionResult(res);
      if (res.has_solution) {
        setNotice(
          `Disruption '${res.scenario_id}' re-optimized (${res.status}) — weighted tardiness ${res.objective_weighted_tardiness_days}d.`
        );
        setStep(4);
      } else {
        setError(`Solver returned ${res.status}: ${res.message || "No valid schedule."}`);
      }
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
      setNotice("Loaded original Scenario 2 event preset (E1 leave Days 3–5 + ORD-105).");
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleAddOrder(e) {
    e.preventDefault();
    setError("");
    setNotice("");
    try {
      await api.createOrder({
        ...newOrder,
        capacity_tr: Number(newOrder.capacity_tr),
        priority_weight: Number(newOrder.priority_weight),
        due_day: Number(newOrder.due_day),
      });
      await refreshCore();
      setNotice(`Added order ${newOrder.order_id} to MongoDB.`);
      setNewOrder((prev) => ({ ...prev, order_id: "", chiller_type: "" }));
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleAddEngineer(e) {
    e.preventDefault();
    setError("");
    setNotice("");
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
      setNotice(`Added engineer ${newEngineer.engineer_id} to MongoDB.`);
      setNewEngineer({ engineer_id: "", name: "", primary_skills: "", secondary_skills: "" });
    } catch (err) {
      setError(err.message);
    }
  }

  function isStepDone(id) {
    if (id === 1) return orders.length > 0 && engineers.length > 0;
    if (id === 2) return Boolean(baseline?.has_solution);
    if (id === 3) return Boolean(disruptionResult?.has_solution);
    if (id === 4) return Boolean(disruptionResult?.has_solution);
    if (id === 5) return runs.length > 0 || Boolean(disruptionResult?.audit_log?.length);
    return false;
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <div>
          <h1>Chiller Resource Allocation Optimizer</h1>
          <p>Guided End-to-End Flow · OR-Tools CP-SAT · FastAPI · React + Vite · MongoDB</p>
        </div>
        <div className="status-pills">
          <span className={`pill ${health ? "pill-ok" : "pill-warn"}`}>
            API: {health ? `v${health.version}` : "offline"}
          </span>
          <span className={`pill ${health?.mongodb === "connected" ? "pill-ok" : "pill-warn"}`}>
            MongoDB: {health?.mongodb || "unknown"}
          </span>
          <span className="pill">Events: {eventTypes.length || 0}</span>
        </div>
      </header>

      <nav className="stepper" aria-label="Workflow steps">
        {STEPS.map((s, idx) => (
          <React.Fragment key={s.id}>
            <button
              className={`step-btn ${step === s.id ? "active" : ""} ${isStepDone(s.id) ? "done" : ""}`}
              onClick={() => goToStep(s.id)}
            >
              <span className="step-num">{isStepDone(s.id) && step !== s.id ? "✓" : s.id}</span>
              <span>{s.title}</span>
            </button>
            {idx < STEPS.length - 1 && <span className="step-arrow">→</span>}
          </React.Fragment>
        ))}
      </nav>

      {error && <div className="banner banner-error">{error}</div>}
      {notice && <div className="banner banner-ok">{notice}</div>}

      {/* STEP 1 — PROBLEM & INPUT DATA */}
      {step === 1 && (
        <>
          <div className="problem-box">
            <strong>Step 1 — What is the problem?</strong>
            <p>
              Each custom chiller order must finish <strong>{skills.length || 5} sequential engineering phases</strong> (
              {skills.join(" → ")}). A small team of <strong>{engineers.length} engineers</strong> shares the workload with
              different primary/secondary skills (backup skills take {secondaryMultiplier ?? "1.25"}× duration, rounded up to
              0.5 day), capacity limits, and one-task-at-a-time capacity. Our goal is to minimize{" "}
              <strong>priority-weighted delay</strong> across all orders.
            </p>
          </div>

          <div className="kpi-grid">
            <div className="kpi">
              <div className="kpi-label">Active Orders</div>
              <div className="kpi-value">{orders.length}</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Engineers</div>
              <div className="kpi-value">{engineers.length}</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Sequential Phases</div>
              <div className="kpi-value">{skills.length}</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Secondary Multiplier</div>
              <div className="kpi-value">{secondaryMultiplier != null ? `${secondaryMultiplier}×` : "—"}</div>
            </div>
          </div>

          <section className="card">
            <h2>Orders ({orders.length})</h2>
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>Order ID</th>
                    <th>Type</th>
                    <th>Capacity (TR)</th>
                    <th>Weight</th>
                    <th>Due Day</th>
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
            <h2>Engineers & Skill Matrix ({engineers.length})</h2>
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>Name</th>
                    <th>Primary Skills</th>
                    <th>Secondary Skills</th>
                    <th>Notes / Restrictions</th>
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
            <h2>Optional: Add Dynamic Order or Engineer (No Hardcoding)</h2>
            <form onSubmit={handleAddOrder} style={{ marginBottom: "18px" }}>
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
                  Priority Weight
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
              <button className="btn btn-secondary" type="submit">Add Order</button>
            </form>

            <form onSubmit={handleAddEngineer}>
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
                  Primary Skills (comma-separated)
                  <input
                    value={newEngineer.primary_skills}
                    onChange={(e) => setNewEngineer({ ...newEngineer, primary_skills: e.target.value })}
                  />
                </label>
                <label>
                  Secondary Skills (comma-separated)
                  <input
                    value={newEngineer.secondary_skills}
                    onChange={(e) => setNewEngineer({ ...newEngineer, secondary_skills: e.target.value })}
                  />
                </label>
              </div>
              <button className="btn btn-secondary" type="submit">Add Engineer</button>
            </form>
          </section>

          <div className="step-footer">
            <span className="muted">Everything is loaded dynamically from MongoDB / validated JSON.</span>
            <button className="btn" onClick={() => goToStep(2)}>
              Next: Step 2 — Solve Baseline →
            </button>
          </div>
        </>
      )}

      {/* STEP 2 — BASELINE PLAN */}
      {step === 2 && (
        <>
          <div className="problem-box">
            <strong>Step 2 — How is the baseline schedule solved?</strong>
            <p>
              <strong>Google OR-Tools CP-SAT</strong> (constraint optimization — <em>not</em> a trained ML model) evaluates
              eligible assignments, enforces sequential task order and non-overlapping capacity, and minimizes{" "}
              <code>Σ weight × max(0, completion − due)</code>.
            </p>
          </div>

          <div className="kpi-grid">
            <div className="kpi">
              <div className="kpi-label">Solver Status</div>
              <div className="kpi-value">{baseline?.status || "Not run"}</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Weighted Tardiness</div>
              <div className="kpi-value">
                {baseline?.objective_weighted_tardiness_days != null
                  ? `${baseline.objective_weighted_tardiness_days}d`
                  : "—"}
              </div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Scheduled Tasks</div>
              <div className="kpi-value">{baseline?.tasks?.length || 0}</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Solve Time</div>
              <div className="kpi-value">
                {baseline?.wall_time_seconds != null ? `${baseline.wall_time_seconds}s` : "—"}
              </div>
            </div>
          </div>

          <section className="card">
            <div className="card-header">
              <h2>Scenario 1 — Baseline Gantt Schedule</h2>
              <button className="btn" onClick={handleSolveBaseline} disabled={loading}>
                {loading ? "Solving..." : baseline ? "Re-Solve Baseline" : "Solve Baseline"}
              </button>
            </div>
            <GanttChart
              tasks={baseline?.tasks || []}
              engineers={baseline?.engineers || engineers}
              orders={baseline?.orders || orders}
              secondaryMultiplier={baseline?.secondary_skill_multiplier ?? secondaryMultiplier}
            />
          </section>

          {baseline?.order_summaries?.length > 0 && (
            <section className="card">
              <h2>Baseline Order Summary</h2>
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Order</th>
                      <th>Chiller</th>
                      <th>Priority</th>
                      <th>Due Day</th>
                      <th>Completion</th>
                      <th>Tardiness</th>
                      <th>Weighted</th>
                    </tr>
                  </thead>
                  <tbody>
                    {baseline.order_summaries.map((s) => (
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

          <div className="step-footer">
            <button className="btn btn-secondary" onClick={() => goToStep(1)}>
              ← Back to Data
            </button>
            <button className="btn" onClick={() => goToStep(3)}>
              Next: Step 3 — Trigger Disruption →
            </button>
          </div>
        </>
      )}

      {/* STEP 3 — TRIGGER DISRUPTION */}
      {step === 3 && (
        <>
          <div className="problem-box">
            <strong>Step 3 — What happens when a disruption hits?</strong>
            <p>
              Submit any JSON batch using our <strong>{eventTypes.length} atomic event types</strong> (leave, rush order,
              priority/due change, cancellation, rework, holiday, outage, overtime, subcontractor, cross-training). Completed
              work before <code>cutoff_day</code> stays <strong>frozen</strong> while CP-SAT re-plans the rest.
            </p>
          </div>

          <section className="card">
            <div className="card-header">
              <h2>Disruption Event Batch (JSON)</h2>
              <button className="btn btn-secondary" onClick={handleLoadPreset}>
                Load Scenario 2 Preset
              </button>
            </div>
            <textarea
              className="json-editor"
              value={eventJson}
              onChange={(e) => setEventJson(e.target.value)}
            />
            <div className="actions-row">
              <button className="btn" onClick={handleRunDisruption} disabled={loading}>
                {loading ? "Re-optimizing..." : "Re-Optimize & Analyze Impact →"}
              </button>
              <label className="checkbox-row">
                <input
                  type="checkbox"
                  checked={runSims}
                  onChange={(e) => setRunSims(e.target.checked)}
                />
                Run real CP-SAT mitigation simulations
              </label>
            </div>
          </section>

          <div className="step-footer">
            <button className="btn btn-secondary" onClick={() => goToStep(2)}>
              ← Back to Baseline
            </button>
            {disruptionResult?.has_solution && (
              <button className="btn" onClick={() => goToStep(4)}>
                View Last Results (Step 4) →
              </button>
            )}
          </div>
        </>
      )}

      {/* STEP 4 — IMPACT & MITIGATIONS */}
      {step === 4 && (
        <>
          <div className="problem-box">
            <strong>Step 4 — Impact & Simulation-Backed Recommendations</strong>
            <p>
              Every number below comes from an executed CP-SAT solve—<strong>zero guessed savings</strong>. Compare before
              vs after, inspect bottlenecks and utilization (excluding leave), and review real mitigation trade-offs.
            </p>
          </div>

          {!disruptionResult?.has_solution ? (
            <section className="card">
              <p className="muted">No disruption run yet. Go to Step 3 to trigger a disruption event batch.</p>
              <button className="btn" onClick={() => goToStep(3)}>Go to Step 3 →</button>
            </section>
          ) : (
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
                <h2>Updated Schedule Gantt (Leave Shaded + Frozen Boundary)</h2>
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
                <h2>Before vs After — Order Comparison</h2>
                <div className="table-scroll">
                  <table>
                    <thead>
                      <tr>
                        <th>Order</th>
                        <th>Priority</th>
                        <th>Due</th>
                        <th>Baseline Done</th>
                        <th>Disruption Done</th>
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
                <h2>Engineer Utilization (Excluding Leave)</h2>
                <div className="table-scroll">
                  <table>
                    <thead>
                      <tr>
                        <th>Engineer</th>
                        <th>Name</th>
                        <th>Baseline Days</th>
                        <th>Disruption Days</th>
                        <th>Available Days</th>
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
                          <td>{u.available_days}</td>
                          <td>{u.utilization_before_pct}%</td>
                          <td>{u.utilization_after_pct}%</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>

              <section className="card">
                <h2>Simulation-Backed Mitigation Recommendations</h2>
                <div className="rec-grid">
                  {(disruptionResult.recommendations || []).map((rec) => (
                    <div key={rec.recommendation_id} className="rec-card">
                      <h3>
                        {rec.recommendation_id}: {rec.proposed_action}
                      </h3>
                      <p><strong>Target:</strong> {rec.affected_target}</p>
                      <p><strong>Reason:</strong> {rec.reason}</p>
                      <p><strong>Benefit:</strong> {rec.expected_benefit}</p>
                      <p><strong>Downside:</strong> {rec.potential_downside}</p>
                      <p><strong>Cost:</strong> {rec.additional_cost}</p>
                      <p><strong>Status:</strong> <code>{rec.simulation_status}</code></p>
                    </div>
                  ))}
                </div>
              </section>
            </>
          )}

          <div className="step-footer">
            <button className="btn btn-secondary" onClick={() => goToStep(3)}>
              ← Modify Events
            </button>
            <button className="btn" onClick={() => goToStep(5)}>
              Next: Step 5 — Audit & History →
            </button>
          </div>
        </>
      )}

      {/* STEP 5 — AUDIT & HISTORY */}
      {step === 5 && (
        <>
          <div className="problem-box">
            <strong>Step 5 — Traceability & MongoDB History</strong>
            <p>
              Every disruption event is recorded in an immutable audit log, and every baseline/disruption run is persisted
              to MongoDB so management can review past decisions.
            </p>
          </div>

          {disruptionResult?.audit_log?.length > 0 && (
            <section className="card">
              <h2>Latest Run Event Audit Log (`{disruptionResult.scenario_id}`)</h2>
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>Event ID</th>
                      <th>Type</th>
                      <th>Status</th>
                      <th>Message</th>
                    </tr>
                  </thead>
                  <tbody>
                    {disruptionResult.audit_log.map((entry) => (
                      <tr key={entry.event_id}>
                        <td>{entry.sequence}</td>
                        <td>{entry.event_id}</td>
                        <td>{entry.event_type}</td>
                        <td>{entry.status}</td>
                        <td>{entry.message}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          <section className="card">
            <div className="card-header">
              <h2>Saved Schedule Runs (MongoDB)</h2>
              <button className="btn btn-secondary" onClick={() => refreshHistory()}>
                Refresh
              </button>
            </div>
            {runs.length === 0 ? (
              <p className="muted">No saved runs yet (or MongoDB is offline).</p>
            ) : (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Scenario</th>
                      <th>Type</th>
                      <th>Status</th>
                      <th>Weighted Tardiness</th>
                      <th>Tasks</th>
                      <th>Horizon</th>
                      <th>Created At</th>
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
            <h2>Stored Audit Logs (MongoDB)</h2>
            {auditLogs.length === 0 ? (
              <p className="muted">No audit logs yet.</p>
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

          <div className="step-footer">
            <button className="btn btn-secondary" onClick={() => goToStep(4)}>
              ← Back to Impact
            </button>
            <button className="btn" onClick={() => goToStep(1)}>
              ↺ Start Over (Step 1)
            </button>
          </div>
        </>
      )}
    </div>
  );
}
