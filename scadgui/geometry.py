"""Geometría para el visor 3D (solo numpy, sin Qt).

* ``load_stl``: lee la malla final que exporta OpenSCAD.
* ``build_ghosts``: calcula en Python una malla aproximada de cada pieza del árbol
  (cubo, cilindro, extrusiones…) con sus transformaciones. Sirve para resaltar la
  selección al instante y para saber qué pieza hay bajo el ratón, sin volver a
  ejecutar OpenSCAD.
* ``feature_edges``: aristas vivas para dibujar el contorno como en FreeCAD.
* ``ray_hits`` / ``pick``: intersección rayo-triángulo (Möller–Trumbore).
"""

from __future__ import annotations

import math
import re
import struct
from typing import Optional

import numpy as np

from .library import CUBE_EDGE_KEYS
from .model import Document, Expr, Node, RawCode

Tris = np.ndarray  # (M, 3, 3)
EMPTY = np.zeros((0, 3, 3))

EXTRUDES = {"linear_extrude", "rotate_extrude"}


# --------------------------------------------------------------------------- STL

def load_stl(path: str) -> Tris:
    with open(path, "rb") as fh:
        data = fh.read()
    if len(data) >= 84:
        n = struct.unpack_from("<I", data, 80)[0]
        if len(data) == 84 + 50 * n:
            rec = np.dtype([("normal", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")])
            arr = np.frombuffer(data, dtype=rec, count=n, offset=84)
            return arr["v"].astype(np.float64)
    text = data.decode("ascii", errors="replace")
    nums = re.findall(r"vertex\s+(\S+)\s+(\S+)\s+(\S+)", text)
    if not nums:
        return EMPTY.copy()
    v = np.array(nums, dtype=np.float64)
    return v[: len(v) // 3 * 3].reshape(-1, 3, 3)


def bbox(tris: Tris):
    if tris is None or len(tris) == 0:
        return None
    pts = tris.reshape(-1, 3)
    return pts.min(axis=0), pts.max(axis=0)


def face_normals(tris: Tris) -> np.ndarray:
    n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    length = np.linalg.norm(n, axis=1, keepdims=True)
    length[length == 0] = 1
    return n / length


def auto_smooth_normals(tris: Tris, crease_angle_deg: float = 35.0) -> np.ndarray:
    """Normales por vértice (N, 3, 3) suavizando caras contiguas con ángulo < crease_angle_deg."""
    N = len(tris)
    if N == 0:
        return np.zeros((0, 3, 3), dtype=np.float64)
    fn = face_normals(tris)
    pts = tris.reshape(-1, 3)
    scale = max(float(np.abs(pts).max()), 1.0)
    keys = np.round(pts / (scale * 1e-7)).astype(np.int64)
    _, inverse = np.unique(keys, axis=0, return_inverse=True)
    cos_thresh = float(np.cos(np.radians(crease_angle_deg)))

    order = np.argsort(inverse)
    inv_sorted = inverse[order]
    face_ids_sorted = order // 3
    splits = np.flatnonzero(np.diff(inv_sorted)) + 1
    groups = np.split(np.arange(len(order)), splits)

    out = np.repeat(fn, 3, axis=0)
    for g in groups:
        if len(g) <= 1:
            continue
        g_faces = face_ids_sorted[g]
        g_fn = fn[g_faces]
        dots = g_fn @ g_fn.T
        mask = dots >= cos_thresh
        summed = mask @ g_fn
        slens = np.linalg.norm(summed, axis=1, keepdims=True)
        slens[slens == 0] = 1.0
        out[order[g]] = summed / slens
    return out.reshape(N, 3, 3)


def feature_edges(tris: Tris, angle_deg: float = 25.0) -> np.ndarray:
    """Segmentos (K, 2, 3) donde las caras forman un ángulo mayor que ``angle_deg`` o hay borde."""
    if len(tris) == 0:
        return np.zeros((0, 2, 3))
    pts = tris.reshape(-1, 3)
    scale = max(float(np.abs(pts).max()), 1.0)
    keys = np.round(pts / (scale * 1e-7)).astype(np.int64)
    _, index, inverse = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    inverse = inverse.reshape(-1)
    verts = pts[index]
    faces = inverse.reshape(-1, 3)
    normals = face_normals(tris)
    good = (faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])
    fid = np.nonzero(good)[0]
    f = faces[fid]
    edges = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    owner = np.concatenate([fid, fid, fid])
    edges.sort(axis=1)
    order = np.lexsort((edges[:, 1], edges[:, 0]))
    edges, owner = edges[order], owner[order]
    same_next = np.zeros(len(edges), dtype=bool)
    if len(edges) > 1:
        same_next[:-1] = np.all(edges[1:] == edges[:-1], axis=1)
    same_prev = np.zeros(len(edges), dtype=bool)
    same_prev[1:] = same_next[:-1]
    # pares de caras que comparten arista
    i = np.nonzero(same_next & ~same_prev)[0]
    dots = np.einsum("ij,ij->i", normals[owner[i]], normals[owner[i + 1]])
    sharp = i[dots < math.cos(math.radians(angle_deg))]
    border = np.nonzero(~same_next & ~same_prev)[0]
    sel = np.concatenate([sharp, border])
    return verts[edges[sel]]


def mesh_edges(tris: Tris) -> np.ndarray:
    """Todas las aristas de los triángulos, cada una una sola vez: segmentos (K, 2, 3).

    Para la vista alámbrica. Una arista compartida por dos caras se dibuja una vez, así que hay unas
    1,5 por triángulo en vez de 3.
    """
    if len(tris) == 0:
        return np.zeros((0, 2, 3))
    pts = tris.reshape(-1, 3)
    scale = max(float(np.abs(pts).max()), 1.0)
    keys = np.round(pts / (scale * 1e-7)).astype(np.int64)
    _, index, inverse = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    faces = inverse.reshape(-1, 3)
    edges = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    edges.sort(axis=1)
    edges = edges[edges[:, 0] != edges[:, 1]]               # caras degeneradas
    edges = np.unique(edges, axis=0)
    return pts[index][edges]


# Modos de visualización de la malla en el visor 3D: (clave, nombre que ve el usuario)
DISPLAY_MODES = (
    ("shaded", "Sombreado"),
    ("shaded_wire", "Sombreado con malla"),
    ("wireframe", "Alámbrica"),
    ("xray", "Rayos X"),
    ("hidden_line", "Sin líneas ocultas"),
)
XRAY_ALPHA = 0.28          # opacidad de las caras en rayos X


_STYLES = {
    "shaded": dict(faces=True, wire=False, outline=False, flat=False, xray=False),
    "shaded_wire": dict(faces=True, wire=True, outline=False, flat=False, xray=False),
    "wireframe": dict(faces=False, wire=True, outline=False, flat=False, xray=False),
    "xray": dict(faces=True, wire=False, outline=False, flat=False, xray=True),
    "hidden_line": dict(faces=True, wire=False, outline=True, flat=True, xray=False),
}


def display_style(mode: str) -> dict:
    """Qué dibuja cada modo (uno desconocido se dibuja sombreado).

    faces: caras visibles · wire: todas las aristas de los triángulos · outline: contornos
    forzados (aunque la casilla Aristas esté apagada) · flat: caras de un solo color, el del fondo
    (dibujo de líneas sin las ocultas) · xray: caras semitransparentes, sin tapar lo de detrás.
    """
    return dict(_STYLES.get(mode, _STYLES["shaded"]))


def next_display_mode(mode: str, step: int = 1) -> str:
    keys = [k for k, _ in DISPLAY_MODES]
    i = keys.index(mode) if mode in keys else 0
    return keys[(i + step) % len(keys)]


def xray_colors(colors: np.ndarray) -> np.ndarray:
    out = np.array(colors, dtype=np.float64, copy=True)
    if out.ndim == 3:
        out[:, :, 3] = XRAY_ALPHA
    else:
        out[:, 3] = XRAY_ALPHA
    return out


# --------------------------------------------------------------------------- rayos

def ray_hits(origin, direction, tris: Tris) -> np.ndarray:
    """Distancia t de cada triángulo al origen del rayo (inf si no lo toca)."""
    if len(tris) == 0:
        return np.zeros(0)
    o = np.asarray(origin, dtype=np.float64)
    d = np.asarray(direction, dtype=np.float64)
    v0 = tris[:, 0]
    e1 = tris[:, 1] - v0
    e2 = tris[:, 2] - v0
    p = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, p)
    with np.errstate(divide="ignore", invalid="ignore"):
        inv = 1.0 / det
        s = o - v0
        u = np.einsum("ij,ij->i", s, p) * inv
        q = np.cross(s, e1)
        v = (q @ d) * inv
        t = np.einsum("ij,ij->i", e2, q) * inv
        ok = (np.abs(det) > 1e-12) & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (t > 1e-9)
    return np.where(ok, t, np.inf)


class Picker:
    """Decide qué pieza está bajo el ratón.

    Primero busca el punto que se ve en la malla real; luego elige la pieza
    cuya malla aproximada pasa más cerca de ese punto. Así un clic en la pared
    de un agujero selecciona el cilindro que se restó.
    """

    def __init__(self, real: Optional[Tris], ghosts: dict):
        self.real = real if real is not None and len(real) else None
        ids, parts = [], []
        for nid, tris in ghosts.items():
            if len(tris):
                parts.append(tris)
                ids.append(np.full(len(tris), nid))
        self.ghost_tris = np.concatenate(parts) if parts else EMPTY
        self.ghost_ids = np.concatenate(ids) if ids else np.zeros(0, dtype=int)
        box = bbox(self.real if self.real is not None else self.ghost_tris)
        self.size = float(np.linalg.norm(box[1] - box[0])) if box else 1.0

    def surface_point(self, origin, direction):
        if self.real is None:
            return None
        t = ray_hits(origin, direction, self.real)
        if not len(t) or not np.isfinite(t.min()):
            return None
        return np.asarray(origin) + np.asarray(direction) * t.min()

    def pick(self, origin, direction) -> tuple[Optional[int], Optional[np.ndarray]]:
        d = np.asarray(direction, dtype=np.float64)
        d = d / np.linalg.norm(d)
        o = np.asarray(origin, dtype=np.float64)
        tg = ray_hits(o, d, self.ghost_tris)
        if self.real is not None:
            tr = ray_hits(o, d, self.real)
            if not len(tr) or not np.isfinite(tr.min()):
                return None, None
            t_real = tr.min()
            hit = o + d * t_real
            if not len(tg):
                return None, hit
            diff = np.abs(tg - t_real)
            k = int(np.argmin(diff))
            if np.isfinite(diff[k]) and diff[k] <= max(1e-3, 0.03 * self.size):
                return int(self.ghost_ids[k]), hit
            return None, hit
        if not len(tg) or not np.isfinite(tg.min()):
            return None, None
        k = int(np.argmin(tg))
        return int(self.ghost_ids[k]), o + d * tg[k]


# --------------------------------------------------------------------------- utilidades numéricas

def _num(v, default=None):
    if isinstance(v, bool) or v is None or isinstance(v, Expr):
        return default
    if isinstance(v, (int, float)):
        return float(v)
    return default


def _vec(v, n=3, default=0.0, fill=None):
    """Convierte número o lista a vector de n componentes; None si no es literal."""
    if isinstance(v, bool) or isinstance(v, Expr) or v is None:
        return None
    if isinstance(v, (int, float)):
        return [float(v)] * n if fill is None else [float(v)] + [fill] * (n - 1)
    if isinstance(v, list) and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v):
        out = [float(x) for x in v[:n]]
        return out + [default] * (n - len(out))
    return None


LIB_FN = 16   # los módulos de la biblioteca usan $fn > 0 ? $fn : 16 en sus círculos y hélices


def lib_fn(ctx: dict) -> int:
    """Resolución que toma un módulo de la biblioteca: el $fn que le llega o, sin él, LIB_FN."""
    fn = ctx.get("fn", 0) or 0
    return max(int(fn), 3) if fn > 0 else LIB_FN


def lib_ctx(ctx: dict) -> dict:
    """Contexto para girar un perfil como un rotate_extrude($fn = $fn > 0 ? $fn : 16) de la biblioteca."""
    return {**ctx, "fn": lib_fn(ctx)}


def helix_slices(turn: float, ctx: dict, minimum: int = 4) -> int:
    """Rebanadas de una extrusión con giro de la biblioteca: max(mín, ceil(|giro| · fn / 360))."""
    return max(minimum, int(math.ceil(abs(turn) * lib_fn(ctx) / 360 - 1e-9)))


def fragments(r: float, ctx: dict) -> int:
    """Misma fórmula que OpenSCAD (get_fragments_from_r)."""
    fn, fa, fs = ctx.get("fn", 0) or 0, ctx.get("fa", 12) or 12, ctx.get("fs", 2) or 2
    if r < 1e-9:
        return 3
    if fn > 0:
        return max(int(fn), 3)
    return int(math.ceil(max(min(360.0 / fa, r * 2 * math.pi / fs), 5)))


def _translate(v):
    m = np.eye(4)
    m[:3, 3] = v
    return m


def _rot_axis(axis, deg):
    a = np.asarray(axis, dtype=float)
    n = np.linalg.norm(a)
    if n == 0:
        return np.eye(4)
    x, y, z = a / n
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    C = 1 - c
    m = np.eye(4)
    m[:3, :3] = [[c + x * x * C, x * y * C - z * s, x * z * C + y * s],
                 [y * x * C + z * s, c + y * y * C, y * z * C - x * s],
                 [z * x * C - y * s, z * y * C + x * s, c + z * z * C]]
    return m


def node_matrix(node: Node, child_box=None) -> Optional[np.ndarray]:
    """Matriz 4×4 de una transformación; None si sus valores no son literales."""
    p = node.params
    k = node.kind
    if k == "translate":
        v = _vec(p.get("v", [0, 0, 0]))
        return None if v is None else _translate(v)
    if k == "rotate":
        a = p.get("a", 0)
        axis = p.get("v")
        if isinstance(a, list):
            r = _vec(a)
            if r is None:
                return None
            return _rot_axis([0, 0, 1], r[2]) @ _rot_axis([0, 1, 0], r[1]) @ _rot_axis([1, 0, 0], r[0])
        ang = _num(a)
        if ang is None:
            return None
        ax = _vec(axis) if axis is not None else [0, 0, 1]
        return None if ax is None else _rot_axis(ax, ang)
    if k == "scale":
        v = p.get("v", [1, 1, 1])
        s = _vec(v, default=1.0) if isinstance(v, list) else _vec(v)
        return None if s is None else np.diag([*s, 1.0])
    if k == "mirror":
        v = _vec(p.get("v", [1, 0, 0]))
        if v is None:
            return None
        n = np.asarray(v)
        if np.linalg.norm(n) == 0:
            return np.eye(4)
        n = n / np.linalg.norm(n)
        m = np.eye(4)
        m[:3, :3] -= 2 * np.outer(n, n)
        return m
    if k == "multmatrix":
        rows = p.get("m")
        if not isinstance(rows, list):
            return None
        m = np.eye(4)
        try:
            for i, row in enumerate(rows[:4]):
                for j, x in enumerate(row[:4]):
                    if isinstance(x, bool) or not isinstance(x, (int, float)):
                        return None
                    m[i, j] = x
        except TypeError:
            return None
        return m
    if k == "resize":
        size = _vec(p.get("newsize"))
        if size is None or child_box is None:
            return None
        lo, hi = child_box
        ext = hi - lo
        auto = p.get("auto", False)
        autos = auto if isinstance(auto, list) else [bool(auto)] * 3
        scales = [size[i] / ext[i] if size[i] > 0 and ext[i] > 0 else None for i in range(3)]
        known = [s for s in scales if s is not None]
        ref = max(known) if known else 1.0
        final = [s if s is not None else (ref if (i < len(autos) and autos[i]) else 1.0)
                 for i, s in enumerate(scales)]
        return np.diag([*final, 1.0])
    return np.eye(4)


ARRAYS = {"linear_array", "polar_array", "grid_array"}
MAX_PREVIEW_COPIES = 500  # el visor no dibuja más copias (OpenSCAD sí las calcula todas)


def _count(v) -> Optional[int]:
    n = _num(v)
    return None if n is None else max(1, int(n))


def array_matrices(node: Node) -> list:
    """Una matriz 4×4 por copia, como el for que escribe model.array_head.

    Si algún valor no es literal (una variable) solo se dibuja la primera copia.
    """
    p = node.params
    one = [np.eye(4)]
    if node.kind == "linear_array":
        n, step = _count(p.get("n")), _vec(p.get("step"))
        if n is None or step is None:
            return one
        return [_translate(np.multiply(i, step)) for i in range(min(n, MAX_PREVIEW_COPIES))]
    if node.kind == "polar_array":
        n, angle, axis = _count(p.get("n")), _num(p.get("angle")), _vec(p.get("axis"))
        if n is None or angle is None or axis is None:
            return one
        return [_rot_axis(axis, i * angle) for i in range(min(n, MAX_PREVIEW_COPIES))]
    if node.kind == "grid_array":
        nx, ny = _count(p.get("nx")), _count(p.get("ny"))
        sx, sy = _vec(p.get("step_x")), _vec(p.get("step_y"))
        if None in (nx, ny, sx, sy):
            return one
        cells = [(i, j) for i in range(nx) for j in range(ny)][:MAX_PREVIEW_COPIES]
        return [_translate(np.multiply(i, sx) + np.multiply(j, sy)) for i, j in cells]
    return one


def transform(tris: Tris, m: np.ndarray) -> Tris:
    if len(tris) == 0:
        return tris
    pts = tris.reshape(-1, 3) @ m[:3, :3].T + m[:3, 3]
    return pts.reshape(-1, 3, 3)


def transform2d(poly: np.ndarray, m: np.ndarray) -> np.ndarray:
    pts = np.column_stack([poly, np.zeros(len(poly))]) @ m[:3, :3].T + m[:3, 3]
    return pts[:, :2]


# --------------------------------------------------------------------------- polígonos

def _area(poly: np.ndarray) -> float:
    x, y = poly[:, 0], poly[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def triangulate(poly: np.ndarray) -> list[tuple[int, int, int]]:
    """Recorte de orejas para un polígono simple. Devuelve índices."""
    n = len(poly)
    if n < 3:
        return []
    idx = list(range(n))
    if _area(poly) < 0:
        idx.reverse()
    result = []

    def inside(p, a, b, c):
        d1 = (p[0] - b[0]) * (a[1] - b[1]) - (a[0] - b[0]) * (p[1] - b[1])
        d2 = (p[0] - c[0]) * (b[1] - c[1]) - (b[0] - c[0]) * (p[1] - c[1])
        d3 = (p[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (p[1] - a[1])
        neg = d1 < 0 or d2 < 0 or d3 < 0
        pos = d1 > 0 or d2 > 0 or d3 > 0
        return not (neg and pos)

    guard = 0
    while len(idx) > 3 and guard < n * n:
        guard += 1
        found = False
        for i in range(len(idx)):
            ia, ib, ic = idx[i - 1], idx[i], idx[(i + 1) % len(idx)]
            a, b, c = poly[ia], poly[ib], poly[ic]
            cross = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
            if cross <= 1e-12:
                continue
            if any(inside(poly[j], a, b, c) for j in idx if j not in (ia, ib, ic)):
                continue
            result.append((ia, ib, ic))
            idx.pop(i)
            found = True
            break
        if not found:
            break
    if len(idx) == 3:
        result.append(tuple(idx))
    elif len(idx) > 3:  # polígono raro: abanico de lo que queda
        result += [(idx[0], idx[i], idx[i + 1]) for i in range(1, len(idx) - 1)]
    return result


def flat_tris(poly: np.ndarray, z: float = 0.0) -> Tris:
    t = triangulate(poly)
    if not t:
        return EMPTY
    p3 = np.column_stack([poly, np.full(len(poly), z)])
    return p3[np.array(t)]


def circle_points(r: float, n: int) -> np.ndarray:
    a = np.arange(n) * 2 * math.pi / n
    return np.column_stack([r * np.cos(a), r * np.sin(a)])


def _quads(ring_a: np.ndarray, ring_b: np.ndarray, closed: bool = True, flip: bool = False) -> Tris:
    """Une dos anillos 3D con la misma cantidad de puntos.

    Cada cuadrilátero se parte en dos triángulos por una de sus diagonales; con flip se usa la
    otra. En una superficie retorcida el cuadrilátero no es plano y las dos diagonales dan formas
    algo distintas, así que ``twisted_prism`` usa la misma que OpenSCAD."""
    n = len(ring_a)
    count = n if closed else n - 1
    i = np.arange(count)
    j = (i + 1) % n
    if flip:
        t1 = np.stack([ring_a[i], ring_a[j], ring_b[i]], axis=1)
        t2 = np.stack([ring_a[j], ring_b[j], ring_b[i]], axis=1)
    else:
        t1 = np.stack([ring_a[i], ring_a[j], ring_b[j]], axis=1)
        t2 = np.stack([ring_a[i], ring_b[j], ring_b[i]], axis=1)
    return np.concatenate([t1, t2])


# --------------------------------------------------------------------------- primitivas

def cube(p) -> Optional[Tris]:
    s = _vec(p.get("size", 1))
    if s is None:
        return None
    lo = -np.array(s) / 2 if p.get("center") is True else np.zeros(3)
    x0, y0, z0 = lo
    x1, y1, z1 = lo + np.array(s)
    v = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                  [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]])
    f = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
         (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    return v[np.array(f)]


def sphere(p, ctx) -> Optional[Tris]:
    r = _num(p.get("r"))
    if p.get("d") is not None:
        d = _num(p.get("d"))
        r = d / 2 if d is not None else None
    if r is None:
        r = 1.0 if "r" not in p and "d" not in p else None
    if r is None:
        return None
    n = fragments(r, ctx)
    rings = (n + 1) // 2
    out = []
    ring_pts = []
    for i in range(rings):
        phi = math.pi * (i + 0.5) / rings
        ring_pts.append(np.column_stack([circle_points(r * math.sin(phi), n), np.full(n, r * math.cos(phi))]))
    for upper, lower in zip(ring_pts, ring_pts[1:]):
        out.append(_quads(lower, upper))
    top, bottom = ring_pts[0], ring_pts[-1]
    out.append(np.stack([np.repeat(top[:1], n - 2, 0), top[1:-1], top[2:]], axis=1))
    out.append(np.stack([np.repeat(bottom[:1], n - 2, 0), bottom[2:], bottom[1:-1]], axis=1))
    return np.concatenate(out)


def cylinder(p, ctx) -> Optional[Tris]:
    h = _num(p.get("h", 1))
    r = _num(p.get("r"), None)
    if p.get("d") is not None:
        d = _num(p.get("d"))
        r = d / 2 if d is not None else None
    if r is None:
        r = 1.0
    r1 = _num(p.get("r1"), None) if "r1" in p else (_num(p.get("d1")) / 2 if _num(p.get("d1")) is not None else r)
    r2 = _num(p.get("r2"), None) if "r2" in p else (_num(p.get("d2")) / 2 if _num(p.get("d2")) is not None else r)
    if h is None or r1 is None or r2 is None:
        return None
    z0 = -h / 2 if p.get("center") is True else 0.0
    n = fragments(max(r1, r2), ctx)
    b = np.column_stack([circle_points(r1, n), np.full(n, z0)])
    t = np.column_stack([circle_points(r2, n), np.full(n, z0 + h)])
    out = [_quads(b, t)]
    if r1 > 0:
        out.append(np.stack([np.repeat(b[:1], n - 2, 0), b[2:], b[1:-1]], axis=1))
    if r2 > 0:
        out.append(np.stack([np.repeat(t[:1], n - 2, 0), t[1:-1], t[2:]], axis=1))
    return np.concatenate(out)


def polyhedron(p) -> Optional[Tris]:
    pts, faces = p.get("points"), p.get("faces", p.get("triangles"))
    if not isinstance(pts, list) or not isinstance(faces, list):
        return None
    try:
        v = np.array(pts, dtype=float)
        out = []
        for f in faces:
            idx = [int(i) for i in f]
            out += [(idx[0], idx[k], idx[k + 1]) for k in range(1, len(idx) - 1)]
        return v[np.array(out)] if out else EMPTY
    except (ValueError, TypeError, IndexError):
        return None


def shape2d(node: Node, ctx) -> Optional[list]:
    """Polígonos 2D (lista de arrays Nx2) de un square/circle/polygon."""
    p = node.params
    if node.kind == "square":
        s = _vec(p.get("size", 1), 2)
        if s is None:
            return None
        lo = -np.array(s) / 2 if p.get("center") is True else np.zeros(2)
        x0, y0 = lo
        x1, y1 = lo + np.array(s)
        return [np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])]
    if node.kind == "circle":
        r = _num(p.get("r", 1))
        if p.get("d") is not None:
            d = _num(p.get("d"))
            r = d / 2 if d is not None else None
        return None if r is None else [circle_points(r, fragments(r, ctx))]
    if node.kind == "polygon":
        pts = p.get("points")
        if not isinstance(pts, list):
            return None
        try:
            v = np.array(pts, dtype=float)[:, :2]
        except (ValueError, TypeError, IndexError):
            return None
        paths = p.get("paths")
        if isinstance(paths, list) and paths and isinstance(paths[0], list):
            try:
                return [v[np.array([int(i) for i in paths[0]])]]
            except (ValueError, IndexError):
                return [v]
        return [v]
    return None


# --------------------------------------------------------------------------- aristas redondeadas

ROUNDABLE_KINDS = {"cube", "cube_edges", "cylinder", "cylinder_edges"}
_AXES = "xyz"


def _edge_frame(key: str):
    """Clave "x1y0" → (eje de la arista, eje u, lado u, eje v, lado v)."""
    u, su, v, sv = _AXES.index(key[0]), int(key[1]), _AXES.index(key[2]), int(key[3])
    axis = 3 - u - v
    return axis, u, su, v, sv


def _box_faces(size) -> list:
    sx, sy, sz = size
    v = np.array([[0, 0, 0], [sx, 0, 0], [sx, sy, 0], [0, sy, 0],
                  [0, 0, sz], [sx, 0, sz], [sx, sy, sz], [0, sy, sz]], dtype=float)
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    return [v[list(q)] for q in quads]


def _clip_convex(faces: list, n: np.ndarray, d: float) -> list:
    """Corta un poliedro convexo (caras en orden antihorario vistas desde fuera) por n·p <= d."""
    eps = 1e-9
    out, cut = [], []
    for poly in faces:
        dist = poly @ n - d
        if np.all(dist <= eps):
            out.append(poly)
            cut += [q for q, dq in zip(poly, dist) if abs(dq) <= eps]
            continue
        kept = []
        for i in range(len(poly)):
            a, b = poly[i], poly[(i + 1) % len(poly)]
            da, db = dist[i], dist[(i + 1) % len(poly)]
            if da <= eps:
                kept.append(a)
            if (da < -eps and db > eps) or (da > eps and db < -eps):
                q = a + (b - a) * (da / (da - db))
                kept.append(q)
                cut.append(q)
            elif abs(da) <= eps:
                cut.append(a)
        if len(kept) >= 3:
            out.append(np.array(kept))
    if len(cut) >= 3:
        pts = np.unique(np.round(np.array(cut), 9), axis=0)
        if len(pts) >= 3:
            c = pts.mean(axis=0)
            ref = np.array([1.0, 0, 0]) if abs(n[0]) < 0.9 else np.array([0, 1.0, 0])
            e1 = np.cross(n, ref)
            e1 /= np.linalg.norm(e1)
            e2 = np.cross(n, e1)
            ang = np.arctan2((pts - c) @ e2, (pts - c) @ e1)
            out.append(pts[np.argsort(ang)])
    return out


def _faces_to_tris(faces: list) -> Tris:
    tris = [np.stack([f[0], f[k], f[k + 1]]) for f in faces for k in range(1, len(f) - 1)]
    return np.array(tris) if tris else EMPTY


def _edge_value(p) -> tuple[Optional[float], bool]:
    """(radio o distancia, es chaflán) como lo interpreta el módulo: el chaflán manda."""
    ch = _num(p.get("chamfer", 0), None)
    ro = _num(p.get("rounding", 0), None)
    if ch is None or ro is None:
        return None, False
    return (ch, True) if ch > 0 else (ro, False)


def prism(poly: np.ndarray, h: float, z0: float = 0.0, shift: float = 0.0,
          scale: float = 1.0) -> Tris:
    """Polígono simple extruido a la altura h (caras hacia fuera).

    Con shift la cara de arriba va corrida esa distancia en X, o sea que el prisma sale sesgado
    (como un ``multmatrix`` de sesgo sobre el extruido). Al correrse todos los puntos lo mismo,
    las caras laterales siguen siendo planas y da igual por qué diagonal se partan. Con scale la
    cara de arriba sale a esa escala, como ``linear_extrude(scale = …)``; si la escala sale de
    barrer desde un vértice del eje, las caras también son planas."""
    if _area(poly) < 0:
        poly = poly[::-1]
    lo = np.column_stack([poly, np.full(len(poly), z0)])
    hi = np.column_stack([poly * scale + [shift, 0], np.full(len(poly), z0 + h)])
    parts = [_quads(lo, hi)]
    tri = triangulate(poly)
    if tri:
        idx = np.array(tri)
        parts += [lo[idx][:, ::-1], hi[idx]]
    return np.concatenate(parts)


def annular_prism(outer: np.ndarray, hole: np.ndarray, h: float, z0: float = 0.0) -> Tris:
    """Corona extruida: ``outer`` con el hueco ``hole``, los dos antihorarios y en estrella respecto
    al origen. La tapa se teje avanzando por ángulo entre los dos contornos."""
    def turn(ring):
        ang = np.arctan2(ring[:, 1], ring[:, 0]) % (2 * math.pi)
        first = int(np.argmin(ang))
        return np.roll(ring, -first, axis=0), np.roll(ang, -first)

    a, aa = turn(outer)
    b, ab = turn(hole)
    i = j = 0
    na, nb = len(a), len(b)
    cap = []
    while i < na or j < nb:
        next_a = aa[i + 1] if i + 1 < na else aa[0] + 2 * math.pi
        next_b = ab[j + 1] if j + 1 < nb else ab[0] + 2 * math.pi
        if j >= nb or (i < na and next_a <= next_b):
            cap.append((a[i % na], a[(i + 1) % na], b[j % nb]))
            i += 1
        else:
            cap.append((b[j % nb], a[i % na], b[(j + 1) % nb]))
            j += 1
    flat = np.array(cap)

    def at(ring, z):
        return np.column_stack([ring, np.full(len(ring), z)])

    def lid(z):
        return np.concatenate([flat, np.full((len(flat), 3, 1), z)], axis=2)

    return np.concatenate([_quads(at(a, z0), at(a, z0 + h)), _quads(at(b[::-1], z0), at(b[::-1], z0 + h)),
                           lid(z0)[:, ::-1], lid(z0 + h)])


def twisted_prism(poly: np.ndarray, h: float, z0: float = 0.0, turn: float = 0.0,
                  slices: int = 8) -> Tris:
    """Polígono extruido girando con la altura, como ``linear_extrude(twist = …)``.

    turn: giro total en grados, positivo en sentido antihorario (al contrario que el ``twist`` de
    OpenSCAD, que gira en sentido horario)."""
    if _area(poly) < 0:
        poly = poly[::-1]
    n = max(1, int(slices))
    rings = []
    for k in range(n + 1):
        a = math.radians(turn * k / n)
        ca, sa = math.cos(a), math.sin(a)
        xy = np.column_stack([poly[:, 0] * ca - poly[:, 1] * sa, poly[:, 0] * sa + poly[:, 1] * ca])
        rings.append(np.column_stack([xy, np.full(len(poly), z0 + h * k / n)]))
    # Al retorcerse, las caras laterales no son planas y cada diagonal da una forma algo distinta.
    # Esta es la que usa OpenSCAD (la del lado hacia el que gira), así que la vista aproximada sale
    # con el mismo volumen que el modelo de verdad.
    parts = [_quads(rings[k], rings[k + 1], flip=turn >= 0) for k in range(n)]
    tri = triangulate(poly)
    if tri:
        idx = np.array(tri)
        parts += [rings[0][idx][:, ::-1], rings[-1][idx]]
    return np.concatenate(parts)


def spur_gear(p) -> Optional[Tris]:
    """Engranaje recto (vista aproximada: sin el agujero, que lo hace OpenSCAD)."""
    from . import gears
    mod, z = _num(p.get("mod", 1)), _num(p.get("teeth", 20))
    t, pa = _num(p.get("thickness", 5)), _num(p.get("pressure_angle", 20))
    if None in (mod, z, t, pa) or mod <= 0 or t <= 0:
        return None
    poly = gears.polygon(mod, int(z), pa, _num(p.get("backlash", 0), 0.0) or 0.0)
    return prism(poly, t, -t / 2 if p.get("center") is True else 0.0)


def helical_gear(p, ctx=None) -> Optional[Tris]:
    """Engranaje helicoidal (vista aproximada: sin el agujero, que lo hace OpenSCAD)."""
    from . import gears
    mod, z = _num(p.get("mod", 1)), _num(p.get("teeth", 20))
    t, ha = _num(p.get("thickness", 10)), _num(p.get("helix_angle", 20))
    pa = _num(p.get("pressure_angle", 20))
    if None in (mod, z, t, ha, pa) or mod <= 0 or t <= 0 or not -89 < ha < 89:
        return None
    poly = gears.helical_polygon(mod, int(z), ha, pa, _num(p.get("backlash", 0), 0.0) or 0.0)
    turn = gears.helix_twist(mod, int(z), ha, t)
    if p.get("left_hand") is True:
        turn = -turn
    return twisted_prism(poly, t, -t / 2 if p.get("center") is True else 0.0, turn,
                         helix_slices(turn, ctx or {}))


def _mirror_z(tris: Tris) -> Tris:
    """Refleja un conjunto de triángulos en el plano Z = 0, invirtiendo también el orden de sus
    vértices para que las caras sigan mirando hacia fuera (como un ``mirror`` de OpenSCAD)."""
    out = tris.copy()
    out[:, :, 2] *= -1
    return out[:, ::-1, :]


def herringbone_gear(p, ctx=None) -> Optional[Tris]:
    """Engranaje espina de pescado (vista aproximada: sin el agujero, que lo hace OpenSCAD).

    Dos mitades helicoidales de mano contraria que se juntan en fase (el mismo perfil, sin
    girar) en el plano central, con una ranura opcional (groove) entre ellas."""
    from . import gears
    mod, z = _num(p.get("mod", 1)), _num(p.get("teeth", 20))
    t, ha = _num(p.get("thickness", 10)), _num(p.get("helix_angle", 20))
    pa = _num(p.get("pressure_angle", 20))
    groove = _num(p.get("groove", 0), 0.0) or 0.0
    if None in (mod, z, t, ha, pa) or mod <= 0 or t <= 0 or not -89 < ha < 89 or groove < 0:
        return None
    half_b = (t - groove) / 2
    if half_b <= 0:
        return None
    poly = gears.helical_polygon(mod, int(z), ha, pa, _num(p.get("backlash", 0), 0.0) or 0.0)
    turn = gears.helix_twist(mod, int(z), ha, half_b)
    if p.get("left_hand") is True:
        turn = -turn
    slices = helix_slices(turn, ctx or {})
    # Una mitad sin girar en su propia base (z = 0) y girada "turn" en su otro extremo; la otra
    # mitad es la misma pero reflejada, así las dos coinciden en el plano central (ninguna hay
    # giro ahí) y se van cada una a su lado, de mano contraria.
    half_mesh = twisted_prism(poly, half_b, 0.0, -turn, slices)
    lower = _mirror_z(half_mesh)
    lower[:, :, 2] += half_b
    upper = half_mesh.copy()
    upper[:, :, 2] += half_b + groove
    mesh = np.concatenate([lower, upper])
    mesh[:, :, 2] += -t / 2 if p.get("center") is True else 0.0
    return mesh


def worm(p) -> Optional[Tris]:
    """Tornillo sin fin (vista aproximada: sin el agujero, que lo hace OpenSCAD)."""
    from . import gears
    mod, starts = _num(p.get("mod", 2)), _num(p.get("starts", 1))
    diam, length = _num(p.get("diam", 20)), _num(p.get("length", 30))
    pa = _num(p.get("pressure_angle", 20))
    if None in (mod, starts, diam, length, pa) or mod <= 0 or starts < 1 or diam <= 0 or length <= 0:
        return None
    fn_val = _num(p.get("$fn", 16)) or 16
    poly = gears.worm_polygon(mod, int(starts), diam, pa, fn=int(fn_val))
    turn = gears.worm_twist(mod, int(starts), length)
    if p.get("left_hand") is True:
        turn = -turn
    return twisted_prism(poly, length, -length / 2 if p.get("center") is True else 0.0, turn,
                         max(16, int(math.ceil(abs(turn) / 4))))


def worm_gear(p) -> Optional[Tris]:
    """Rueda corona de un tornillo sin fin (vista aproximada, sin agujero ni garganta tallada:
    la garganta exacta -- intersección con el toro que envuelve al sinfín -- la hace OpenSCAD;
    aquí basta con el diente recto para que la vista previa dé una idea del tamaño y la hélice)."""
    from . import gears
    mod, z = _num(p.get("mod", 2)), _num(p.get("teeth", 30))
    wd, ws = _num(p.get("worm_diam", 20)), _num(p.get("worm_starts", 1))
    t, pa = _num(p.get("thickness", 10)), _num(p.get("pressure_angle", 20))
    if None in (mod, z, wd, ws, t, pa) or mod <= 0 or z < 3 or wd <= 0 or ws < 1 or t <= 0:
        return None
    poly = gears.worm_gear_polygon(mod, int(z), wd, int(ws), pa, _num(p.get("backlash", 0), 0.0) or 0.0)
    turn = gears.worm_gear_twist(mod, int(z), wd, int(ws), t)
    if p.get("left_hand") is True:
        turn = -turn
    return twisted_prism(poly, t, -t / 2 if p.get("center") is True else 0.0, turn,
                         max(8, int(math.ceil(abs(turn) / 2))))

def bevel_gear(p) -> Optional[Tris]:
    """Engranaje cónico recto (vista aproximada: sin el agujero, que lo hace OpenSCAD).

    Es el perfil de la cara trasera barrido hacia el vértice, que está en el origen: la cara
    delantera es el mismo perfil a escala. Como cada punto y su copia quedan alineados con el
    vértice, las caras laterales son planas y la malla sale igual que la de OpenSCAD."""
    from . import gears
    mod, z = _num(p.get("mod", 1)), _num(p.get("teeth", 20))
    zm, sigma = _num(p.get("mate_teeth", 20)), _num(p.get("shaft_angle", 90))
    face, pa = _num(p.get("face_width", 4)), _num(p.get("pressure_angle", 20))
    if None in (mod, z, zm, sigma, face, pa) or mod <= 0 or z < 3 or zm < 3 or not 1 < sigma < 179:
        return None
    d = gears.bevel_dims(mod, int(z), int(zm), sigma, pa, face)
    if d["face_angle"] >= 89.5 or d["root_angle"] <= 0.5 or d["outer_z"] <= 0:
        return None
    outer_z = d["outer_z"]
    cos_g = math.cos(math.radians(d["gamma"]))
    inner_z = outer_z - min(max(0.01, face), outer_z / cos_g * 0.95) * cos_g
    poly = gears.bevel_polygon(mod, int(z), int(zm), sigma, pa, _num(p.get("backlash", 0), 0.0) or 0.0)
    k = inner_z / outer_z
    return prism(poly * k, outer_z - inner_z, inner_z, scale=1 / k)


def pulley(p, ctx=None) -> Optional[Tris]:
    """Polea dentada (vista aproximada: sin el agujero, que lo hace OpenSCAD)."""
    from . import gears
    section = p.get("section", "XL")
    z, w = _num(p.get("teeth", 20)), _num(p.get("width", 6))
    if section not in gears.PULLEY_SECTIONS or None in (z, w) or w <= 0 or z < 3:
        return None
    zz = int(z)
    flange = p.get("flange", "ninguna")
    fh = max(0.0, _num(p.get("flange_height", 1.5), 0.0) or 0.0)
    bot = fh if flange in ("inferior", "ambas") else 0.0
    top = fh if flange in ("superior", "ambas") else 0.0
    poly = gears.pulley_polygon(section, zz)
    d = gears.pulley_dims(section, zz)
    total = bot + w + top
    z0 = -total / 2 if p.get("center") is True else 0.0
    parts = [prism(poly, w, z0 + bot)]
    if bot > 0 or top > 0:
        n = lib_fn(ctx or {})                  # fn_c del módulo
        a = np.linspace(0, 2 * math.pi, n, endpoint=False)
        ring = np.column_stack([np.cos(a), np.sin(a)]) * (d["outer_d"] / 2 + fh)
        if bot > 0:
            parts.append(prism(ring, bot, z0))
        if top > 0:
            parts.append(prism(ring, top, z0 + bot + w))
    return np.concatenate(parts)


def spline(p, ctx) -> Optional[Tris]:
    """Estriado de evolvente: el eje es un prisma y el cubo, una corona con el hueco estriado."""
    from . import gears
    mod, z, length = _num(p.get("mod", 1)), _num(p.get("teeth", 20)), _num(p.get("length", 20))
    pa, es = _num(p.get("pressure_angle", 30)), _num(p.get("clearance", 0), 0.0)
    hub = _num(p.get("hub_d", 0), 0.0)
    if None in (mod, z, length, pa, es, hub) or mod <= 0 or length <= 0 or z < 3 or not 0 < pa < 90:
        return None
    fillet, internal = p.get("fillet_root") is True, p.get("internal") is True
    z0 = -length / 2 if p.get("center") is True else 0.0
    poly = gears.spline_polygon(mod, int(z), pa, fillet, internal, es)
    if not internal:
        return prism(poly, length, z0)
    d = gears.spline_dims(mod, int(z), pa, fillet, 0.0, hub)
    if d["hub_d"] <= d["major_i"]:
        return None                                  # el hueco se sale del cubo: no hay pieza
    return annular_prism(circle_points(d["hub_d"] / 2, fragments(d["hub_d"] / 2, ctx)), poly, length, z0)


def v_pulley(p, ctx) -> Optional[Tris]:
    """Polea trapecial para correa en V (vista aproximada: sin el agujero, que lo hace
    OpenSCAD). Pieza axisimétrica: se gira el perfil con revolve()."""
    from . import gears
    section = p.get("section", "A")
    d, g = _num(p.get("datum_d", 80)), _num(p.get("grooves", 1))
    if section not in gears.V_BELT_SECTIONS or None in (d, g) or d <= 0 or g < 1:
        return None
    ng = int(g)
    prof = gears.v_pulley_profile(section, d, ng)
    width = gears.v_pulley_dims(section, d, ng)["face_width"]
    if p.get("center") is True:
        prof = prof.copy()
        prof[:, 1] -= width / 2
    return revolve(prof, lib_ctx(ctx))


def cam(p) -> Optional[Tris]:
    """Leva de disco (vista aproximada: sin el agujero, que lo hace OpenSCAD). Perfil extruido
    recto, sin necesidad de ctx (su resolución es propia, en grados por punto, no $fn)."""
    from . import gears
    base_d, lift = _num(p.get("base_d", 40)), _num(p.get("lift", 10))
    rise, dwell = _num(p.get("rise_angle", 90)), _num(p.get("dwell_angle", 0), 0.0)
    fall, t = _num(p.get("fall_angle", 90)), _num(p.get("thickness", 8))
    motion = p.get("motion", "cicloidal")
    if (motion not in gears.CAM_MOTIONS or None in (base_d, lift, rise, dwell, fall, t)
            or base_d <= 0 or t <= 0 or lift < 0 or rise <= 0 or fall <= 0):
        return None
    poly = gears.cam_polygon(base_d, lift, rise, dwell, fall, motion)
    z0 = -t / 2 if p.get("center") is True else 0.0
    return prism(poly, t, z0)


def pipe_flange(p, ctx) -> Optional[Tris]:
    """Brida: el perfil de flanges.flange_profile girado (vista aproximada: sin los agujeros de
    los tornillos, que los hace OpenSCAD)."""
    from . import flanges
    vals = [_num(p.get(k, 0), 0.0) for k in ("od", "thickness", "face_h", "hub_d", "length", "bore")]
    if None in vals or vals[0] <= 0 or vals[1] <= 0:
        return None
    prof = np.array(flanges.flange_profile(p), dtype=float)
    if p.get("center") is True:
        prof[:, 1] -= prof[:, 1].max() / 2
    return revolve(prof, lib_ctx(ctx))


def concave_fillet(p, ctx) -> Optional[Tris]:
    """Tramo de filete cóncavo: la sección de fillets.section extruida a lo largo de X."""
    from . import fillets
    r, length = _num(p.get("r", 2)), _num(p.get("length", 20))
    e = _num(p.get("overlap", fillets.OVERLAP), fillets.OVERLAP)
    if None in (r, length, e) or r <= 0 or length <= 0:
        return None
    mesh = prism(fillets.section(r, ctx.get("fn", 0), e), length)
    return mesh[:, :, [2, 0, 1]]                     # (u, v, h) -> (x = h, y = u, z = v)


def concave_corner(p, ctx) -> Optional[Tris]:
    """Esquina de bola: el mismo poliedro que escribe el módulo."""
    from . import fillets
    r = _num(p.get("r", 2))
    e = _num(p.get("overlap", fillets.OVERLAP), fillets.OVERLAP)
    if None in (r, e) or r <= 0:
        return None
    pts, faces = fillets.corner_mesh(r, ctx.get("fn", 0), e)
    return np.array([[pts[f[0]], pts[b], pts[c]] for f in faces for b, c in zip(f[1:-1], f[2:])])


def concave_wrap(p, ctx) -> Optional[Tris]:
    """Vuelta de 90°: la sección girada alrededor de Z, como rotate_extrude(angle = 90)."""
    from . import fillets
    r = _num(p.get("r", 2))
    e = _num(p.get("overlap", fillets.OVERLAP), fillets.OVERLAP)
    inner = _num(p.get("inner", 0), 0.0)
    if None in (r, e, inner) or r <= 0 or inner < 0:
        return None
    return revolve(fillets.wrap_section(r, ctx.get("fn", 0), e, inner), lib_ctx(ctx), 90.0)


def camshaft_main_shaft(p, ctx) -> Optional[Tris]:
    """Eje del árbol de levas: cilindro de z = 0 a z = length."""
    length, d = _num(p.get("length", 250)), _num(p.get("d", 25))
    if None in (length, d) or length <= 0 or d <= 0:
        return None
    return revolve(np.array([[0, 0], [d / 2, 0], [d / 2, length], [0, length]], dtype=float), lib_ctx(ctx))


def cam_lobe(p) -> Optional[Tris]:
    """Lóbulo del árbol de levas: el perfil de gears.lobe_polygon extruido a lo largo de Z."""
    from . import gears
    keys = (("base_r", 15), ("lift", 8), ("width", 12), ("rise_angle", 110), ("dwell_angle", 20),
            ("fall_angle", 110), ("angle", 0), ("position", 20), ("step", 1))
    vals = [_num(p.get(k, v)) for k, v in keys]
    motion, profile = p.get("motion", "cicloidal"), p.get("profile", "ley")
    nose_r = _num(p.get("nose_r", 0))
    if None in vals or nose_r is None or motion not in gears.CAM_MOTIONS or profile not in gears.LOBE_PROFILES:
        return None
    base_r, lift, width, rise, dwell, fall, angle, position, step = vals
    if base_r <= 0 or width <= 0 or lift < 0:
        return None
    poly = gears.lobe_polygon(base_r, lift, rise, dwell, fall, motion, angle, step, profile, nose_r)
    return prism(poly, width, position - width / 2)


def camshaft_bearing(p, ctx) -> Optional[Tris]:
    """Muñón de apoyo del árbol de levas: cilindro centrado en position."""
    d, width = _num(p.get("d", 28)), _num(p.get("width", 15))
    pos = _num(p.get("position", 0))
    if None in (d, width, pos) or d <= 0 or width <= 0:
        return None
    z0 = pos - width / 2
    return revolve(np.array([[0, z0], [d / 2, z0], [d / 2, z0 + width], [0, z0 + width]], dtype=float), ctx)


def camshaft_end(p, ctx) -> Optional[Tris]:
    """Extremo del árbol de levas."""
    end_type = p.get("end_type", "liso")
    pos = _num(p.get("position", 0)) or 0.0
    if end_type == "plato":
        fd, ft = _num(p.get("flange_d", 60)), _num(p.get("flange_t", 8))
        if None in (fd, ft) or fd <= 0 or ft <= 0:
            return None
        return revolve(np.array([[0, pos], [fd / 2, pos], [fd / 2, pos + ft], [0, pos + ft]], dtype=float), ctx)
    if end_type == "estriado":
        from . import gears
        mod = _num(p.get("spline_mod", 1.0)) or 1.0
        teeth = int(_num(p.get("spline_teeth", 16)) or 16)
        length = _num(p.get("length", 25)) or 25.0
        poly = gears.spline_polygon(mod, teeth, internal=False)
        return prism(poly, length, pos)
    d, length = _num(p.get("d", 20)), _num(p.get("length", 25))
    if None in (d, length) or d <= 0 or length <= 0:
        return None
    return revolve(np.array([[0, pos], [d / 2, pos], [d / 2, pos + length], [0, pos + length]], dtype=float), ctx)


def rack(p) -> Optional[Tris]:
    """Cremallera, recta o helicoidal (el dentado inclinado sale sesgando el prisma)."""
    from . import gears
    mod, z = _num(p.get("mod", 1)), _num(p.get("teeth", 10))
    t, pa = _num(p.get("thickness", 5)), _num(p.get("pressure_angle", 20))
    base, psi = _num(p.get("base", 5), 0.0), _num(p.get("helix_angle", 0), 0.0)
    if None in (mod, z, t, pa, base, psi) or mod <= 0 or t <= 0 or z < 1 or not -89 < psi < 89:
        return None
    poly = gears.rack_polygon(mod, int(z), pa, _num(p.get("backlash", 0), 0.0) or 0.0, base, psi)
    shift = gears.rack_shear(psi) * t * (-1 if p.get("left_hand") is True else 1)
    return prism(poly, t, -t / 2 if p.get("center") is True else 0.0, shift)


def cube_edges(p, ctx) -> Optional[Tris]:
    """Malla de cube_edges: la caja cortada por planos.

    Las aristas salen igual que en el módulo de OpenSCAD (cada tramo del arco es un plano). Donde
    se juntan tres aristas redondeadas, el módulo pone un octante de esfera; aquí se aproxima con
    unos cuantos planos tangentes, suficiente para la vista y para elegir con el ratón.
    """
    s = _vec(p.get("size", 1))
    keys = p.get("edges", [])
    value, chamfer = _edge_value(p)
    if s is None or value is None or not isinstance(keys, list):
        return None
    keys = [k for k in keys if isinstance(k, str) and len(k) == 4 and k[0] in _AXES and k[2] in _AXES]
    r = min(value, min(s) / 2 * 0.9999)  # como el módulo
    faces = _box_faces(s)
    if r > 1e-9:
        # Los mismos tramos que el módulo: cada tramo del arco es un plano por dos vértices del círculo.
        k_planes = max(1, int(math.ceil(fragments(r, ctx) / 4)))
        inset = r * math.cos(math.pi / (4 * k_planes))
        for key in keys:
            axis, u, su, v, sv = _edge_frame(key)
            eu, ev = np.eye(3)[u], np.eye(3)[v]
            sign_u, sign_v = (1 if su else -1), (1 if sv else -1)
            U, V = su * s[u], sv * s[v]
            if chamfer:
                n = (sign_u * eu + sign_v * ev) / math.sqrt(2)
                faces = _clip_convex(faces, n, (sign_u * U + sign_v * V - r) / math.sqrt(2))
                continue
            for i in range(k_planes):
                th = (i + 0.5) / k_planes * math.pi / 2
                c, sn = math.cos(th), math.sin(th)
                n = sign_u * c * eu + sign_v * sn * ev
                faces = _clip_convex(faces, n, sign_u * c * U + sign_v * sn * V - r * c - r * sn + inset)
        if not chamfer:
            k_sphere = min(k_planes, 4)
            for i, j, k in np.ndindex(2, 2, 2):
                if not {f"x{i}y{j}", f"y{j}z{k}", f"x{i}z{k}"} <= set(keys):
                    continue
                sign = np.array([1 if i else -1, 1 if j else -1, 1 if k else -1], dtype=float)
                center = np.array([i, j, k]) * s - sign * r
                for a, b in np.ndindex(k_sphere, k_sphere):
                    az = (a + 0.5) / k_sphere * math.pi / 2
                    el = (b + 0.5) / k_sphere * math.pi / 2
                    n = sign * np.array([math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)])
                    faces = _clip_convex(faces, n, float(n @ center) + r)
    tris = _faces_to_tris(faces)
    if p.get("center") is True:
        tris = tris - np.array(s) / 2
    return tris


def _cylinder_edges_profile(h: float, r: float, b: float, t: float, chamfer: bool, ctx) -> np.ndarray:
    pts = [(0.0, 0.0)]

    def arc(cx, cy, rad, a0, a1):
        n = max(2, int(math.ceil(fragments(rad, ctx) / 4)))
        return [(cx + rad * math.cos(math.radians(a0 + (a1 - a0) * k / n)),
                 cy + rad * math.sin(math.radians(a0 + (a1 - a0) * k / n))) for k in range(n + 1)]
    if b > 0:
        pts += [(r - b, 0.0), (r, b)] if chamfer else arc(r - b, b, b, -90, 0)
    else:
        pts.append((r, 0.0))
    if t > 0:
        pts += [(r, h - t), (r - t, h)] if chamfer else arc(r - t, h - t, t, 0, 90)
    else:
        pts.append((r, h))
    pts.append((0.0, h))
    clean = [pts[0]]
    for q in pts[1:]:
        if abs(q[0] - clean[-1][0]) > 1e-9 or abs(q[1] - clean[-1][1]) > 1e-9:
            clean.append(q)
    return np.array(clean)


def cylinder_edges(p, ctx) -> Optional[Tris]:
    h, r = _num(p.get("h", 10)), _num(p.get("r", 5))
    keys = p.get("edges", [])
    value, chamfer = _edge_value(p)
    if h is None or r is None or value is None or not isinstance(keys, list) or h <= 0 or r <= 0:
        return None
    c = min(value, r, h / 2)
    b = c if "bottom" in keys else 0.0
    t = c if "top" in keys else 0.0
    tris = revolve(_cylinder_edges_profile(h, r, b, t, chamfer, ctx), ctx)
    return tris - [0, 0, h / 2] if p.get("center") is True else tris


def _local_edges(node: Node, ctx) -> list:
    """Aristas elegibles de una primitiva: (clave, polilínea Nx3) en coordenadas locales."""
    p = node.params
    if node.kind in ("cube", "cube_edges"):
        s = _vec(p.get("size", 1))
        if s is None:
            return []
        lo = -np.array(s) / 2 if p.get("center") is True else np.zeros(3)
        out = []
        for key in CUBE_EDGE_KEYS:
            axis, u, su, v, sv = _edge_frame(key)
            a = np.zeros(3)
            a[u], a[v] = su * s[u], sv * s[v]
            b = a.copy()
            b[axis] = s[axis]
            out.append((key, np.array([a, b]) + lo))
        return out
    if node.kind == "cylinder" and any(k in p for k in ("r1", "r2", "d1", "d2")):
        return []
    h = _num(p.get("h", 1))
    r = _num(p.get("r"), None)
    if "r" not in p and p.get("d") is not None:
        d = _num(p.get("d"))
        r = d / 2 if d is not None else None
    if "r" not in p and "d" not in p:
        r = 1.0
    if h is None or r is None:
        return []
    z0 = -h / 2 if p.get("center") is True else 0.0
    ring = circle_points(r, fragments(r, ctx))
    ring = np.vstack([ring, ring[:1]])
    return [("bottom", np.column_stack([ring, np.full(len(ring), z0)])),
            ("top", np.column_stack([ring, np.full(len(ring), z0 + h)]))]


_PASS_THROUGH = {"union", "difference", "intersection", "group", "color", "render"}
_TRANSFORMS = {"translate", "rotate", "scale", "mirror", "multmatrix"}


def pickable_edges(doc: Document) -> list:
    """Aristas que se pueden elegir en el visor: (id del nodo, clave, polilínea Nx3 del mundo).

    Solo las de cube y cylinder (y sus versiones redondeadas) que no estén dentro de una
    extrusión, hull, minkowski, resize... ni con valores que no sean literales. Una pieza dentro
    de una matriz da una polilínea por copia, todas con la misma clave.
    """
    out = []
    ctx0 = {"fn": doc.fn or 0, "fa": 12, "fs": 2}

    def rec(node, mats, ctx):
        if not isinstance(node, Node) or node.modifier == "*":
            return
        ctx = _ctx(ctx, node)
        k = node.kind
        if k in ROUNDABLE_KINDS:
            for key, local in _local_edges(node, ctx):
                for m in mats:
                    out.append((node.id, key, local @ m[:3, :3].T + m[:3, 3]))
            return
        if k in _TRANSFORMS:
            m = node_matrix(node)
            if m is None:
                return
            mats = [w @ m for w in mats]
        elif k in ARRAYS:
            mats = [w @ a for w in mats for a in array_matrices(node)]
        elif k not in _PASS_THROUGH:
            return
        for c in node.children:
            rec(c, mats, ctx)

    for n in doc.children:
        rec(n, [np.eye(4)], ctx0)
    return out


def pick_edge(edges: list, origin, direction, max_angle: float, occluders: Optional[Tris] = None,
              ) -> Optional[int]:
    """Índice de la arista bajo el ratón (o None).

    Candidatas: las que pasan a menos de ``max_angle`` radianes del rayo (unos píxeles) y no
    están tapadas por la malla ``occluders``. De ellas gana la más cercana a la cámara: al mirar
    desde arriba junto al borde de una cara, la arista de arriba y no la de abajo, que se ve
    rozando la pared.
    """
    if not edges:
        return None
    o = np.asarray(origin, dtype=float)
    d = np.asarray(direction, dtype=float)
    d = d / np.linalg.norm(d)
    p0 = np.concatenate([e[2][:-1] for e in edges])
    p1 = np.concatenate([e[2][1:] for e in edges])
    owner = np.concatenate([np.full(len(e[2]) - 1, i) for i, e in enumerate(edges)])
    u = p1 - p0
    w = p0 - o
    b = u @ d
    c = np.einsum("ij,ij->i", u, u)
    dw = w @ d
    uw = np.einsum("ij,ij->i", u, w)
    denom = c - b * b
    # Una arista paralela al rayo (vista de punta) se toma por su extremo más cercano a la cámara.
    nearest_end = np.where(dw <= (p1 - o) @ d, 0.0, 1.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        s = np.where(denom > 1e-9 * np.maximum(c, 1e-12), (b * dw - uw) / denom, nearest_end)
    s = np.clip(s, 0.0, 1.0)
    q = p0 + u * s[:, None]
    t = np.maximum((q - o) @ d, 1e-9)
    angle = np.linalg.norm(q - (o + t[:, None] * d), axis=1) / t
    best, best_t = None, math.inf
    for k in np.argsort(angle)[:24]:
        if angle[k] > max_angle:
            break
        if occluders is not None and len(occluders):
            to_q = q[k] - o
            dist = float(np.linalg.norm(to_q))
            hits = ray_hits(o, to_q / dist, occluders)
            if len(hits) and hits.min() < dist * (1 - 1e-3) - 1e-3:
                continue  # hay una cara delante
        if t[k] < best_t * (1 - 1e-6):
            best, best_t = int(owner[k]), float(t[k])
    return best


# --------------------------------------------------------------------------- recorrido del árbol

def _ctx(ctx: dict, node) -> dict:
    p = getattr(node, "params", {})
    if any(k in p for k in ("$fn", "$fa", "$fs")):
        ctx = dict(ctx)
        for key in ("fn", "fa", "fs"):
            v = _num(p.get("$" + key))
            if v is not None:
                ctx[key] = v
    return ctx


def _merge(into: dict, other: dict, m: Optional[np.ndarray] = None) -> None:
    for k, v in other.items():
        into[k] = transform(v, m) if m is not None else v


def flat(node, ctx) -> dict:
    """Contexto 2D: id → lista de polígonos (coordenadas locales)."""
    if not isinstance(node, Node):
        return {}
    ctx = _ctx(ctx, node)
    if node.kind in ("square", "circle", "polygon"):
        polys = shape2d(node, ctx)
        return {node.id: polys} if polys else {}
    if node.kind in ("translate", "rotate", "scale", "mirror", "multmatrix"):
        m = node_matrix(node)
        if m is None:
            return {}
        out = {}
        for c in node.children:
            for k, polys in flat(c, ctx).items():
                out[k] = [transform2d(pl, m) for pl in polys]
        return out
    if node.kind in ARRAYS:
        mats = array_matrices(node)
        out = {}
        for c in node.children:
            for k, polys in flat(c, ctx).items():
                out[k] = [transform2d(pl, m) for m in mats for pl in polys]
        return out
    out = {}
    if node.is_container:
        for c in node.children:
            out.update(flat(c, ctx))
    return out


def linear_extrude(node: Node, ctx) -> dict:
    p = node.params
    h = _num(p.get("height", p.get("h")))
    if h is None and isinstance(p.get("v"), list):
        v = _vec(p.get("v"))
        h = float(np.linalg.norm(v)) if v else None
    if h is None:
        h = 100.0 if not any(k in p for k in ("height", "h", "v")) else None
    if h is None:
        return {}
    twist = _num(p.get("twist", 0), 0.0) or 0.0
    sc = p.get("scale", 1)
    s2 = _vec(sc, 2, default=1.0) if isinstance(sc, list) else ([_num(sc, 1.0)] * 2)
    if s2 is None or None in s2:
        s2 = [1.0, 1.0]
    slices = _num(p.get("slices"))
    if slices is None:
        slices = max(1, int(math.ceil(abs(twist) / 5))) if twist else (1 if s2 == [1.0, 1.0] else 1)
    slices = max(1, int(slices))
    z0 = -h / 2 if p.get("center") is True else 0.0
    out = {}
    for nid, polys in flat_children(node, ctx).items():
        parts = []
        for poly in polys:
            if len(poly) < 3:
                continue
            if _area(poly) < 0:
                poly = poly[::-1]
            layers = []
            for k in range(slices + 1):
                t = k / slices
                ang = -math.radians(twist * t)
                sx = 1 + (s2[0] - 1) * t
                sy = 1 + (s2[1] - 1) * t
                c, s = math.cos(ang), math.sin(ang)
                xy = poly * [sx, sy]
                xy = np.column_stack([xy[:, 0] * c - xy[:, 1] * s, xy[:, 0] * s + xy[:, 1] * c])
                layers.append(np.column_stack([xy, np.full(len(xy), z0 + h * t)]))
            for a, b in zip(layers, layers[1:]):
                parts.append(_quads(a, b))
            tri = triangulate(poly)
            if tri:
                idx = np.array(tri)
                parts.append(layers[0][idx][:, ::-1])
                parts.append(layers[-1][idx])
        if parts:
            out[nid] = np.concatenate(parts)
    return out


def revolve(poly: np.ndarray, ctx, angle: float = 360.0, start: float = 0.0) -> Tris:
    """Gira un perfil 2D (x = radio, y = altura) alrededor de Z, como rotate_extrude."""
    if len(poly) < 2:
        return EMPTY
    full = abs(angle) >= 360
    rmax = float(np.abs(poly[:, 0]).max())
    n = max(3, int(math.ceil(fragments(rmax, ctx) * abs(angle) / 360)))
    steps = n if full else n + 1
    rings = []
    for k in range(steps):
        a = math.radians(start + angle * k / n)
        rings.append(np.column_stack([poly[:, 0] * math.cos(a), poly[:, 0] * math.sin(a), poly[:, 1]]))
    pairs = list(zip(rings, rings[1:])) + ([(rings[-1], rings[0])] if full else [])
    parts = [_quads(a, b) for a, b in pairs]
    if not full:
        tri = triangulate(poly)
        if tri:
            idx = np.array(tri)
            parts.append(rings[0][idx])
            parts.append(rings[-1][idx][:, ::-1])
    tris = np.concatenate(parts) if parts else EMPTY
    if len(tris) and signed_volume(tris) < 0:  # caras hacia fuera, sea cual sea el sentido del perfil
        tris = tris[:, ::-1]
    return tris


def signed_volume(tris: Tris) -> float:
    """Volumen de una malla cerrada; negativo si sus caras miran hacia dentro."""
    return float(np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum()) / 6


def rotate_extrude(node: Node, ctx) -> dict:
    p = node.params
    angle = _num(p.get("angle", 360), None)
    start = _num(p.get("start", 0), 0.0) or 0.0
    if angle is None:
        return {}
    angle = max(-360.0, min(360.0, angle))
    out = {}
    for nid, polys in flat_children(node, ctx).items():
        parts = [revolve(poly, ctx, angle, start) for poly in polys if len(poly) >= 2]
        parts = [t for t in parts if len(t)]
        if parts:
            out[nid] = np.concatenate(parts)
    return out


def flat_children(node: Node, ctx) -> dict:
    out = {}
    for c in node.children:
        out.update(flat(c, ctx))
    return out


def solid(node, ctx) -> dict:
    """Contexto 3D: id → triángulos (coordenadas locales del nodo)."""
    if isinstance(node, RawCode):
        params = getattr(node, "params", {})
        if "size" in params:
            size = params["size"]
            center = params.get("center", (0, 0, 0))
            m = cube({"size": size, "center": True})
            if any(center):
                m = transform(m, _translate(center))
            return {node.id: m}
        return {}
    if not isinstance(node, Node) or node.modifier == "*":
        return {}
    ctx = _ctx(ctx, node)
    k = node.kind
    p = node.params
    mesh = None
    if k == "cube":
        mesh = cube(p)
    elif k == "sphere":
        mesh = sphere(p, ctx)
    elif k == "cylinder":
        mesh = cylinder(p, ctx)
    elif k == "polyhedron":
        mesh = polyhedron(p)
    elif k == "cube_edges":
        mesh = cube_edges(p, ctx)
    elif k == "spur_gear":
        mesh = spur_gear(p)
    elif k == "helical_gear":
        mesh = helical_gear(p, ctx)
    elif k == "herringbone_gear":
        mesh = herringbone_gear(p, ctx)
    elif k == "rack":
        mesh = rack(p)
    elif k == "bevel_gear":
        mesh = bevel_gear(p)
    elif k == "worm":
        mesh = worm(p)
    elif k == "worm_gear":
        mesh = worm_gear(p)
    elif k == "pulley":
        mesh = pulley(p, ctx)
    elif k == "v_pulley":
        mesh = v_pulley(p, ctx)
    elif k == "spline":
        mesh = spline(p, ctx)
    elif k == "cam":
        mesh = cam(p)
    elif k == "pipe_flange":
        mesh = pipe_flange(p, ctx)
    elif k == "camshaft_main_shaft":
        mesh = camshaft_main_shaft(p, ctx)
    elif k == "concave_fillet":
        mesh = concave_fillet(p, ctx)
    elif k == "concave_corner":
        mesh = concave_corner(p, ctx)
    elif k == "concave_wrap":
        mesh = concave_wrap(p, ctx)
    elif k == "cam_lobe":
        mesh = cam_lobe(p)
    elif k == "camshaft_bearing":
        mesh = camshaft_bearing(p, ctx)
    elif k == "camshaft_end":
        mesh = camshaft_end(p, ctx)
    elif k == "cylinder_edges":
        mesh = cylinder_edges(p, ctx)
    elif k in ("square", "circle", "polygon"):
        polys = shape2d(node, ctx)
        if polys:
            mesh = np.concatenate([flat_tris(pl) for pl in polys] or [EMPTY])
    elif k == "linear_extrude":
        return linear_extrude(node, ctx)
    elif k == "rotate_extrude":
        return rotate_extrude(node, ctx)
    elif node.is_container:
        out: dict = {}
        for c in node.children:
            out.update(solid(c, ctx))
        if k in ARRAYS:  # cada pieza de dentro se repite; todas las copias son la misma pieza
            mats = array_matrices(node)
            return {key: np.concatenate([transform(v, m) for m in mats]) for key, v in out.items()}
        if k in ("translate", "rotate", "scale", "mirror", "multmatrix", "resize"):
            box = bbox(np.concatenate(list(out.values()))) if out and k == "resize" else None
            m = node_matrix(node, box)
            if m is None:
                return {}
            out = {key: transform(v, m) for key, v in out.items()}
        return out
    if mesh is None or len(mesh) == 0:
        return {}
    return {node.id: mesh}


def build_ghosts(doc: Document) -> dict:
    """Malla aproximada de cada pieza visible, en coordenadas del mundo."""
    ctx = {"fn": doc.fn or 0, "fa": 12, "fs": 2}
    out: dict = {}
    for n in doc.children:
        out.update(solid(n, ctx))
    return out


def pick_target(doc: Document, leaf_id: int) -> int:
    """Al hacer clic en un perfil 2D que está dentro de una extrusión, se selecciona la extrusión."""
    target = leaf_id
    for n, _, _ in doc.walk():
        if isinstance(n, Node) and n.kind in EXTRUDES and doc.is_descendant(leaf_id, n.id):
            target = n.id
    return target


def collect(doc: Document, ghosts: dict, ids) -> Tris:
    """Triángulos de las piezas indicadas (y de todo lo que contienen)."""
    parts = []
    for nid in ids:
        if nid in ghosts:
            parts.append(ghosts[nid])
        node = doc.find(nid)
        if node is None:
            continue
        stack = list(node.children)
        while stack:
            c = stack.pop()
            if c.id in ghosts:
                parts.append(ghosts[c.id])
            stack.extend(c.children)
    return np.concatenate(parts) if parts else EMPTY


def model_box(doc: Document, ghosts: dict, ids=None):
    """Caja (mínimo, máximo) de lo que queda en el resultado: de un difference() solo cuenta la
    primera pieza (lo que se resta no añade tamaño), de un intersection() el cruce de las cajas, y
    las piezas con % o * no cuentan. Con ids, solo esas piezas; sin ellas, todo el documento."""
    def box(node):
        if not isinstance(node, Node) or node.modifier in ("%", "*"):
            return None
        if node.id in ghosts:
            return bbox(ghosts[node.id])
        kids = [c for c in node.children if isinstance(c, Node) and c.modifier not in ("%", "*")]
        if node.kind == "difference":
            return box(kids[0]) if kids else None
        boxes = [b for b in (box(c) for c in kids) if b is not None]
        if not boxes:
            return None
        if node.kind == "intersection":
            lo, hi = np.max([b[0] for b in boxes], axis=0), np.min([b[1] for b in boxes], axis=0)
            return (lo, hi) if np.all(lo <= hi) else None
        return np.min([b[0] for b in boxes], axis=0), np.max([b[1] for b in boxes], axis=0)

    nodes = doc.children if ids is None else [doc.find(i) for i in ids]
    boxes = [b for b in (box(n) for n in nodes if n is not None) if b is not None]
    if not boxes:
        return None
    return np.min([b[0] for b in boxes], axis=0), np.max([b[1] for b in boxes], axis=0)


def with_modifier(doc: Document, ghosts: dict, mod: str) -> Tris:
    ids = [n.id for n, _, _ in doc.walk() if isinstance(n, Node) and n.modifier == mod]
    return collect(doc, ghosts, ids)


# --------------------------------------------------------------------------- colores e iluminación

DEFAULT_COLOR = (0.80, 0.82, 0.86, 1.0)


UNCOLORED = (-1.0, -1.0, -1.0, -1.0)   # marca de cara sin color() en una malla de OpenSCAD


def set_default_color(rgba) -> None:
    """Color de las piezas sin color() (lo cambia el esquema de color del visor)."""
    global DEFAULT_COLOR
    DEFAULT_COLOR = tuple(float(v) for v in rgba)

# Luces fijas en el mundo (z hacia arriba): principal desde arriba-delante, relleno lateral y contraluz.
_LIGHTS = [
    (np.array([0.35, -0.55, 0.85]), 0.50),
    (np.array([-0.80, -0.35, 0.30]), 0.22),
    (np.array([0.60, 0.70, -0.20]), 0.14),
]
_AMBIENT = 0.40


def shade(normals: np.ndarray, colors: np.ndarray) -> np.ndarray:
    """Color final por cara (N, 4) aplicando luz ambiente + 3 luces direccionales."""
    k = np.full(len(normals), _AMBIENT)
    for direction, strength in _LIGHTS:
        d = direction / np.linalg.norm(direction)
        k += strength * np.clip(normals @ d, 0, None)
    out = np.array(colors, dtype=np.float64, copy=True)
    out[:, :3] = np.clip(out[:, :3] * k[:, None], 0, 1)
    return out


def load_off(path: str):
    """Lee un .off de OpenSCAD. Devuelve (triángulos, colores por cara o None)."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        words = []
        for line in fh:
            line = line.split("#", 1)[0].strip()
            if line:
                words.append(line.split())
    if not words or not words[0][0].upper().endswith("OFF"):
        raise ValueError("No es un archivo OFF")
    head = words[0][1:] if len(words[0]) > 1 else []
    rows = words[1:]
    if not head:
        head, rows = rows[0], rows[1:]
    nv, nf = int(head[0]), int(head[1])
    verts = np.array([[float(x) for x in r[:3]] for r in rows[:nv]], dtype=np.float64).reshape(-1, 3)
    tris, colors, has_color = [], [], False
    for r in rows[nv:nv + nf]:
        n = int(r[0])
        idx = [int(x) for x in r[1:1 + n]]
        extra = r[1 + n:]
        rgba = None
        if len(extra) >= 3:
            vals = [float(x) for x in extra[:4]]
            if any(v > 1.0 for v in vals) or all(x.isdigit() for x in extra[:4]):
                vals = [v / 255.0 for v in vals]
            rgba = (vals + [1.0])[:4]
            has_color = True
        for k in range(1, n - 1):
            tris.append((idx[0], idx[k], idx[k + 1]))
            colors.append(rgba)
    if not tris:
        return EMPTY.copy(), None
    out = verts[np.array(tris)]
    if not has_color:
        return out, None
    # Caras sin color() (OpenSCAD no les escribe color): alfa -1, y colored() les pone el color por
    # defecto del momento, así siguen al esquema de color aunque se cambie después de cargar.
    return out, np.array([c if c is not None else UNCOLORED for c in colors], dtype=np.float64)


def load_mesh(path: str):
    if path.lower().endswith(".off"):
        return load_off(path)
    return load_stl(path), None


_BASIC_COLORS = {  # por si no hay Qt para resolver nombres (pruebas)
    "red": (1, 0, 0), "green": (0, 0.5, 0), "blue": (0, 0, 1), "yellow": (1, 1, 0),
    "white": (1, 1, 1), "black": (0, 0, 0), "gray": (0.5, 0.5, 0.5), "grey": (0.5, 0.5, 0.5),
    "orange": (1, 0.647, 0), "steelblue": (0.275, 0.510, 0.706), "gold": (1, 0.843, 0),
    "tomato": (1, 0.388, 0.278), "seagreen": (0.180, 0.545, 0.341),
}


def parse_color(c, alpha=None, resolve=None):
    """Convierte el argumento de color() a (r, g, b, a) entre 0 y 1. None si no se puede."""
    rgba = None
    if isinstance(c, list) and 3 <= len(c) <= 4 and all(_num(x) is not None for x in c):
        rgba = [float(x) for x in c] + [1.0] * (4 - len(c))
    elif isinstance(c, str):
        s = c.strip()
        if re.fullmatch(r"#?[0-9a-fA-F]{3,8}", s) and s.startswith("#"):
            h = s[1:]
            if len(h) in (3, 4):
                h = "".join(ch * 2 for ch in h)
            if len(h) in (6, 8):
                vals = [int(h[i:i + 2], 16) / 255 for i in range(0, len(h), 2)]
                rgba = vals + [1.0] * (4 - len(vals))
        if rgba is None and resolve is not None:
            r = resolve(s)
            if r is not None:
                rgba = list(r) + [1.0] * (4 - len(r))
        if rgba is None and s.lower() in _BASIC_COLORS:
            rgba = list(_BASIC_COLORS[s.lower()]) + [1.0]
    if rgba is None:
        return None
    a = _num(alpha)
    if a is not None:
        rgba[3] = a
    return tuple(float(min(1, max(0, x))) for x in rgba)


def node_colors(doc: Document, resolve=None) -> dict:
    """Color de cada pieza: el color() más cercano por encima de ella (como OpenSCAD)."""
    out = {}

    def rec(items, current):
        for n in items:
            col = current
            if isinstance(n, Node) and n.kind == "color":
                parsed = parse_color(n.params.get("c"), n.params.get("alpha"), resolve)
                col = parsed if parsed is not None else current
            out[n.id] = col
            rec(n.children, col)
    rec(doc.children, DEFAULT_COLOR)
    return out


def assign_faces(real: Tris, ghosts: dict) -> np.ndarray:
    """A qué pieza pertenece cada cara de la malla real (id, o -1 si no se sabe).

    Busca, para cada cara, una cara aproximada casi coplanar y cercana; así la
    pared de un agujero queda asociada al cilindro que se restó.
    """
    owner = np.full(len(real), -1, dtype=np.int64)
    if len(real) == 0 or not ghosts:
        return owner
    centers = real.mean(axis=1)
    normals = face_normals(real)
    box = bbox(real)
    tol = max(1e-3, 0.004 * float(np.linalg.norm(box[1] - box[0])))
    best = np.full(len(real), np.inf)
    for nid, g in ghosts.items():
        if len(g) == 0:
            continue
        lo, hi = g.reshape(-1, 3).min(axis=0) - tol, g.reshape(-1, 3).max(axis=0) + tol
        cand = np.nonzero(np.all((centers >= lo) & (centers <= hi), axis=1))[0]
        if not len(cand):
            continue
        gn = face_normals(g)
        g0 = g[:, 0]
        glo, ghi = g.min(axis=1) - tol, g.max(axis=1) + tol
        chunk = max(1, 2_000_000 // max(len(g), 1))
        for s in range(0, len(cand), chunk):
            c = cand[s:s + chunk]
            pc = centers[c]
            dist = np.abs(np.einsum("ijk,jk->ij", pc[:, None, :] - g0[None], gn))
            aligned = np.abs(normals[c] @ gn.T) > 0.9
            inside = np.all((pc[:, None, :] >= glo[None]) & (pc[:, None, :] <= ghi[None]), axis=2)
            dist = np.where(aligned & inside, dist, np.inf).min(axis=1)
            better = dist < np.minimum(best[c], tol)
            best[c[better]] = dist[better]
            owner[c[better]] = nid
    return owner


def colored(tris: Tris, owner: Optional[np.ndarray], colors: dict, face_colors=None, smooth: bool = False) -> np.ndarray:
    """Colores por cara o vértice ya iluminados, listos para el visor."""
    if face_colors is not None:
        base = np.array(face_colors, dtype=np.float64)
        base[base[:, 3] < 0] = DEFAULT_COLOR
    else:
        base = np.tile(np.array(DEFAULT_COLOR), (len(tris), 1))
        if owner is not None:
            for nid in np.unique(owner[owner >= 0]):
                base[owner == nid] = colors.get(int(nid), DEFAULT_COLOR)
    if smooth and len(tris) > 0:
        norms = auto_smooth_normals(tris, 35.0)
        v_base = np.repeat(base[:, None, :], 3, axis=1)
        return shade(norms.reshape(-1, 3), v_base.reshape(-1, 4)).reshape(len(tris), 3, 4)
    return shade(face_normals(tris), base)


def ghost_colors(ghosts: dict, colors: dict, smooth: bool = False):
    """Triángulos y colores iluminados de la vista aproximada."""
    if not ghosts:
        return EMPTY, np.zeros((0, 4))
    tris = np.concatenate(list(ghosts.values()))
    base = np.concatenate([np.tile(np.array(colors.get(nid, DEFAULT_COLOR)), (len(t), 1))
                           for nid, t in ghosts.items()])
    if smooth and len(tris) > 0:
        norms = auto_smooth_normals(tris, 35.0)
        v_base = np.repeat(base[:, None, :], 3, axis=1)
        return tris, shade(norms.reshape(-1, 3), v_base.reshape(-1, 4)).reshape(len(tris), 3, 4)
    return tris, shade(face_normals(tris), base)


# --------------------------------------------------------------------------- vista explosionada

_GROUPING = {"union", "group", "color", "render"}


def assembly_parts(doc: Document) -> dict:
    """Pieza del montaje a la que pertenece cada nodo (id → id de la pieza).

    Las piezas son los nodos del nivel superior. Si todo el modelo está dentro de un único
    union/group/color/render, se baja un nivel: sus hijos son las piezas.
    """
    top = [n for n in doc.children if isinstance(n, Node)]
    while len(top) == 1 and top[0].kind in _GROUPING and len(top[0].children) > 1:
        top = [n for n in top[0].children if isinstance(n, Node)]
    owner = {}

    def mark(node, part_id):
        owner[node.id] = part_id
        for c in node.children:
            mark(c, part_id)
    for part in top:
        mark(part, part.id)
    return owner


def subtracted_ids(doc: Document) -> set:
    """Nodos que se restan (hijos de difference salvo el primero, con todo lo que contienen)."""
    out = set()

    def mark(node):
        out.add(node.id)
        for c in node.children:
            mark(c)
    for n, _, _ in doc.walk():
        if isinstance(n, Node) and n.kind == "difference":
            for c in n.children[1:]:
                mark(c)
    return out


def explosion_offsets(tris: Tris, face_parts: np.ndarray, amount: float) -> dict:
    """Desplazamiento de cada pieza para la vista explosionada.

    Cada pieza se aleja del centro del conjunto en la dirección de su propio centro.
    ``amount`` va de 0 a 1 y se mide en diagonales del conjunto (1 = una diagonal entera).
    """
    if len(tris) == 0 or amount <= 0:
        return {}
    box = bbox(tris)
    center = (box[0] + box[1]) / 2
    diag = float(np.linalg.norm(box[1] - box[0])) or 1.0
    offsets = {}
    for pid in np.unique(face_parts[face_parts >= 0]):
        pts = tris[face_parts == pid].reshape(-1, 3)
        c = (pts.min(axis=0) + pts.max(axis=0)) / 2
        v = c - center
        n = float(np.linalg.norm(v))
        v = v / n if n > 1e-6 * diag else np.array([0.0, 0.0, 1.0])
        offsets[int(pid)] = v * amount * diag
    return offsets


def apply_offsets(tris: Tris, face_parts: np.ndarray, offsets: dict) -> Tris:
    out = tris.copy()
    for pid, off in offsets.items():
        out[face_parts == pid] += off
    return out


# --------------------------------------------------------------------------- regla de los ejes

def nice_step(span: float, target: int = 8) -> float:
    """Paso «redondo» (1, 2 o 5 por una potencia de 10) para unas ``target`` divisiones en ``span``."""
    raw = max(float(span), 1e-6) / target
    k = 10 ** math.floor(math.log10(raw))
    return next(m * k for m in (1, 2, 5, 10) if m * k >= raw * (1 - 1e-9))


def ruler(span: float) -> dict:
    """Regla de los tres ejes, como la de OpenSCAD, para una vista que abarca ``span`` mm.

    Marca corta en cada décima del paso, media en la mitad y larga (con número) en cada paso.
    Devuelve, por eje (0 X, 1 Y, 2 Z), los segmentos del lado positivo y los del negativo (el eje
    negativo va punteado) y los números: ``labels`` = [(eje, punto, texto, negativo)].
    """
    major = nice_step(span)
    minor = major / 10
    n = int(math.ceil(span * 0.75 / major)) * 10           # marcas cortas por lado
    extent = n * minor
    tick_dir = (np.array([0.0, -1.0, 0.0]), np.array([-1.0, 0.0, 0.0]), np.array([-1.0, 0.0, 0.0]))
    pos, neg, labels = [], [], []
    for axis in range(3):
        e = np.zeros(3)
        e[axis] = 1.0
        t = tick_dir[axis]
        p_segs = [(np.zeros(3), e * extent)]
        n_segs = [(-e * (k + 0.6) * minor, -e * k * minor) for k in range(n)]   # trazos del punteado
        for i in range(-n, n + 1):
            if i == 0:
                continue
            v = i * minor
            length = major * (0.35 if i % 10 == 0 else 0.22 if i % 5 == 0 else 0.11)
            (p_segs if i > 0 else n_segs).append((e * v, e * v + t * length))
            if i % 10 == 0:
                labels.append((axis, e * v + t * major * 0.7, f"{round(v, 6):g}", i < 0))
        pos.append(np.array(p_segs, dtype=np.float64))
        neg.append(np.array(n_segs, dtype=np.float64))
    return {"major": major, "extent": extent, "pos": pos, "neg": neg, "labels": labels}


# --------------------------------------------------------------------------- flechas del gizmo

def arrow_cone(tip, direction, length: float, radius: float, n: int = 20) -> Tris:
    """Cono cerrado (punta de flecha) con la punta en ``tip`` y apuntando hacia ``direction``."""
    d = np.asarray(direction, dtype=np.float64)
    d = d / np.linalg.norm(d)
    tip = np.asarray(tip, dtype=np.float64)
    helper = np.array([1.0, 0.0, 0.0]) if abs(d[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    u = np.cross(d, helper)
    u /= np.linalg.norm(u)
    v = np.cross(d, u)
    base = tip - d * length
    a = np.linspace(0.0, 2 * math.pi, n, endpoint=False)
    ring = base + radius * (np.cos(a)[:, None] * u + np.sin(a)[:, None] * v)
    nxt = np.roll(ring, -1, axis=0)
    sides = np.stack([ring, nxt, np.broadcast_to(tip, ring.shape)], axis=1)
    cap = np.stack([np.broadcast_to(base, ring.shape), nxt, ring], axis=1)
    return np.concatenate([sides, cap])


# --------------------------------------------------------------------------- rayos rápidos

class RayIndex:
    """Triángulos agrupados por cercanía, cada grupo con su caja: un rayo solo se compara con los
    triángulos de las cajas que atraviesa. Para saber si algo tapa un punto (números de la regla)
    sin recorrer toda la malla."""

    LEAF = 256

    def __init__(self, tris: Tris):
        tris = np.asarray(tris, dtype=np.float64)
        self.tris = tris
        leaves = []
        if len(tris):
            centers = tris.mean(axis=1)
            stack = [np.arange(len(tris))]
            while stack:                       # división por la mediana del eje más largo
                idx = stack.pop()
                if len(idx) <= self.LEAF:
                    leaves.append(idx)
                    continue
                c = centers[idx]
                axis = int(np.argmax(c.max(axis=0) - c.min(axis=0)))
                order = idx[np.argsort(c[:, axis], kind="stable")]
                half = len(order) // 2
                stack += [order[:half], order[half:]]
        self.leaves = leaves
        if leaves:
            self.lo = np.array([tris[i].reshape(-1, 3).min(axis=0) for i in leaves])
            self.hi = np.array([tris[i].reshape(-1, 3).max(axis=0) for i in leaves])

    def blocked(self, origin, point, eps: float = 1e-3) -> bool:
        """Si algún triángulo corta el segmento de ``origin`` a ``point`` (sin contar sus extremos)."""
        if not self.leaves:
            return False
        o = np.asarray(origin, dtype=np.float64)
        d = np.asarray(point, dtype=np.float64) - o
        with np.errstate(divide="ignore", invalid="ignore"):
            inv = 1.0 / d
            t1 = (self.lo - o) * inv
            t2 = (self.hi - o) * inv
        t1 = np.where(np.isnan(t1), -np.inf, t1)
        t2 = np.where(np.isnan(t2), np.inf, t2)
        near = np.minimum(t1, t2).max(axis=1)
        far = np.maximum(t1, t2).min(axis=1)
        hit = np.nonzero((near <= far) & (far >= 0) & (near <= 1))[0]
        if not len(hit):
            return False
        cand = self.tris[np.concatenate([self.leaves[i] for i in hit])]
        t = ray_hits(o, d, cand)
        return bool(np.any((t > eps) & (t < 1 - eps)))
