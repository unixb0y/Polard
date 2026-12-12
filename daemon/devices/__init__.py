"""One class per PETLIBRO model. config.json names them by "type"."""
from .air import Air
from .polar import Polar

DEVICE_TYPES = {cls.TYPE: cls for cls in (Polar, Air)}
