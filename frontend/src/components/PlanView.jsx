import React, { useState } from "react";
import { api } from "../api.js";
import AskBox from "./AskBox.jsx";
import GanttChart from "./GanttChart.jsx";
import {
  ApproveForm,
  BottleneckTable,
  Details,
  Kpis,
  LateBadge,
  SHORT_SKILL,
  Table,
  WaitingTable,
  bottleneckNames,
  priorityLabel,
} from "./common.jsx";

export default function PlanView({ plan, active, busy, onApprove, startOnApproved }) {
  const [view, setView] = useState(startOnApproved ? "approved" : "current");
  const showApproved = view === "approved" && Boolean(active);
  const shown = showApproved ? active : plan;

  if (!shown) return <p className="card muted">Finding the best plan…</p>;
  if (!shown.tasks?.length) {
    return (
      <div className="banner banner-error">
        No plan is possible: {shown.message} Change the team or orders and try again.
      </div>
    );
  }

  const late = (shown.order_summaries || []).filter((o) => o.tardiness_days > 0).length;
  const analytics = showApproved ? null : plan.analytics;
  const firstLate = shown.order_summaries?.find((o) => o.tardiness_days > 0)?.order_id;

  return (
    <>
      <div className="toolbar">
        {active ? (
          <div className="toggle">
            <button className={showApproved ? "" : "on"} onClick={() => setView("current")}>
              Current plan
            </button>
            <button className={showApproved ? "on" : ""} onClick={() => setView("approved")}>
              Approved v{active.version}
              {active.run_type === "disruption" ? " (after disruption)" : ""}
            </button>
          </div>
        ) : (
          <span className="muted">Not approved yet</span>
        )}
        <div className="toolbar">
          {!showApproved && (
            <ApproveForm
              label="Approve plan"
              busy={busy}
              onApprove={async (name) => (await onApprove(plan, name)) && setView("approved")}
            />
          )}
          {showApproved && (
            <a className="btn btn-plain" href={api.exportCsvUrl()}>
              Download CSV
            </a>
          )}
        </div>
      </div>

      {showApproved && (
        <p className="muted">
          Approved by {active.approved_by} on {new Date(active.approved_at).toLocaleString()}.
        </p>
      )}
      {showApproved && active.outdated && (
        <div className="banner banner-warn">
          Orders or engineers changed after this approval. Check the current plan and approve it.
        </div>
      )}

      <Kpis
        items={[
          {
            label: "Score",
            value: shown.objective_weighted_tardiness_days,
            note: "Days late × priority. Lower is better.",
          },
          { label: "Late orders", value: `${late} of ${shown.order_summaries?.length}` },
          ...(analytics
            ? [{ label: "Bottleneck", value: bottleneckNames(analytics.bottleneck_ranking) }]
            : []),
          {
            label: "Result",
            value: shown.status === "OPTIMAL" ? "Best possible" : "Good plan",
            note:
              shown.status === "OPTIMAL"
                ? "Proven by the solver"
                : "Time limit reached; a better plan may exist",
          },
        ]}
      />

      <section className="card">
        <h2>Who does what, and when</h2>
        <GanttChart
          tasks={shown.tasks}
          engineers={shown.engineers}
          orders={shown.orders}
          leaveWindows={shown.leave_windows || []}
          interruptedSegments={shown.interrupted_segments || []}
          replanBoundaryDay={shown.cutoff_day != null ? shown.cutoff_day - 1 : null}
          secondaryMultiplier={shown.secondary_skill_multiplier}
        />
      </section>

      <section className="card">
        <h2>Orders</h2>
        <Table
          head={["Order", "Chiller", "Priority", "Due day", "Done", "Result", "Score"]}
          empty="Order details were not saved with this older plan. Approve it again to see them."
          rows={(shown.order_summaries || []).map((o) => ({
            key: o.order_id,
            cells: [
              o.order_id,
              o.chiller_type,
              priorityLabel(o.priority_weight),
              o.due_day,
              o.completion_day,
              <LateBadge days={o.tardiness_days} />,
              o.weighted_tardiness_days,
            ],
          }))}
        />
      </section>

      {analytics && (
        <Details title="Bottleneck and workload">
          <BottleneckTable
            ranking={analytics.bottleneck_ranking}
            utilization={analytics.engineer_utilization}
            score={plan.objective_weighted_tardiness_days}
          />
          <WaitingTable waiting={analytics.waiting} />
          <h3>How busy is each engineer?</h3>
          <Table
            head={["Engineer", "Working days", "Busy"]}
            rows={analytics.engineer_utilization.map((u) => ({
              key: u.engineer_id,
              cells: [
                u.name,
                `${u.assigned_days} of ${u.available_days}`,
                <div className="busy">
                  <div className="util-bar-track">
                    <div
                      className="util-bar-fill"
                      style={{ width: `${Math.min(u.utilization_pct, 100)}%` }}
                    />
                  </div>
                  {u.utilization_pct}%
                </div>,
              ],
            }))}
          />
          <h3>Work only one person can do</h3>
          <Table
            head={["Order", "Step", "Only"]}
            empty="None. Every step has at least two people who can do it."
            rows={analytics.single_point_of_failure_tasks.map((s) => ({
              key: s.order_id + s.skill,
              cells: [
                `${s.order_id} (${s.capacity_tr} TR)`,
                SHORT_SKILL[s.skill] || s.skill,
                s.only_engineer_name,
              ],
            }))}
          />
        </Details>
      )}

      {!showApproved && (
        <AskBox
          suggestions={[
            "What is the main bottleneck?",
            "Summarize engineer workload",
            ...(firstLate ? [`Why is ${firstLate} delayed?`] : []),
          ]}
        />
      )}
    </>
  );
}
