#!/usr/bin/env python3
"""
Example API client for WS2812B LED Controller

Demonstrates how to control the LEDs programmatically via HTTP requests.
Run this on any device that can reach the LED controller's IP address.

Uses only native Python libraries (urllib) - no external dependencies!

Usage:
    python3 example_client.py                                  # Controller at http://localhost:8080
    python3 example_client.py --url http://192.168.1.100:8080
    LED_CONTROLLER_URL=http://192.168.1.100:8080 python3 example_client.py

Exit status: 0 on success, 1 if the controller can't be reached or reports an error,
2 for invalid input.
"""

import argparse
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# Configuration - your LED controller's address (or use --url / the LED_CONTROLLER_URL environment variable)
DEFAULT_URL = "http://localhost:8080"
LED_CONTROLLER_URL = DEFAULT_URL  # Set from the command line in main()


class ControllerError(Exception):
    """A request to the LED controller failed. The message says why."""


def print_error(message):
    """Report a problem on stderr."""
    print(f"✗ {message}", file=sys.stderr, flush=True)


def _server_error_message(http_error):
    """The server's {"error": "..."} message from an error response, if it sent one."""
    try:
        body = json.loads(http_error.read().decode("utf-8"))
        return body.get("error") if isinstance(body, dict) else None
    except Exception:
        return None  # No body, or not the JSON we expected


def api_get(path, params=None):
    """
    GET a controller endpoint and return the response body as text.
    Raises ControllerError if the controller can't be reached or returns an error.
    """
    url = f"{LED_CONTROLLER_URL}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        # HTTPError is a subclass of URLError, so it has to be caught first.
        # It means the controller answered, but with an error status.
        message = _server_error_message(e) or e.reason
        raise ControllerError(f"Controller returned HTTP {e.code}: {message}") from None
    except urllib.error.URLError as e:
        raise ControllerError(f"Cannot reach controller at {LED_CONTROLLER_URL}: {e.reason}") from None
    except (OSError, http.client.HTTPException) as e:
        # e.g. the connection timed out or dropped after the request was sent
        raise ControllerError(f"No valid response from controller at {LED_CONTROLLER_URL}: {e}") from None


def set_color(r, g, b, quiet=False):
    """
    Set all LEDs to a specific RGB colour.
    Returns True on success. Errors are always reported; quiet=True skips the success message.
    """
    try:
        api_get("/update", {"r": r, "g": g, "b": b})
    except ControllerError as e:
        print_error(e)
        return False
    if not quiet:
        print(f"✓ Set LEDs to RGB({r}, {g}, {b})")
    return True


def get_health():
    """Get health status and system information. Returns None (after reporting why) on failure."""
    try:
        health = json.loads(api_get("/health"))
        if not isinstance(health, dict):
            raise ValueError
        return health
    except ControllerError as e:
        print_error(e)
    except ValueError:
        print_error(f"{LED_CONTROLLER_URL}/health didn't return the expected JSON - is this an LED controller?")
    return None


def describe_color(health):
    """The strip's colour from a /health response; current_color is null when the LEDs differ."""
    color = health.get("current_color")
    if color:
        return f"RGB({color['r']}, {color['g']}, {color['b']})"
    distinct = len(set(health.get("leds") or []))
    return f"mixed ({distinct} different colours)" if distinct > 1 else "mixed"


def rainbow_cycle(delay=0.1):
    """Cycle through rainbow colours. Returns False if an update fails."""
    print("\n🌈 Rainbow cycle (Ctrl+C to stop)...")
    colors = [
        (255, 0, 0),    # Red
        (255, 127, 0),  # Orange
        (255, 255, 0),  # Yellow
        (0, 255, 0),    # Green
        (0, 0, 255),    # Blue
        (75, 0, 130),   # Indigo
        (148, 0, 211),  # Violet
    ]

    try:
        while True:
            for r, g, b in colors:
                if not set_color(r, g, b, quiet=True):
                    print("⏹ Animation stopped")
                    return False
                time.sleep(delay)
    except KeyboardInterrupt:
        print("\n⏹ Stopped")
        return True


def breathing_effect(color=(255, 255, 255), steps=20, delay=0.05):
    """Create a breathing effect with the specified colour. Returns False if an update fails."""
    print(f"\n💨 Breathing effect with RGB{color} (Ctrl+C to stop)...")
    r, g, b = color

    # Fade in, then back out
    levels = list(range(steps + 1)) + list(range(steps, -1, -1))
    try:
        while True:
            for i in levels:
                brightness = i / steps
                if not set_color(int(r * brightness), int(g * brightness), int(b * brightness), quiet=True):
                    print("⏹ Animation stopped")
                    return False
                time.sleep(delay)
    except KeyboardInterrupt:
        print("\n⏹ Stopped")
        return True


def parse_args():
    """Read the controller URL from --url, then LED_CONTROLLER_URL, then the default."""
    parser = argparse.ArgumentParser(
        description="Interactive demo client for the WS2812B LED Controller.",
        epilog="Exit status: 0 on success, 1 if the controller can't be reached or reports an error, "
               "2 for invalid input.",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("LED_CONTROLLER_URL") or DEFAULT_URL,
        help=f"controller address (default: $LED_CONTROLLER_URL if set, otherwise {DEFAULT_URL})",
    )
    args = parser.parse_args()

    url = args.url.strip().rstrip("/")
    try:
        parts = urllib.parse.urlsplit(url)
        valid = parts.scheme in ("http", "https") and bool(parts.hostname) and not parts.query and not parts.fragment
        parts.port  # Raises ValueError if the port isn't a number
    except ValueError:
        valid = False
    if not valid:
        parser.error(f"invalid controller URL {args.url!r} (expected something like http://192.168.1.100:8080)")
    return url


def main():
    """Main demo function. Returns the process exit status."""
    global LED_CONTROLLER_URL

    # Print '?' instead of crashing if the console or a redirected stdout can't show the emoji
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace", line_buffering=True)
        except AttributeError:
            pass  # Not a regular text stream

    LED_CONTROLLER_URL = parse_args()

    print("=" * 50)
    print("WS2812B LED Controller - API Client Demo")
    print("=" * 50)
    print(f"\nController: {LED_CONTROLLER_URL}\n")

    # Check if controller is reachable
    print("Checking controller health...")
    health = get_health()
    if health is None:
        print(f"  Make sure the server is running at {LED_CONTROLLER_URL}", file=sys.stderr)
        return 1

    print("✓ Controller is online")
    status = health.get("status", "unknown")
    if health.get("last_error"):
        status += f" (last LED update failed: {health['last_error']})"
    print(f"  Status: {status}")
    print(f"  LEDs: {health.get('num_leds', '?')}")
    print(f"  Colour: {describe_color(health)}")
    print(f"  Uptime: {health.get('server_uptime', '?')}")
    print(f"  Platform: {health.get('system', {}).get('platform', 'unknown')}")

    print("\n" + "=" * 50)
    print("Choose a demo:")
    print("=" * 50)
    print("1. Rainbow cycle")
    print("2. White breathing effect")
    print("3. Red breathing effect")
    print("4. Set to white")
    print("5. Set to red")
    print("6. Set to green")
    print("7. Set to blue")
    print("8. Turn off")
    print("9. Exit")

    try:
        choice = input("\nEnter choice (1-9): ").strip()

        if choice == "1":
            ok = rainbow_cycle()
        elif choice == "2":
            ok = breathing_effect((255, 255, 255))
        elif choice == "3":
            ok = breathing_effect((255, 0, 0))
        elif choice == "4":
            ok = set_color(255, 255, 255)
        elif choice == "5":
            ok = set_color(255, 0, 0)
        elif choice == "6":
            ok = set_color(0, 255, 0)
        elif choice == "7":
            ok = set_color(0, 0, 255)
        elif choice == "8":
            ok = set_color(0, 0, 0, quiet=True)
            if ok:
                print("✓ LEDs turned off")
        elif choice == "9":
            print("Goodbye!")
            ok = True
        else:
            print_error(f"Invalid choice {choice!r} - please enter a number from 1 to 9")
            return 2

    except (KeyboardInterrupt, EOFError):
        print("\n\nGoodbye!")
        return 0

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
