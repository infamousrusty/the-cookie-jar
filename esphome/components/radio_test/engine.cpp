// The Cookie Jar: radio test engine. See engine.h.
//
// SPDX-License-Identifier: Apache-2.0
#include "engine.h"

#include <algorithm>

namespace cookie_jar::radio_test {

namespace {

constexpr std::array<uint8_t, 4> MAGIC{'T', 'E', 'S', 'T'};
constexpr size_t VERSION_AT = MAGIC.size();
constexpr size_t KIND_AT = VERSION_AT + 1;
constexpr size_t RUN_ID_AT = KIND_AT + 1;
constexpr size_t NUMBER_AT = RUN_ID_AT + RUN_ID_SIZE;
static_assert(NUMBER_AT + 2 == MESSAGE_SIZE);

/// Bluetooth reports this instead of a signal strength it does not know.
constexpr int RSSI_UNKNOWN = 127;

int hex_value(char c) {
  if (c >= '0' && c <= '9')
    return c - '0';
  if (c >= 'a' && c <= 'f')
    return c - 'a' + 10;
  return -1;
}

/// Milliseconds since `then`; right across the 49-day wrap of the clock.
uint32_t since(uint32_t now, uint32_t then) { return now - then; }

}  // namespace

bool parse_run_id(std::string_view text, RunId &out) {
  if (text.size() != RUN_ID_SIZE * 2)
    return false;
  RunId parsed{};
  uint8_t any = 0;
  for (size_t i = 0; i < RUN_ID_SIZE; i++) {
    const int high = hex_value(text[i * 2]);
    const int low = hex_value(text[i * 2 + 1]);
    if (high < 0 || low < 0)
      return false;
    parsed[i] = static_cast<uint8_t>(high * 16 + low);
    any |= parsed[i];
  }
  if (any == 0)
    return false;
  out = parsed;
  return true;
}

std::string format_run_id(const RunId &run_id) {
  static constexpr char DIGITS[] = "0123456789abcdef";
  std::string text;
  text.reserve(RUN_ID_SIZE * 2);
  for (const uint8_t byte : run_id) {
    text.push_back(DIGITS[byte >> 4]);
    text.push_back(DIGITS[byte & 0x0F]);
  }
  return text;
}

Message build_message(Kind kind, const RunId &run_id, uint16_t number) {
  Message message{};
  std::copy(MAGIC.begin(), MAGIC.end(), message.begin());
  message[VERSION_AT] = MESSAGE_VERSION;
  message[KIND_AT] = static_cast<uint8_t>(kind);
  std::copy(run_id.begin(), run_id.end(), message.begin() + RUN_ID_AT);
  message[NUMBER_AT] = static_cast<uint8_t>(number >> 8);
  message[NUMBER_AT + 1] = static_cast<uint8_t>(number & 0xFF);
  return message;
}

ParseResult parse_message(std::span<const uint8_t> data, Parsed &out) {
  if (data.size() < MAGIC.size() || !std::equal(MAGIC.begin(), MAGIC.end(), data.begin()))
    return ParseResult::NOT_OURS;
  if (data.size() != MESSAGE_SIZE || data[VERSION_AT] != MESSAGE_VERSION)
    return ParseResult::MALFORMED;
  const uint8_t kind = data[KIND_AT];
  if (kind != static_cast<uint8_t>(Kind::BROADCAST) && kind != static_cast<uint8_t>(Kind::ECHO))
    return ParseResult::MALFORMED;
  out.kind = static_cast<Kind>(kind);
  std::copy_n(data.begin() + RUN_ID_AT, RUN_ID_SIZE, out.run_id.begin());
  out.number = static_cast<uint16_t>((data[NUMBER_AT] << 8) | data[NUMBER_AT + 1]);
  return ParseResult::OK;
}

const char *to_text(Role role) {
  switch (role) {
    case Role::NONE:
      return "none";
    case Role::BROADCAST:
      return "broadcast";
    case Role::LISTEN:
      return "listen";
    case Role::ECHO:
      return "echo";
  }
  return "unknown";
}

const char *to_text(Refusal refusal) {
  switch (refusal) {
    case Refusal::NONE:
      return "";
    case Refusal::NOT_PAIRED:
      return "not_paired";
    case Refusal::NO_LINK:
      return "no_link";
    case Refusal::BUSY:
      return "busy";
    case Refusal::BAD_RUN_ID:
      return "bad_run_id";
    case Refusal::RUN_ID_USED:
      return "run_id_used";
    case Refusal::BAD_SECONDS:
      return "bad_seconds";
    case Refusal::BAD_INTERVAL:
      return "bad_interval";
    case Refusal::PAUSE:
      return "pause";
    case Refusal::HOUR_USED_UP:
      return "hour_used_up";
    case Refusal::RADIO:
      return "radio";
  }
  return "unknown";
}

const char *to_text(End end) {
  switch (end) {
    case End::NONE:
      return "";
    case End::FINISHED:
      return "finished";
    case End::COMMAND:
      return "stopped";
    case End::BUTTON:
      return "button";
    case End::LINK_LOST:
      return "link_lost";
    case End::RADIO:
      return "radio_error";
  }
  return "unknown";
}

void Engine::set_link(uint32_t now, bool paired, bool linked) {
  this->paired_ = paired;
  this->linked_ = linked;
  if (linked)
    this->link_seen_ = now;
}

Refusal Engine::check_start_(uint32_t now, std::string_view run_id, uint32_t seconds, uint32_t max_seconds, bool sends,
                             RunId &out) {
  if (!this->paired_)
    return Refusal::NOT_PAIRED;
  if (!this->linked_)
    return Refusal::NO_LINK;
  if (this->is_running())
    return Refusal::BUSY;
  if (!parse_run_id(run_id, out))
    return Refusal::BAD_RUN_ID;
  if (this->is_remembered_(out))
    return Refusal::RUN_ID_USED;
  if (seconds < MIN_SECONDS || seconds > max_seconds)
    return Refusal::BAD_SECONDS;
  if (sends) {
    if (this->ever_sent_ && since(now, this->silent_since_) < PAUSE_MS)
      return Refusal::PAUSE;
    this->account_(now);
    if (this->air_left_ms_ < std::min(seconds, MAX_BROADCAST_SECONDS) * 1000U)
      return Refusal::HOUR_USED_UP;
  }
  return Refusal::NONE;
}

void Engine::begin_(uint32_t now, Role role, const RunId &run_id, uint32_t planned_ms) {
  this->remember_(run_id);
  this->role_ = role;
  this->started_ = now;
  this->run_air_ms_ = 0;
  this->number_ = 0;
  this->echo_wanted_ = 0;
  this->awaiting_confirm_ = false;
  this->result_ = Report{};
  this->result_.role = role;
  this->result_.running = true;
  this->result_.run_id = run_id;
  this->result_.planned_ms = planned_ms;
  this->heard_.fill(false);
  this->sent_at_.fill(0);
  this->round_trip_count_ = 0;
  this->rssi_counts_.fill(0);
}

Refusal Engine::start_broadcast(uint32_t now, std::string_view run_id, uint32_t seconds, uint32_t interval_ms,
                                bool hear_echoes) {
  RunId id{};
  const Refusal refusal = this->check_start_(now, run_id, seconds, MAX_BROADCAST_SECONDS, true, id);
  if (refusal != Refusal::NONE)
    return refusal;
  if (interval_ms < MIN_INTERVAL_MS || interval_ms > MAX_INTERVAL_MS)
    return Refusal::BAD_INTERVAL;
  if (hear_echoes && !this->radio_.listen(true))
    return Refusal::RADIO;

  this->begin_(now, Role::BROADCAST, id, seconds * 1000U);
  this->hear_echoes_ = hear_echoes;
  this->interval_ms_ = interval_ms;
  if (!this->transmit_(now, Kind::BROADCAST, 1, seconds * 1000U)) {
    this->stop(now, End::RADIO);
    return Refusal::RADIO;
  }
  return Refusal::NONE;
}

Refusal Engine::start_listen(uint32_t now, std::string_view run_id, uint32_t seconds) {
  RunId id{};
  const Refusal refusal = this->check_start_(now, run_id, seconds, MAX_LISTEN_SECONDS, false, id);
  if (refusal != Refusal::NONE)
    return refusal;
  if (!this->radio_.listen(true))
    return Refusal::RADIO;
  this->begin_(now, Role::LISTEN, id, seconds * 1000U);
  return Refusal::NONE;
}

Refusal Engine::start_echo(uint32_t now, std::string_view run_id, uint32_t seconds) {
  RunId id{};
  const Refusal refusal = this->check_start_(now, run_id, seconds, MAX_LISTEN_SECONDS, true, id);
  if (refusal != Refusal::NONE)
    return refusal;
  if (!this->radio_.listen(true))
    return Refusal::RADIO;
  this->begin_(now, Role::ECHO, id, seconds * 1000U);
  return Refusal::NONE;
}

void Engine::stop(uint32_t now, End reason) {
  if (!this->is_running())
    return;
  this->silence_(now);
  this->radio_.listen(false);
  this->result_.elapsed_ms = since(now, this->started_);
  this->result_.end = reason;
  this->result_.running = false;
  this->role_ = Role::NONE;
}

void Engine::tick(uint32_t now) {
  this->account_(now);
  if (!this->is_running())
    return;

  const bool sends = this->role_ == Role::BROADCAST || this->role_ == Role::ECHO;
  if (since(now, this->started_) >= this->result_.planned_ms) {
    this->stop(now, End::FINISHED);
    return;
  }
  if (sends && !this->linked_ && since(now, this->link_seen_) >= LINK_LOST_MS) {
    this->stop(now, End::LINK_LOST);
    return;
  }
  if (this->awaiting_confirm_) {
    if (since(now, this->transmit_asked_) >= CONFIRM_MS)
      this->stop(now, End::RADIO);
    return;
  }

  if (this->role_ == Role::BROADCAST) {
    const uint32_t shown = since(now, this->message_started_);
    const uint32_t left = this->result_.planned_ms - since(now, this->started_);
    // Every number stays on air for its time, also when the board was late: a
    // number shown for a moment only would count as lost by the listener.
    if (shown >= this->interval_ms_ && left >= this->interval_ms_ / 2U && this->number_ < MAX_NUMBER) {
      const uint32_t late = shown - this->interval_ms_;
      if (!this->transmit_(now, Kind::BROADCAST, static_cast<uint16_t>(this->number_ + 1U), left)) {
        this->stop(now, End::RADIO);
        return;
      }
      if (late < this->interval_ms_ / 2U)
        this->message_started_ = now - late;  // small delays do not add up
    }
  } else if (this->role_ == Role::ECHO) {
    if (this->on_air_ && since(now, this->message_started_) >= ECHO_MS)
      this->silence_(now);
    if (this->echo_wanted_ != 0) {
      const uint16_t number = this->echo_wanted_;
      this->echo_wanted_ = 0;
      if (this->run_air_ms_ + ECHO_MS <= MAX_BROADCAST_SECONDS * 1000U && this->air_left_ms_ >= ECHO_MS &&
          !this->transmit_(now, Kind::ECHO, number, ECHO_MS))
        this->stop(now, End::RADIO);
    }
  }
}

bool Engine::transmit_(uint32_t now, Kind kind, uint16_t number, uint32_t at_most_ms) {
  this->account_(now);
  if (!this->radio_.transmit(build_message(kind, this->result_.run_id, number), at_most_ms))
    return false;
  this->on_air_ = true;
  this->ever_sent_ = true;
  this->awaiting_confirm_ = true;
  this->transmit_asked_ = now;
  this->message_started_ = now;
  this->number_ = number;
  return true;
}

void Engine::silence_(uint32_t now) {
  this->account_(now);
  this->awaiting_confirm_ = false;
  if (!this->on_air_)
    return;
  this->radio_.silence();
  this->on_air_ = false;
  this->silent_since_ = now;
}

void Engine::on_transmit(uint32_t now, bool ok) {
  if (!this->is_running() || !this->awaiting_confirm_)
    return;
  this->awaiting_confirm_ = false;
  if (!ok) {
    this->stop(now, End::RADIO);
    return;
  }
  this->result_.sent++;
  this->sent_at_[this->number_] = now;
}

void Engine::on_message(uint32_t now, std::span<const uint8_t> data, int rssi) {
  if (!this->is_running())
    return;
  Parsed parsed{};
  switch (parse_message(data, parsed)) {
    case ParseResult::NOT_OURS:
      return;
    case ParseResult::MALFORMED:
      this->result_.malformed++;
      return;
    case ParseResult::OK:
      break;
  }
  if (parsed.run_id != this->result_.run_id) {
    this->result_.other_runs++;
    return;
  }
  // A sender hears only answers, and everybody else only the sender. An echo is
  // therefore never echoed.
  const Kind expected = this->role_ == Role::BROADCAST ? Kind::ECHO : Kind::BROADCAST;
  if (parsed.kind != expected)
    return;
  if (parsed.number == 0 || parsed.number > MAX_NUMBER) {
    this->result_.impossible++;
    return;
  }
  if (this->role_ == Role::BROADCAST && parsed.number > this->result_.sent) {
    this->result_.impossible++;  // an answer to something not sent yet
    return;
  }
  this->note_heard_(now, parsed.number, rssi);
}

void Engine::note_heard_(uint32_t now, uint16_t number, int rssi) {
  const uint32_t at = since(now, this->started_);
  if (this->result_.messages == 0)
    this->result_.first_heard_ms = at;
  this->result_.last_heard_ms = at;
  this->result_.messages++;
  if (rssi != RSSI_UNKNOWN) {
    const int bounded = std::clamp(rssi, RSSI_LOWEST, RSSI_HIGHEST);
    this->rssi_counts_[static_cast<size_t>(bounded - RSSI_LOWEST)]++;
  }

  if (this->heard_[number])
    return;
  this->heard_[number] = true;
  this->result_.heard++;
  if (this->role_ == Role::ECHO) {
    this->echo_wanted_ = number;
  } else if (this->role_ == Role::BROADCAST) {
    const uint32_t trip = std::min<uint32_t>(since(now, this->sent_at_[number]), UINT16_MAX);
    this->round_trips_[this->round_trip_count_++] = static_cast<uint16_t>(trip);
  }
}

/// Bring the time on air up to date. Called before every change of on_air_.
void Engine::account_(uint32_t now) {
  const uint32_t elapsed = since(now, this->air_updated_);
  this->air_updated_ = now;
  if (this->on_air_) {
    this->run_air_ms_ += elapsed;
    this->air_left_ms_ -= std::min(elapsed, this->air_left_ms_);
  }
  const uint64_t refill = static_cast<uint64_t>(elapsed) + this->air_remainder_;
  this->air_remainder_ = static_cast<uint32_t>(refill % AIR_REFILL_DIVISOR);
  this->air_left_ms_ =
      static_cast<uint32_t>(std::min<uint64_t>(this->air_left_ms_ + refill / AIR_REFILL_DIVISOR, AIR_STORE_MS));
}

void Engine::remember_(const RunId &run_id) {
  this->remembered_[this->remembered_next_] = run_id;
  this->remembered_next_ = (this->remembered_next_ + 1U) % REMEMBERED_RUNS;
  this->remembered_count_ = std::min(this->remembered_count_ + 1U, REMEMBERED_RUNS);
}

bool Engine::is_remembered_(const RunId &run_id) const {
  const auto end = this->remembered_.begin() + static_cast<std::ptrdiff_t>(this->remembered_count_);
  return std::find(this->remembered_.begin(), end, run_id) != end;
}

int8_t Engine::rssi_median_() const {
  uint32_t total = 0;
  for (const uint32_t count : this->rssi_counts_)
    total += count;
  uint32_t passed = 0;
  for (size_t i = 0; i < this->rssi_counts_.size(); i++) {
    passed += this->rssi_counts_[i];
    if (passed * 2U >= total && passed != 0)
      return static_cast<int8_t>(static_cast<int>(i) + RSSI_LOWEST);
  }
  return 0;
}

uint32_t Engine::round_trip_median_() const {
  if (this->round_trip_count_ == 0)
    return 0;
  auto sorted = this->round_trips_;
  const auto middle = sorted.begin() + static_cast<std::ptrdiff_t>(this->round_trip_count_ / 2U);
  std::nth_element(sorted.begin(), middle, sorted.begin() + static_cast<std::ptrdiff_t>(this->round_trip_count_));
  return *middle;
}

Report Engine::report(uint32_t now) const {
  Report report = this->result_;
  if (this->is_running())
    report.elapsed_ms = since(now, this->started_);
  for (size_t i = 0; i < this->rssi_counts_.size(); i++) {
    if (this->rssi_counts_[i] == 0)
      continue;
    const auto level = static_cast<int8_t>(static_cast<int>(i) + RSSI_LOWEST);
    if (!report.has_rssi)
      report.rssi_min = level;
    report.has_rssi = true;
    report.rssi_max = level;
  }
  report.rssi_median = this->rssi_median_();
  report.round_trip_median_ms = this->round_trip_median_();
  return report;
}

std::string Engine::heard_ranges() const {
  std::string text;
  for (uint32_t first = 1; first <= MAX_NUMBER; first++) {
    if (!this->heard_[first])
      continue;
    uint32_t last = first;
    while (last < MAX_NUMBER && this->heard_[last + 1U])
      last++;
    if (!text.empty())
      text.push_back(',');
    text += std::to_string(first);
    if (last != first) {
      text.push_back('-');
      text += std::to_string(last);
    }
    first = last;
  }
  return text;
}

}  // namespace cookie_jar::radio_test
