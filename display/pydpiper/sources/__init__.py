__all__ = ["musicdata_mpd"]

try:
    import musicdata_lms
except ImportError:
    pass

try:
    from . import musicdata_mpd, __all__
except ImportError:
    pass

try:
    import musicdata_spop
except ImportError:
    pass

try:
    import musicdata_rune
except ImportError:
    pass

try:
    from . import musicdata
except ImportError:
    pass

try:
    import kegdata
except ImportError:
    pass
