"""ESPHome component of the development image: a radio test board.

The rules live in ``engine.cpp``, which does not know ESPHome. This component
gives it a Bluetooth radio and the state of the link to Home Assistant.
"""

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import esp32_ble, esp32_ble_tracker
from esphome.const import CONF_ID

CODEOWNERS = ["@infamousrusty"]
DEPENDENCIES = ["api", "esp32_ble_tracker"]
AUTO_LOAD = ["esp32_ble", "json"]

radio_test_ns = cg.global_ns.namespace("cookie_jar").namespace("radio_test")
RadioTest = radio_test_ns.class_(
    "RadioTest", cg.Component, esp32_ble_tracker.ESPBTDeviceListener
)

CONFIG_SCHEMA = (
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(RadioTest),
            cv.GenerateID(esp32_ble.CONF_BLE_ID): cv.use_id(esp32_ble.ESP32BLE),
        }
    )
    .extend(esp32_ble_tracker.ESP_BLE_DEVICE_SCHEMA)
    .extend(cv.COMPONENT_SCHEMA)
)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    await esp32_ble_tracker.register_ble_device(var, config)
    ble = await cg.get_variable(config[esp32_ble.CONF_BLE_ID])
    esp32_ble.register_gap_event_handler(ble, var)
    # The tests compare company identifiers of received advertisements.
    cg.add_define("USE_ESP32_BLE_UUID")
