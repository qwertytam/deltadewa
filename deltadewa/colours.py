"""To hold pallete for colours."""

from dataclasses import dataclass

# Single constants
# Reds - error / negative / bad
CLAYEY_RED = "#d73a49"

# Blues - neutral, informational, or background
RUSSIAN_BLUE = "#2196F3"
EARTH_BLUE = "#1f77b4"
MYSTIC_NAVY = "#2c3e50"

# Oranges - warnings / cautions / attention
CHILEAN_FIRE = "#f57c00"

# Neutrals - neutral / background
OFF_WHITE_GREY = "#f0f0f0"
SUPER_GREY = "#999999"


# Optional grouped palette
@dataclass(frozen=True)
class Palette:
    """To hold colours.

    Only the colours a chart reads are here (12a.2, #448): the rest had no
    reader once the matplotlib charts went (#312).
    """

    negative: str = CLAYEY_RED
    call: str = RUSSIAN_BLUE
    orange: str = CHILEAN_FIRE

    very_light_grey: str = OFF_WHITE_GREY
    medium_grey: str = SUPER_GREY

    medium_background: str = EARTH_BLUE
    dark_background: str = MYSTIC_NAVY


DEFAULT_PALETTE = Palette()
__all__ = [
    "DEFAULT_PALETTE",
    "Palette",
]
