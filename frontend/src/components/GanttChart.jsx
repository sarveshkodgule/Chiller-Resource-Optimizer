import React from "react";

const ORDER_COLORS = [
  "#2563eb",
  "#059669",
  "#dc2626",
  "#7c3aed",
  "#d97706",
  "#0891b2",
  "#db2777",
  "#4f46e5",
];

const PHASE_LABELS = {
  "Thermal Sizing": "Thermal",
  "3D CAD Modeling": "CAD",
  "Sheet Metal & Piping": "Piping",
  "Electrical & PLC": "Elec",
  "2D Manufacturing Drawings": "2D",
};

function phaseLabel(taskName) {
  const [skill, rework] = taskName.split(" (rework");
  return rework ? "Redo" : PHASE_LABELS[skill] || skill;
}

function formatDay(value) {
  return Number.isInteger(value) ? `${value}` : `${value}`;
}

export default function GanttChart({
  tasks = [],
  engineers = [],
  orders = [],
  leaveWindows = [],
  interruptedSegments = [],
  replanBoundaryDay = null,
  secondaryMultiplier = null,
}) {
  if (!tasks.length) {
    return <p className="muted">No scheduled tasks to display.</p>;
  }

  const maxTaskDay = Math.max(...tasks.map((t) => t.end_day), 1);
  const maxLeaveDay = leaveWindows.length
    ? Math.max(...leaveWindows.map((lw) => lw.end_day), 1)
    : 1;
  const totalDays = Math.ceil(Math.max(maxTaskDay, maxLeaveDay, 10));

  const colorMap = {};
  orders.forEach((order, idx) => {
    colorMap[order.order_id] = ORDER_COLORS[idx % ORDER_COLORS.length];
  });
  tasks.forEach((task) => {
    if (!colorMap[task.order_id]) {
      const idx = Object.keys(colorMap).length;
      colorMap[task.order_id] = ORDER_COLORS[idx % ORDER_COLORS.length];
    }
  });

  const dueMap = {};
  orders.forEach((o) => {
    dueMap[o.order_id] = o.due_day;
  });

  const engineerNameMap = {};
  engineers.forEach((eng) => {
    engineerNameMap[eng.engineer_id] = eng.name;
  });

  const days = Array.from({ length: totalDays }, (_, i) => i);
  const sortedTasks = [...tasks].sort(
    (a, b) =>
      a.start_day - b.start_day ||
      a.assigned_engineer.localeCompare(b.assigned_engineer) ||
      a.order_id.localeCompare(b.order_id)
  );

  return (
    <div className="gantt-wrapper">
      <div className="gantt-legend">
        {Object.entries(colorMap).map(([orderId, color]) => (
          <span key={orderId} className="legend-item">
            <span className="legend-swatch" style={{ backgroundColor: color }} />
            {orderId}
            {dueMap[orderId] ? ` (due D${dueMap[orderId]})` : ""}
          </span>
        ))}
        <span className="legend-item">Dashed = second skill (slower)</span>
        {leaveWindows.length > 0 && (
          <span className="legend-item">
            <span className="legend-swatch leave-swatch" />
            On leave
          </span>
        )}
      </div>

      <div className="gantt-scroll">
        <div className="gantt-grid" style={{ minWidth: `${Math.max(totalDays * 44, 720)}px` }}>
          <div className="gantt-header">
            <div className="gantt-label-col">Engineer</div>
            <div className="gantt-timeline-col">
              {days.map((day) => (
                <div
                  key={day}
                  className="gantt-tick"
                  style={{ left: `${(day / totalDays) * 100}%`, width: `${(1 / totalDays) * 100}%` }}
                >
                  D{day + 1}
                </div>
              ))}
            </div>
          </div>

          {engineers.map((eng) => {
            const engTasks = tasks.filter((t) => t.assigned_engineer === eng.engineer_id);
            const engLeaves = leaveWindows.filter((lw) => lw.engineer_id === eng.engineer_id);
            return (
              <div key={eng.engineer_id} className="gantt-row">
                <div className="gantt-label-col">
                  {eng.name}
                </div>
                <div className="gantt-timeline-col">
                  {days.map((day) => (
                    <div
                      key={day}
                      className="gantt-gridline"
                      style={{ left: `${(day / totalDays) * 100}%` }}
                    />
                  ))}

                  {engLeaves.map((lw, i) => {
                    const left = ((lw.start_day - 1) / totalDays) * 100;
                    const width = ((lw.end_day - lw.start_day + 1) / totalDays) * 100;
                    return (
                      <div
                        key={`lv-${i}`}
                        className="gantt-leave"
                        style={{ left: `${left}%`, width: `${width}%` }}
                        title={`Leave: D${lw.start_day}–D${lw.end_day} (${lw.reason || "Unavailable"})`}
                      >
                        {lw.reason || "Leave"} (D{lw.start_day}–D{lw.end_day})
                      </div>
                    );
                  })}

                  {interruptedSegments
                    .filter((s) => s.assigned_engineer === eng.engineer_id)
                    .map((s) => (
                      <div
                        key={`int-${s.order_id}-${s.task_name}`}
                        className="gantt-bar gantt-bar-interrupted"
                        style={{
                          left: `${(s.start_day / totalDays) * 100}%`,
                          width: `${(s.duration_days / totalDays) * 100}%`,
                          color: colorMap[s.order_id],
                          borderColor: colorMap[s.order_id],
                        }}
                        title={`${s.order_id} — ${s.task_name}: ${s.duration_days}d done before the interruption`}
                      >
                        <span>{s.order_id.replace(/^ORD-/, "")}</span>
                        <span>started</span>
                      </div>
                    ))}

                  {engTasks.map((task) => {
                    const left = (task.start_day / totalDays) * 100;
                    const width = (task.duration_days / totalDays) * 100;
                    const skillTier = task.is_secondary_skill
                      ? secondaryMultiplier != null
                        ? `Secondary (${secondaryMultiplier}x)`
                        : "Secondary"
                      : "Primary (1.0x)";
                    const rangeLabel = `${formatDay(task.start_day)}–${formatDay(task.end_day)}`;
                    return (
                      <div
                        key={`${task.order_id}-${task.task_name}`}
                        className={`gantt-bar ${task.is_secondary_skill ? "gantt-bar-secondary" : ""}`}
                        style={{
                          left: `${left}%`,
                          width: `${Math.max(width, 1.0)}%`,
                          backgroundColor: colorMap[task.order_id] || "#475569",
                        }}
                        title={`${task.order_id} — ${task.task_name}\n${eng.engineer_id} ${eng.name}\nDays ${rangeLabel} (${task.duration_days}d)\n${skillTier}`}
                      >
                        <span>{task.order_id.replace(/^ORD-/, "")}</span>
                        <span>{phaseLabel(task.task_name)}</span>
                      </div>
                    );
                  })}

                  {replanBoundaryDay !== null && (
                    <div
                      className="gantt-boundary"
                      style={{ left: `${(replanBoundaryDay / totalDays) * 100}%` }}
                      title={`Replan start: Day ${replanBoundaryDay + 1}`}
                    />
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      <p className="gantt-caption">
        In the table and CSV, start 0 is the morning of Day 1 and end 4 is the end of Day 4.
      </p>

      <details className="task-details">
        <summary>Show all {tasks.length} task assignments</summary>
      <div className="table-scroll" style={{ marginTop: "14px" }}>
        <table>
          <thead>
            <tr>
              <th>Start Day</th>
              <th>End Day</th>
              <th>Duration</th>
              <th>Engineer</th>
              <th>Order</th>
              <th>Task</th>
              <th>Skill</th>
            </tr>
          </thead>
          <tbody>
            {sortedTasks.map((t) => (
              <tr key={`${t.order_id}-${t.task_name}-${t.assigned_engineer}`}>
                <td>{formatDay(t.start_day)}</td>
                <td>{formatDay(t.end_day)}</td>
                <td>{t.duration_days}d</td>
                <td>
                  {t.assigned_engineer} {engineerNameMap[t.assigned_engineer] ? `— ${engineerNameMap[t.assigned_engineer]}` : ""}
                </td>
                <td>{t.order_id}</td>
                <td>{t.task_name}</td>
                <td>
                  {t.is_secondary_skill
                    ? secondaryMultiplier != null
                      ? `Secondary (${secondaryMultiplier}x)`
                      : "Secondary"
                    : "Primary"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      </details>
    </div>
  );
}
