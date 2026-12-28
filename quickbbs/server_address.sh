# shellcheck shell=bash
# Set HOST, PORT and BIND_ADDRESS for the start_*.sh scripts, which source
# this file from the directory holding manage.py.
#
# An address given to the script wins, in the form `runserver` accepts:
#   ./start_granian_http2.sh 9000             (port only)
#   ./start_granian_http2.sh 127.0.0.1:9000   (address and port)
# Anything not given comes from SERVER_IP and SERVER_PORT in
# quickbbs/quickbbs_settings.py.

if ! DEFAULT_ADDRESS="$(python -c 'from quickbbs.quickbbs_settings import SERVER_IP, SERVER_PORT; print(f"{SERVER_IP}:{SERVER_PORT}")')"; then
    echo "ERROR: could not read SERVER_IP and SERVER_PORT from quickbbs/quickbbs_settings.py"
    exit 1
fi

HOST="${DEFAULT_ADDRESS%:*}"
PORT="${DEFAULT_ADDRESS##*:}"
case "${1:-}" in
    "") ;;
    *:*) HOST="${1%:*}"; PORT="${1##*:}" ;;
    *) PORT="$1" ;;
esac

if [ -z "$HOST" ] || [[ ! "$PORT" =~ ^[0-9]+$ ]]; then
    echo "ERROR: '$1' is not a port number or an address:port pair"
    exit 1
fi
BIND_ADDRESS="$HOST:$PORT"
