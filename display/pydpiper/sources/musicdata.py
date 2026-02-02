# meta - base class for collecting meta data from music sources

from __future__ import annotations

import abc
import contextlib
import logging
import re
import urllib.request
from typing import Any, Dict, Iterable, Mapping, MutableMapping, Optional


class MusicData(abc.ABC):
    """
    Base class for music sources that produce a dict of state updates.
    Subclasses should update self.musicdata and call self.send_update().
    """

    musicdata_init: Dict[str, Any] = {
        "state": "stop",
        "musicdatasource": "",
        "stream": "",
        "actPlayer": "",
        "artist": "",
        "title": "",
        "uri": "",
        "encoding": "",
        "tracktype": "",
        "bitdepth": "",
        "bitrate": "",
        "samplerate": "",
        "elapsed_formatted": "",
        "album": "",
        "elapsed": -1,
        "channels": 0,
        "length": 0,
        "remaining": "",
        "volume": -1,
        "repeat": False,
        "single": False,
        "random": False,
        "playlist_display": "",
        "playlist_position": -1,
        "playlist_length": -1,
        "my_name": "",  # Volumio 2 only

        # Deprecated values
        "current": -1,
        "duration": -1,
        "position": "",
        "playlist_count": -1,
        "type": "",
    }

    # Schema of required keys by coercion type
    varcheck: Dict[str, Iterable[str]] = {
        "str": (
            "state",
            "actPlayer",
            "musicdatasource",
            "album",
            "artist",
            "title",
            "uri",
            "encoding",
            "tracktype",
            "bitdepth",
            "bitrate",
            "samplerate",
            "elapsed_formatted",
            "remaining",
            "playlist_display",
            "my_name",
            "stream",
        ),
        "bool": ("random", "single", "repeat"),
        "int": (
            "volume",
            "channels",
            "length",
            "elapsed",
            "playlist_position",
            "playlist_length",
        ),
    }

    def __init__(self, q):
        self.musicdata: Dict[str, Any] = self.musicdata_init.copy()
        self.musicdata_prev: Dict[str, Any] = self.musicdata.copy()
        self.dataqueue = q

    # ----------------------------
    # Coercion helpers
    # ----------------------------

    @staticmethod
    def _to_str(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, (bytes, bytearray)):
            try:
                return value.decode("utf-8", errors="replace")
            except Exception:
                return ""
        # last resort: stringify (or return "" if you prefer strictness)
        try:
            return str(value)
        except Exception:
            return ""

    @staticmethod
    def _to_bool(value: Any) -> bool:
        if value is None:
            return False
        if isinstance(value, bool):
            return value
        if isinstance(value, int):
            return bool(value)
        # conservative: do not treat arbitrary strings as truthy
        return False

    @staticmethod
    def _to_int(value: Any) -> int:
        if value is None:
            return 0
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int):
            return value
        try:
            return int(value)
        except Exception:
            return 0

    # ----------------------------
    # Public API
    # ----------------------------

    def validatemusicvars(self, vars: MutableMapping[str, Any]) -> None:
        """
        Ensure vars contains required keys and coerce them to expected types.
        (Kept original name for compatibility.)
        """
        # strings
        for k in self.varcheck["str"]:
            if k not in vars:
                logging.debug("Missing required value %s. Adding empty version", k)
                vars[k] = ""
            else:
                vars[k] = self._to_str(vars[k])

        # bools
        for k in self.varcheck["bool"]:
            if k not in vars:
                logging.debug("Missing required value %s. Adding empty version", k)
                vars[k] = False
            else:
                vars[k] = self._to_bool(vars[k])

        # ints
        for k in self.varcheck["int"]:
            if k not in vars:
                logging.debug("Missing required value %s. Adding empty version", k)
                vars[k] = 0
            else:
                vars[k] = self._to_int(vars[k])

    def webradioname(self, url: str, *, timeout: float = 2.5, max_lines: int = 30) -> str:
        """
        Attempt to get a webradio station name from M3U/PLS headers.
        Returns '' on failure.

        Only checks when state is 'play' (matches your original behavior).
        """
        if self.musicdata.get("state") != "play":
            return ""

        try:
            req = urllib.request.Request(url, headers={"User-Agent": "pydPiper/1.0"})
            with contextlib.closing(urllib.request.urlopen(req, timeout=timeout)) as resp:
                # Read line-by-line, limit to avoid large downloads
                for i, raw in enumerate(resp):
                    if i >= max_lines:
                        break
                    line = raw.decode("utf-8", errors="replace").strip()

                    # M3U: #EXTINF:-1,Some Name
                    if line.startswith("#EXTINF:"):
                        # Split once on comma
                        parts = line.split(",", 1)
                        if len(parts) == 2:
                            name = parts[1]
                            # your old code tried to strip stuff after ')'
                            # keep a gentle cleanup, but don't depend on ')'
                            name = re.sub(r".*\)\s*", "", name).strip()
                            return name or ""

                    # PLS style: Title1=Station Name
                    if line.startswith("Title1="):
                        name = line.split("Title1=", 1)[1].strip()
                        # your old code tried to split ':' and '('; keep minimal normalization
                        name = name.split("(")[0].strip()
                        return name or ""

        except Exception as e:
            logging.debug("webradioname(%s) failed: %s", url, e)

        logging.debug("Didn't find an appropriate header at %s", url)
        return ""

    def sendUpdate(self) -> None:
        """
        Compute delta vs previous state and send only changed fields.
        Always includes 'elapsed' and 'state' to keep downstream timers correct.
        (Kept original name for compatibility.)
        """
        md: Dict[str, Any] = {}

        for k, v in self.musicdata.items():
            if self.musicdata_prev.get(k) != v:
                md[k] = v

        if md:
            md["elapsed"] = self.musicdata.get("elapsed", -1)
            md["state"] = self.musicdata.get("state", "stop")
            self.dataqueue.put(md)
            self.musicdata_prev = self.musicdata.copy()

    # Keep your convenience converters, but tighten exceptions
    def intn(self, val: Any) -> int:
        return self._to_int(val)

    def booln(self, val: Any) -> bool:
        return self._to_bool(val)

    def floatn(self, val: Any) -> float:
        try:
            return float(val)
        except Exception:
            return 0.0

    def clear(self) -> None:
        self.musicdata = self.musicdata_init.copy()

    @abc.abstractmethod
    def run(self) -> None:
        """Start thread(s) to monitor music source (daemon threads)."""
        raise NotImplementedError
