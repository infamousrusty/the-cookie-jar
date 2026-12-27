// The Cookie Jar: radio test engine.
//
// Decides what a test board may send and counts what it hears. It knows nothing
// about ESPHome, FreeRTOS or a Bluetooth stack: time comes in as a number and
// the radio is an interface, so the same code runs on a PC in the tests.
//
// Every limit in this file holds on the board itself, whatever asks for a test.
// The message format is described in docs/development-image.md.
//
// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <span>
#include <string>
#include <string_view>

namespace cookie_jar::radio_test {

// --- Limits -----------------------------------------------------------------
inline constexpr uint32_t MIN_SECONDS = 1;
inline constexpr uint32_t MAX_BROADCAST_SECONDS = 60;
inline constexpr uint32_t MAX_LISTEN_SECONDS = 120;
inline constexpr uint32_t MIN_INTERVAL_MS = 200;
inline constexpr uint32_t MAX_INTERVAL_MS = 5000;
/// The board stays silent at least this long between two broadcasts.
inline constexpr uint32_t PAUSE_MS = 5000;
/// Time on air in any hour never exceeds 30 minutes: a store of 15 minutes that
/// refills at a quarter of real time gives 15 + 60 / 4 at most.
inline constexpr uint32_t AIR_STORE_MS = 15U * 60U * 1000U;
inline constexpr uint32_t AIR_REFILL_DIVISOR = 4;
/// A broadcast ends when nothing has been connected to the board for this long.
inline constexpr uint32_t LINK_LOST_MS = 5000;
/// The radio has this long to confirm a message before the run ends as an error.
inline constexpr uint32_t CONFIRM_MS = 2000;
/// An echo is repeated for at most this long.
inline constexpr uint32_t ECHO_MS = 1000;
inline constexpr uint16_t MAX_NUMBER = MAX_BROADCAST_SECONDS * 1000U / MIN_INTERVAL_MS;
inline constexpr size_t REMEMBERED_RUNS = 32;

// --- Message ----------------------------------------------------------------
/// Bluetooth company identifier set aside for internal testing.
inline constexpr uint16_t COMPANY_ID = 0xFFFF;
inline constexpr size_t RUN_ID_SIZE = 8;
/// "TEST", version, kind, run id, number (big-endian).
inline constexpr size_t MESSAGE_SIZE = 4 + 1 + 1 + RUN_ID_SIZE + 2;
inline constexpr uint8_t MESSAGE_VERSION = 1;

using RunId = std::array<uint8_t, RUN_ID_SIZE>;
using Message = std::array<uint8_t, MESSAGE_SIZE>;

enum class Kind : uint8_t { BROADCAST = 1, ECHO = 2 };

struct Parsed {
  Kind kind;
  RunId run_id;
  uint16_t number;
};

enum class ParseResult : uint8_t { OK, NOT_OURS, MALFORMED };

/// Exactly 16 lower-case hexadecimal digits, not all zero.
bool parse_run_id(std::string_view text, RunId &out);
std::string format_run_id(const RunId &run_id);
Message build_message(Kind kind, const RunId &run_id, uint16_t number);
/// `data` is what follows the company identifier.
ParseResult parse_message(std::span<const uint8_t> data, Parsed &out);

// --- State ------------------------------------------------------------------
enum class Role : uint8_t { NONE, BROADCAST, LISTEN, ECHO };

enum class Refusal : uint8_t {
  NONE,
  NOT_PAIRED,
  NO_LINK,
  BUSY,
  BAD_RUN_ID,
  RUN_ID_USED,
  BAD_SECONDS,
  BAD_INTERVAL,
  PAUSE,
  HOUR_USED_UP,
  RADIO,
};

enum class End : uint8_t { NONE, FINISHED, COMMAND, BUTTON, LINK_LOST, RADIO };

const char *to_text(Role role);
const char *to_text(Refusal refusal);
const char *to_text(End end);

/// What the engine needs from a radio.
class Radio {
 public:
  virtual ~Radio() = default;
  /// Repeat this message until the next call. The radio answers with
  /// Engine::on_transmit() once the message is on air. The radio itself must stop
  /// after `at_most_ms`, without help from the engine.
  virtual bool transmit(const Message &message, uint32_t at_most_ms) = 0;
  virtual void silence() = 0;
  virtual bool listen(bool on) = 0;
};

struct Report {
  Role role{Role::NONE};
  bool running{false};
  End end{End::NONE};
  RunId run_id{};
  uint32_t planned_ms{0};
  uint32_t elapsed_ms{0};
  /// Different numbers confirmed as sent by this board (broadcasts or echoes).
  uint16_t sent{0};
  /// Different numbers of this run heard (echoes, when this board broadcasts).
  uint16_t heard{0};
  /// Messages of this run heard, repeats included.
  uint32_t messages{0};
  /// Numbers of this run that no sender can have sent.
  uint32_t impossible{0};
  uint32_t other_runs{0};
  uint32_t malformed{0};
  uint32_t first_heard_ms{0};
  uint32_t last_heard_ms{0};
  /// dBm; meaningful only when has_rssi.
  bool has_rssi{false};
  int8_t rssi_min{0};
  int8_t rssi_median{0};
  int8_t rssi_max{0};
  /// From the first sending of a number to its first echo; 0 without echoes.
  uint32_t round_trip_median_ms{0};
};

class Engine {
 public:
  explicit Engine(Radio &radio) : radio_(radio) {}

  /// `paired`: the link to the board is encrypted with its own key.
  /// `linked`: something is connected to the board now.
  void set_link(uint32_t now, bool paired, bool linked);

  Refusal start_broadcast(uint32_t now, std::string_view run_id, uint32_t seconds, uint32_t interval_ms,
                          bool hear_echoes);
  Refusal start_listen(uint32_t now, std::string_view run_id, uint32_t seconds);
  Refusal start_echo(uint32_t now, std::string_view run_id, uint32_t seconds);
  void stop(uint32_t now, End reason);

  void tick(uint32_t now);
  void on_transmit(uint32_t now, bool ok);
  void on_message(uint32_t now, std::span<const uint8_t> data, int rssi);

  bool is_running() const { return this->role_ != Role::NONE; }
  bool is_transmitting() const { return this->on_air_; }
  Report report(uint32_t now) const;
  /// The numbers heard, as "1-44,46-120".
  std::string heard_ranges() const;

 protected:
  Refusal check_start_(uint32_t now, std::string_view run_id, uint32_t seconds, uint32_t max_seconds, bool sends,
                       RunId &out);
  void begin_(uint32_t now, Role role, const RunId &run_id, uint32_t planned_ms);
  bool transmit_(uint32_t now, Kind kind, uint16_t number, uint32_t at_most_ms);
  void silence_(uint32_t now);
  void account_(uint32_t now);
  void remember_(const RunId &run_id);
  bool is_remembered_(const RunId &run_id) const;
  void note_heard_(uint32_t now, uint16_t number, int rssi);
  int8_t rssi_median_() const;
  uint32_t round_trip_median_() const;

  static constexpr int RSSI_LOWEST = -127;
  static constexpr int RSSI_HIGHEST = 20;

  Radio &radio_;

  bool paired_{false};
  bool linked_{false};
  uint32_t link_seen_{0};

  Role role_{Role::NONE};
  bool hear_echoes_{false};
  uint32_t started_{0};
  uint32_t interval_ms_{0};

  bool on_air_{false};
  bool awaiting_confirm_{false};
  uint32_t transmit_asked_{0};
  uint32_t message_started_{0};
  uint16_t number_{0};
  /// The number to echo next; 0 when there is none.
  uint16_t echo_wanted_{0};

  bool ever_sent_{false};
  uint32_t silent_since_{0};
  uint32_t air_left_ms_{AIR_STORE_MS};
  uint32_t air_updated_{0};
  uint32_t air_remainder_{0};
  /// Time on air within this run.
  uint32_t run_air_ms_{0};

  std::array<RunId, REMEMBERED_RUNS> remembered_{};
  size_t remembered_count_{0};
  size_t remembered_next_{0};

  Report result_{};
  std::array<bool, MAX_NUMBER + 1U> heard_{};
  std::array<uint32_t, MAX_NUMBER + 1U> sent_at_{};
  std::array<uint16_t, MAX_NUMBER> round_trips_{};
  size_t round_trip_count_{0};
  std::array<uint32_t, RSSI_HIGHEST - RSSI_LOWEST + 1> rssi_counts_{};
};

}  // namespace cookie_jar::radio_test
