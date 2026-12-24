"""wwwdrive: agents drive the visible browser. Jev chooses an action; code executes it."""

from importlib.metadata import PackageNotFoundError, version

try:  # the wheel has metadata; a raw checkout may not
    __version__ = version("wwwdrive")
except PackageNotFoundError:  # pragma: no cover - development checkout
    __version__ = "0.0.0+unknown"
