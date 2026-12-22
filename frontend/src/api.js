const BASE_URL = import.meta.env.VITE_API_URL || "";

async function request(path, options = {}) {
  const response = await fetch(`${BASE_URL}${path}`, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.detail || `Request failed with status ${response.status}`);
  }
  return data;
}

export const api = {
  health: () => request("/api/health"),
  getSkills: () => request("/api/skills"),
  getEventTypes: () => request("/api/event-types"),
  getScenario2Preset: () => request("/api/presets/scenario2-events"),
  getOrders: () => request("/api/orders"),
  createOrder: (payload) =>
    request("/api/orders", { method: "POST", body: JSON.stringify(payload) }),
  getEngineers: () => request("/api/engineers"),
  createEngineer: (payload) =>
    request("/api/engineers", { method: "POST", body: JSON.stringify(payload) }),
  solveBaseline: (payload = {}) =>
    request("/api/solve/baseline", { method: "POST", body: JSON.stringify(payload) }),
  getActiveSchedule: () => request("/api/schedule/active"),
  getAutoPreview: () => request("/api/schedule/auto-preview"),
  approveSchedule: (payload) =>
    request("/api/schedule/approve", { method: "POST", body: JSON.stringify(payload) }),
  exportCsvUrl: () => `${BASE_URL}/api/export/csv`,
  parseDisruptionText: (payload) =>
    request("/api/disrupt/parse-text", { method: "POST", body: JSON.stringify(payload) }),
  runDisruption: (payload) =>
    request("/api/disrupt", { method: "POST", body: JSON.stringify(payload) }),
  askAssistant: (payload) =>
    request("/api/assistant/ask", { method: "POST", body: JSON.stringify(payload) }),
  getRuns: () => request("/api/runs"),
  getAuditLogs: () => request("/api/audit-logs"),
};
