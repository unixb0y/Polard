# No REQUIRES list: the main component then depends on every component in the build. That works
# with ESP-IDF 5.x (mqtt, json built in) and 6.x (espressif/mqtt, espressif/cjson from the registry).
idf_component_register(
    SRCS "main.cpp" "settings.cpp" "light.cpp" "detector.cpp" "net.cpp" "web.cpp" "status.cpp" "photos.cpp"
    INCLUDE_DIRS ".")
