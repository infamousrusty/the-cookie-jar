// Tests of the radio test engine on a simulated radio and clock.
//
// Built and run by tests/firmware/test_radio_test_engine.py, with the address
// and undefined behaviour sanitizers on.
//
// SPDX-License-Identifier: Apache-2.0
#include "engine.h"

#include <cstdio>
#include <cstdlib>
#include <deque>
#include <functional>
#include <random>
#include <vector>

using namespace cookie_jar::radio_test;

namespace {

int failures = 0;
const char *current = "";

#define CHECK(condition) \
  do { \
    if (!(condition)) { \
      std::printf("%s: line %d: %s\n", current, __LINE__, #condition); \
      failures++; \
    } \
  } while (0)

constexpr const char *RUN_1 = "00112233445566aa";
constexpr const char *RUN_2 = "00112233445566ab";
constexpr const char *RUN_3 = "00112233445566ac";

RunId id_of(const char *text) {
  RunId id{};
  if (!parse_run_id(text, id))
    std::abort();
  return id;
}

/// One board: an engine and a radio that repeats its message every 100 ms.
struct Board : Radio {
  Engine engine{*this};
  bool on_air = false;
  bool listening = false;
  bool transmit_works = true;
  bool listen_works = true;
  bool confirms = true;
  bool confirm_ok = true;
  bool paired = true;
  bool linked = true;
  Message message{};
  uint32_t air_until = 0;
  uint32_t clock = 0;
  std::deque<bool> confirmations;
  int transmits = 0;
  int silences = 0;

  bool transmit(const Message &next, uint32_t at_most_ms) override {
    if (!this->transmit_works)
      return false;
    this->transmits++;
    this->message = next;
    this->on_air = true;
    this->air_until = this->clock + at_most_ms;
    if (this->confirms)
      this->confirmations.push_back(this->confirm_ok);
    return true;
  }
  void silence() override {
    this->on_air = false;
    this->silences++;
  }
  bool listen(bool on) override {
    if (on && !this->listen_works)
      return false;
    this->listening = on;
    return true;
  }

  void step(uint32_t now) {
    this->clock = now;
    this->engine.set_link(now, this->paired, this->linked);
    while (!this->confirmations.empty()) {
      const bool ok = this->confirmations.front();
      this->confirmations.pop_front();
      this->engine.on_transmit(now, ok);
    }
    this->engine.tick(now);
    // The radio's own limit, independent of the engine.
    if (this->on_air && static_cast<int32_t>(now - this->air_until) >= 0)
      this->on_air = false;
  }
};

/// Several boards that hear each other. Time advances in steps of 10 ms.
struct Air {
  std::vector<Board *> boards;
  uint32_t now = 1000;
  std::function<bool(uint16_t number)> lost = [](uint16_t) { return false; };
  std::function<void()> each_step = [] {};
  int rssi = -60;

  void run(uint32_t ms) {
    for (uint32_t passed = 0; passed < ms; passed += 10) {
      this->now += 10;
      for (Board *board : this->boards)
        board->step(this->now);
      if (this->now % 100 == 0)
        this->deliver();
      this->each_step();
    }
  }
  void deliver() {
    for (Board *from : this->boards) {
      if (!from->on_air)
        continue;
      const uint16_t number = static_cast<uint16_t>((from->message[14] << 8) | from->message[15]);
      if (this->lost(number))
        continue;
      for (Board *to : this->boards) {
        if (to != from && to->listening)
          to->engine.on_message(this->now, from->message, this->rssi);
      }
    }
  }
};

// --- Message ----------------------------------------------------------------

void run_ids() {
  RunId id{};
  CHECK(parse_run_id(RUN_1, id));
  CHECK(format_run_id(id) == RUN_1);
  for (const char *bad : {"", "0", "0011223344556677889", "00112233445566AA", "00112233445566ag", "0000000000000000",
                          "00112233445566a", " 0112233445566aa", "00112233445566a\n"})
    CHECK(!parse_run_id(bad, id));
  CHECK(format_run_id(id) == RUN_1);  // a refused text changes nothing
}

void message_format() {
  const Message message = build_message(Kind::BROADCAST, id_of(RUN_1), 0x0102);
  const Message expected{'T', 'E', 'S', 'T', 1, 1, 0x00, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0xAA, 1, 2};
  CHECK(message == expected);
  // Flags (3), length, type and company identifier (4): all of it fits one advertisement.
  CHECK(3 + 4 + MESSAGE_SIZE <= 31);

  Parsed parsed{};
  CHECK(parse_message(message, parsed) == ParseResult::OK);
  CHECK(parsed.kind == Kind::BROADCAST && parsed.run_id == id_of(RUN_1) && parsed.number == 0x0102);

  for (size_t size = 0; size < MESSAGE_SIZE; size++)
    CHECK(parse_message(std::span(message).first(size), parsed) ==
          (size < 4 ? ParseResult::NOT_OURS : ParseResult::MALFORMED));
  std::vector<uint8_t> longer(message.begin(), message.end());
  longer.push_back(0);
  CHECK(parse_message(longer, parsed) == ParseResult::MALFORMED);
  Message wrong = message;
  wrong[4] = 2;
  CHECK(parse_message(wrong, parsed) == ParseResult::MALFORMED);
  wrong = message;
  wrong[5] = 3;
  CHECK(parse_message(wrong, parsed) == ParseResult::MALFORMED);
  wrong = message;
  wrong[0] = 't';
  CHECK(parse_message(wrong, parsed) == ParseResult::NOT_OURS);
}

// --- Refusals ---------------------------------------------------------------

void refuses() {
  Board board;
  Air air{{&board}};
  CHECK(board.engine.start_broadcast(1000, RUN_1, 10, 500, false) == Refusal::NOT_PAIRED);
  board.paired = false;
  air.run(10);
  CHECK(board.engine.start_broadcast(air.now, RUN_1, 10, 500, false) == Refusal::NOT_PAIRED);
  CHECK(board.engine.start_listen(air.now, RUN_1, 10) == Refusal::NOT_PAIRED);
  CHECK(board.engine.start_echo(air.now, RUN_1, 10) == Refusal::NOT_PAIRED);
  board.paired = true;
  board.linked = false;
  air.run(10);
  CHECK(board.engine.start_broadcast(air.now, RUN_1, 10, 500, false) == Refusal::NO_LINK);
  board.linked = true;
  air.run(10);
  CHECK(board.engine.start_broadcast(air.now, "TEST", 10, 500, false) == Refusal::BAD_RUN_ID);
  CHECK(board.engine.start_broadcast(air.now, RUN_1, 0, 500, false) == Refusal::BAD_SECONDS);
  CHECK(board.engine.start_broadcast(air.now, RUN_1, 61, 500, false) == Refusal::BAD_SECONDS);
  CHECK(board.engine.start_broadcast(air.now, RUN_1, UINT32_MAX, 500, false) == Refusal::BAD_SECONDS);
  CHECK(board.engine.start_listen(air.now, RUN_1, 121) == Refusal::BAD_SECONDS);
  CHECK(board.engine.start_broadcast(air.now, RUN_1, 10, 199, false) == Refusal::BAD_INTERVAL);
  CHECK(board.engine.start_broadcast(air.now, RUN_1, 10, 5001, false) == Refusal::BAD_INTERVAL);
  CHECK(board.engine.start_broadcast(air.now, RUN_1, 10, 0, false) == Refusal::BAD_INTERVAL);
  CHECK(board.transmits == 0 && !board.on_air && !board.listening);

  CHECK(board.engine.start_broadcast(air.now, RUN_1, 10, 500, false) == Refusal::NONE);
  CHECK(board.engine.start_listen(air.now, RUN_2, 10) == Refusal::BUSY);
  board.engine.stop(air.now, End::COMMAND);
  CHECK(!board.on_air);
  CHECK(board.engine.start_broadcast(air.now, RUN_2, 10, 500, false) == Refusal::PAUSE);
  air.run(PAUSE_MS);
  CHECK(board.engine.start_broadcast(air.now, RUN_1, 10, 500, false) == Refusal::RUN_ID_USED);
  CHECK(board.engine.start_broadcast(air.now, RUN_2, 10, 500, false) == Refusal::NONE);
}

void silent_after_start_up() {
  Board board;
  Air air{{&board}};
  air.run(60000);
  CHECK(board.transmits == 0 && !board.on_air && !board.listening);
  CHECK(board.engine.report(air.now).role == Role::NONE);
}

// --- Runs -------------------------------------------------------------------

void perfect_broadcast() {
  Board sender, listener, stranger;
  Air air{{&sender, &listener, &stranger}};
  air.run(10);
  CHECK(listener.engine.start_listen(air.now, RUN_1, 80) == Refusal::NONE);
  CHECK(stranger.engine.start_listen(air.now, RUN_2, 80) == Refusal::NONE);
  air.run(10000);
  CHECK(listener.engine.report(air.now).messages == 0);
  CHECK(sender.engine.start_broadcast(air.now, RUN_1, 60, 500, false) == Refusal::NONE);
  CHECK(!sender.listening);
  air.run(60000);
  const Report sent = sender.engine.report(air.now);
  CHECK(!sent.running && sent.end == End::FINISHED && sent.sent == 120 && sent.elapsed_ms == 60000);
  CHECK(!sender.on_air);
  air.run(10000);
  const Report heard = listener.engine.report(air.now);
  CHECK(!heard.running && heard.end == End::FINISHED);
  CHECK(heard.heard == 120 && heard.impossible == 0 && heard.other_runs == 0 && heard.malformed == 0);
  CHECK(heard.first_heard_ms >= 10000 && heard.last_heard_ms <= 70000);
  CHECK(heard.has_rssi && heard.rssi_min == -60 && heard.rssi_median == -60 && heard.rssi_max == -60);
  CHECK(listener.engine.heard_ranges() == "1-120");
  CHECK(!listener.listening);
  const Report other = stranger.engine.report(air.now);
  CHECK(other.heard == 0 && other.other_runs > 0 && stranger.engine.heard_ranges().empty());
}

void known_loss() {
  Board sender, listener;
  Air air{{&sender, &listener}};
  air.lost = [](uint16_t number) { return number == 1 || number == 45 || (number >= 50 && number <= 59) || number == 120; };
  air.run(10);
  CHECK(listener.engine.start_listen(air.now, RUN_1, 70) == Refusal::NONE);
  CHECK(sender.engine.start_broadcast(air.now, RUN_1, 60, 500, false) == Refusal::NONE);
  air.run(70000);
  CHECK(listener.engine.report(air.now).heard == 120 - 13);
  CHECK(listener.engine.heard_ranges() == "2-44,46-49,60-119");
}

void fastest_run() {
  Board sender, listener;
  Air air{{&sender, &listener}};
  air.run(10);
  CHECK(listener.engine.start_listen(air.now, RUN_1, 70) == Refusal::NONE);
  CHECK(sender.engine.start_broadcast(air.now, RUN_1, 60, MIN_INTERVAL_MS, false) == Refusal::NONE);
  air.run(70000);
  CHECK(sender.engine.report(air.now).sent == MAX_NUMBER);
  CHECK(listener.engine.report(air.now).heard == MAX_NUMBER);
  CHECK(listener.engine.heard_ranges() == "1-300");
}

void echo() {
  Board sender, answering, listener;
  Air air{{&sender, &answering, &listener}};
  air.run(10);
  CHECK(answering.engine.start_echo(air.now, RUN_1, 30) == Refusal::NONE);
  CHECK(listener.engine.start_listen(air.now, RUN_1, 30) == Refusal::NONE);
  CHECK(!answering.on_air);
  CHECK(sender.engine.start_broadcast(air.now, RUN_1, 20, 500, true) == Refusal::NONE);
  air.run(31000);
  const Report sent = sender.engine.report(air.now);
  const Report answered = answering.engine.report(air.now);
  CHECK(sent.sent == 40 && sent.heard >= 39 && sent.impossible == 0);
  CHECK(sent.round_trip_median_ms > 0 && sent.round_trip_median_ms <= 300);
  CHECK(answered.heard == 40 && answered.sent == 40);
  CHECK(!answering.on_air && !answering.listening);
  // A third board hears the sender only; answers do not count as broadcasts.
  CHECK(listener.engine.report(air.now).heard == 40);
}

void echo_never_loops() {
  Board first, second;
  Air air{{&first, &second}};
  air.run(10);
  CHECK(first.engine.start_echo(air.now, RUN_1, 120) == Refusal::NONE);
  CHECK(second.engine.start_echo(air.now, RUN_1, 120) == Refusal::NONE);
  // One foreign broadcast starts both; after that they hear only each other.
  const Message spark = build_message(Kind::BROADCAST, id_of(RUN_1), 1);
  first.engine.on_message(air.now, spark, -50);
  second.engine.on_message(air.now, spark, -50);
  air.run(100);
  CHECK(first.engine.is_transmitting());
  air.run(ECHO_MS);
  CHECK(!first.engine.is_transmitting() && first.engine.is_running());
  air.run(120000);
  CHECK(first.transmits == 1 && second.transmits == 1);
}

void echo_air_time_is_bounded() {
  Board board;
  Air air{{&board}};
  uint32_t on_air = 0;
  air.each_step = [&] { on_air += board.on_air ? 10U : 0U; };
  air.run(10);
  CHECK(board.engine.start_echo(air.now, RUN_1, 120) == Refusal::NONE);
  for (uint16_t number = 1; number <= 240; number++) {
    board.engine.on_message(air.now, build_message(Kind::BROADCAST, id_of(RUN_1), number), -50);
    air.run(500);
  }
  CHECK(on_air <= MAX_BROADCAST_SECONDS * 1000U);
  CHECK(on_air > 50000);
}

void bad_messages_are_counted() {
  Board board;
  Air air{{&board}};
  air.run(10);
  CHECK(board.engine.start_listen(air.now, RUN_1, 60) == Refusal::NONE);
  board.engine.on_message(air.now, build_message(Kind::BROADCAST, id_of(RUN_1), 0), -50);
  board.engine.on_message(air.now, build_message(Kind::BROADCAST, id_of(RUN_1), MAX_NUMBER + 1), -50);
  board.engine.on_message(air.now, build_message(Kind::BROADCAST, id_of(RUN_1), 65535), -50);
  board.engine.on_message(air.now, build_message(Kind::ECHO, id_of(RUN_1), 1), -50);
  const std::vector<uint8_t> cut{'T', 'E', 'S', 'T', 1};
  board.engine.on_message(air.now, cut, -50);
  board.engine.on_message(air.now, {}, -50);
  board.engine.on_message(air.now, build_message(Kind::BROADCAST, id_of(RUN_1), 7), 127);
  const Report report = board.engine.report(air.now);
  CHECK(report.impossible == 3 && report.malformed == 1 && report.heard == 1 && report.messages == 1);
  CHECK(!report.has_rssi);
  board.engine.on_message(air.now, build_message(Kind::BROADCAST, id_of(RUN_1), 7), -300);
  board.engine.on_message(air.now, build_message(Kind::BROADCAST, id_of(RUN_1), 7), -40);
  board.engine.on_message(air.now, build_message(Kind::BROADCAST, id_of(RUN_1), 7), -30);
  const Report levels = board.engine.report(air.now);
  CHECK(levels.rssi_min == -127 && levels.rssi_median == -40 && levels.rssi_max == -30);
}

void early_answer_is_impossible() {
  Board board;
  Air air{{&board}};
  air.run(10);
  CHECK(board.engine.start_broadcast(air.now, RUN_1, 10, 500, true) == Refusal::NONE);
  air.run(600);
  board.engine.on_message(air.now, build_message(Kind::ECHO, id_of(RUN_1), 9), -50);
  CHECK(board.engine.report(air.now).impossible == 1 && board.engine.report(air.now).heard == 0);
}

// --- Ends -------------------------------------------------------------------

void stops() {
  for (const End reason : {End::COMMAND, End::BUTTON}) {
    Board board;
    Air air{{&board}};
    air.run(10);
    CHECK(board.engine.start_broadcast(air.now, RUN_1, 60, 500, true) == Refusal::NONE);
    air.run(5000);
    board.engine.stop(air.now, reason);
    CHECK(!board.on_air && !board.listening && !board.engine.is_running() && !board.engine.is_transmitting());
    const Report report = board.engine.report(air.now);
    CHECK(report.end == reason && report.sent == 10 && report.elapsed_ms == 5000);
    board.engine.stop(air.now, End::RADIO);  // a second stop changes nothing
    CHECK(board.engine.report(air.now).end == reason);
  }
}

void stops_when_the_link_is_lost() {
  Board board, listener;
  Air air{{&board, &listener}};
  air.run(10);
  CHECK(board.engine.start_broadcast(air.now, RUN_1, 60, 500, false) == Refusal::NONE);
  CHECK(listener.engine.start_listen(air.now, RUN_1, 60) == Refusal::NONE);
  air.run(1000);
  board.linked = false;
  listener.linked = false;
  air.run(LINK_LOST_MS - 100);
  CHECK(board.on_air);
  air.run(200);
  CHECK(!board.on_air && board.engine.report(air.now).end == End::LINK_LOST);
  CHECK(listener.engine.is_running());  // listening disturbs nobody, and its result is still wanted
}

void short_gap_in_the_link_is_fine() {
  Board board;
  Air air{{&board}};
  air.run(10);
  CHECK(board.engine.start_broadcast(air.now, RUN_1, 20, 500, false) == Refusal::NONE);
  board.linked = false;
  air.run(4000);
  board.linked = true;
  air.run(16000);
  CHECK(board.engine.report(air.now).end == End::FINISHED);
}

void radio_errors() {
  {
    Board board;
    Air air{{&board}};
    air.run(10);
    board.transmit_works = false;
    CHECK(board.engine.start_broadcast(air.now, RUN_1, 10, 500, true) == Refusal::RADIO);
    CHECK(!board.engine.is_running() && !board.listening);
  }
  {
    Board board;
    Air air{{&board}};
    air.run(10);
    board.listen_works = false;
    CHECK(board.engine.start_listen(air.now, RUN_1, 10) == Refusal::RADIO);
    CHECK(board.engine.start_echo(air.now, RUN_1, 10) == Refusal::RADIO);
    CHECK(board.engine.start_broadcast(air.now, RUN_1, 10, 500, true) == Refusal::RADIO);
    CHECK(!board.engine.is_running() && board.transmits == 0);
  }
  {
    Board board;
    Air air{{&board}};
    air.run(10);
    board.confirm_ok = false;
    CHECK(board.engine.start_broadcast(air.now, RUN_1, 10, 500, false) == Refusal::NONE);
    air.run(20);
    const Report report = board.engine.report(air.now);
    CHECK(report.end == End::RADIO && report.sent == 0 && !board.on_air);
  }
  {
    Board board;
    Air air{{&board}};
    air.run(10);
    board.confirms = false;
    CHECK(board.engine.start_broadcast(air.now, RUN_1, 10, 500, false) == Refusal::NONE);
    air.run(CONFIRM_MS + 100);
    CHECK(board.engine.report(air.now).end == End::RADIO && !board.on_air);
  }
}

void late_board_shows_every_number_long_enough() {
  Board board;
  Air air{{&board}};
  std::array<uint32_t, MAX_NUMBER + 1> shown{};
  air.each_step = [&] {
    if (board.on_air)
      shown[static_cast<size_t>((board.message[14] << 8) | board.message[15])] += 10;
  };
  air.run(10);
  CHECK(board.engine.start_broadcast(air.now, RUN_1, 10, 500, false) == Refusal::NONE);
  air.run(700);
  air.now += 3010;  // the board was busy with something else
  air.run(8000);
  const Report report = board.engine.report(air.now);
  CHECK(report.end == End::FINISHED && report.sent == 15);
  for (uint16_t number = 1; number <= report.sent; number++)
    CHECK(shown[number] >= 200);
}

void small_delays_do_not_add_up() {
  Board board;
  uint32_t now = 1000;
  board.step(now);
  CHECK(board.engine.start_broadcast(now, RUN_1, 60, 500, false) == Refusal::NONE);
  for (; now < 62000; now += 17)
    board.step(now);
  CHECK(board.engine.report(now).sent == 120);
}

void hour_is_bounded() {
  Board board;
  Air air{{&board}};
  std::deque<bool> hour;
  uint32_t on_air = 0, worst = 0;
  air.each_step = [&] {
    hour.push_back(board.on_air);
    on_air += board.on_air;
    if (hour.size() > 360000) {
      on_air -= hour.front();
      hour.pop_front();
    }
    worst = std::max(worst, on_air);
  };
  air.run(10);
  bool refused = false;
  for (uint32_t run = 1; run <= 150; run++) {
    char id[17];
    std::snprintf(id, sizeof id, "%016x", run);
    const Refusal refusal = board.engine.start_broadcast(air.now, id, 60, 1000, false);
    refused |= refusal == Refusal::HOUR_USED_UP;
    CHECK(refusal == Refusal::NONE || refusal == Refusal::HOUR_USED_UP);
    air.run(65010);
  }
  CHECK(refused);
  CHECK(worst <= 30U * 60U * 100U);
  CHECK(worst >= 25U * 60U * 100U);
}

void clock_wraps() {
  Board sender, listener;
  Air air{{&sender, &listener}};
  air.now = UINT32_MAX - 30005;
  air.run(10);
  CHECK(listener.engine.start_listen(air.now, RUN_1, 80) == Refusal::NONE);
  CHECK(sender.engine.start_broadcast(air.now, RUN_1, 60, 500, false) == Refusal::NONE);
  // 2^32 is not a multiple of 10, so delivery is driven from here.
  for (int i = 0; i < 8000; i++) {
    air.now += 10;
    sender.step(air.now);
    listener.step(air.now);
    if (i % 10 == 0)
      air.deliver();
  }
  CHECK(sender.engine.report(air.now).sent == 120 && sender.engine.report(air.now).end == End::FINISHED);
  CHECK(listener.engine.report(air.now).heard == 120);
}

void old_run_ids_are_forgotten_in_order() {
  Board board;
  Air air{{&board}};
  air.run(10);
  for (uint32_t run = 1; run <= REMEMBERED_RUNS + 1; run++) {
    char id[17];
    std::snprintf(id, sizeof id, "%016x", run);
    CHECK(board.engine.start_listen(air.now, id, 1) == Refusal::NONE);
    board.engine.stop(air.now, End::COMMAND);
  }
  CHECK(board.engine.start_listen(air.now, "0000000000000002", 1) == Refusal::RUN_ID_USED);
  CHECK(board.engine.start_listen(air.now, "0000000000000001", 1) == Refusal::NONE);
}

/// Random commands, messages, link losses and radio faults. Whatever happens,
/// the rules a board must keep on its own hold.
void rules_hold_under_random_use() {
  for (uint32_t seed = 1; seed <= 60; seed++) {
    std::mt19937 random(seed);
    const auto pick = [&](uint32_t limit) { return static_cast<uint32_t>(random() % limit); };
    Board board;
    uint32_t now = random();
    uint32_t run_air = 0, silent = 0;
    bool was_on_air = false, ever = false;
    uint32_t last_run = 0;
    for (int step = 0; step < 40000; step++) {
      now += 10;
      if (pick(400) == 0)
        board.linked = !board.linked;
      if (pick(3000) == 0)
        board.paired = !board.paired;
      board.confirm_ok = pick(2000) != 0;
      board.transmit_works = pick(2000) != 0;
      board.step(now);
      const uint32_t before = board.engine.is_running();
      if (pick(300) == 0) {
        char id[17];
        std::snprintf(id, sizeof id, "%016x", pick(4) ? ++last_run : last_run);
        Refusal refusal = Refusal::NONE;
        const uint32_t seconds = pick(140);
        switch (pick(3)) {
          case 0:
            refusal = board.engine.start_broadcast(now, id, seconds, pick(6000), pick(2) != 0);
            break;
          case 1:
            refusal = board.engine.start_listen(now, id, seconds);
            break;
          default:
            refusal = board.engine.start_echo(now, id, seconds);
        }
        if (refusal == Refusal::NONE) {
          CHECK(!before && board.paired && board.linked);
          run_air = 0;
        }
      }
      if (pick(500) == 0)
        board.engine.stop(now, End::COMMAND);
      if (pick(10) == 0) {
        std::vector<uint8_t> data(pick(32));
        for (uint8_t &byte : data)
          byte = static_cast<uint8_t>(random());
        const Report report = board.engine.report(now);
        const Message real = build_message(pick(2) ? Kind::BROADCAST : Kind::ECHO, report.run_id,
                                           static_cast<uint16_t>(pick(320)));
        if (pick(2))
          data.assign(real.begin(), real.begin() + static_cast<std::ptrdiff_t>(pick(2) ? MESSAGE_SIZE : pick(17)));
        board.engine.on_message(now, data, static_cast<int>(pick(300)) - 200);
      }
      // Never on air without a run, never longer than a run allows, never without a pause.
      CHECK(!board.on_air || board.engine.is_running());
      if (board.on_air) {
        if (!was_on_air && ever && run_air == 0)
          CHECK(silent >= PAUSE_MS - 10);
        ever = true;
        silent = 0;
        run_air += 10;
        CHECK(run_air <= MAX_BROADCAST_SECONDS * 1000U + 10U);
      } else {
        silent += 10;
      }
      was_on_air = board.on_air;
      const Report report = board.engine.report(now);
      CHECK(report.heard <= MAX_NUMBER && report.sent <= MAX_NUMBER);
      CHECK(report.heard <= report.messages);
    }
  }
}

}  // namespace

int main() {
  const std::pair<const char *, void (*)()> tests[] = {
      {"run_ids", run_ids},
      {"message_format", message_format},
      {"refuses", refuses},
      {"silent_after_start_up", silent_after_start_up},
      {"perfect_broadcast", perfect_broadcast},
      {"known_loss", known_loss},
      {"fastest_run", fastest_run},
      {"echo", echo},
      {"echo_never_loops", echo_never_loops},
      {"echo_air_time_is_bounded", echo_air_time_is_bounded},
      {"bad_messages_are_counted", bad_messages_are_counted},
      {"early_answer_is_impossible", early_answer_is_impossible},
      {"stops", stops},
      {"stops_when_the_link_is_lost", stops_when_the_link_is_lost},
      {"short_gap_in_the_link_is_fine", short_gap_in_the_link_is_fine},
      {"radio_errors", radio_errors},
      {"late_board_shows_every_number_long_enough", late_board_shows_every_number_long_enough},
      {"small_delays_do_not_add_up", small_delays_do_not_add_up},
      {"hour_is_bounded", hour_is_bounded},
      {"clock_wraps", clock_wraps},
      {"old_run_ids_are_forgotten_in_order", old_run_ids_are_forgotten_in_order},
      {"rules_hold_under_random_use", rules_hold_under_random_use},
  };
  for (const auto &[name, test] : tests) {
    current = name;
    const int before = failures;
    test();
    std::printf("%s %s\n", failures == before ? "ok  " : "FAIL", name);
    if (failures > 40)
      break;
  }
  return failures == 0 ? 0 : 1;
}
