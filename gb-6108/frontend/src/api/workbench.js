import { request } from "./http.js";

export const api = {
  config: () => request("/workbench"),
  login: data => request("/auth/login", {method: "POST", data}),
  cases: () => request("/cases"),
  createCase: data => request("/cases", {method: "POST", data}),
  runs: () => request("/runs"),
  run: (id, signal) => request(`/runs/${id}`, {signal}),
  enqueue: (id, data) => request(`/cases/${id}/runs`, {method: "POST", data}),
  review: id => request(`/runs/${id}/review`),
  submitReview: (id, data) => request(`/runs/${id}/review`, {method: "POST", data}),
  export: id => request(`/runs/${id}/export`, {raw: true}),
  audit: () => request("/audit", {signal: AbortSignal.timeout(5000)}),
  collections: () => request("/collections"),
  createCollection: (caseId, data) => request(`/collections/case/${caseId}`, {method: "POST", data}),
  collection: id => request(`/collections/${id}`),
  deliveryScript: id => request(`/collections/${id}/deliveries`),
  deliver: (id, data) => request(`/collections/${id}/deliveries`, {method: "POST", data}),
  seal: id => request(`/collections/${id}/seal`, {method: "POST"}),
  exportCollection: id => request(`/collections/${id}/export`, {raw: true}),
};
