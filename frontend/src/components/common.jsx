import React from "react";

export const SHORT_SKILL = {
  "Thermal Sizing": "Thermal",
  "3D CAD Modeling": "CAD",
  "Sheet Metal & Piping": "Piping",
  "Electrical & PLC": "Electrical",
  "2D Manufacturing Drawings": "2D Drawings",
};

export const PRIORITIES = [
  { value: 1, label: "Medium (1x)" },
  { value: 2, label: "High (2x)" },
  { value: 4, label: "Critical (4x)" },
];

export const priorityLabel = (weight) =>
  PRIORITIES.find((p) => p.value === Number(weight))?.label || `${weight}x`;

export function Kpis({ items }) {
  return (
    <div className="kpi-grid">
      {items.map(({ label, value, note }) => (
        <div className="kpi" key={label}>
          <div className="kpi-label">{label}</div>
          <div className="kpi-value">{value}</div>
          {note && <div className="muted">{note}</div>}
        </div>
      ))}
    </div>
  );
}

export function Table({ head, rows, empty = "Nothing to show." }) {
  if (!rows.length) return <p className="muted">{empty}</p>;
  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>
            {head.map((h, i) => (
              <th key={i}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>
              {row.cells.map((cell, i) => (
                <td key={i}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Details({ title, children }) {
  return (
    <details className="card">
      <summary>{title}</summary>
      <div className="details-body">{children}</div>
    </details>
  );
}

export function LateBadge({ days }) {
  return days > 0 ? (
    <span className="badge badge-bad">{days}d late</span>
  ) : (
    <span className="badge badge-good">On time</span>
  );
}

export function BottleneckTable({ ranking, score, utilization }) {
  if (!ranking?.length) {
    return (
      <p className="muted">
        {score === 0
          ? "No order is late, so nobody is a bottleneck."
          : "Not available, because the plan is not a proven best result."}
      </p>
    );
  }
  const best = ranking[0].improvement_days;
  const busy = Object.fromEntries(utilization.map((u) => [u.engineer_id, u.utilization_pct]));
  return (
    <>
      <p className="muted">
        We add one extra copy of each engineer and solve again. The biggest drop from {score} is the
        bottleneck.
      </p>
      <Table
        head={["One more engineer like", "Skills", "Busy now", "New score", "Improvement"]}
        rows={ranking.map((r) => ({
          key: r.engineer_id,
          cells: [
            <>
              {r.name}{" "}
              {best > 0 && r.improvement_days === best && (
                <span className="badge badge-bad">Bottleneck</span>
              )}
            </>,
            r.primary_skills.map((s) => SHORT_SKILL[s] || s).join(", "),
            `${busy[r.engineer_id]}%`,
            r.weighted_tardiness_with_extra,
            r.improvement_days,
          ],
        }))}
      />
    </>
  );
}

export function bottleneckNames(ranking) {
  const best = ranking?.[0]?.improvement_days;
  if (!best || best <= 0) return "None";
  return ranking
    .filter((r) => r.improvement_days === best)
    .map((r) => r.name)
    .join(", ");
}

export function SkillDurations({ skills, value, onChange }) {
  return skills.map((skill) => (
    <label key={skill}>
      {SHORT_SKILL[skill] || skill} (days)
      <input
        type="number"
        step="0.5"
        min="0.5"
        required
        value={value[skill] ?? ""}
        onChange={(e) => onChange({ ...value, [skill]: e.target.value })}
      />
    </label>
  ));
}

export const toNumbers = (durations) =>
  Object.fromEntries(Object.entries(durations).map(([k, v]) => [k, Number(v)]));
