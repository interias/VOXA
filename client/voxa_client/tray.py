"""Tray icon with the VOXA logo and a menu built from a list of entries.

Menu callbacks run on the pystray thread; the app hands them to Tk itself.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PIL import Image, ImageDraw

from .theme import palette

# Logo (DESIGN.md): five columns 4 px wide, 2 px apart, heights 10/18/26/18/12, radius 2.
LOGO_HEIGHTS = (10, 18, 26, 18, 12)
LOGO_BAR, LOGO_GAP, LOGO_BOX = 4, 2, 28


@dataclass(frozen=True)
class MenuEntry:
    label: str
    action: Callable[[], None]
    default: bool = False  # triggered by a click on the icon


def logo_image(light: bool, size: int = 64) -> Image.Image:
    """The five sound columns in the Stimmspektrum on a transparent square."""
    scale = size / LOGO_BOX
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    width = len(LOGO_HEIGHTS) * LOGO_BAR + (len(LOGO_HEIGHTS) - 1) * LOGO_GAP
    left = (LOGO_BOX - width) / 2
    for index, (height, colour) in enumerate(zip(LOGO_HEIGHTS, palette(light)["spectrum"])):
        x = left + index * (LOGO_BAR + LOGO_GAP)
        top = (LOGO_BOX - height) / 2
        draw.rounded_rectangle(
            [x * scale, top * scale, (x + LOGO_BAR) * scale - 1, (top + height) * scale - 1],
            radius=2 * scale, fill=colour,
        )
    return image


class Tray:
    def __init__(self, entries: list[MenuEntry], light: bool) -> None:
        import pystray

        menu = pystray.Menu(
            *(pystray.MenuItem(entry.label, self._invoke(entry), default=entry.default)
              for entry in entries)
        )
        self._icon = pystray.Icon("VOXA", logo_image(light), "VOXA", menu)

    @staticmethod
    def _invoke(entry: MenuEntry):
        return lambda _icon, _item: entry.action()

    def run_detached(self) -> None:
        self._icon.run_detached()

    def notify(self, message: str) -> None:
        try:
            self._icon.notify(message, "VOXA")
        except Exception:
            pass  # notifications are a hint only

    def stop(self) -> None:
        self._icon.stop()
