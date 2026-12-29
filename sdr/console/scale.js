// SDR console: frequencies, levels, and where they are on the screen.
//
// Nothing but arithmetic, so all of it is tested without a browser
// (sdr/tests/console/scale.test.js).

"use strict";

const UNITS = { ghz: 1e9, g: 1e9, mhz: 1e6, m: 1e6, khz: 1e3, k: 1e3, hz: 1, "": 1e6 };

/**
 * What somebody typed as a frequency, in hertz: "100.1", "433.92 MHz", "7074k",
 * "50 Hz". A number alone is megahertz. `null` if it is not a frequency; a comma
 * is none, because half of the world writes thousands with it and the other half
 * a fraction.
 */
export function readFrequency(text) {
  const match = /^([0-9][0-9 ]*(?:\.[0-9 ]*)?|\.[0-9 ]+)\s*(ghz|g|mhz|m|khz|k|hz|)$/i.exec(text.trim());
  if (!match) return null;
  const hz = Math.round(Number(match[1].replaceAll(" ", "")) * UNITS[match[2].toLowerCase()]);
  return Number.isSafeInteger(hz) ? hz : null;
}

/** A number without the zeros at its end, but with at least `least` places. */
function trimmed(value, least, most) {
  const text = value.toFixed(most);
  const from = text.length - (most - least) - (least === 0 ? 1 : 0);
  let end = text.length;
  while (end > from && (text[end - 1] === "0" || text[end - 1] === ".")) end -= 1;
  return text.slice(0, end);
}

/** The number of megahertz, as the frequency field shows it. */
export function megahertz(hz) {
  return trimmed(hz / 1e6, 3, 6);
}

/** A frequency to read: "433.920 MHz", "198 kHz". */
export function formatFrequency(hz) {
  return Math.abs(hz) >= 1e6 ? megahertz(hz) + " MHz" : trimmed(hz / 1e3, 0, 3) + " kHz";
}

/** All that a radio hears at this moment: "99.550 MHz to 101.950 MHz". */
export function bandOf({ centre_hz: centre, sample_rate_sps: rate }) {
  return formatFrequency(Math.max(0, centre - rate / 2)) + " to " + formatFrequency(centre + rate / 2);
}

/** A frequency with no more digits than are true, if it is known to within `unsure` hertz. */
export function rounded(hz, unsure) {
  const unit = 10 ** Math.max(0, Math.floor(Math.log10(unsure)));
  return Math.round(hz / unit) * unit;
}

/** A width or a sample rate to read: "12.5 kHz", "2.4 MHz", "500 Hz". */
export function formatWidth(hz, unit = "Hz") {
  if (hz >= 1e6) return trimmed(hz / 1e6, 0, 3) + " M" + unit;
  if (hz >= 1e3) return trimmed(hz / 1e3, 0, 3) + " k" + unit;
  return Math.round(hz) + " " + unit;
}

/** A level to read, with a real minus. */
export function formatLevel(value, unit = "dBFS") {
  return value.toFixed(1).replace("-", "−") + " " + unit;
}

/** The smallest of 1, 2 and 5 times a power of ten that is not below `least`. */
function roundStep(least) {
  const power = 10 ** Math.floor(Math.log10(least));
  return [1, 2, 5, 10].map((step) => step * power).find((step) => step >= least * 0.999999);
}

/** Marks of the frequency scale between two frequencies, at least `apart` pixels from each other. */
export function frequencyMarks(low, high, width, apart) {
  const step = Math.max(1, roundStep(((high - low) / width) * apart));
  const places = Math.max(0, Math.min(6, 6 - Math.floor(Math.log10(step) + 1e-9)));
  const marks = [];
  for (let hz = Math.ceil(low / step) * step; hz <= high; hz += step) {
    marks.push({ hz, label: (hz / 1e6).toFixed(places) });
  }
  return marks;
}

/** Marks of the level scale. */
export function levelMarks(low, high, height, apart) {
  const step = Math.max(1, roundStep(((high - low) / height) * apart));
  const marks = [];
  for (let level = Math.ceil(low / step) * step; level <= high; level += step) marks.push(level);
  return marks;
}

// --- the part of the band that is shown: {centre, span}, in hertz ---

/** Never shown closer than this many points of the spectrum. */
export const FEWEST_POINTS = 24;

/** The view moved and widened as little as it takes to lie within the band {low, high}. */
export function within(view, band, least = 1) {
  const span = Math.min(band.high - band.low, Math.max(view.span, least));
  const centre = Math.min(band.high - span / 2, Math.max(band.low + span / 2, view.centre));
  return { centre, span };
}

/** The view `factor` times closer, with the frequency `at` in its place. */
export function zoomed(view, factor, at) {
  return { centre: at + (view.centre - at) / factor, span: view.span / factor };
}

/** Where a frequency is, in pixels from the left. */
export function xOf(hz, view, width) {
  return ((hz - view.centre) / view.span + 0.5) * width;
}

/** The frequency at a place. */
export function hzAt(x, view, width) {
  return view.centre + (x / width - 0.5) * view.span;
}

// --- spectra ---

/** What `columns` gives where the radio has heard nothing. */
export const NOTHING = -1;

/**
 * One level for each column of pixels: the highest of the points in it, so that a
 * narrow signal is never lost between two columns. Where there are fewer points than
 * columns, that of the point which the column lies in.
 *
 * A line is {centre, span, levels}: the levels as the platform sends them, a byte for
 * each point, the lowest frequency first.
 */
export function columns(line, view, out) {
  const { levels } = line;
  const points = levels.length;
  const step = line.span / points;
  // Where the view begins, counted in points from the left edge of the first.
  const begin = (view.centre - view.span / 2 - (line.centre - line.span / 2)) / step + 0.5;
  const each = view.span / out.length / step;
  // The first point whose middle is not before this place.
  const from = (place) => Math.ceil(place - 0.5);
  for (let x = 0; x < out.length; x += 1) {
    let highest = NOTHING;
    if (each < 1) {
      const point = Math.floor(begin + (x + 0.5) * each);
      if (point >= 0 && point < points) highest = levels[point];
    } else {
      const last = Math.min(points, from(begin + (x + 1) * each));
      for (let point = Math.max(0, from(begin + x * each)); point < last; point += 1) {
        if (levels[point] > highest) highest = levels[point];
      }
    }
    out[x] = highest;
  }
  return out;
}

/** Whether two spectra have the same points. */
export function samePoints(one, other) {
  return (
    one.levels.length === other.levels.length && one.centre === other.centre &&
    one.span === other.span && one.step === other.step
  );
}

/**
 * Raise each point of `line` to that of `frame` where it is lower. The level that stands for
 * a byte follows the strongest signal, so it can differ from frame to frame.
 */
export function raise(line, frame) {
  const { levels } = line;
  let shift = Math.round((frame.floor - line.floor) / line.step);
  if (shift > 0) {
    for (let point = 0; point < levels.length; point += 1) levels[point] = Math.max(0, levels[point] - shift);
    line.floor = frame.floor;
    shift = 0;
  }
  for (let point = 0; point < levels.length; point += 1) {
    const level = frame.levels[point] + shift;
    if (level > levels[point]) levels[point] = level;
  }
}

/**
 * The highest levels so far, `line`, on the points of a frame that has others. It can be
 * done again and again without making a signal wider. Where the line has nothing, that is
 * the lowest level.
 */
export function onto(line, frame) {
  const { centre, span } = frame;
  const points = frame.levels.length;
  // The first point has its middle at the lowest frequency, and begins half a point before.
  const cells = { centre: centre - span / points / 2, span };
  const levels = Uint8Array.from(columns(line, cells, new Int16Array(points)), (level) => Math.max(0, level));
  return { centre, span, floor: line.floor, step: line.step, levels };
}

/** The frequency of a point. */
export function frequencyOf(line, point) {
  return line.centre + (point - line.levels.length / 2) * (line.span / line.levels.length);
}

/** The point nearest to a frequency, or `null` outside of what is heard. */
export function pointAt(line, hz) {
  const point = Math.round((hz - line.centre) / (line.span / line.levels.length) + line.levels.length / 2);
  return point >= 0 && point < line.levels.length ? point : null;
}

/** The level that stands for a byte of a frame. */
export function levelOf(frame, byte) {
  return frame.floor + frame.step * byte;
}

/**
 * The power in a channel, and that of the noise in one as wide, in dBFS. `null` if a part
 * of it is outside of what the radio hears.
 *
 * Neighbouring points collect some of the same power, by the window. `pointWidth` is the
 * band that each collects, so the sum counts everything once.
 */
export function channelPower(frame, hz, width) {
  const step = frame.span / frame.levels.length;
  const first = pointAt(frame, hz - width / 2);
  const last = pointAt(frame, hz + width / 2);
  if (first === null || last === null) return null;
  let sum = 0;
  for (let point = first; point <= last; point += 1) sum += 10 ** (levelOf(frame, frame.levels[point]) / 10);
  const inBand = Math.max(width, step);
  return {
    level: 10 * Math.log10((sum * inBand) / ((last - first + 1) * frame.pointWidth)),
    noise: frame.noise + 10 * Math.log10(inBand / frame.pointWidth),
  };
}

/** The levels to show, from a little below the noise to a little above the strongest signal. */
export function fittingRange(frame) {
  let highest = 0;
  for (const byte of frame.levels) if (byte > highest) highest = byte;
  const low = Math.floor((frame.noise - 12) / 5) * 5;
  const high = Math.ceil((levelOf(frame, highest) + 8) / 5) * 5;
  return { low, high: Math.max(high, low + 40) };
}

// --- tuning ---

/** Of the band that a radio hears, this much is used on either side of its middle. Beyond, its filter takes over. */
const USABLE = 0.45;
/** A channel can be wider than the band. Then so much of it on either side has to be heard. */
const ENOUGH = 0.4;

/**
 * The part of the band that a channel takes, by its middle and width. A sideband lies on
 * one side of the frequency that it is tuned to.
 */
export function passband({ hz, width, mode }) {
  const beside = mode === "usb" ? width / 2 : mode === "lsb" ? -width / 2 : 0;
  return { hz: hz + beside, width };
}

/** The width of a channel whose edge is moved here. */
export function widthTo(edge, { hz, mode }) {
  if (mode === "usb") return Math.round(edge - hz);
  if (mode === "lsb") return Math.round(hz - edge);
  return Math.round(2 * Math.abs(edge - hz));
}

/** Whether a channel lies well within what the radio hears, or as much of it as goes in. */
export function heard(channel, radio) {
  return Math.abs(channel.hz - radio.centre) + Math.min(channel.width / 2, radio.rate * ENOUGH) <= radio.rate * USABLE;
}

/**
 * Where to tune the radio so that it hears a channel: a quarter of its band beside it.
 * Many radios make a signal of their own in the very middle, and that would lie on
 * the channel. A channel too wide for that goes into the middle.
 */
export function centreFor(channel, rate, ranges, step) {
  const beside = channel.width / 2 <= rate * (USABLE - 0.25) ? rate / 4 : 0;
  const fits = (hz) => ranges.some((range) => range.low_hz <= hz && hz <= range.high_hz);
  for (const wanted of [channel.hz - beside, channel.hz + beside, channel.hz]) {
    const hz = Math.round(wanted / step) * step;
    if (fits(hz) && heard(channel, { centre: hz, rate })) return hz;
  }
  // At the very end of what the radio takes: as near as it gets.
  const nearest = ranges
    .flatMap((range) => [
      Math.ceil(range.low_hz / step) * step,
      Math.floor(range.high_hz / step) * step,
      Math.min(range.high_hz, Math.max(range.low_hz, channel.hz)),
    ])
    .filter((hz) => fits(hz) && hz % step === 0)
    .sort((a, b) => Math.abs(a - channel.hz) - Math.abs(b - channel.hz))[0];
  return nearest !== undefined && heard(channel, { centre: nearest, rate }) ? nearest : null;
}

/** How many points a spectrum needs so that each column of pixels has one of its own. */
export function pointsFor(pixels, view, rate, framesPerSecond) {
  let points = 1024;
  // More points take longer to hear. At least one whole transform goes into each line.
  const most = Math.min(65536, rate / framesPerSecond);
  while (points * 2 <= most && (points * view.span) / rate < pixels) points *= 2;
  return points;
}
