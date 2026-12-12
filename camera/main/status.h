#pragma once
char *status_json();  // malloc'd JSON for MQTT <prefix>/state and GET /status; caller frees
