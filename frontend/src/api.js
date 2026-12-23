const BASE_URL = import.meta.env.VITE_API_URL || "";

async function request(path, options = {}) {
  let response;
  try {
    response = await fetch(`${BASE_URL}${path}`, {
      headers: { "Content-Type": "application/json" },
      credentials: "include",
      ...options,
    });
  } catch {
    throw new Error("Cannot reach the server. Check that the backend is running.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = Array.isArray(data.detail)
      ? data.detail.map((d) => `${d.loc?.slice(1).join(".")}: ${d.msg}`).join("; ")
      : data.detail;
    throw new Error(detail || `Request failed (${response.status})`);
  }
  return data;
}

const send = (method, path, payload = {}) =>
  request(path, { method, body: JSON.stringify(payload) });
const id = encodeURIComponent;

export const api = {
  health: () => request("/api/health"),
  getSkills: () => request("/api/skills"),
  getOrders: () => request("/api/orders"),
  createOrder: (order) => send("POST", "/api/orders", order),
  updateOrder: (order) => send("PUT", `/api/orders/${id(order.order_id)}`, order),
  deleteOrder: (orderId) => send("DELETE", `/api/orders/${id(orderId)}`),
  getEngineers: () => request("/api/engineers"),
  createEngineer: (eng) => send("POST", "/api/engineers", eng),
  updateEngineer: (eng) => send("PUT", `/api/engineers/${id(eng.engineer_id)}`, eng),
  deleteEngineer: (engId) => send("DELETE", `/api/engineers/${id(engId)}`),
  getSamples: () => request("/api/samples"),
  loadSample: (name) => send("POST", `/api/samples/${id(name)}/load`),
  getActiveSchedule: () => request("/api/schedule/active"),
  getPlan: () => request("/api/schedule/auto-preview"),
  approve: (payload) => send("POST", "/api/schedule/approve", payload),
  exportCsvUrl: () => `${BASE_URL}/api/export/csv`,
  getScenario2: () => request("/api/presets/scenario2-events"),
  parseText: (payload) => send("POST", "/api/disrupt/parse-text", payload),
  runDisruption: (payload) => send("POST", "/api/disrupt", payload),
  ask: (payload) => send("POST", "/api/assistant/ask", payload),
  getRuns: () => request("/api/runs"),
  getAuditLogs: () => request("/api/audit-logs"),
};
