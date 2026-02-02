import argparse
import copy
import datetime as dt
import logging
import queue
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

try:
    from zoneinfo import ZoneInfo  # Python 3.9+
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore

from pydpiper import displays
from pydpiper import config
from pydpiper import sources


# ----------------------------
# Utilities
# ----------------------------

def safe_local_time(tz) -> dt.datetime:
    # tz may be ZoneInfo or pytz tz; dt.now(tz) works with both.
    return dt.datetime.now(tz)


def format_clock(localtime: dt.datetime, use_24h: bool) -> tuple[str, str]:
    """Return (time_str, ampm_str). ampm_str may be '' for 24h."""
    if use_24h:
        return localtime.strftime("%H:%M").strip(), ""
    # Portable 12h formatting: avoid %-I
    hour = localtime.strftime("%I").lstrip("0") or "12"
    minute = localtime.strftime("%M")
    ampm = localtime.strftime("%p").strip()
    return f"{hour}:{minute} {ampm}", ampm


def fmt_mmss(seconds: int) -> str:
    seconds = max(0, int(seconds))
    m, s = divmod(seconds, 60)
    return f"{m}:{s:02d}"


# ----------------------------
# Controller Thread
# ----------------------------

@dataclass
class MusicState:
    # Keep it as dict-like structure, but typed + centralized defaults.
    data: Dict[str, Any] = field(default_factory=dict)

    @staticmethod
    def default() -> "MusicState":
        # NOTE: utc/localtime are set during runtime, not as fixed defaults.
        return MusicState(
            data={
                "state": "stop",
                "musicdatasource": "",
                "actPlayer": "",
                "artist": "",
                "title": "",
                "album": "",
                "uri": "",
                "current": -1,
                "elapsed": -1,
                "remaining": "",
                "duration": -1,
                "length": -1,
                "position": "",
                "elapsed_formatted": "",
                "volume": -1,
                "repeat": 0,
                "single": 0,
                "random": 0,
                "channels": 0,
                "bitdepth": "",
                "bitrate": "",
                "samplerate": "",
                "type": "",
                "tracktype": "",
                "repeat_onoff": "Off",
                "single_onoff": "Off",
                "random_onoff": "Off",
                "playlist_display": "",
                "playlist_position": -1,
                "playlist_count": -1,
                "playlist_length": -1,
                "stream": "",
                "current_tempc": 0,
                "current_tempf": 0,
                "disk_avail": 0,
                "disk_availp": 0,
                "current_time": "",
                "utc": None,
                "localtime": None,
                "current_time_sec": "",
                "current_time_formatted": "",
                "time_formatted": "",
                "current_ip": "",
                "outside_conditions": "No data",
                "outside_temp_min": 0,
                "outside_temp_max": 0,
                "outside_temp_formatted": "",
                "system_temp_formatted": "",
                # also used later:
                "time": "",
                "time_ampm": "",
            }
        )


class MusicController(threading.Thread):
    def __init__(self, servicelist, display_controller, stop_event: threading.Event):
        super().__init__(daemon=True)

        self.musicqueue: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self.display_controller = display_controller
        self.stop_event = stop_event

        self.state = MusicState.default()
        self.prev = copy.deepcopy(self.state.data)

        self.musicdata_lock = threading.Lock()

        # timezone init (prefer zoneinfo if available)
        if ZoneInfo is not None:
            self.tz = ZoneInfo(config.TIMEZONE)
        else:
            import pytz  # fallback
            self.tz = pytz.timezone(config.TIMEZONE)

        self.services: Dict[str, Any] = {}
        self.servicelist = servicelist
        self._init_services()

    def _init_services(self) -> None:
        for s in self.servicelist:
            key = s.lower()
            try:
                if key in ("mpd", "moode"):
                    self.services[key] = sources.musicdata_mpd.MusicDataMPD(
                        self.musicqueue,
                        config.MPD_SERVER,
                        config.MPD_PORT,
                        stop_event=self.stop_event
                    )
                else:
                    logging.debug("Unsupported music service %s requested", s)
                    continue
            except NameError:
                logging.warning("Request for %s failed due to missing dependencies", s)
                continue

        if not self.services:
            logging.critical("No music services succeeded in initializing")
            raise RuntimeError("No music services succeeded in initializing")

    def run(self) -> None:
        logging.debug("Music Controller Starting")

        timesongstarted = 0.0
        starttime = time.time()

        # Startup state
        with self.musicdata_lock:
            self.prev["state"] = ""
            self.state.data["state"] = "starting"

        last_force_refresh = 0.0  # for once-per-second refresh

        while not self.stop_event.is_set():
            # Startup screen window
            if starttime + config.STARTUP_MSG_DURATION > time.time():
                # wait, but allow early stop
                if self.stop_event.wait(timeout=config.STARTUP_MSG_DURATION):
                    break
                with self.musicdata_lock:
                    self.state.data["state"] = "stop"
                continue

            # Wait for updates (or timeout to refresh elapsed/time)
            try:
                updates = self.musicqueue.get(timeout=0.25)
                self.musicqueue.task_done()
            except queue.Empty:
                updates = {}

            now = time.time()
            dirty = False

            # Compute time once per loop
            try:
                utc = dt.datetime.now(dt.UTC)
                localtime = safe_local_time(self.tz)
                current_time, current_time_ampm = format_clock(localtime, config.TIME24HOUR)
            except Exception:
                utc = None
                localtime = None
                current_time = "00:00"
                current_time_ampm = ""

            with self.musicdata_lock:
                # Apply updates
                for k, v in updates.items():
                    if self.state.data.get(k) != v:
                        self.state.data[k] = v
                        dirty = True

                # Timing bookkeeping
                if "elapsed" in updates:
                    self.state.data["elapsed"] = self.state.data["current"] = int(updates["elapsed"])
                    timesongstarted = now - float(self.state.data["elapsed"])
                    dirty = True

                if self.state.data.get("state") == "play" and "elapsed" not in updates:
                    if timesongstarted > 0:
                        new_elapsed = int(now - timesongstarted)
                        if new_elapsed != self.state.data.get("elapsed"):
                            self.state.data["elapsed"] = new_elapsed
                            dirty = True
                    else:
                        logging.debug("Uninitialized start time while updating elapsed")

                # If elapsed changed -> recompute formatted timing fields
                if self.state.data.get("elapsed") != self.prev.get("elapsed"):
                    elapsed = int(self.state.data.get("elapsed") or 0)
                    length = int(self.state.data.get("length") or 0)
                    if length > 0:
                        timepos = f"{fmt_mmss(elapsed)}/{fmt_mmss(length)}"
                        remaining = fmt_mmss(length - elapsed)
                    else:
                        timepos = fmt_mmss(elapsed)
                        remaining = timepos
                    self.state.data["remaining"] = remaining
                    self.state.data["elapsed_formatted"] = self.state.data["position"] = timepos
                    dirty = True

                # On/off flags
                self.state.data["random_onoff"] = "On" if self.state.data.get("random") else "Off"
                self.state.data["single_onoff"] = "On" if self.state.data.get("single") else "Off"
                self.state.data["repeat_onoff"] = "On" if self.state.data.get("repeat") else "Off"

                # Time fields (always update)
                self.state.data["utc"] = utc
                self.state.data["localtime"] = localtime
                self.state.data["time"] = current_time
                self.state.data["time_ampm"] = current_time_ampm
                # Backwards compatibility
                self.state.data["current_time"] = current_time
                self.state.data["current_time_sec"] = current_time

            # Force refresh at least once per second (clock tick)
            if now >= last_force_refresh:
                dirty = True
                last_force_refresh = now + 1.0

            if dirty:
                # time_formatted used downstream; compute outside lock
                if localtime is not None:
                    tf = localtime.strftime("%H:%M").strip()
                else:
                    tf = "00:00"

                with self.musicdata_lock:
                    self.state.data["time_formatted"] = tf
                    self.state.data["current_time_formatted"] = tf

                # Trigger display controller update
                next(self.display_controller)

                # Update prev snapshot (minimal copying)
                with self.musicdata_lock:
                    for k, v in self.state.data.items():
                        self.prev[k] = v


# ----------------------------
# Main
# ----------------------------

def configure_logging() -> None:
    logging.basicConfig(
        format="%(asctime)s:%(levelname)s:%(message)s",
        filename=config.LOGFILE,
        level=config.LOGLEVEL,
    )
    logging.getLogger().addHandler(logging.StreamHandler())
    logging.getLogger("socketIO-client").setLevel(logging.WARNING)
    logging.getLogger("mpd").setLevel(logging.WARN)
    logging.getLogger("PIL").setLevel(logging.WARN)


def main() -> int:
    stop_event = threading.Event()

    def sigterm_handler(_signo, _stack_frame):
        stop_event.set()

    signal.signal(signal.SIGTERM, sigterm_handler)

    configure_logging()

    def handle_uncaught(exc_type, exc_value, exc_traceback):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_traceback)
            return
        logging.error("Uncaught exception", exc_info=(exc_type, exc_value, exc_traceback))
        sys.__excepthook__(exc_type, exc_value, exc_traceback)

    sys.excepthook = handle_uncaught

    parser = argparse.ArgumentParser(description="pydPiper - display controller for music services")
    parser.add_argument("-d", "--driver", type=str, help="Display driver")
    parser.add_argument("--devicetype", type=str, help="Device type (for LUMA devices)")
    parser.add_argument("--width", type=int, help="Width in pixels")
    parser.add_argument("--height", type=int, help="Height in pixels")
    parser.add_argument("--rs", type=int, help="RS pin")
    parser.add_argument("--e", type=int, help="E pin")
    parser.add_argument("--d4", type=int, help="D4 pin")
    parser.add_argument("--d5", type=int, help="D5 pin")
    parser.add_argument("--d6", type=int, help="D6 pin")
    parser.add_argument("--d7", type=int, help="D7 pin")
    parser.add_argument("--i2caddress", type=lambda x: int(x, 0), help="I2C address")
    parser.add_argument("--i2cport", type=lambda x: int(x, 0), help="I2C port")
    parser.add_argument("--enable", type=int, help="Enable duration")
    parser.add_argument("--timezone", type=str, help="Timezone")
    parser.add_argument("--mpd", action="store_true", help="Enable MPD service")
    parser.add_argument("--pages", type=str, help="Page file")
    args = parser.parse_args()

    services_list = []
    if hasattr(config, "MUSIC_SERVICE"):
        services_list.append(config.MUSIC_SERVICE)
    if args.mpd:
        services_list.append("mpd")

    if not services_list:
        logging.critical("Must have at least one music service to monitor")
        return 2

    # Override timezone early
    if args.timezone:
        config.TIMEZONE = args.timezone

    driver = args.driver or getattr(config, "DISPLAY_DRIVER", "")
    devicetype = args.devicetype or getattr(config, "DISPLAY_DEVICETYPE", "")
    pagefile = args.pages or getattr(config, "PAGEFILE", "pages.py")

    # Pins / dimensions
    pin_rs = args.rs if args.rs is not None else config.DISPLAY_PIN_RS
    pin_e = args.e if args.e is not None else config.DISPLAY_PIN_E
    pin_d4 = args.d4 if args.d4 is not None else config.DISPLAY_PINS_DATA[0]
    pin_d5 = args.d5 if args.d5 is not None else config.DISPLAY_PINS_DATA[1]
    pin_d6 = args.d6 if args.d6 is not None else config.DISPLAY_PINS_DATA[2]
    pin_d7 = args.d7 if args.d7 is not None else config.DISPLAY_PINS_DATA[3]
    rows = args.height if args.height is not None else config.DISPLAY_HEIGHT
    cols = args.width if args.width is not None else config.DISPLAY_WIDTH
    enable = args.enable if args.enable is not None else config.DISPLAY_ENABLE_DURATION

    config.DISPLAY_SIZE = (cols, rows)
    pins_data = [pin_d4, pin_d5, pin_d6, pin_d7]

    logging.info("pydPiper starting")

    # Choose display
    if driver == "winstar_weg":
        lcd = displays.winstar_weg.winstar_weg(rows, cols, pin_rs, pin_e, pins_data, enable)
    else:
        logging.critical("No valid display found (driver=%r devicetype=%r)", driver, devicetype)
        return 2

    lcd.clear()

    logging.debug("Loading display controller")
    dc = displays.display.display_controller(config.DISPLAY_SIZE)

    logging.debug("Loading music controller")
    mc = MusicController(services_list, dc, stop_event)

    time.sleep(2)
    mc.start()

    dc.load(pagefile, mc.state.data, mc.prev)

    try:
        while not stop_event.is_set():
            with mc.musicdata_lock:
                img = next(dc)
            lcd.update(img)
            if stop_event.wait(timeout=config.ANIMATION_SMOOTHING):
                break
    except KeyboardInterrupt:
        stop_event.set()
    finally:
        logging.info("Shutting down")
        stop_event.set()
        try:
            lcd.clear()
            lcd.message("Exiting...")
            time.sleep(1)
            lcd.clear()
            lcd.cleanup()
        except Exception:
            logging.exception("Display cleanup failed")
        mc.join(timeout=2.0)

    logging.info("Exiting...")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
