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

export default function GanttChart({
  tasks = [],
  engineers = [],
  orders = [],
  leaveWindows = [],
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

  const days = Array.from({ length: totalDays + 1 }, (_, i) => i);

  return (
    <div className="gantt-wrapper">
      <div className="gantt-legend">
        {Object.entries(colorMap).map(([orderId, color]) => (
          <span key={orderId} className="legend-item">
            <span className="legend-swatch" style={{ backgroundColor: color }} />
            {orderId}
            {dueMap[orderId] ? ` (due ${dueMap[orderId]})` : ""}
          </span>
        ))}
        {leaveWindows.length > 0 && (
          <span className="legend-item">
            <span className="legend-swatch leave-swatch" />
            Leave / Unavailable
          </span>
        )}
      </div>

      <div className="gantt-scroll">
        <div className="gantt-grid" style={{ minWidth: `${Math.max(totalDays * 34, 680)}px` }}>
          <div className="gantt-header">
            <div className="gantt-label-col">Engineer</div>
            <div className="gantt-timeline-col">
              {days.slice(0, totalDays).map((day) => (
                <div
                  key={day}
                  className="gantt-tick"
                  style={{ left: `${(day / totalDays) * 100}%`, width: `${(1 / totalDays) * 100}%` }}
                >
                  {day}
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
                  <strong>{eng.engineer_id}</strong> — {eng.name}
                </div>
                <div className="gantt-timeline-col">
                  {days.slice(0, totalDays).map((day) => (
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
                        title={`Leave: Days ${lw.start_day}–${lw.end_day} (${lw.reason || "Unavailable"})`}
                      >
                        {lw.reason || "Leave"}
                      </div>
                    );
                  })}

                  {engTasks.map((task) => {
                    const left = (task.start_day / totalDays) * 100;
                    const width = (task.duration_days / totalDays) * 100;
                    const skillTier = task.is_secondary_skill
                      ? secondaryMultiplier != null
                        ? `Secondary (${secondaryMultiplier}x)`
                        : "Secondary"
                      : "Primary (1.0x)";
                    return (
                      <div
                        key={`${task.order_id}-${task.task_name}`}
                        className="gantt-bar"
                        style={{
                          left: `${left}%`,
                          width: `${Math.max(width, 0.8)}%`,
                          backgroundColor: colorMap[task.order_id] || "#475569",
                        }}
                        title={`${task.order_id} — ${task.task_name}\n${eng.engineer_id} ${eng.name}\nDay ${task.start_day} to ${task.end_day} (${task.duration_days}d)\n${skillTier}`}
                      >
                        <span>
                          {task.order_id}: {task.task_name.split(" ")[0]}
                        </span>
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
        Half-open working-day intervals <code>[Start_Day, End_Day)</code> — hover any bar for details.
      </p>
    </div>
  );
}
