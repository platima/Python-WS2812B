#!/bin/sh
# Simple shell script to control WS2812B LEDs via curl
# Works with any POSIX shell (sh, dash, bash, BusyBox ash) - only needs curl
# (python3 is used to pretty-print the health status if it's installed)
#
# Usage examples:
#   sh example_client.sh red
#   sh example_client.sh 255 128 0
#   sh example_client.sh 255 - -      # Change red only, keep green and blue
#   sh example_client.sh off
#   sh example_client.sh health
#   LED_CONTROLLER_URL=http://192.168.1.100:8080 sh example_client.sh blue
#
# Exit status: 0 on success, 1 if the controller can't be reached or reports an error,
# 2 for invalid arguments.

# Configuration - set LED_CONTROLLER_URL to point at your controller
LED_CONTROLLER="${LED_CONTROLLER_URL:-http://localhost:8080}"
LED_CONTROLLER="${LED_CONTROLLER%/}"

# Colour presets: name red green blue
PRESETS="red 255 0 0
green 0 255 0
blue 0 0 255
white 255 255 255
yellow 255 255 0
cyan 0 255 255
magenta 255 0 255
orange 255 165 0
purple 128 0 128
pink 255 192 203
off 0 0 0"

NL='
'

# Print an error message to stderr
error() {
    printf '✗ %s\n' "$*" >&2
}

# Print the preset names, sorted, separated by ", "
preset_list() {
    printf '%s\n' "$PRESETS" | awk '{ print $1 }' | sort |
        awk '{ printf "%s%s", sep, $0; sep = ", " } END { print "" }'
}

# Print "r g b" for a (lowercase) preset name; fails if there's no such preset
preset_rgb() {
    printf '%s\n' "$PRESETS" | awk -v name="$1" '
        $1 == name { print $2, $3, $4; found = 1 }
        END { exit !found }'
}

# Succeed if $1 is a whole number from 0 to 255
is_byte() {
    case $1 in
        ''|*[!0-9]*) return 1 ;;
    esac
    [ ${#1} -le 3 ] && [ "$1" -le 255 ]
}

# GET a controller path. Sets $body and $http_code.
# On failure, explains what went wrong and returns 1.
api_get() {
    if ! command -v curl >/dev/null 2>&1; then
        error "This script needs curl - please install it first"
        return 1
    fi

    response=$(curl -sS --connect-timeout 3 --max-time 5 -w "${NL}%{http_code}" "${LED_CONTROLLER}$1")
    curl_status=$?
    if [ "$curl_status" -ne 0 ]; then
        error "Cannot reach the controller at $LED_CONTROLLER (curl exit code $curl_status)"
        return 1
    fi

    http_code=${response##*"$NL"}   # Last line
    body=${response%"$NL"*}         # Everything before it

    if [ "$http_code" != "200" ]; then
        # Errors come back as {"error": "message"}
        message=$(printf '%s\n' "$body" | sed -n 's/.*"error": *"\([^"]*\)".*/\1/p')
        error "Controller returned HTTP $http_code${message:+: $message}"
        return 1
    fi
}

# Function to set LED colour; "-" leaves that channel as it was
set_color() {
    query=""
    for pair in "r=$1" "g=$2" "b=$3"; do
        case $pair in
            *=-) ;;
            *) query="$query&$pair" ;;
        esac
    done

    echo "Setting LEDs to RGB($1, $2, $3)..."
    api_get "/update?${query#&}" || return 1
    echo "✓ Success"
}

# Function to get health status
get_health() {
    echo "Fetching health status..."
    api_get "/health" || return 1

    # Pretty-print if python3 is available, otherwise show the JSON as-is
    if ! { command -v python3 >/dev/null 2>&1 &&
           printf '%s\n' "$body" | python3 -m json.tool 2>/dev/null; }; then
        printf '%s\n' "$body"
    fi

    case $body in
        *'"current_color": null'*)
            echo "Colour: mixed (the LEDs aren't all the same colour - see \"leds\")" ;;
    esac
}

usage() {
    echo "WS2812B LED Controller - Command Line Tool"
    echo "=========================================="
    echo ""
    echo "Controller: $LED_CONTROLLER (set LED_CONTROLLER_URL to change it)"
    echo ""
    echo "Usage:"
    printf '  %s <preset>           Set colour by name\n' "$0"
    printf '  %s <r> <g> <b>        Set colour by RGB values (0-255, or - to keep a channel)\n' "$0"
    printf '  %s health             Show health status\n' "$0"
    echo ""
    echo "Available presets:"
    printf '%s\n' "$PRESETS" | awk '{ print "  - " $1 }' | sort
    echo ""
    echo "Examples:"
    printf '  %s red\n' "$0"
    printf '  %s 255 128 0\n' "$0"
    printf '  %s off\n' "$0"
    printf '  %s health\n' "$0"
    printf '  LED_CONTROLLER_URL=http://192.168.1.100:8080 %s blue\n' "$0"
}

# Main script
if [ $# -eq 0 ]; then
    usage
    exit 0
fi

# Commands and presets are case-insensitive
action=$(printf '%s' "$1" | tr 'ABCDEFGHIJKLMNOPQRSTUVWXYZ' 'abcdefghijklmnopqrstuvwxyz')

# Handle commands
case "$action" in
    -h|--help|help)
        usage
        exit 0
        ;;
    health)
        if [ $# -ne 1 ]; then
            error "'health' doesn't take any arguments"
            exit 2
        fi
        get_health || exit 1
        ;;
    *)
        if [ $# -eq 1 ]; then
            # Try to match preset colour
            if rgb=$(preset_rgb "$action"); then
                set -- $rgb
                set_color "$1" "$2" "$3" || exit 1
            else
                error "Unknown preset '$1'"
                echo "Available presets: $(preset_list)" >&2
                exit 2
            fi
        elif [ $# -eq 3 ]; then
            # RGB values provided
            for value in "$1" "$2" "$3"; do
                if [ "$value" != "-" ] && ! is_byte "$value"; then
                    error "Invalid colour value '$value' - use a whole number from 0 to 255 (or - to keep a channel)"
                    exit 2
                fi
            done
            set_color "$1" "$2" "$3" || exit 1
        else
            error "Invalid number of arguments"
            printf "Run '%s' without arguments for usage information\n" "$0" >&2
            exit 2
        fi
        ;;
esac

exit 0
