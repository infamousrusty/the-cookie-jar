// The Cookie Jar: the radio test board as an ESPHome component. See radio_test.h.
//
// SPDX-License-Identifier: Apache-2.0
#include "radio_test.h"

#ifdef USE_ESP32

#include "esphome/components/api/api_server.h"
#include "esphome/core/application.h"
#include "esphome/core/log.h"

#include <esp_bt.h>

namespace cookie_jar::radio_test {

namespace {

const char *const TAG = "radio_test";

/// In units of 0.625 ms: a message goes out about every 100 ms.
constexpr uint16_t ADVERTISING_INTERVAL = 160;
/// The board's own timer fires this long after the engine should have stopped.
constexpr uint32_t TIMER_MARGIN_MS = 250;
constexpr uint8_t MAX_STOP_RETRIES = 20;

/// Flags, then the company identifier and the message as manufacturer data.
constexpr size_t PACKET_SIZE = 3 + 4 + MESSAGE_SIZE;
static_assert(PACKET_SIZE <= ESP_BLE_ADV_DATA_LEN_MAX);

std::string_view view(const esphome::StringRef &text) { return {text.c_str(), text.size()}; }

}  // namespace

void RadioTest::setup() {
  this->advertising_params_.adv_int_min = ADVERTISING_INTERVAL;
  this->advertising_params_.adv_int_max = ADVERTISING_INTERVAL;
  // Nobody can connect to a test broadcast or ask it for more data.
  this->advertising_params_.adv_type = ADV_TYPE_NONCONN_IND;
  this->advertising_params_.own_addr_type = BLE_ADDR_TYPE_PUBLIC;
  this->advertising_params_.channel_map = ADV_CHNL_ALL;
  this->advertising_params_.adv_filter_policy = ADV_FILTER_ALLOW_SCAN_ANY_CON_ANY;

  const esp_timer_create_args_t timer{
      .callback = &RadioTest::time_is_up_,
      .arg = nullptr,
      .dispatch_method = ESP_TIMER_TASK,
      .name = "radio_test_stop",
      .skip_unhandled_events = true,
  };
  if (esp_timer_create(&timer, &this->stop_timer_) != ESP_OK) {
    ESP_LOGE(TAG, "No timer to stop a broadcast with");
    this->mark_failed();
  }
}

/// Runs in the timer task, so it also ends a broadcast when the main loop hangs.
void RadioTest::time_is_up_(void * /*arg*/) { esp_ble_gap_stop_advertising(); }

void RadioTest::refresh_link_() {
  auto *server = esphome::api::global_api_server;
  const bool present = server != nullptr;
  this->engine_.set_link(esphome::millis(), present && server->get_noise_ctx().has_psk(),
                         present && server->is_connected_with_state_subscription());
}

void RadioTest::loop() {
  const uint32_t now = esphome::millis();
  if (this->engine_.is_running() && this->parent_->scan_running())
    this->listening_ms_ += now - this->last_loop_;
  this->last_loop_ = now;
  this->refresh_link_();
  this->engine_.tick(now);
  // A scan that was still starting when the test ended could not be stopped then.
  if (!this->engine_.is_running() && this->parent_->scan_running())
    this->parent_->stop_scan();
}

void RadioTest::dump_config() {
  ESP_LOGCONFIG(TAG,
                "Radio test board:\n"
                "  Message version: %u\n"
                "  Longest broadcast: %u s at 0 dBm\n"
                "  Sends nothing until Home Assistant has set a key and starts a test",
                MESSAGE_VERSION, static_cast<unsigned>(MAX_BROADCAST_SECONDS));
}

// --- Actions ----------------------------------------------------------------

void RadioTest::answer_(Refusal refusal, JsonObject answer) const {
  answer["accepted"] = refusal == Refusal::NONE;
  answer["refusal"] = to_text(refusal);
  if (refusal != Refusal::NONE)
    ESP_LOGW(TAG, "Refused: %s", to_text(refusal));
}

void RadioTest::reset_listening_time_() {
  this->listening_ms_ = 0;
  this->last_loop_ = esphome::millis();
}

void RadioTest::broadcast(esphome::StringRef run_id, int32_t seconds, int32_t interval_ms, bool hear_echoes,
                          JsonObject answer) {
  this->refresh_link_();
  const Refusal refusal = this->is_failed()
                              ? Refusal::RADIO
                              : this->engine_.start_broadcast(esphome::millis(), view(run_id), static_cast<uint32_t>(seconds),
                                                              static_cast<uint32_t>(interval_ms), hear_echoes);
  if (refusal == Refusal::NONE)
    this->reset_listening_time_();
  this->answer_(refusal, answer);
}

void RadioTest::listen_for(esphome::StringRef run_id, int32_t seconds, JsonObject answer) {
  this->refresh_link_();
  const Refusal refusal = this->engine_.start_listen(esphome::millis(), view(run_id), static_cast<uint32_t>(seconds));
  if (refusal == Refusal::NONE)
    this->reset_listening_time_();
  this->answer_(refusal, answer);
}

void RadioTest::echo(esphome::StringRef run_id, int32_t seconds, JsonObject answer) {
  this->refresh_link_();
  const Refusal refusal = this->is_failed() ? Refusal::RADIO
                                            : this->engine_.start_echo(esphome::millis(), view(run_id),
                                                                       static_cast<uint32_t>(seconds));
  if (refusal == Refusal::NONE)
    this->reset_listening_time_();
  this->answer_(refusal, answer);
}

void RadioTest::stop_by_command() { this->engine_.stop(esphome::millis(), End::COMMAND); }
void RadioTest::stop_by_button() { this->engine_.stop(esphome::millis(), End::BUTTON); }

void RadioTest::report(JsonObject answer) {
  const Report report = this->engine_.report(esphome::millis());
  answer["version"] = 1;
  answer["board"] = esphome::App.get_name().c_str();
  answer["chip"] = CONFIG_IDF_TARGET;
  answer["ready"] = !this->is_failed() && esphome::esp32_ble::global_ble->is_active();
  answer["running"] = report.running;
  answer["role"] = to_text(report.role);
  answer["end"] = to_text(report.end);
  answer["run_id"] = report.role == Role::NONE ? std::string() : format_run_id(report.run_id);
  answer["planned_ms"] = report.planned_ms;
  answer["elapsed_ms"] = report.elapsed_ms;
  answer["listening_ms"] = this->listening_ms_;
  answer["sent"] = report.sent;
  answer["power_level"] = this->power_level_;
  answer["heard"] = report.heard;
  answer["heard_numbers"] = this->engine_.heard_ranges();
  answer["messages"] = report.messages;
  answer["impossible"] = report.impossible;
  answer["other_runs"] = report.other_runs;
  answer["malformed"] = report.malformed;
  if (report.messages != 0) {
    answer["first_heard_ms"] = report.first_heard_ms;
    answer["last_heard_ms"] = report.last_heard_ms;
  }
  if (report.has_rssi) {
    answer["rssi_min"] = report.rssi_min;
    answer["rssi_median"] = report.rssi_median;
    answer["rssi_max"] = report.rssi_max;
  }
  if (report.role == Role::BROADCAST && report.heard != 0)
    answer["round_trip_median_ms"] = report.round_trip_median_ms;
}

const char *RadioTest::state_text() const {
  const Report report = this->engine_.report(esphome::millis());
  if (report.running)
    return to_text(report.role);
  return report.role == Role::NONE ? "idle" : to_text(report.end);
}

// --- Radio ------------------------------------------------------------------

/// 0 dBm is 1 mW. A board that does not take the limit does not send.
///
/// The controller of the C6 refuses a power for its advertiser until that has
/// been given data, and copies the default into it at every start. So the default
/// is set first of all, and the advertiser's own once it exists.
bool RadioTest::limit_power_(esp_ble_power_type_t type) {
  const esp_err_t error = esp_ble_tx_power_set(type, ESP_PWR_LVL_N0);
  if (error != ESP_OK)
    ESP_LOGE(TAG, "Cannot limit the transmit power: %s", esp_err_to_name(error));
  return error == ESP_OK;
}

/// Reads the limit back, which needs an advertiser that has started.
bool RadioTest::power_is_limited_() {
  this->power_level_ = esp_ble_tx_power_get(ESP_BLE_PWR_TYPE_ADV);
  if (this->power_level_ >= 0 && this->power_level_ <= ESP_PWR_LVL_N0)
    return true;
  ESP_LOGE(TAG, "The transmit power is at level %d, the limit is %d", this->power_level_, ESP_PWR_LVL_N0);
  return false;
}

bool RadioTest::transmit(const Message &message, uint32_t at_most_ms) {
  if (!esphome::esp32_ble::global_ble->is_active() || !this->limit_power_(ESP_BLE_PWR_TYPE_DEFAULT))
    return false;

  std::array<uint8_t, PACKET_SIZE> packet{
      2,
      ESP_BLE_AD_TYPE_FLAG,
      ESP_BLE_ADV_FLAG_GEN_DISC | ESP_BLE_ADV_FLAG_BREDR_NOT_SPT,
      1 + 2 + MESSAGE_SIZE,
      ESP_BLE_AD_MANUFACTURER_SPECIFIC_TYPE,
      COMPANY_ID & 0xFF,
      COMPANY_ID >> 8,
  };
  std::copy(message.begin(), message.end(), packet.begin() + 7);

  // The timer is armed before the radio is, so nothing is sent without it.
  esp_timer_stop(this->stop_timer_);  // fails when it is not running, which is fine
  if (esp_timer_start_once(this->stop_timer_, static_cast<uint64_t>(at_most_ms + TIMER_MARGIN_MS) * 1000U) != ESP_OK)
    return false;
  const esp_err_t error = esp_ble_gap_config_adv_data_raw(packet.data(), packet.size());
  if (error != ESP_OK) {
    ESP_LOGE(TAG, "Setting the message failed: %s", esp_err_to_name(error));
    return false;
  }
  this->wanted_ = true;
  return true;
}

void RadioTest::silence() {
  this->wanted_ = false;
  this->advertising_ = false;
  this->stop_retries_ = 0;
  // This only asks for it. The timer goes on until the controller has confirmed.
  const esp_err_t error = esp_ble_gap_stop_advertising();
  if (error != ESP_OK)
    this->retry_stop_(error);
}

void RadioTest::retry_stop_(int error) {
  ESP_LOGE(TAG, "Stopping failed: %d", error);
  if (this->stop_retries_ >= MAX_STOP_RETRIES)
    return;
  this->stop_retries_++;
  esp_timer_stop(this->stop_timer_);
  esp_timer_start_once(this->stop_timer_, static_cast<uint64_t>(TIMER_MARGIN_MS) * 1000U);
}

bool RadioTest::listen(bool on) {
  if (!on) {
    this->parent_->stop_scan();
    return true;
  }
  if (!esphome::esp32_ble::global_ble->is_active())
    return false;
  this->parent_->set_scan_continuous(true);
  this->parent_->start_scan_if_idle();
  return true;
}

void RadioTest::gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param) {
  if (event == ESP_GAP_BLE_ADV_STOP_COMPLETE_EVT) {
    // Also when the board's own timer ended it: the next message starts it again.
    this->advertising_ = false;
    if (this->wanted_)
      return;  // the timer belongs to a newer message
    if (param->adv_stop_cmpl.status == ESP_BT_STATUS_SUCCESS)
      esp_timer_stop(this->stop_timer_);
    else
      this->retry_stop_(param->adv_stop_cmpl.status);
    return;
  }
  if (!this->wanted_)
    return;
  const uint32_t now = esphome::millis();
  switch (event) {
    case ESP_GAP_BLE_ADV_DATA_RAW_SET_COMPLETE_EVT: {
      const bool ok = param->adv_data_raw_cmpl.status == ESP_BT_STATUS_SUCCESS;
      if (ok && !this->advertising_) {
        if (!this->limit_power_(ESP_BLE_PWR_TYPE_ADV) ||
            esp_ble_gap_start_advertising(&this->advertising_params_) != ESP_OK)
          this->engine_.on_transmit(now, false);
        return;  // on air only once the start is confirmed
      }
      this->engine_.on_transmit(now, ok);
      break;
    }
    case ESP_GAP_BLE_ADV_START_COMPLETE_EVT: {
      this->advertising_ = param->adv_start_cmpl.status == ESP_BT_STATUS_SUCCESS;
      // A failure makes the engine end the test and silence the radio.
      const bool ok = this->advertising_ && this->limit_power_(ESP_BLE_PWR_TYPE_ADV) && this->power_is_limited_();
      this->engine_.on_transmit(now, ok);
      break;
    }
    default:
      break;
  }
}

bool RadioTest::parse_device(const esphome::ble_device_base::ESPBTDevice &device) {
  if (!this->engine_.is_running())
    return false;
  const auto company = esphome::esp32_ble::ESPBTUUID::from_uint16(COMPANY_ID);
  for (const auto &entry : device.get_manufacturer_datas()) {
    if (entry.uuid == company)
      this->engine_.on_message(esphome::millis(), entry.data, device.get_rssi());
  }
  return false;
}

}  // namespace cookie_jar::radio_test

#endif  // USE_ESP32
