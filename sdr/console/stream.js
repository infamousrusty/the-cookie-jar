// SDR console: the connection on which everything arrives that changes by itself.
//
// It knows every radio as it is now, and connects again by itself when it is cut off.
// docs/sdr/API_REFERENCE.md, section 6, has the messages, and DATA_SCHEMAS.md, section 4,
// the frame.

"use strict";

/** There is a message every other second. After this long the line is dead. */
const SILENCE_MS = 6000;
/** Waiting times before each further try, a little different for each page. */
const AGAIN_MS = [500, 1000, 2000, 4000, 8000];
/** "CJSF" */
const MAGIC = 0x434a5346;
const FLAGS = { gap: 1, overload: 2, uncalibrated: 4, simulated: 8 };
const SQUELCHED = 16;
const SPECTRUM = 1;
const AUDIO = 2;
/** Sound at another rate, or more of it at once, would keep the page busy with nothing else. */
const SOUND_SPS = [8000, 50_000];
const SOUND_S = 0.25;
const HEADER = 96;
/** The version of the frames that this page reads. */
const VERSION = 1;

/** The code for a message that is no frame: from a newer platform, or not understood. */
function strange(buffer) {
  const known = buffer instanceof ArrayBuffer && buffer.byteLength > 4 && new DataView(buffer).getUint32(0, false) === MAGIC;
  return known && new DataView(buffer).getUint8(4) !== VERSION ? "newer_schema" : "bad_frame";
}

/** What only a spectrum has, or `null` if this is none. */
function spectrumOf(buffer, head, size) {
  const points = head.getUint32(60, true);
  if (head.getUint8(80) !== 0 || points === 0 || size + points !== buffer.byteLength) return null;
  return {
    span: head.getUint32(56, true),
    floor: head.getFloat32(64, true),
    step: head.getFloat32(68, true),
    noise: head.getFloat32(72, true),
    pointWidth: head.getFloat32(76, true),
    levels: new Uint8Array(buffer, size),
  };
}

/** What only sound has, or `null` if this is none that can be played here: one channel. */
function soundOf(buffer, head, size, flags) {
  const [rate, count] = [head.getUint32(56, true), head.getUint32(60, true)];
  if (head.getUint8(68) !== 1 || head.getUint8(69) !== 1 || count === 0 || size + 2 * count !== buffer.byteLength) return null;
  if (rate < SOUND_SPS[0] || rate > SOUND_SPS[1] || count > SOUND_S * rate) return null;
  // Whatever this machine is, the numbers come with their low byte first.
  const samples = Float32Array.from({ length: count }, (_, at) => head.getInt16(size + 2 * at, true) / 32768);
  return { rate, level: head.getFloat32(64, true), squelched: (flags & SQUELCHED) !== 0, samples };
}

/** Read a spectrum (with `levels`) or sound (with `samples`), or give `null` for anything else. */
export function readFrame(buffer) {
  if (!(buffer instanceof ArrayBuffer) || buffer.byteLength < HEADER) return null;
  const head = new DataView(buffer);
  const kind = head.getUint8(5);
  const size = head.getUint16(6, true);
  // A longer header is one with more fields at its end.
  if (head.getUint32(0, false) !== MAGIC || head.getUint8(4) !== VERSION || size < HEADER || size % 8) return null;
  const flags = head.getUint32(48, true);
  const own = kind === SPECTRUM ? spectrumOf(buffer, head, size) : kind === AUDIO ? soundOf(buffer, head, size, flags) : null;
  if (!own) return null;
  const frame = {
    subscription: head.getUint32(8, true),
    sequence: head.getUint32(12, true),
    /** Seconds since 1970, by the clock of the platform, and how many the line stands for. */
    time: Number(head.getBigUint64(16, true)) / 1e6,
    centre: Number(head.getBigUint64(24, true)),
    run: head.getUint32(32, true),
    revision: head.getUint32(36, true),
    interval: head.getUint32(40, true) / 1e6,
    lost: head.getUint32(44, true),
    analysed: head.getFloat32(52, true),
    ...own,
  };
  for (const [name, bit] of Object.entries(FLAGS)) frame[name] = (flags & bit) !== 0;
  return frame;
}

/**
 * How many frames are missing between two numbers. They have 32 bits and begin again after
 * the last one. A step back means that the counting has started anew, as with every new view.
 */
export function missingBetween(before, now) {
  if (before === null) return 0;
  const ahead = (now - before + 2 ** 32) % 2 ** 32;
  return ahead === 0 || ahead >= 2 ** 31 ? 0 : ahead - 1;
}

/**
 * The connection. `on` has functions for what happens, each of them optional: `line(code)`
 * when it is there or lost, with the reason if the platform gave one; `radios()` when
 * something about them is new, and that includes the line; `scans(job)` the same about scans,
 * with the job if one has ended; `decoders()` the same about decoders; `recordings(one)` about
 * recordings, with the one that is told of; `results(message)`;
 * `signals(message)`; `frame(frame)`; `peaks(message)`;
 * `refused(message)`; for sound the same three: `sound(frame)`, `silent(message)` and
 * `unheard(message)`; `strange(code)` once for a connection, if a frame cannot be read;
 * `beat()` with everything that comes; and `out()` when nobody is signed in any more.
 */
export class Stream {
  constructor(url, stillSignedIn, connect = (address) => new WebSocket(address)) {
    this.url = url;
    /** Asks the platform, because a browser does not say why a connection was refused. */
    this.stillSignedIn = stillSignedIn;
    this.connect = connect;
    this.on = {};
    this.radios = new Map();
    /** The scans that have not ended. */
    this.scans = new Map();
    this.decoders = new Map();
    /** The recordings that are being made. */
    this.recordings = new Map();
    this.watches = new Map();
    this.last = 0;
    this.up = false;
    /** Whether every radio is known. That is some moments after the first connection. */
    this.complete = false;
    this.tries = 0;
    this.socket = null;
    this.timer = 0;
    this.ended = false;
  }

  start() {
    this.ended = false;
    this.open();
  }

  stop() {
    this.ended = true;
    clearTimeout(this.timer);
    this.drop();
    this.watches.clear();
    this.radios.clear();
    this.scans.clear();
    this.decoders.clear();
    this.recordings.clear();
    this.complete = false;
  }

  /**
   * Show me the spectrum of this radio. Gives the number that its frames will have. It is a
   * new one each time, so that a frame of an earlier view is never taken for one of this.
   */
  watch(deviceId, view) {
    this.last += 1;
    const message = { type: "watch", subscription: this.last, device_id: deviceId, view };
    this.watches.set(this.last, message);
    this.say(message);
    return this.last;
  }

  /** Let me hear this channel of this radio. Gives the number that its sound will have. */
  listen(deviceId, channel) {
    this.last += 1;
    this.retune(this.last, deviceId, channel);
    return this.last;
  }

  /** Another channel in the place of the one with this number. The sound goes on. */
  retune(subscription, deviceId, channel) {
    const message = { type: "listen", subscription, device_id: deviceId, channel };
    this.watches.set(subscription, message);
    this.say(message);
  }

  unwatch(subscription) {
    if (this.watches.delete(subscription)) this.say({ type: "unwatch", subscription });
  }

  /** This frame is on the screen, or on its way to the loudspeaker. */
  drawn({ subscription, sequence }) {
    this.say({ type: "drawn", subscription, sequence });
  }

  say(message) {
    if (this.up) this.socket.send(JSON.stringify(message));
  }

  tell(what, value) {
    const heard = this.on[what];
    if (heard) heard(value);
  }

  open() {
    const socket = this.connect(this.url);
    socket.binaryType = "arraybuffer";
    this.socket = socket;
    /** The radios, scans, decoders and recordings that were told since, or `null` once all of them are. */
    this.told = new Set();
    this.code = "";
    this.puzzled = false;
    socket.onopen = () => {
      if (socket !== this.socket) return;
      this.up = true;
      for (const message of this.watches.values()) this.say(message);
      this.tell("line", "");
      this.tell("radios");
      this.tell("scans");
      this.tell("decoders");
      this.alive();
    };
    socket.onmessage = (event) => {
      if (socket !== this.socket) return;
      this.alive();
      if (typeof event.data === "string") this.read(event.data);
      else {
        const frame = readFrame(event.data);
        if (frame) this.tell(frame.samples ? "sound" : "frame", frame);
        else if (!this.puzzled) {
          this.puzzled = true;
          this.tell("strange", strange(event.data));
        }
      }
      this.tell("beat");
    };
    socket.onclose = () => {
      if (socket === this.socket) this.lost();
    };
    this.alive();
  }

  /** Something has come, or was sent off. If nothing follows, the line is dead, whatever it says. */
  alive() {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.lost(), SILENCE_MS);
  }

  drop() {
    const { socket, up } = this;
    if (!socket) return;
    this.socket = null;
    this.up = false;
    socket.close();
    // Also if it was never there: whoever has just signed in would wait for it otherwise.
    this.tell("line", this.code);
    if (!up) return;
    this.tell("radios");
    this.tell("scans");
    this.tell("decoders");
  }

  async lost() {
    clearTimeout(this.timer);
    this.drop();
    if (this.ended) return;
    const wait = AGAIN_MS[Math.min(this.tries, AGAIN_MS.length - 1)] * (0.75 + Math.random() / 2);
    this.tries += 1;
    const signedIn = await this.stillSignedIn();
    if (this.ended || this.socket) return;
    if (!signedIn) {
      this.ended = true;
      this.tell("out");
      return;
    }
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.open(), wait);
  }

  read(text) {
    let message;
    try {
      message = JSON.parse(text);
    } catch {
      return;
    }
    if (message.type === "ended") {
      // The connection is closed now. Whether somebody is signed in is asked for as always.
      this.code = message.code;
      return;
    }
    this.tries = 0;
    if (message.type === "radio") {
      const id = message.radio.device.device_id;
      this.told?.add(id);
      this.radios.set(id, message.radio);
      this.tell("radios");
    } else if (message.type === "all_told") {
      if (!this.told) return;
      // What was there before the break and was not told again is gone.
      for (const known of [this.radios, this.scans, this.decoders, this.recordings]) {
        for (const id of [...known.keys()]) if (!this.told.has(id)) known.delete(id);
      }
      this.told = null;
      this.complete = true;
      this.tell("radios");
      this.tell("scans");
      this.tell("decoders");
      this.tell("recordings");
    } else if (message.type === "status") {
      const radio = this.radios.get(message.status.device_id);
      if (!radio) return;
      // The other parts of the record stay as they were.
      this.radios.set(message.status.device_id, { ...radio, status: message.status, lease: message.lease ?? null });
      this.tell("radios");
    } else if (message.type === "removed") {
      this.radios.delete(message.device_id);
      this.tell("radios");
    } else if (message.type === "scan") {
      const { job } = message;
      this.told?.add(job.job_id);
      if (job.ended_at) this.scans.delete(job.job_id);
      else this.scans.set(job.job_id, job);
      this.tell("scans", job.ended_at ? job : undefined);
    } else if (message.type === "decoder") {
      this.told?.add(message.decoder.decoder_id);
      this.decoders.set(message.decoder.decoder_id, message.decoder);
      this.tell("decoders");
    } else if (message.type === "decoder_removed") {
      this.decoders.delete(message.decoder_id);
      this.tell("decoders");
    } else if (message.type === "recording") {
      const { recording: one } = message;
      this.told?.add(one.recording_id);
      if (one.state === "writing") this.recordings.set(one.recording_id, one);
      else this.recordings.delete(one.recording_id);
      this.tell("recordings", one);
    } else if (message.type === "results") {
      this.tell("results", message);
    } else if (message.type === "signals") {
      this.tell("signals", message);
    } else if (message.type === "refused") {
      // What the platform does not give is not asked for again after a break.
      const { type } = this.watches.get(message.subscription) ?? {};
      this.watches.delete(message.subscription);
      if (type !== "listen") return this.tell("refused", message);
      // Another channel may have been asked for under this number before that was known, and
      // the platform can have given it. Nobody here would take its sound.
      this.say({ type: "unwatch", subscription: message.subscription });
      this.tell("unheard", message);
    } else if (message.type === "silent") {
      this.tell("silent", message);
    } else if (message.type === "peaks") {
      this.tell("peaks", message);
    }
  }
}
