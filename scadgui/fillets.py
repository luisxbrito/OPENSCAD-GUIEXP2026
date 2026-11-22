"""Filetes cóncavos (bola rodante) y su convergencia en esquinas. Sin Qt.

Tres piezas, todas como módulos de la biblioteca (``library.py``) con su gemelo NumPy
(``geometry.py``), construidas con las mismas fórmulas para que los volúmenes coincidan:

- ``concave_fillet``: tramo recto. Rellena el diedro interior de 90° entre dos caras de apoyo, los
  planos y = 0 y z = 0 (su material está en y < 0 y z < 0), a lo largo de X. Una bola de radio r
  que rueda tocando las dos caras tiene el centro en la espina m(x) = (x, r, r) (la intersección
  de las dos caras desplazadas r hacia el hueco) y las toca en los raíles ρ_y = m − r·(0, 1, 0) y
  ρ_z = m − r·(0, 0, 1). La sección es el cuadrado [0, r]² menos el círculo de centro (r, r): un
  cilindro tangente (G1) a las dos caras a lo largo de los raíles.
- ``concave_corner``: esquina de bola. Donde convergen tres aristas cóncavas ortogonales con el
  mismo radio, la bola queda tangente a los tres planos con el centro en (r, r, r): la pieza es el
  cubo [0, r]³ menos esa bola. En los planos x = r, y = r, z = r su borde es la misma sección que
  la del tramo, así que cada tramo se acorta r (retranqueo) y se junta con ella sin escalón: el
  cilindro y la esfera son tangentes a lo largo de ese cuarto de círculo máximo.
- ``concave_wrap``: vuelta de 90° alrededor de una esquina convexa (las dos aristas cóncavas de la
  base de una pieza que se cruzan en su arista vertical). Es la misma sección girada 90° alrededor
  de esa arista: un toro que es tangente a los dos tramos en sus extremos.

Para no unir caras coplanarias ni dejar contactos tangentes con las caras de apoyo (lo que CGAL
no soporta bien, ver la regla 14 de CONTEXTO_PARA_IA.md), las caras planas de las piezas se
meten ``overlap`` mm dentro del material de apoyo.

``concave_edges`` encuentra las aristas cóncavas entre cubos alineados con los ejes que se tocan
cara con cara, y ``plan_fillets`` decide qué pieza va en cada arista y en cada esquina.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

LIB_FN = 16       # como geometry.LIB_FN: los módulos usan $fn > 0 ? $fn : 16
OVERLAP = 0.01    # lo que entran las caras planas de las piezas en el material de apoyo


def lib_fn(fn) -> int:
    return max(int(fn), 3) if fn and fn > 0 else LIB_FN


def arc_steps(fn) -> int:
    """Tramos del cuarto de círculo: los mismos que daría un círculo completo de fn lados."""
    return max(1, math.ceil(lib_fn(fn) / 4))


def arc(r: float, fn) -> np.ndarray:
    """Cuarto de círculo de centro (r, r) del lado del origen, de (r, 0) a (0, r), con ángulos
    uniformes t: (r − r·sin t, r − r·cos t)."""
    n = arc_steps(fn)
    t = np.radians(90.0 * np.arange(n + 1) / n)
    return np.column_stack([r - r * np.sin(t), r - r * np.cos(t)])


def section(r: float, fn, overlap: float = OVERLAP) -> np.ndarray:
    """Sección del tramo en el plano (y, z), en sentido antihorario."""
    e = max(float(overlap), 1e-3)
    return np.vstack([[[-e, -e], [r, -e]], arc(r, fn), [[-e, r]]])


def wrap_section(r: float, fn, overlap: float = OVERLAP, inner: float = 0.0) -> np.ndarray:
    """Sección de la vuelta (radio u desde el eje, altura v). Con inner > 0 la esquina de la pieza
    está redondeada con ese radio: el filete empieza en u = inner, y lo de dentro (de 0 a inner)
    queda metido en el redondeo, que es material: no hay caras curvas que coincidan."""
    e = max(float(overlap), 1e-3)
    return np.vstack([[[0.0, -e], [inner + r, -e]], arc(r, fn) + [inner, 0.0], [[0.0, r]]])


def section_area(r: float, fn, overlap: float = OVERLAP) -> float:
    p = section(r, fn, overlap)
    x, y = p[:, 0], p[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def corner_mesh(r: float, fn, overlap: float = OVERLAP):
    """Esquina de bola: (puntos, caras) del cubo [−e, r]³ menos la bola de centro (r, r, r).

    El casquete se triangula con una malla (i, j, k), i + j + k = n, y la dirección
    normalize(sin(90°·i/n), sin(90°·j/n), sin(90°·k/n)): en los bordes (un índice a 0) los
    ángulos son uniformes y coinciden punto por punto con la sección del tramo. Las caras van en
    sentido antihorario visto desde fuera (normales hacia fuera)."""
    n = arc_steps(fn)
    e = max(float(overlap), 1e-3)
    c = np.array([r, r, r], dtype=float)
    pts, index = [], {}
    for i in range(n + 1):
        for j in range(n + 1 - i):
            k = n - i - j
            d = np.sin(np.radians(90.0 * np.array([i, j, k]) / n))
            d = d / np.linalg.norm(d)
            index[(i, j)] = len(pts)
            pts.append(c - r * d)
    faces = []
    # Casquete: triángulos de la malla. Su normal hacia fuera del sólido apunta al centro de la bola.
    for i in range(n):
        for j in range(n - i):
            a, b, cc = index[(i, j)], index[(i + 1, j)], index[(i, j + 1)]
            faces.append([a, b, cc])
            if j + i + 1 < n:
                faces.append([index[(i + 1, j)], index[(i + 1, j + 1)], index[(i, j + 1)]])
    base = len(pts)
    corners = {
        "o": (-e, -e, -e),
        "x": (r, -e, -e), "y": (-e, r, -e), "z": (-e, -e, r),
        "xy": (r, r, -e), "xz": (r, -e, r), "yz": (-e, r, r),
    }
    cid = {}
    for name, p in corners.items():
        cid[name] = len(pts)
        pts.append(np.array(p, dtype=float))
    del base
    # Bordes del casquete en cada plano lejano: i = 0 está en x = r, j = 0 en y = r, k = 0 en z = r.
    edge_x = [index[(0, j)] for j in range(n + 1)]                 # de (r, r, 0) a (r, 0, r)
    edge_y = [index[(i, 0)] for i in range(n + 1)]                 # de (r, r, 0) a (0, r, r)
    edge_z = [index[(i, n - i)] for i in range(n + 1)]             # de (r, 0, r) a (0, r, r)
    # Caras cercanas (cuadrados enteros, metidos e en el apoyo)
    faces.append([cid["o"], cid["y"], cid["yz"], cid["z"]])        # x = −e
    faces.append([cid["o"], cid["z"], cid["xz"], cid["x"]])        # y = −e
    faces.append([cid["o"], cid["x"], cid["xy"], cid["y"]])        # z = −e
    # Caras lejanas: el borde del casquete más el rincón del cuadrado
    faces.append([cid["x"], cid["xz"]] + edge_x[::-1] + [cid["xy"]])          # x = r
    faces.append([cid["y"], cid["xy"]] + edge_y + [cid["yz"]])                # y = r
    faces.append([cid["z"], cid["yz"]] + edge_z[::-1] + [cid["xz"]])          # z = r
    pts = np.array(pts)
    # Cada cara en sentido antihorario visto desde fuera: las planas miran hacia fuera de su
    # plano y las del casquete hacia el centro de la bola (el sólido queda fuera de ella).
    outward = [c - pts[f].mean(axis=0) for f in faces[:-6]]
    outward += [np.array(v, dtype=float) for v in ((-1, 0, 0), (0, -1, 0), (0, 0, -1), (1, 0, 0), (0, 1, 0),
                                                   (0, 0, 1))]
    faces = [f if np.dot(_newell(pts[f]), w) > 0 else f[::-1] for f, w in zip(faces, outward)]
    return pts, faces


def _newell(poly: np.ndarray) -> np.ndarray:
    nxt = np.roll(poly, -1, axis=0)
    return np.array([np.sum((poly[:, 1] - nxt[:, 1]) * (poly[:, 2] + nxt[:, 2])),
                     np.sum((poly[:, 2] - nxt[:, 2]) * (poly[:, 0] + nxt[:, 0])),
                     np.sum((poly[:, 0] - nxt[:, 0]) * (poly[:, 1] + nxt[:, 1]))])


def _signed_volume(pts, faces) -> float:
    v = 0.0
    for f in faces:
        a = pts[f[0]]
        for b, c in zip(f[1:-1], f[2:]):
            v += float(np.dot(a, np.cross(pts[b], pts[c])))
    return v / 6


def corner_volume(r: float, fn, overlap: float = OVERLAP) -> float:
    pts, faces = corner_mesh(r, fn, overlap)
    return _signed_volume(pts, faces)


# --------------------------------------------------------------------------- aristas cóncavas

@dataclass
class Box:
    """Cubo alineado con los ejes: id del nodo, sus esquinas en el mundo y sus aristas tratadas
    (las de un cube_edges): clave como en CUBE_EDGE_KEYS -> ("round" | "chamfer", radio efectivo)."""
    node_id: int
    lo: np.ndarray
    hi: np.ndarray
    treat: dict = field(default_factory=dict)


AXIS_NAMES = "xyz"


def edge_key(box: Box, point, axis: int, tol: float = 1e-6):
    """Clave de la arista del cubo paralela a ``axis`` que pasa por ``point`` ("x1y0"…), o None si
    por ahí no pasa ninguna arista del cubo."""
    letters = []
    for k in range(3):
        if k == axis:
            continue
        if abs(point[k] - box.lo[k]) <= tol:
            letters.append(f"{AXIS_NAMES[k]}0")
        elif abs(point[k] - box.hi[k]) <= tol:
            letters.append(f"{AXIS_NAMES[k]}1")
        else:
            return None
    return "".join(letters)


def treatment(box: Box, point, axis: int):
    """(modo, radio) de la arista del cubo por ese punto y en esa dirección, o None si está viva."""
    key = edge_key(box, point, axis)
    return box.treat.get(key) if key else None


@dataclass
class ConcaveEdge:
    """Arista cóncava: segmento de a a b, con las normales de sus dos caras de apoyo hacia el hueco
    (n_wall: la cara lateral de la pieza que sobresale; n_floor: la cara sobre la que se apoya)."""
    a: np.ndarray
    b: np.ndarray
    n_wall: np.ndarray
    n_floor: np.ndarray
    floor_room: float = math.inf   # cuánto sigue la cara de apoyo más allá de la arista
    wall_room: float = math.inf    # cuánto sube la cara lateral desde la arista
    wall: "Box" = None             # el cubo de la cara lateral
    floor: "Box" = None            # el cubo de la cara de apoyo
    setback: list = field(default_factory=lambda: [0.0, 0.0])

    @property
    def direction(self) -> np.ndarray:
        d = self.b - self.a
        return d / np.linalg.norm(d)

    @property
    def length(self) -> float:
        return float(np.linalg.norm(self.b - self.a))


def _unit(axis: int, sign: float) -> np.ndarray:
    v = np.zeros(3)
    v[axis] = sign
    return v


def concave_edges(boxes: list, tol: float = 1e-9) -> list:
    """Aristas cóncavas de 90° entre cubos que se tocan cara con cara.

    Si B se apoya en una cara de A (mismo plano, superficies que se solapan), cada lado del
    rectángulo de contacto que es borde de B y queda dentro de la cara de A (A sigue más allá) es
    una arista cóncava: entre la cara lateral de B y la cara de A. Y al revés. Donde los dos
    bordes coinciden (cara a ras) no hay arista."""
    out = []
    for ia, A in enumerate(boxes):
        for B in boxes[ia + 1:]:
            for axis in range(3):
                for P, Q, sign in ((A, B, 1.0), (B, A, 1.0)):
                    # Q se apoya en la cara +axis de P
                    if abs(Q.lo[axis] - P.hi[axis]) > tol:
                        continue
                    plane = P.hi[axis]
                    u, v = [a for a in range(3) if a != axis]
                    lo = np.maximum(P.lo, Q.lo)
                    hi = np.minimum(P.hi, Q.hi)
                    if hi[u] - lo[u] <= tol or hi[v] - lo[v] <= tol:
                        continue
                    up = _unit(axis, 1.0)          # de la cara de P hacia el hueco, por encima
                    for side_axis, run_axis in ((u, v), (v, u)):
                        for end, s in ((lo, -1.0), (hi, 1.0)):
                            pos = end[side_axis]
                            q_edge = abs(pos - (Q.lo if s < 0 else Q.hi)[side_axis]) <= tol
                            p_edge = abs(pos - (P.lo if s < 0 else P.hi)[side_axis]) <= tol
                            if q_edge and not p_edge:
                                # borde de Q dentro de la cara de P: filete sobre la cara de P, contra Q
                                n_wall, n_floor = _unit(side_axis, s), up
                                floor, wall = P, Q
                                wall_room = Q.hi[axis] - plane
                            elif p_edge and not q_edge:
                                # borde de P dentro de la cara de Q: filete sobre la cara de Q, contra P
                                n_wall, n_floor = _unit(side_axis, s), -up
                                floor, wall = Q, P
                                wall_room = plane - P.lo[axis]
                            else:
                                continue
                            floor_room = (floor.hi[side_axis] - pos) if s > 0 else (pos - floor.lo[side_axis])
                            a = np.zeros(3)
                            a[axis] = plane
                            a[side_axis] = pos
                            a[run_axis] = lo[run_axis]
                            b = a.copy()
                            b[run_axis] = hi[run_axis]
                            # La arista de la pieza que se apoya tiene que ser viva: redondeada o
                            # achaflanada no forma un rincón de 90° con la cara de apoyo.
                            if treatment(wall, (a + b) / 2, run_axis):
                                raise ValueError("contact")
                            # Un borde tratado de la cara de apoyo le quita sitio al filete.
                            border = (a + b) / 2 + n_wall * floor_room
                            edge = treatment(floor, border, run_axis)
                            if edge:
                                floor_room -= edge[1]
                            out.append(ConcaveEdge(a, b, n_wall, n_floor, float(floor_room), float(wall_room),
                                                   wall, floor))
    return [piece for e in out for piece in _exposed(e, boxes, tol)]


def _exposed(e: ConcaveEdge, boxes: list, tol: float) -> list:
    """Los trozos de la arista que dan al hueco: donde otro cubo ocupa el rincón junto a ella
    (una tercera pieza que tapa parte de la arista), ahí no hay filete."""
    d = e.b - e.a
    length = float(np.linalg.norm(d))
    probe = (e.n_wall + e.n_floor) * max(tol * 1e3, 1e-6)
    axis = int(np.argmax(np.abs(d)))
    covered = []
    for C in boxes:
        p0, p1 = e.a + probe, e.b + probe
        inside = all(C.lo[k] - tol < p0[k] < C.hi[k] + tol for k in range(3) if k != axis)
        if not inside:
            continue
        lo_t = (C.lo[axis] - p0[axis]) / d[axis]
        hi_t = (C.hi[axis] - p0[axis]) / d[axis]
        lo_t, hi_t = sorted((lo_t, hi_t))
        lo_t, hi_t = max(0.0, lo_t), min(1.0, hi_t)
        if hi_t - lo_t > tol / length:
            covered.append((lo_t, hi_t))
    pieces, t = [], 0.0
    for lo_t, hi_t in sorted(covered) + [(1.0, 1.0)]:
        if lo_t - t > tol / length:
            pieces.append(ConcaveEdge(e.a + d * t, e.a + d * lo_t, e.n_wall, e.n_floor, e.floor_room,
                                      e.wall_room, e.wall, e.floor))
        t = max(t, hi_t)
    return pieces


@dataclass
class Piece:
    """Pieza que hay que colocar: kind (concave_fillet, concave_corner, concave_wrap), su matriz 4×4
    de colocación y sus parámetros."""
    kind: str
    matrix: np.ndarray
    params: dict


def _frame(x, y, z, origin) -> np.ndarray:
    m = np.eye(4)
    m[:3, 0], m[:3, 1], m[:3, 2], m[:3, 3] = x, y, z, origin
    return m


def plan_fillets(edges: list, r: float, tol: float = 1e-6) -> list:
    """Piezas para redondear las aristas cóncavas con radio r.

    En cada extremo se mira qué otras aristas llegan:
    - tres aristas ortogonales en caras distintas (rincón): esquina de bola; cada tramo se acorta
      r en ese extremo (retranqueo), porque la esquina ocupa el cubo [0, r]³;
    - dos aristas sobre la misma cara de apoyo, perpendiculares, con la pieza que sobresale por
      dentro del ángulo (esquina convexa de esa pieza): vuelta de 90°, sin retranqueo;
    - nada: el tramo termina en plano.
    Lanza ValueError("room") si una cara de apoyo es más corta que r, y ValueError("short") si un
    tramo no da para sus retranqueos."""
    if any(r > e.floor_room + tol or r > e.wall_room + tol for e in edges):
        raise ValueError("room")
    # Esquina de la pieza que sobresale en cada extremo: si su arista (la que sube desde el apoyo)
    # está redondeada con radio rv, el tramo se acorta rv y la vuelta gira alrededor de ese
    # redondeo; si está achaflanada, el filete no tiene por dónde dar la vuelta.
    corner_r = {}
    for ei, e in enumerate(edges):
        for which, point in ((0, e.a), (1, e.b)):
            t = treatment(e.wall, point, int(np.argmax(np.abs(e.n_floor)))) if e.wall is not None else None
            if t and t[0] == "chamfer":
                raise ValueError("chamfer_corner")
            corner_r[(ei, which)] = t[1] if t else 0.0
            e.setback[which] += corner_r[(ei, which)]
    pieces = []
    ends = []
    for ei, e in enumerate(edges):
        ends.append((ei, 0, e.a))
        ends.append((ei, 1, e.b))
    groups: list = []
    for item in ends:
        for g in groups:
            if np.linalg.norm(g[0][2] - item[2]) < tol:
                g.append(item)
                break
        else:
            groups.append([item])
    for g in groups:
        point = g[0][2]
        members = [(edges[ei], which) for ei, which, _ in g]
        rv = max(corner_r[(ei, which)] for ei, which, _ in g)
        dirs = [e.direction if which == 0 else -e.direction for e, which in members]  # hacia fuera del punto
        if len(members) == 3 and abs(np.linalg.det(np.array(dirs))) > 1 - 1e-6:
            # Rincón: la bola toca las tres caras. Los ejes de la esquina son las direcciones de
            # las tres aristas, que van por el hueco.
            x, y, z = dirs
            if np.linalg.det(np.array([x, y, z])) < 0:
                y, z = z, y
            pieces.append(Piece("concave_corner", _frame(x, y, z, point), {"r": r}))
            for e, which in members:
                e.setback[which] = r
        elif len(members) == 2:
            (e1, w1), (e2, w2) = members
            d1, d2 = dirs
            same_floor = np.allclose(e1.n_floor, e2.n_floor)
            # Esquina convexa de la pieza que sobresale: la cara de cada tramo mira hacia fuera
            # del otro tramo. (En un rincón del contorno las caras se miran y no hay vuelta.)
            convex = np.allclose(e1.n_wall, -d2) and np.allclose(e2.n_wall, -d1)
            if same_floor and abs(np.dot(d1, d2)) < 1e-6 and convex:
                # La vuelta ocupa el cuadrante de fuera, entre las dos caras laterales.
                up = e1.n_floor
                x, y = e1.n_wall, e2.n_wall
                if np.dot(np.cross(x, y), up) < 0:
                    x, y = y, x
                # Con la esquina redondeada, el eje de la vuelta es el del redondeo (dentro de la pieza).
                axis_point = point - rv * (e1.n_wall + e2.n_wall)
                params = {"r": r, "inner": rv} if rv > 0 else {"r": r}
                pieces.append(Piece("concave_wrap", _frame(x, y, up, axis_point), params))
    for e in edges:
        length = e.length - sum(e.setback)
        if length <= tol:
            raise ValueError("short")
        d = e.direction
        x, y, z = d, e.n_wall, e.n_floor
        start = e.a + d * e.setback[0]
        if np.linalg.det(np.array([x, y, z])) < 0:          # misma pieza recorrida al revés
            x = -d
            start = e.b - d * e.setback[1]
        pieces.append(Piece("concave_fillet", _frame(x, y, z, start), {"r": r, "length": round(length, 9)}))
    return pieces
