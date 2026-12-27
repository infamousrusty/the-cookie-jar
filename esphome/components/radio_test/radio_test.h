// The Cookie Jar: the radio test board as an ESPHome component. The rules are in
// engine.h; this is the Bluetooth radio and the link to Home Assistant.
//
// SPDX-License-Identifier: Apache-2.0
#pragma once

#ifdef USE_ESP32

#include "engine.h"

#include "esphome/components/esp32_ble/ble.h"
#include "esphome/components/esp32_ble_tracker/esp32_ble_tracker.h"
#include "esphome/components/json/json_util.h"
#include "esphome/core/component.h"
#include "esphome/core/string_ref.h"

#include <esp_bt.h>
#include <esp_gap_ble_api.h>
#include <esp_timer.h>

namespace cookie_jar::radio_test {

class RadioTest final : public esphome::Component,
                        public esphome::esp32_ble_tracker::ESPBTDeviceListener,
                        protected Radio {
 public:
  void setup() override;
  void loop() override;
  void dump_config() override;

  // Called from the actions in the YAML file. The numbers come from Home
  // Assistant unchecked; the engine refuses what is out of range.
  void broadcast(esphome::StringRef run_id, int32_t seconds, int32_t interval_ms, bool hear_echoes, JsonObject answer);
  void listen_for(esphome::StringRef run_id, int32_t seconds, JsonObject answer);
  void echo(esphome::StringRef run_id, int32_t seconds, JsonObject answer);
  void report(JsonObject answer);
  void stop_by_command();
  void stop_by_button();

  bool is_transmitting() const { return this->engine_.is_transmitting(); }
  const char *state_text() const;

  // From Bluetooth, in the main loop.
  bool parse_device(const esphome::ble_device_base::ESPBTDevice &device) override;
  void gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param);

 protected:
  bool transmit(const Message &message, uint32_t at_most_ms) override;
  void silence() override;
  bool listen(bool on) override;

  void refresh_link_();
  bool limit_power_(esp_ble_power_type_t type);
  bool power_is_limited_();
  void retry_stop_(int error);
  void answer_(Refusal refusal, JsonObject answer) const;
  void reset_listening_time_();
  static void time_is_up_(void *arg);

  Engine engine_{*this};
  esp_ble_adv_params_t advertising_params_{};
  esp_timer_handle_t stop_timer_{nullptr};
  bool wanted_{false};
  bool advertising_{false};
  uint8_t stop_retries_{0};
  /// ESP-IDF's number for the power read back last; 8 is 0 dBm, -1 is not read yet.
  int power_level_{-1};
  uint32_t last_loop_{0};
  /// How long the receiver really was on in this run.
  uint32_t listening_ms_{0};
};

}  // namespace cookie_jar::radio_test

#endif  // USE_ESP32
