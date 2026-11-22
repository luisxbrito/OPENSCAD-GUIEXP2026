"""Redondear y achaflanar aristas: convierte cube ↔ cube_edges y cylinder ↔ cylinder_edges.

Una arista se identifica por (id del nodo, clave), por ejemplo (12, "x1y1") o (7, "top"). La
clave se refiere a la primitiva y no a la malla final, así que sigue siendo válida aunque
cambien las medidas de la pieza.
"""

from __future__ import annotations

from typing import Any, Iterable

import numpy as np

from . import fillets
from .i18n import tr
from .library import CUBE_EDGE_KEYS, CYLINDER_EDGE_KEYS
from .model import Document, Expr, Node, as_factor

ROUNDABLE = {"cube": CUBE_EDGE_KEYS, "cube_edges": CUBE_EDGE_KEYS,
             "cylinder": CYLINDER_EDGE_KEYS, "cylinder_edges": CYLINDER_EDGE_KEYS}
MODES = ("round", "chamfer", "none")


def cylinder_problem(node: Node) -> str:
    """Por qué no se pueden redondear los bordes de este cilindro ('' si se puede)."""
    if any(k in node.params for k in ("r1", "r2", "d1", "d2")):
        return tr("Solo se pueden redondear cilindros rectos (con r o d, sin r1/r2).")
    return ""


def _radius(node: Node) -> Any:
    p = node.params
    if "r" in p:
        return p["r"]
    d = p.get("d")
    if d is None:
        return 1  # valor por defecto de OpenSCAD
    if isinstance(d, (int, float)) and not isinstance(d, bool):
        return d / 2
    return Expr(f"{as_factor(d)} / 2")


def _drop_default_name(node: Node) -> None:
    """Un nombre igual a la palabra de OpenSCAD ("cube") dejaría de serlo al cambiar de tipo."""
    if node.name == node.kind:
        node.name = ""


def _to_rounded(node: Node, keys: list) -> None:
    _drop_default_name(node)
    p = node.params
    if node.kind == "cube":
        params = {"size": p.get("size", 1)}
        if "center" in p:
            params["center"] = p["center"]
        node.kind = "cube_edges"
    else:
        problem = cylinder_problem(node)
        if problem:
            raise ValueError(problem)
        params = {"h": p.get("h", 1), "r": _radius(node)}
        if "center" in p:
            params["center"] = p["center"]
        node.kind = "cylinder_edges"
    for key in ("$fn", "$fa", "$fs"):
        if key in p:
            params[key] = p[key]
    params["edges"] = keys
    node.params = params


def _to_plain(node: Node) -> None:
    _drop_default_name(node)
    p = node.params
    keep = ("size", "center") if node.kind == "cube_edges" else ("h", "r", "center")
    node.kind = "cube" if node.kind == "cube_edges" else "cylinder"
    node.params = {k: v for k, v in p.items() if k in keep or k.startswith("$")}


def finish_edges(doc: Document, edges: Iterable[tuple[int, str]], mode: str, value: float) -> list[int]:
    """Redondea (``round``), achaflana (``chamfer``) o deja vivas (``none``) las aristas indicadas.

    Hay un solo valor por pieza: aplicarlo cambia también las aristas que ya estaban tratadas.
    Devuelve los ids de los nodos que cambiaron. Lanza ValueError si alguna no se puede.
    """
    if mode not in MODES:
        raise ValueError(mode)
    if mode != "none" and not value > 0:
        raise ValueError(tr("El radio o la distancia tiene que ser mayor que 0."))
    by_node: dict[int, list[str]] = {}
    for nid, key in edges:
        by_node.setdefault(nid, [])
        if key not in by_node[nid]:
            by_node[nid].append(key)

    plans = []  # primero se comprueba todo; así un error no deja el modelo a medias
    for nid, keys in by_node.items():
        node = doc.find(nid)
        if not isinstance(node, Node) or node.kind not in ROUNDABLE:
            raise ValueError(tr("Solo se pueden redondear aristas de cube y cylinder."))
        valid = ROUNDABLE[node.kind]
        if any(k not in valid for k in keys):
            raise ValueError(f"Arista desconocida: {keys}")
        if node.kind == "cylinder" and mode != "none" and cylinder_problem(node):
            raise ValueError(cylinder_problem(node))
        current = node.params.get("edges", []) if node.kind.endswith("_edges") else []
        if not isinstance(current, list):
            raise ValueError(tr("Las aristas de esta pieza dependen de una expresión: edítalas en el código."))
        chosen = set(current) - set(keys) if mode == "none" else set(current) | set(keys)
        plans.append((node, [k for k in valid if k in chosen]))

    changed = []
    for node, chosen in plans:
        rounded = node.kind.endswith("_edges")
        if not chosen:
            if rounded:
                _to_plain(node)
                changed.append(node.id)
            continue
        if rounded:
            node.params["edges"] = chosen
        else:
            _to_rounded(node, chosen)
        if mode != "none":
            node.params.pop("rounding" if mode == "chamfer" else "chamfer", None)
            node.params[mode if mode == "chamfer" else "rounding"] = value
        changed.append(node.id)
    return changed


# --------------------------------------------------------------------------- aristas cóncavas

# Por dentro de qué se puede buscar: lo que suma material y solo traslada. Un giro, una escala o
# una resta cambiarían qué es cóncavo; ahí no se busca.
ADDITIVE = ("translate", "union", "group", "color", "render")


def _ancestry(doc: Document, node_id: int) -> list:
    """Antecesores del nodo, del documento hacia dentro."""
    parent_of = {n.id: p for n, _, p in doc.walk()}
    chain, current = [], parent_of.get(node_id)
    while current is not None:
        chain.append(current)
        current = parent_of.get(current.id)
    return chain[::-1]


def _literal(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _cube_box(node: Node, offset: np.ndarray):
    size = node.params.get("size", 1)
    if _literal(size):
        size = [size] * 3
    if not (isinstance(size, list) and len(size) == 3 and all(_literal(v) for v in size)):
        raise ValueError(tr("El tamaño de este cubo depende de una expresión: no se puede buscar sus aristas."))
    s = np.array(size, dtype=float)
    lo = -s / 2 if node.params.get("center") is True else np.zeros(3)
    return fillets.Box(node.id, offset + lo, offset + lo + s, _treated_edges(node, s))


def _treated_edges(node: Node, size: np.ndarray) -> dict:
    """Aristas redondeadas o achaflanadas de un cube_edges, con el radio que de verdad usa el
    módulo (no pasa de casi la mitad del lado más corto)."""
    if node.kind != "cube_edges":
        return {}
    p = node.params
    keys, rounding, chamfer = p.get("edges", []), p.get("rounding", 0), p.get("chamfer", 0)
    if not isinstance(keys, list) or not all(_literal(v) for v in (rounding, chamfer)):
        raise ValueError(tr("Las aristas de este cubo dependen de una expresión: no se pueden tener en cuenta."))
    mode, value = ("chamfer", chamfer) if chamfer > 0 else ("round", rounding)
    value = min(float(value), float(size.min()) / 2 * 0.9999)
    if value <= 0:
        return {}
    return {k: (mode, value) for k in keys}


def concave_fillet_group(doc: Document, ids, r: float):
    """Filetes cóncavos de radio r en las aristas interiores entre los cubos indicados.

    Devuelve (lista donde va, grupo): el grupo, con cada pieza en su multmatrix, va en el antecesor
    común de los cubos para que sume material con ellos. Lanza ValueError con el motivo si no se
    puede (piezas que no son cubos, giros o restas por medio, cubos que no se tocan, radio que no
    cabe)."""
    if not r > 0:
        raise ValueError(tr("El radio o la distancia tiene que ser mayor que 0."))
    nodes = [doc.find(i) for i in dict.fromkeys(ids)]
    if len(nodes) < 2 or any(not isinstance(n, Node) or n.kind not in ("cube", "cube_edges") for n in nodes):
        raise ValueError(tr("Selecciona dos o más cubos (cube) que se toquen cara con cara."))
    # Un cubo con aristas tratadas sirve igual: se tienen en cuenta sus redondeos.
    chains = [_ancestry(doc, n.id) for n in nodes]
    for chain in chains:
        if any(a.kind not in ADDITIVE for a in chain):
            raise ValueError(tr("Los cubos tienen que estar dentro de uniones, grupos o traslaciones: con giros, "
                                "escalas o restas por medio no se sabe qué arista es interior."))
    common = 0
    while all(len(c) > common for c in chains) and len({id(c[common]) for c in chains}) == 1:
        common += 1
    host = chains[0][common - 1] if common else None
    boxes = []
    for node, chain in zip(nodes, chains):
        offset = np.zeros(3)
        for a in chain[common:]:
            if a.kind == "translate":
                v = a.params.get("v", [0, 0, 0])
                if not (isinstance(v, list) and len(v) == 3 and all(_literal(x) for x in v)):
                    raise ValueError(tr("Una traslación depende de una expresión: no se puede saber dónde está el cubo."))
                offset = offset + np.array(v, dtype=float)
        boxes.append(_cube_box(node, offset))
    try:
        edges = fillets.concave_edges(boxes)
    except ValueError:                                  # "contact": arista de apoyo tratada
        raise ValueError(tr("Una arista que se apoya en el otro cubo ya está redondeada o achaflanada: ahí no "
                            "hay rincón que redondear. Quítale ese tratamiento o elige otros cubos.")) from None
    if not edges:
        raise ValueError(tr("Los cubos seleccionados no se tocan cara con cara: no hay aristas interiores que redondear."))
    try:
        pieces = fillets.plan_fillets(edges, float(r))
    except ValueError as exc:
        if str(exc) == "chamfer_corner":
            raise ValueError(tr("Una esquina de la pieza que sobresale está achaflanada: el filete no puede dar "
                                "la vuelta a un chaflán. Redondéala o déjala viva.")) from None
        if str(exc) == "room":
            raise ValueError(tr("El radio no cabe: alguna cara de apoyo es más corta que el radio.")) from None
        raise ValueError(tr("El radio no cabe: alguna arista es más corta que lo que se come la esquina.")) from None
    group = Node(kind="group", params={}, name=tr("Filetes cóncavos R{r}").format(r=f"{r:g}"))
    for piece in pieces:
        m = [[_tidy(v) for v in row] for row in piece.matrix.tolist()]
        child = Node(kind=piece.kind, params=dict(piece.params))
        group.children.append(Node(kind="multmatrix", params={"m": m}, children=[child]))
    target = host.children if host is not None else doc.children
    return target, group


def _tidy(v: float):
    """Números limpios en la matriz: 0, 1 y -1 enteros, el resto sin ruido de coma flotante."""
    v = round(float(v), 9) + 0.0
    return int(v) if v == int(v) else v
