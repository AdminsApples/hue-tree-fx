#!/usr/bin/with-contenv bashio
# Pull MQTT credentials from the Supervisor if the Mosquitto app (or any MQTT service) is available.
if bashio::services.available "mqtt"; then
    export MQTT_HOST="$(bashio::services mqtt 'host')"
    export MQTT_PORT="$(bashio::services mqtt 'port')"
    export MQTT_USER="$(bashio::services mqtt 'username')"
    export MQTT_PASSWORD="$(bashio::services mqtt 'password')"
else
    bashio::log.warning "No MQTT service found - Home Assistant entities will not be created."
fi
export LOG_LEVEL="$(bashio::config 'log_level')"
export DATA_DIR=/data
exec /venv/bin/python -m app
