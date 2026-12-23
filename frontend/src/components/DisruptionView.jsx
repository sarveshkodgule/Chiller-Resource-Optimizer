import React, { useState } from "react";
import { api } from "../api.js";
import AskBox from "./AskBox.jsx";
import GanttChart from "./GanttChart.jsx";
import {
  ApproveForm,
  BottleneckTable,
  Details,
  Kpis,
  PRIORITIES,
  SHORT_SKILL,
  SkillDurations,
  Table,
  WaitingTable,
  bottleneckNames,
  toNumbers,
} from "./common.jsx";

const EVENT_FORMS = {
  ENGINEER_LEAVE: { label: "Engineer on leave", fields: ["engineer_id", "start_day", "end_day"] },
  NEW_ORDER: {
    label: "Urgent new order",
    fields: ["new_order_id", "chiller_type", "capacity_tr", "priority_weight", "due_day", "durations"],
  },
  ORDER_CANCELLED: { label: "Order cancelled", fields: ["order_id"] },
  ORDER_DUE_DATE_CHANGED: { label: "Due date changed", fields: ["order_id", "due_day"] },
  ORDER_PRIORITY_CHANGED: { label: "Priority changed", fields: ["order_id", "priority_weight"] },
  TASK_DURATION_INCREASED: {
    label: "Task takes longer",
    fields: ["order_id", "task_name", "delta_days"],
  },
  REWORK_TASK_ADDED: {
    label: "Rework needed",
    fields: ["order_id", "task_name", "duration_days"],
  },
  SUBCONTRACTOR_ADDED: { label: "Extra person joins", fields: ["name", "skill"] },
};

const NUMBER_FIELDS = {
  start_day: "From day",
  end_day: "To day",
  due_day: "Due day",
  capacity_tr: "Size (TR)",
  delta_days: "Extra days",
  duration_days: "Rework days",
};

const HALF_DAY_FIELDS = new Set(["delta_days", "duration_days"]);

const NUMBER_KEYS = new Set([...Object.keys(NUMBER_FIELDS), "priority_weight"]);

function describe(event, engineers) {
  const who = engineers.find((e) => e.engineer_id === event.engineer_id)?.name || event.engineer_id;
  switch (event.event_type) {
    case "ENGINEER_LEAVE":
    case "ENGINEER_UNAVAILABLE":
      return `${who} is away, Days ${event.start_day}–${event.end_day}`;
    case "NEW_ORDER":
      return `New order ${event.order_id}: ${event.chiller_type}, ${event.priority_weight}x priority, due Day ${event.due_day}`;
    case "ORDER_CANCELLED":
      return `${event.order_id} is cancelled`;
    case "ORDER_DUE_DATE_CHANGED":
      return `${event.order_id} is now due on Day ${event.due_day}`;
    case "ORDER_PRIORITY_CHANGED":
      return `${event.order_id} now has ${event.priority_weight}x priority`;
    case "TASK_DURATION_INCREASED":
      return `${event.order_id} ${SHORT_SKILL[event.task_name] || event.task_name} takes ${event.delta_days} more day(s)`;
    case "REWORK_TASK_ADDED":
      return `${event.order_id} ${SHORT_SKILL[event.task_name] || event.task_name} needs ${event.duration_days} day(s) of rework`;
    case "SUBCONTRACTOR_ADDED":
      return `${event.name} joins for ${event.primary_skills.map((s) => SHORT_SKILL[s] || s).join(", ")}`;
    default:
      return `${event.event_type.replaceAll("_", " ").toLowerCase()} ${event.order_id || event.engineer_id || event.skill || ""}`;
  }
}

function EventForm({ day, orders, engineers, skills, onAdd }) {
  const blank = () => ({
    engineer_id: engineers[0]?.engineer_id || "",
    order_id: orders[0]?.order_id || "",
    new_order_id: "",
    chiller_type: "",
    name: "",
    skill: skills[0],
    task_name: skills[0],
    start_day: day,
    end_day: Number(day) + 2,
    due_day: Number(day) + 10,
    capacity_tr: 100,
    delta_days: 1,
    duration_days: 1,
    priority_weight: 4,
    durations: Object.fromEntries(skills.map((s) => [s, 1])),
  });
  const [type, setType] = useState("ENGINEER_LEAVE");
  const [values, setValues] = useState(blank);
  const set = (key) => (e) => setValues({ ...values, [key]: e.target.value });

  function submit(e) {
    e.preventDefault();
    const event = { event_type: type, reason: EVENT_FORMS[type].label };
    EVENT_FORMS[type].fields.forEach((key) => {
      if (key === "durations") event.task_durations_days = toNumbers(values.durations);
      else if (key === "new_order_id") event.order_id = values.new_order_id.trim();
      else if (key === "skill") event.primary_skills = [values.skill];
      else event[key] = NUMBER_KEYS.has(key) ? Number(values[key]) : values[key];
    });
    if (type === "SUBCONTRACTOR_ADDED") {
      event.engineer_id = `TEMP-${values.name.trim().replace(/\s+/g, "-")}`;
      event.secondary_skills = [];
    }
    onAdd(event);
    setValues(blank());
  }

  const select = (key, label, options) => (
    <label key={key}>
      {label}
      <select value={values[key]} onChange={set(key)}>
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </label>
  );
  const skillOptions = skills.map((s) => ({ value: s, label: SHORT_SKILL[s] || s }));

  function field(key) {
    if (key === "engineer_id")
      return select(key, "Who", engineers.map((e) => ({ value: e.engineer_id, label: e.name })));
    if (key === "order_id")
      return select(key, "Order", orders.map((o) => ({ value: o.order_id, label: o.order_id })));
    if (key === "priority_weight") return select(key, "Priority", PRIORITIES);
    if (key === "skill") return select(key, "Skill", skillOptions);
    if (key === "task_name") return select(key, "Step", skillOptions);
    if (key === "durations")
      return (
        <SkillDurations
          key={key}
          skills={skills}
          value={values.durations}
          onChange={(durations) => setValues({ ...values, durations })}
        />
      );
    const numeric = NUMBER_FIELDS[key];
    const labels = { new_order_id: "Order ID", chiller_type: "Chiller type", name: "Name" };
    return (
      <label key={key}>
        {numeric || labels[key]}
        <input
          required
          type={numeric ? "number" : "text"}
          min={numeric ? (HALF_DAY_FIELDS.has(key) ? 0.5 : 1) : undefined}
          step={HALF_DAY_FIELDS.has(key) ? 0.5 : undefined}
          value={values[key]}
          onChange={set(key)}
        />
      </label>
    );
  }

  return (
    <form className="form-grid" onSubmit={submit}>
      <label>
        Event
        <select value={type} onChange={(e) => setType(e.target.value)}>
          {Object.entries(EVENT_FORMS).map(([value, f]) => (
            <option key={value} value={value}>
              {f.label}
            </option>
          ))}
        </select>
      </label>
      {EVENT_FORMS[type].fields.map(field)}
      <button className="btn btn-plain">Add event</button>
    </form>
  );
}

function Result({ result, busy, onApprove, batch }) {
  const { comparison, recommendations, interrupted_options: options } = result;
  const helpful = recommendations.filter((r) => r.delta_vs_disruption_days < 0);
  return (
    <>
      <Kpis
        items={[
          { label: "Score before", value: result.baseline_weighted_tardiness_days },
          {
            label: "Score after",
            value: result.objective_weighted_tardiness_days,
            note: "Days late × priority. Lower is better.",
          },
          { label: "Orders that slip", value: comparison.orders_delayed_count },
          { label: "Bottleneck", value: bottleneckNames(result.bottleneck_ranking) },
        ]}
      />

      <section className="card">
        <div className="card-header">
          <h2>New plan from Day {result.cutoff_day}</h2>
          <ApproveForm
            label="Approve new plan"
            busy={busy}
            onApprove={(name) => onApprove(result, name)}
          />
        </div>
        <GanttChart
          tasks={result.tasks}
          engineers={result.engineers}
          orders={result.orders}
          leaveWindows={result.leave_windows}
          interruptedSegments={result.interrupted_segments}
          replanBoundaryDay={result.cutoff_day - 1}
          secondaryMultiplier={result.secondary_skill_multiplier}
        />
        {options && (
          <p className="note">
            Leave interrupted{" "}
            {result.interrupted_segments
              .map((s) => `${s.order_id} ${SHORT_SKILL[s.task_name] || s.task_name}`)
              .join(", ")}
            . The score is <strong>{options.restart ?? "—"} if that work restarts</strong> and{" "}
            <strong>{options.resume ?? "—"} if it continues</strong>. Showing:{" "}
            {result.resume_interrupted ? "continues" : "restarts"}.
          </p>
        )}
      </section>

      <section className="card">
        <h2>What changed for each order</h2>
        <Table
          head={["Order", "Due day", "Before", "After", "Change"]}
          rows={comparison.order_comparisons.map((c) => ({
            key: c.order_id,
            cells: [
              c.order_id,
              c.due_day,
              c.baseline_completion_day ?? "—",
              c.disruption_completion_day,
              c.slippage_days == null ? (
                <span className="badge">New order</span>
              ) : c.slippage_days > 0 ? (
                <span className="badge badge-bad">{c.slippage_days}d later</span>
              ) : c.slippage_days < 0 ? (
                <span className="badge badge-good">{-c.slippage_days}d earlier</span>
              ) : (
                "Same"
              ),
            ],
          }))}
        />
      </section>

      <section className="card">
        <h2>What the manager can do</h2>
        <Table
          head={["Action", "New score", "Keep in mind"]}
          empty="No tested action improves the score."
          rows={helpful.map((r) => ({
            key: r.recommendation_id,
            cells: [
              r.proposed_action,
              <strong>
                {result.objective_weighted_tardiness_days} → {r.simulated_weighted_tardiness_days}
              </strong>,
              <span className="muted">{r.potential_downside}</span>,
            ],
          }))}
        />
      </section>

      <Details title="How the bottleneck was found">
        <BottleneckTable
          ranking={result.bottleneck_ranking}
          utilization={result.engineer_utilization}
          score={result.objective_weighted_tardiness_days}
        />
        <WaitingTable waiting={result.waiting} />
      </Details>

      <AskBox
        context={batch}
        suggestions={["What is the main bottleneck?", "Explain the schedule changes", "Compare mitigations"]}
      />
    </>
  );
}

export default function DisruptionView(props) {
  const { skills, busy, run, onApprove, active } = props;
  // A plan can only be continued while the data behind it is unchanged.
  const canContinue = Boolean(active) && !active.outdated;
  const [continuing, setContinuing] = useState(canContinue);
  const orders = continuing ? active.order_summaries : props.orders;
  const engineers = continuing ? active.engineers : props.engineers;
  const [day, setDay] = useState((canContinue && active.cutoff_day) || 3);
  const [events, setEvents] = useState([]);
  const [resume, setResume] = useState(false);
  const [text, setText] = useState("");
  const [done, setDone] = useState(null);
  const [warnings, setWarnings] = useState([]);

  const change = (next) => {
    setEvents(next.map((e, i) => ({ ...e, event_id: `EV-${i + 1}` })));
    setDone(null);
  };

  const replan = () =>
    run(async () => {
      const batch = {
        cutoff_day: Number(day),
        events,
        resume_interrupted: resume,
        continue_from_approved: continuing,
      };
      const result = await api.runDisruption({ scenario_id: "disruption", ...batch });
      if (!result.has_solution) {
        throw new Error(
          `No plan is possible: ${result.message || "no engineer can do some of the work."}`
        );
      }
      setDone({ batch, result });
    });

  return (
    <>
      <section className="card">
        <div className="card-header">
          <h2>What happened?</h2>
          <button
            className="btn btn-plain"
            disabled={busy}
            onClick={() =>
              run(async () => {
                const preset = await api.getScenario2();
                setContinuing(false); // Scenario 2 is defined against the original plan.
                setWarnings([]);
                setDay(preset.cutoff_day);
                change(preset.events);
              })
            }
          >
            Load Scenario 2
          </button>
        </div>

        {canContinue && (
          <label className="checkbox-row start-from">
            <input
              type="checkbox"
              checked={continuing}
              onChange={(e) => {
                setContinuing(e.target.checked);
                change([]);
              }}
            />
            Continue from approved plan v{active.version}, keeping its earlier events
          </label>
        )}

        <label className="day-field">
          Re-plan from the morning of Day
          <input
            type="number"
            min={(continuing && active.cutoff_day) || 1}
            value={day}
            onChange={(e) => {
              setDay(e.target.value);
              setDone(null);
            }}
          />
        </label>

        <EventForm
          key={`${orders.length}-${engineers.length}-${continuing}-${day}`}
          day={day}
          orders={orders}
          engineers={engineers}
          skills={skills}
          onAdd={(event) => change([...events, event])}
        />

        <form
          className="inline-row"
          onSubmit={(e) => {
            e.preventDefault();
            run(async () => {
              const res = await api.parseText({
                text,
                cutoff_day: Number(day),
                continue_from_approved: continuing,
              });
              setWarnings(res.warnings.filter((w) => w.includes("assumed")));
              change([...events, ...res.batch.events]);
              setText("");
            });
          }}
        >
          <input
            required
            aria-label="Describe what happened"
            placeholder="Or describe it: Anil is on leave Days 3-5 and cancel ORD-104"
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          <button className="btn btn-plain" disabled={busy}>
            Add from text
          </button>
        </form>

        {warnings.map((w) => (
          <div className="banner banner-warn" key={w}>
            {w}
          </div>
        ))}

        {events.length > 0 && (
          <ul className="event-list">
            {events.map((event, i) => (
              <li key={event.event_id}>
                {describe(event, engineers)}
                <button
                  className="link"
                  aria-label={`Remove event ${i + 1}`}
                  onClick={() => change(events.filter((_, j) => j !== i))}
                >
                  Remove
                </button>
              </li>
            ))}
          </ul>
        )}

        <div className="toolbar">
          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={resume}
              onChange={(e) => {
                setResume(e.target.checked);
                setDone(null);
              }}
            />
            Interrupted work continues instead of restarting
          </label>
          <button className="btn" disabled={busy || !events.length} onClick={replan}>
            {busy ? "Working…" : "Find new plan"}
          </button>
        </div>
      </section>

      {done && (
        <Result result={done.result} batch={done.batch} busy={busy} onApprove={onApprove} />
      )}
    </>
  );
}
