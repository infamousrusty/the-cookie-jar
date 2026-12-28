// The address says everything about what is on the screen: "#/pulls?group=draft&open=134".
// So Back returns to the same filters and the same open record, and a view can be shared.

export function readRoute() {
  const text = location.hash.startsWith("#/") ? location.hash.slice(2) : "overview";
  const [name, query = ""] = text.split("?");
  return { name: name || "overview", query: new URLSearchParams(query) };
}

export function writeQuery(query) {
  const kept = new URLSearchParams([...query].filter(([, v]) => v !== ""));
  const text = kept.toString();
  history.replaceState(null, "", "#/" + readRoute().name + (text ? "?" + text : ""));
}

export function announce(text) {
  document.getElementById("announce").textContent = text;
}
