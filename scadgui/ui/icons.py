"""Iconos dibujados a partir de los trazos SVG del catálogo."""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from ..catalog import ICONS
from .style import c


@lru_cache(maxsize=256)
def icon(name: str, color: str = "#1B2230", size: int = 48, width: float = 1.6, fixed: bool = False) -> QIcon:
    """Icono del catálogo. El color se adapta al tema salvo con ``fixed`` (fondos que ya son oscuros)."""
    color = color if fixed else c(color, text=True)  # trazos finos: como letra, con brillo mínimo
    path = ICONS.get(name, ICONS["raw"])
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
           f'stroke="{color}" stroke-width="{width}" stroke-linecap="round" stroke-linejoin="round">'
           f'<path d="{path}"/></svg>')
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return QIcon(pix)


# Iconos de la barra del visor (siempre oscura): un cubo en isométrica con la cara de cada vista
# rellena, como el cubo de vistas de los programas de CAD, y una cota para medir.
_CUBE_FACES = {
    "top": "M12 3L20 7.5L12 12L4 7.5Z",
    "front": "M4 7.5L12 12L12 21L4 16.5Z",       # la cara -Y queda a la izquierda en la isométrica
    "right": "M12 12L20 7.5L20 16.5L12 21Z",     # la cara +X, a la derecha
}
VIEW_ICON = {"Isométrica": "iso", "Frontal": "front", "Superior": "top", "Derecha": "right"}
BAR_STROKE, BAR_ACCENT = "#FFFFFF", "#5BD3FF"


def _svg_icon(body: str, size: int = 48) -> QIcon:
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{body}</svg>'
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return QIcon(pix)


@lru_cache(maxsize=16)
def view_icon(kind: str) -> QIcon:
    """Icono de una vista de la barra del visor: "iso", "front", "top" o "right"."""
    faces = ("top", "front", "right") if kind == "iso" else (kind,)
    alpha = "0.55" if kind == "iso" else "0.85"
    fill = "".join(f'<path d="{_CUBE_FACES[f]}" fill="{BAR_ACCENT}" fill-opacity="{alpha}" stroke="none"/>'
                   for f in faces)
    outline = (f'<path d="M12 3L20 7.5V16.5L12 21L4 16.5V7.5Z M4 7.5L12 12L20 7.5 M12 12V21" fill="none" '
               f'stroke="{BAR_STROKE}" stroke-width="1.5" stroke-linejoin="round"/>')
    return _svg_icon(fill + outline)


@lru_cache(maxsize=4)
def measure_icon() -> QIcon:
    """Icono de medir: una cota con sus líneas de referencia y flechas, sobre un tramo resaltado."""
    body = (f'<path d="M4 15h16" stroke="{BAR_ACCENT}" stroke-width="2.4" stroke-linecap="round"/>'
            f'<path d="M4 5v13 M20 5v13 M4 9h16 M7 6.8L4 9L7 11.2 M17 6.8L20 9L17 11.2" fill="none" '
            f'stroke="{BAR_STROKE}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>')
    return _svg_icon(body)
