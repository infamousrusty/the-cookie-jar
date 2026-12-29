// SDR console: requests to the platform.

"use strict";

import { errorText } from "./errors.js";

const BASE = "/api/v1";
/** After this long there is no answer to come. A request that takes longer says so. */
const PATIENCE_MS = 10_000;

/** What the platform refused, or what kept the request from it. */
export class Refused extends Error {
  constructor(code, detail = "") {
    super(code ? errorText(code) : "The platform does not answer.");
    /** Empty if there was no answer. */
    this.code = code;
    /** Names a field or a person. It comes from the platform and is shown as text only. */
    this.detail = detail;
  }
}

/**
 * Ask the platform for something. Gives the record that comes back, or `null` where there is
 * none. Throws `Refused` for everything else.
 */
export async function ask(method, path, body, patience = PATIENCE_MS) {
  const headers = { Accept: "application/json" };
  const init = { method, headers, cache: "no-store", credentials: "same-origin", redirect: "error", signal: AbortSignal.timeout(patience) };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  let response;
  let data = null;
  try {
    response = await fetch(BASE + path, init);
    if (response.status !== 204) data = await response.json();
  } catch {
    // No line, no answer in time, or one that was cut off or is not from the platform.
    throw new Refused(response && response.status === 401 ? "not_signed_in" : "");
  }
  if (response.ok) return data;
  const { code = "", detail = "" } = (data && data.error) || {};
  throw new Refused(String(code), String(detail));
}
