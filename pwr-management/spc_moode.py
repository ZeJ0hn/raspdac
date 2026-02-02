#!/usr/bin/env python3
"""
Moode for Audiophonics SPC II power management board

- Initializes GPIO:
  - GPIO4  : SoftShutDown (OUT)
  - GPIO22 : BootOK (OUT)
  - GPIO17 : Shutdown button (IN)

Launched by /etc/rc.local or systemd.

Usage:
  spc_moode.py              -> init/boot mode (default)
  spc_moode.py reboot       -> reboot
  spc_moode.py shutdown     -> shutdown
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
import subprocess

import RPi.GPIO as GPIO

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
LOG_LEVEL = logging.INFO

logging.basicConfig(
    level=LOG_LEVEL,
    format=LOG_FORMAT,
    stream=sys.stdout,
)

logger = logging.getLogger("spc_moode")

# GPIO pin mapping (BCM numbering)
PIN_SOFT_SHUTDOWN = 4
PIN_BUTTON = 17
PIN_BOOT_OK = 22

# MoOde readiness check
MOODEUTL_PATH = "/usr/local/bin/moodeutl"
MOODEUTL_OPTION = "-q"
MOODEUTL_SQL = "select value from cfg_system where param='wrkready'"

POLL_INTERVAL_SEC = 2


def setup_gpio() -> None:
    logger.debug("Initializing GPIO")
    GPIO.setwarnings(False)
    GPIO.setmode(GPIO.BCM)

    GPIO.setup(PIN_SOFT_SHUTDOWN, GPIO.OUT, initial=GPIO.LOW)
    GPIO.setup(PIN_BOOT_OK, GPIO.OUT, initial=GPIO.LOW)

    # If your button wiring already provides a stable level, you can remove pull_up_down.
    # Common setup: button to 3.3V -> use PUD_DOWN; button to GND -> use PUD_UP and invert logic.
    GPIO.setup(PIN_BUTTON, GPIO.IN, pull_up_down=GPIO.PUD_DOWN)


def run_cmd(cmd: list[str]) -> None:
    logger.debug("Executing command: %s", " ".join(cmd))
    # check=True raises if command fails
    subprocess.run(cmd, check=True)


def pulse_soft_shutdown(high_sec: float = 1.0, low_sec: float = 1.0) -> None:
    GPIO.output(PIN_SOFT_SHUTDOWN, GPIO.HIGH)
    time.sleep(high_sec)
    GPIO.output(PIN_SOFT_SHUTDOWN, GPIO.LOW)
    time.sleep(low_sec)


def moode_is_ready() -> bool:
    try:
        out = subprocess.check_output(
            [MOODEUTL_PATH, MOODEUTL_OPTION, MOODEUTL_SQL]
        )
        ready = out.strip() == b"1"
        logger.debug("MoOde ready state: %s", ready)
        return ready

    except FileNotFoundError:
        logger.error("moodeutl not found at %s", MOODEUTL_PATH)
    except subprocess.CalledProcessError as e:
        logger.warning("moodeutl call failed: %s", e)

    return False


def wait_for_moode_ready(timeout_sec: int | None = None) -> bool:
    logger.info(
        "Waiting for MoOde availability (poll every %ds)",
        POLL_INTERVAL_SEC,
    )

    start = time.monotonic()
    while True:
        if moode_is_ready():
            return True

        if timeout_sec is not None and (time.monotonic() - start) >= timeout_sec:
            return False

        time.sleep(POLL_INTERVAL_SEC)


def init_mode() -> None:
    logger.info("Audiophonics SPC II initialization started")

    logger.info(
        "GPIO configuration: SoftShutDown=%d, BootOK=%d, Button=%d",
        PIN_SOFT_SHUTDOWN,
        PIN_BOOT_OK,
        PIN_BUTTON,
    )

    if wait_for_moode_ready():
        logger.info("MoOde ready → setting BootOK HIGH")
        GPIO.output(PIN_BOOT_OK, GPIO.HIGH)
    else:
        logger.warning("MoOde not ready → BootOK left LOW")

    logger.info("Monitoring shutdown button")
    try:
        while True:
            if GPIO.input(PIN_BUTTON) == GPIO.HIGH:
                logger.info("Shutdown order received -> shutting down now...")
                run_cmd(["sudo", "/usr/sbin/shutdown", "-h", "-P", "now"])
                return
            time.sleep(POLL_INTERVAL_SEC)
    except KeyboardInterrupt:
        print("Interrupted by user.")


def shutdown_mode() -> None:
    logger.info("Shutdown requested")
    pulse_soft_shutdown()
    run_cmd(["sudo", "shutdown", "-h", "-P", "now"])


def reboot_mode() -> None:
    logger.info("Reboot requested")
    GPIO.output(PIN_SOFT_SHUTDOWN, GPIO.HIGH)
    time.sleep(1)
    run_cmd(["sudo", "reboot"])


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Audiophonics SPC II power management helper for MoOde"
    )
    parser.add_argument(
        "action",
        nargs="?",
        default="init",
        choices=("init", "reboot", "shutdown"),
        help="Action to perform (default: init)",
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)

    setup_gpio()
    try:
        if args.action == "init":
            init_mode()
        elif args.action == "reboot":
            reboot_mode()
        elif args.action == "shutdown":
            shutdown_mode()
        return 0
    finally:
        logger.debug("Cleaning up GPIO")
        # Ensure we leave GPIO in a clean state when the process exits
        GPIO.cleanup()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
