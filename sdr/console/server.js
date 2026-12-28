// SDR console: requests to the platform.

"use strict";

import { errorText, saysMore } from "./errors.js";
import { place } from "./place.js";

/** After this long there is no answer to come. A request that takes longer says so. */
const PATIENCE_MS = 10_000;
const PATH = /^(\/[A-Za-z0-9_-]+)+(\?[^#\s]*)?$/;

/** What the platform refused, or what kept the request from it. */
export class Refused extends Error {
  constructor(code, detail = "") {
    super(code ? errorText(code, detail) : "The platform does not answer.");
    /** Empty if there was no answer. */
    this.code = code;
    /** Names a field or a person, unless the sentence says that already. It comes from the
     * platform and is shown as text only. */
    this.detail = saysMore(code, detail) ? "" : detail;
  }
}

/**
 * Ask the platform for something. Gives the record that comes back, or `null` where there is
 * none. Throws `Refused` for everything else.
 */
export async function ask(method, path, body, patience = PATIENCE_MS) {
  const headers = { Accept: "application/json", ...place.headers };
  const init = { method, headers, cache: "no-store", credentials: "same-origin", redirect: "error", signal: AbortSignal.timeout(patience) };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  // Ids in an address come from the platform. In the app its pages stand beside others, and an
  // id with dots or slashes of its own could lead a request there.
  if (!PATH.test(path)) throw new Refused("bad_record");
  let response;
  let data = null;
  try {
    response = await fetch(place.api + path, init);
    if (response.status !== 204) data = await response.json();
  } catch {
    // No line, no answer in time, or one that was cut off or is not from the platform.
    throw new Refused(response && response.status === 401 ? "not_signed_in" : "");
  }
  if (response.ok) return data;
  const { code = "", detail = "" } = (data && data.error) || {};
  throw new Refused(String(code), String(detail));
}
