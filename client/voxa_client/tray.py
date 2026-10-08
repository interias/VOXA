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
    label: str | Callable[[], str]  # a callable is read each time the menu opens
    action: Callable[[], None]
    default: bool = False  # triggered by a click on the icon
    enabled: Callable[[], bool] | None = None

    def text(self) -> str:
        return self.label if isinstance(self.label, str) else self.label()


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

        menu = pystray.Menu(*(self._item(pystray, entry) for entry in entries))
        self._icon = pystray.Icon("VOXA", logo_image(light), "VOXA", menu)

    @classmethod
    def _item(cls, pystray, entry: MenuEntry):
        text = entry.label if isinstance(entry.label, str) else (lambda _item: entry.text())
        options = {"default": entry.default}
        if entry.enabled is not None:
            options["enabled"] = lambda _item: entry.enabled()
        return pystray.MenuItem(text, cls._invoke(entry), **options)

    @staticmethod
    def _invoke(entry: MenuEntry):
        return lambda _icon, _item: entry.action()

    def refresh(self) -> None:
        """Re-read dynamic labels and enabled states (after a state change)."""
        try:
            self._icon.update_menu()
        except Exception:
            pass  # the icon may not run yet

    def run_detached(self) -> None:
        self._icon.run_detached()

    def set_title(self, title: str) -> None:
        """Tooltip of the icon."""
        try:
            self._icon.title = title
        except Exception:
            pass  # the icon may not run yet

    def notify(self, message: str) -> None:
        try:
            self._icon.notify(message, "VOXA")
        except Exception:
            pass  # notifications are a hint only

    def stop(self) -> None:
        self._icon.stop()
