"""The "send to" targets ROMarr ships, one module per device, frontend or emulator.

Each module defines ``TARGET``, an instance of a :class:`romarr.targets.base.Target`
subclass. The list is explicit rather than discovered from the folder, because
the Android app loads ROMarr from an asset bundle where folder listing is not
guaranteed; a module missing from ``MODULES`` is caught by the tests.
"""

MODULES: tuple[str, ...] = (
    "analogue_pocket",
    "attract_mode",
    "flycast",
    "hatari",
    "mame",
    "mister",
    "openmsx",
    "xemu",
)
