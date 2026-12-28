// The snapshot: from the server, or from the page itself when it is a saved copy.

const state = { data: null, saved: false, tag: "" };

export function store() {
  return state;
}

export function sourceOf(id) {
  return state.data.sources.find((source) => source.id === id);
}

export async function loadSnapshot() {
  const inside = document.getElementById("snapshot");
  if (inside) {
    state.saved = true;
    state.data = JSON.parse(inside.textContent);
    return;
  }
  const answer = await fetch("api/snapshot", { headers: { Accept: "application/json" } });
  if (!answer.ok) {
    const told = await answer.json().catch(() => ({}));
    throw new Error(told.error || "http_" + answer.status);
  }
  state.tag = (answer.headers.get("ETag") || "").replace(/^W\/|"/g, "");
  state.data = await answer.json();
}

export async function askStatus() {
  const answer = await fetch("api/status");
  if (!answer.ok) throw new Error("http_" + answer.status);
  return answer.json();
}

export async function askRefresh() {
  const answer = await fetch("api/refresh", { method: "POST", headers: { "X-Dashboard-Refresh": "1" } });
  return answer.status;
}
