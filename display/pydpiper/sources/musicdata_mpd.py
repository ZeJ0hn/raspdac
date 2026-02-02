import logging
import sys
import threading
import time
from typing import Any, Dict, Optional, Tuple

import mpd

from . import musicdata


def fmt_mmss(seconds: int) -> str:
    seconds = max(0, int(seconds))
    m, s = divmod(seconds, 60)
    return f"{m}:{s:02d}"


def parse_mpd_time(value: Any) -> Tuple[int, int]:
    """
    MPD status['time'] is usually 'elapsed:duration' (e.g. '24:243').
    Return (elapsed, duration). Robust to missing/invalid values.
    """
    if not value or not isinstance(value, str) or ":" not in value:
        return 0, 0
    a, b = value.split(":", 1)
    try:
        return int(float(a)), int(float(b))
    except Exception:
        return 0, 0


class MusicDataMPD(musicdata.MusicData):
    """
    MPD source. Starts one daemon thread to:
    - connect/reconnect
    - wait for idle events
    - refresh status and send deltas
    """

    def __init__(self, q, server: str = "localhost", port: int = 6600, stop_event: Optional[threading.Event] = None):
        super().__init__(q)
        self.server = server
        self.port = port

        self.stop_event = stop_event or threading.Event()

        self.timeout = 20  # used for reconnect backoff / periodic refresh window
        self.dataclient: Optional[mpd.MPDClient] = None

        t = threading.Thread(target=self.run, daemon=True)
        t.start()

    # ----------------------------
    # Connection management
    # ----------------------------

    def connect(self) -> None:
        logging.debug("Connecting to MPD service on %s:%s", self.server, self.port)

        client = mpd.MPDClient()
        # python-mpd2 supports these attributes; safe to set if present
        try:
            client.timeout = 10
            client.idletimeout = None
        except Exception:
            pass

        # If your mpd lib supports use_unicode:
        try:
            client = mpd.MPDClient(use_unicode=True)  # type: ignore[arg-type]
            try:
                client.timeout = 10
                client.idletimeout = None
            except Exception:
                pass
        except TypeError:
            # older/newer lib variant: fall back to default constructor
            client = mpd.MPDClient()

        client.connect(self.server, self.port)
        self.dataclient = client
        logging.debug("Connected to MPD")

    def disconnect(self) -> None:
        if not self.dataclient:
            return
        try:
            self.dataclient.close()
            self.dataclient.disconnect()
        except Exception:
            pass
        self.dataclient = None

    # ----------------------------
    # Main loop
    # ----------------------------

    def run(self) -> None:
        logging.debug("MPD musicdata service starting")

        backoff = 1.0
        last_refresh = 0.0

        while not self.stop_event.is_set():
            if self.dataclient is None:
                try:
                    self.connect()
                    self.status()
                    self.sendUpdate()
                    backoff = 1.0
                except (mpd.ConnectionError, OSError) as e:
                    logging.debug("MPD connect failed: %s", e)
                    self.disconnect()
                    # backoff up to 10s
                    if self.stop_event.wait(timeout=min(backoff, 10.0)):
                        break
                    backoff = min(backoff * 2.0, 10.0)
                    continue

            try:
                # Wait for changes. If idle blocks too long, we still want periodic refresh.
                # Many MPD servers only return when something changes; that's fine.
                # If your mpd library supports a timeout parameter for idle(), use it; otherwise we rely on periodic update after events.
                self.dataclient.idle()  # blocks until something changes
                self.status()
                self.sendUpdate()

                # tiny sleep to avoid tight loop if server spuriously returns
                time.sleep(0.01)

            except mpd.ConnectionError as e:
                logging.debug("MPD connection error: %s", e)
                self.disconnect()
                # give MPD a moment before retrying
                if self.stop_event.wait(timeout=5.0):
                    break
                continue
            except mpd.CommandError as e:
                # Command errors shouldn't kill the connection necessarily
                logging.debug("MPD command error: %s", e)
                # Try a refresh anyway after a short delay
                if self.stop_event.wait(timeout=0.5):
                    break
            except Exception as e:
                logging.debug("Unexpected error in MPD loop: %s", e)
                # treat as connection issue
                self.disconnect()
                if self.stop_event.wait(timeout=2.0):
                    break

            # Optional: periodic refresh even if idle isn't firing (kept lightweight).
            now = time.time()
            if now - last_refresh >= 1.0:
                last_refresh = now
                try:
                    self.status()
                    self.sendUpdate()
                except Exception:
                    # don't spam logs; loop will reconnect if needed
                    pass

        self.disconnect()
        logging.debug("MPD musicdata service stopped")

    # ----------------------------
    # Status parsing
    # ----------------------------

    def status(self) -> None:
        if not self.dataclient:
            raise mpd.ConnectionError("Not connected")

        try:
            status = self.dataclient.status()
            current_song = self.dataclient.currentsong()
        except (mpd.ConnectionError, OSError) as e:
            logging.debug("Caught %s trying to get status", e)
            raise
        except Exception as e:
            logging.debug("Caught %s trying to get status", e)
            raise RuntimeError("Could not get status from MPD") from e

        state = status.get("state", "stop")
        self.musicdata["state"] = "play" if state == "play" else "stop"

        # Track metadata
        self.musicdata["artist"] = current_song.get("artist", "")
        self.musicdata["title"] = current_song.get("title", "")
        self.musicdata["album"] = current_song.get("album", "")
        self.musicdata["uri"] = current_song.get("file", "")

        # Player flags
        self.musicdata["volume"] = self.intn(status.get("volume", 0))
        self.musicdata["repeat"] = bool(self.intn(status.get("repeat", 0)))
        self.musicdata["random"] = bool(self.intn(status.get("random", 0)))
        self.musicdata["single"] = bool(self.intn(status.get("single", 0)))

        # elapsed/length
        elapsed, length = parse_mpd_time(status.get("time"))
        self.musicdata["elapsed"] = elapsed
        self.musicdata["length"] = length

        # backwards compatibility
        self.musicdata["current"] = elapsed
        self.musicdata["duration"] = length

        self.musicdata["actPlayer"] = "MPD"
        self.musicdata["musicdatasource"] = "MPD"

        # encoding
        uri = self.musicdata["uri"] or ""
        scheme = uri.split(":", 1)[0] if ":" in uri else ""
        self.musicdata["encoding"] = "webradio" if scheme in ("http", "https") else scheme

        # bitrate
        br = status.get("bitrate")
        self.musicdata["bitrate"] = f"{br} kbps" if br else ""

        # playlist
        song_index = self.intn(status.get("song", 0))
        pl_len = self.intn(status.get("playlistlength", 0))
        self.musicdata["playlist_position"] = song_index + 1 if pl_len else 0
        self.musicdata["playlist_length"] = pl_len
        self.musicdata["playlist_count"] = pl_len  # backwards compatibility

        # radio display
        if self.musicdata["encoding"] == "webradio":
            self.musicdata["playlist_display"] = "Radio"
            if not self.musicdata["artist"]:
                self.musicdata["artist"] = current_song.get("name", "")
        else:
            if pl_len > 0:
                self.musicdata["playlist_display"] = f"{self.musicdata['playlist_position']}/{pl_len}"
            else:
                self.musicdata["playlist_display"] = ""

        # audio format: "44100:16:2"
        audio = status.get("audio")
        bitdepth = ""
        samplerate = ""
        chnum = 0
        tracktype = self.musicdata["encoding"] or "MPD"

        if isinstance(audio, str):
            parts = audio.split(":")
            if len(parts) == 3:
                try:
                    sample_khz = round(float(parts[0]) / 1000.0, 1)
                    bits = parts[1]
                    chnum = int(parts[2])

                    if chnum == 1:
                        channels = "Mono"
                    elif chnum == 2:
                        channels = "Stereo"
                    elif chnum > 2:
                        channels = "Multi"
                    else:
                        channels = ""

                    tracktype = f"{self.musicdata['encoding']} {channels} {bits} bit {sample_khz} kHz".strip()
                    bitdepth = f"{bits} bits"
                    samplerate = f"{sample_khz} kHz"
                except Exception:
                    pass

        self.musicdata["tracktype"] = tracktype
        self.musicdata["bitdepth"] = bitdepth
        self.musicdata["samplerate"] = samplerate
        self.musicdata["channels"] = chnum

        # formatted times
        if length > 0:
            timepos = f"{fmt_mmss(elapsed)}/{fmt_mmss(length)}"
            remaining = fmt_mmss(length - elapsed)
        else:
            timepos = fmt_mmss(elapsed)
            remaining = timepos

        self.musicdata["remaining"] = remaining
        self.musicdata["elapsed_formatted"] = timepos
        self.musicdata["position"] = timepos  # backwards compatibility

        # Normalize required types/keys
        self.validatemusicvars(self.musicdata)
