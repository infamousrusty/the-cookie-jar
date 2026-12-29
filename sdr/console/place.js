// SDR console: where the platform is, and under which addresses these pages are. The app of
// Home Assistant shows the same pages in another place, and says so before the first of them.

"use strict";

export const place = {
  /** Before the path of every request. */
  api: "/api/v1",
  /** What a request carries besides. */
  headers: {},
  /** Before the name of every page. */
  pages: "#/",
  /** Whether this is the app of Home Assistant: people have signed in there and not here. */
  inHouse: false,
  /** Whether radios at other places can join. */
  joins: true,
  /** The address that such a machine should use, if that is not the one of this page. */
  address: "",
};

export function settle(other) {
  Object.assign(place, other);
}

/** The address of a page: its name, and what it is to show. */
export const toPage = (...parts) => place.pages + parts.join("/");

/** The address of the connection on which everything arrives by itself. */
export function streamAddress() {
  const address = new URL(place.api + "/stream", document.baseURI);
  address.protocol = address.protocol.replace("http", "ws");
  return address.href;
}
