cmake_minimum_required(VERSION 3.13)

include(pico_sdk_import.cmake)

project(pico_w2_bt_mqtt C CXX ASM)
set(CMAKE_C_STANDARD 11)
set(CMAKE_CXX_STANDARD 17)

pico_sdk_init()

set(WIFI_SSID "" CACHE STRING "Wi-Fi SSID")
set(WIFI_PASSWORD "" CACHE STRING "Wi-Fi password")
set(MQTT_SERVER "" CACHE STRING "MQTT broker host/IP")
set(MQTT_PORT "1883" CACHE STRING "MQTT broker port")
set(MQTT_TOPIC_PREFIX "iot" CACHE STRING "MQTT topic prefix")
set(MQTT_DEVICE_ID "pico-joystick-01" CACHE STRING "MQTT device id")
set(BT_CONTROLLER_ADDRESS "" CACHE STRING "Bluetooth controller address")
set(BT_CONTROLLER_NAME "Wireless Controller" CACHE STRING "Bluetooth controller display name")

if (NOT WIFI_SSID)
    message(FATAL_ERROR "WIFI_SSID is required")
endif()

if (NOT MQTT_SERVER)
    message(FATAL_ERROR "MQTT_SERVER is required")
endif()

add_executable(pico_w2_bt_mqtt
    src/main.c
)

target_include_directories(pico_w2_bt_mqtt PRIVATE
    ${CMAKE_CURRENT_LIST_DIR}
)

target_compile_definitions(pico_w2_bt_mqtt PRIVATE
    WIFI_SSID="${WIFI_SSID}"
    WIFI_PASSWORD="${WIFI_PASSWORD}"
    MQTT_SERVER="${MQTT_SERVER}"
    MQTT_PORT=${MQTT_PORT}
    MQTT_TOPIC_PREFIX="${MQTT_TOPIC_PREFIX}"
    MQTT_DEVICE_ID="${MQTT_DEVICE_ID}"
    BT_CONTROLLER_ADDRESS="${BT_CONTROLLER_ADDRESS}"
    BT_CONTROLLER_NAME="${BT_CONTROLLER_NAME}"
    PICO_STDIO_USB_CONNECT_WAIT_TIMEOUT_MS=1500
    PICO_STDIO_USB_CONNECTION_WITHOUT_DTR=1
)

target_link_libraries(pico_w2_bt_mqtt PRIVATE
    pico_stdlib
    pico_unique_id
    pico_cyw43_arch_lwip_threadsafe_background
    pico_btstack_cyw43
    pico_btstack_classic
    pico_lwip_mqtt
)

pico_enable_stdio_usb(pico_w2_bt_mqtt 1)
pico_enable_stdio_uart(pico_w2_bt_mqtt 0)
pico_add_extra_outputs(pico_w2_bt_mqtt)
