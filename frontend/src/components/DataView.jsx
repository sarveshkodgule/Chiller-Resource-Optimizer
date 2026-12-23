import React, { useEffect, useState } from "react";
import { api } from "../api.js";
import {
  Details,
  PRIORITIES,
  SHORT_SKILL,
  SkillDurations,
  Table,
  priorityLabel,
  toNumbers,
} from "./common.jsx";

// Product families published by Kirloskar Chillers; any other text is accepted too.
const CHILLER_TYPES = [
  "Magnetic Bearing Centrifugal",
  "Centrifugal",
  "Water-Cooled Screw",
  "Air-Cooled Screw",
  "Scroll",
  "Brine Process",
  "Heat Pump",
];

function OrderForm({ initial, skills, busy, onSave, onCancel }) {
  const isNew = !initial;
  const [form, setForm] = useState(
    initial || {
      order_id: "",
      chiller_type: "",
      capacity_tr: 100,
      priority_weight: 1,
      due_day: 15,
      task_durations_days: Object.fromEntries(skills.map((s) => [s, 1])),
    }
  );
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value });
  const priorities = PRIORITIES.some((p) => p.value === Number(form.priority_weight))
    ? PRIORITIES
    : [...PRIORITIES, { value: form.priority_weight, label: `${form.priority_weight}x` }];

  return (
    <form
      className="edit-form"
      onSubmit={(e) => {
        e.preventDefault();
        onSave({
          ...form,
          order_id: form.order_id.trim(),
          capacity_tr: Number(form.capacity_tr),
          priority_weight: Number(form.priority_weight),
          due_day: Number(form.due_day),
          task_durations_days: toNumbers(form.task_durations_days),
        });
      }}
    >
      <h3>{isNew ? "New order" : `Edit ${form.order_id}`}</h3>
      <div className="form-grid">
        {isNew && (
          <label>
            Order ID
            <input required value={form.order_id} onChange={set("order_id")} />
          </label>
        )}
        <label>
          Chiller type
          <input required list="chiller-types" value={form.chiller_type} onChange={set("chiller_type")} />
          <datalist id="chiller-types">
            {CHILLER_TYPES.map((t) => (
              <option key={t} value={t} />
            ))}
          </datalist>
        </label>
        <label>
          Size (TR)
          <input type="number" min="1" required value={form.capacity_tr} onChange={set("capacity_tr")} />
        </label>
        <label>
          Priority
          <select value={form.priority_weight} onChange={set("priority_weight")}>
            {priorities.map((p) => (
              <option key={p.value} value={p.value}>
                {p.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          Due day
          <input type="number" min="1" required value={form.due_day} onChange={set("due_day")} />
        </label>
        <SkillDurations
          skills={skills}
          value={form.task_durations_days}
          onChange={(task_durations_days) => setForm({ ...form, task_durations_days })}
        />
      </div>
      <button className="btn" disabled={busy}>
        Save
      </button>{" "}
      <button type="button" className="btn btn-plain" onClick={onCancel}>
        Cancel
      </button>
    </form>
  );
}

function EngineerForm({ initial, skills, busy, onSave, onCancel }) {
  const isNew = !initial;
  const [ids, setIds] = useState({
    engineer_id: initial?.engineer_id || "",
    name: initial?.name || "",
  });
  const [levels, setLevels] = useState(
    Object.fromEntries(
      skills.map((s) => [
        s,
        {
          level: initial?.primary_skills.includes(s)
            ? "main"
            : initial?.secondary_skills.includes(s)
              ? "second"
              : "none",
          limit: initial?.max_capacity_tr_by_skill?.[s] ?? "",
        },
      ])
    )
  );
  const update = (skill, patch) =>
    setLevels({ ...levels, [skill]: { ...levels[skill], ...patch } });
  const having = (level) => skills.filter((s) => levels[s].level === level);

  return (
    <form
      className="edit-form"
      onSubmit={(e) => {
        e.preventDefault();
        onSave({
          engineer_id: ids.engineer_id.trim(),
          name: ids.name.trim(),
          primary_skills: having("main"),
          secondary_skills: having("second"),
          max_capacity_tr_by_skill: Object.fromEntries(
            skills
              .filter((s) => levels[s].level !== "none" && levels[s].limit !== "")
              .map((s) => [s, Number(levels[s].limit)])
          ),
          notes: initial?.notes || "",
        });
      }}
    >
      <h3>{isNew ? "New engineer" : `Edit ${ids.name}`}</h3>
      <div className="form-grid">
        {isNew && (
          <label>
            Engineer ID
            <input
              required
              value={ids.engineer_id}
              onChange={(e) => setIds({ ...ids, engineer_id: e.target.value })}
            />
          </label>
        )}
        <label>
          Name
          <input required value={ids.name} onChange={(e) => setIds({ ...ids, name: e.target.value })} />
        </label>
      </div>
      <Table
        head={["Skill", "Level", "Largest chiller (TR), empty = any"]}
        rows={skills.map((s) => ({
          key: s,
          cells: [
            SHORT_SKILL[s] || s,
            <select
              aria-label={`${s} level`}
              value={levels[s].level}
              onChange={(e) => update(s, { level: e.target.value })}
            >
              <option value="none">Cannot do</option>
              <option value="main">Main skill</option>
              <option value="second">Second skill (slower)</option>
            </select>,
            levels[s].level !== "none" && (
              <input
                aria-label={`${s} size limit`}
                type="number"
                min="1"
                value={levels[s].limit}
                onChange={(e) => update(s, { limit: e.target.value })}
              />
            ),
          ],
        }))}
      />
      <button className="btn" disabled={busy}>
        Save
      </button>{" "}
      <button type="button" className="btn btn-plain" onClick={onCancel}>
        Cancel
      </button>
    </form>
  );
}

const skillText = (list, limits = {}) =>
  list.map((s) => (SHORT_SKILL[s] || s) + (limits[s] ? ` (up to ${limits[s]} TR)` : "")).join(", ") ||
  "—";

export default function DataView({ orders, engineers, skills, busy, run, onChanged }) {
  const [editing, setEditing] = useState(null); // { kind: "order" | "engineer", item }
  const [samples, setSamples] = useState([]);
  const [history, setHistory] = useState({ runs: [], logs: [] });

  useEffect(() => {
    Promise.all([api.getSamples(), api.getRuns(), api.getAuditLogs()])
      .then(([s, r, a]) => {
        setSamples(s.samples);
        setHistory({ runs: r.runs, logs: a.audit_logs });
      })
      .catch(() => {});
  }, []);

  const change = (action, message) =>
    run(async () => {
      await action();
      setEditing(null);
      await onChanged(message);
    });
  const remove = (label, action) =>
    window.confirm(`Delete ${label}?`) && change(action, `${label} deleted. The plan is updated.`);

  const actions = (kind, item, label, onDelete) => (
    <span className="row-actions">
      <button className="link" disabled={busy} onClick={() => setEditing({ kind, item })}>
        Edit
      </button>
      <button className="link" disabled={busy} onClick={() => remove(label, onDelete)}>
        Delete
      </button>
    </span>
  );
  const isEditing = (kind) => editing?.kind === kind;

  return (
    <>
      <div className="toolbar">
        <span className="muted">Any change here updates the plan automatically.</span>
        <div className="toolbar">
          {samples.map((s) => (
            <button
              key={s.name}
              className="btn btn-plain"
              disabled={busy}
              onClick={() =>
                window.confirm(`Replace all orders and engineers with "${s.label}"?`) &&
                change(() => api.loadSample(s.name), `${s.label} loaded.`)
              }
            >
              Load {s.label.charAt(0).toLowerCase() + s.label.slice(1)}
            </button>
          ))}
        </div>
      </div>

      <section className="card">
        <div className="card-header">
          <h2>Orders ({orders.length})</h2>
          <button className="btn" onClick={() => setEditing({ kind: "order", item: null })}>
            Add order
          </button>
        </div>
        {isEditing("order") && (
          <OrderForm
            key={editing.item?.order_id || "new"}
            initial={editing.item}
            skills={skills}
            busy={busy}
            onCancel={() => setEditing(null)}
            onSave={(order) =>
              change(
                () => (editing.item ? api.updateOrder(order) : api.createOrder(order)),
                `${order.order_id} saved. The plan is updated.`
              )
            }
          />
        )}
        <Table
          head={["Order", "Chiller", "TR", "Priority", "Due day", ...skills.map((s) => SHORT_SKILL[s] || s), ""]}
          rows={orders.map((o) => ({
            key: o.order_id,
            cells: [
              o.order_id,
              o.chiller_type,
              o.capacity_tr,
              priorityLabel(o.priority_weight),
              o.due_day,
              ...skills.map((s) => `${o.task_durations_days[s]}d`),
              actions("order", o, o.order_id, () => api.deleteOrder(o.order_id)),
            ],
          }))}
        />
      </section>

      <section className="card">
        <div className="card-header">
          <h2>Engineers ({engineers.length})</h2>
          <button className="btn" onClick={() => setEditing({ kind: "engineer", item: null })}>
            Add engineer
          </button>
        </div>
        {isEditing("engineer") && (
          <EngineerForm
            key={editing.item?.engineer_id || "new"}
            initial={editing.item}
            skills={skills}
            busy={busy}
            onCancel={() => setEditing(null)}
            onSave={(eng) =>
              change(
                () => (editing.item ? api.updateEngineer(eng) : api.createEngineer(eng)),
                `${eng.name} saved. The plan is updated.`
              )
            }
          />
        )}
        <Table
          head={["ID", "Name", "Main skills", "Second skills (slower)", ""]}
          rows={engineers.map((e) => ({
            key: e.engineer_id,
            cells: [
              e.engineer_id,
              e.name,
              skillText(e.primary_skills, e.max_capacity_tr_by_skill),
              skillText(e.secondary_skills, e.max_capacity_tr_by_skill),
              actions("engineer", e, e.name, () => api.deleteEngineer(e.engineer_id)),
            ],
          }))}
        />
      </section>

      <Details title="History">
        <h3>Past runs</h3>
        <Table
          head={["When", "Type", "Score", "Tasks"]}
          empty="No runs yet."
          rows={history.runs.map((r, i) => ({
            key: i,
            cells: [
              r.created_at ? new Date(r.created_at).toLocaleString() : "—",
              r.run_type.replaceAll("_", " "),
              r.weighted_tardiness_days ?? "—",
              r.task_count,
            ],
          }))}
        />
        <h3>Event log</h3>
        <Table
          head={["Event", "Status", "Details"]}
          empty="No events yet."
          rows={history.logs.map((a, i) => ({
            key: i,
            cells: [a.event_type.replaceAll("_", " ").toLowerCase(), a.status, a.message],
          }))}
        />
      </Details>
    </>
  );
}
