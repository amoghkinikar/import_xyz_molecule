"""Geometry Nodes trees for the molecule object.

Each molecule gets one small top-level tree (``<name>_GN``), laid out left
to right in numbered, labelled frames:

    Group Input -> 1 Dynamic bonds -> 2 Color by Attribute
    -> 3 Atoms / 4 Bonds -> Join -> Group Output

The work is done by shared node groups that every molecule reuses, each
organised into labelled frames inside:

* ``XYZ Dynamic Bonds``: drop bonds longer than their per-edge
  ``BondCutoff`` at the current frame (trajectories).
* ``XYZ Hidden``: field that is 1 for atoms of hidden elements and for
  periodic ghost atoms while ghosts are switched off.
* ``XYZ Atoms``: style-dependent radii, alignment, random variation and
  instancing of the per-element template objects.
* ``XYZ Bonds``: bond tubes (radius, resolution, wireframe thinning).

The colormap lives in the molecule's own tree (frame 2): a Named
Attribute is normalised (automatic or manual range) and run through the
"Colormap" Color Ramp, whose stops can be edited freely, then stored as
``ElementColor``. The imported element colours stay untouched on the
mesh, so switching Color by Attribute off restores them.

The modifier panel groups the inputs into collapsible panels (Style,
Visibility, Color, Bonds, Instances, Animation).

Requires Blender 5.1 or newer (see blender_manifest.toml).
"""

import json

import bpy

from . import materials

# Bump when a shared group's interface or nodes change: groups with an
# older version are rebuilt in place the next time a molecule is built.
SHARED_GROUP_VERSION = 1
SHARED_VERSION_KEY = "xyz_group_version"

GROUP_DYNAMIC_BONDS = "XYZ Dynamic Bonds"
GROUP_HIDDEN = "XYZ Hidden"
GROUP_ATOMS = "XYZ Atoms"
GROUP_BONDS = "XYZ Bonds"

# Node names in the per-molecule tree that code looks up later.
COLORMAP_NODE_NAME = "Colormap"
TEMPLATES_NODE_NAME = "Atom Templates"

# Keys under which the build stores a name -> identifier map and a
# name -> default map on the node group, so lookups never have to walk
# the live interface collection.
SOCKET_ID_KEY = "xyz_socket_ids"
SOCKET_DEFAULT_KEY = "xyz_socket_defaults"
# Menu (dropdown) inputs: name -> modifier value of each item, in the
# order of the add-on's integer codes (Style: STYLE_* constants).
SOCKET_MENU_KEY = "xyz_menu_values"

# Style socket values (imported by the preset operator as well).
STYLE_BALL_AND_STICK = 0
STYLE_SPACE_FILLING = 1
STYLE_LICORICE = 2
STYLE_WIREFRAME = 3

STYLE_ITEMS = [
    ('BALL_AND_STICK', "Ball-and-Stick",
     "Atoms at covalent radius x atom scale, with bond cylinders"),
    ('SPACE_FILLING', "Space-Filling",
     "Atoms at their van der Waals radius, no bonds (CPK view)"),
    ('LICORICE', "Licorice / Sticks",
     "Uniform thin atoms and bonds of equal radius"),
    ('WIREFRAME', "Wireframe",
     "Thin bond lines only, no atom spheres"),
]

STYLE_TO_INT = {
    'BALL_AND_STICK': STYLE_BALL_AND_STICK,
    'SPACE_FILLING': STYLE_SPACE_FILLING,
    'LICORICE': STYLE_LICORICE,
    'WIREFRAME': STYLE_WIREFRAME,
}


def _socket(node, name, sock_types=None, output=False):
    """Find a (possibly type-multiplexed) node socket by name.

    Nodes like Compare, Switch, and Random Value expose one socket per data
    type under the same name; the enabled one depends on ``data_type``.
    """
    sockets = node.outputs if output else node.inputs
    matches = [s for s in sockets if s.name == name]
    if not matches:
        raise KeyError(f"{node.bl_idname} has no socket named '{name}'")
    if len(matches) == 1:
        return matches[0]
    if sock_types is not None:
        for s in matches:
            if s.type in sock_types and s.enabled:
                return s
        for s in matches:
            if s.type in sock_types:
                return s
    for s in matches:
        if s.enabled:
            return s
    return matches[0]


def iter_input_sockets(ng):
    """Snapshot of a group's input sockets as plain tuples.

    Returning a fully materialised list matters for safety, not style:
    ``interface.items_tree`` is a live RNA collection, and touching the
    node group or its modifier while an iterator over it is still open
    can invalidate that iterator and crash Blender with a use-after-free.
    Callers therefore always work from this snapshot, never from the
    collection itself.
    """
    return [
        (item.identifier, item.name, item.socket_type,
         getattr(item, "default_value", None))
        for item in ng.interface.items_tree
        if item.item_type == 'SOCKET' and item.in_out == 'INPUT'
    ]


def _write_modifier_input(mod, identifier, value):
    """Write one value onto a Geometry Nodes modifier input."""
    try:
        mod[identifier] = value
        return True
    except (KeyError, TypeError):
        return False


def _menu_values(mod, socket_name):
    if mod is None or mod.node_group is None:
        return None
    return stored_socket_map(mod.node_group, SOCKET_MENU_KEY).get(
        socket_name)


def set_gn_input(mod, socket_name, value):
    """Set a Geometry Nodes modifier input by socket name. Dropdown
    inputs (Style) take the add-on's integer code."""
    identifier = gn_input_identifier(mod, socket_name)
    if identifier is None:
        return False
    menu = _menu_values(mod, socket_name)
    if menu is not None:
        if not 0 <= int(value) < len(menu):
            return False
        value = menu[int(value)]
    return _write_modifier_input(mod, identifier, value)


def push_interface_defaults(mod):
    """Write every non-geometry group input default onto the modifier.

    Blender seeds a modifier's input values from the node group's
    interface at the moment the group is assigned. Any socket added
    afterwards has no value on the modifier, and an unset boolean reads
    as False -- which would hide the atoms and bonds entirely. Pushing
    the defaults explicitly makes the result independent of ordering.
    """
    ng = mod.node_group
    if ng is None:
        return
    ids = stored_socket_map(ng, SOCKET_ID_KEY)
    defaults = stored_socket_map(ng, SOCKET_DEFAULT_KEY)
    if ids and defaults:
        for name, default in defaults.items():
            set_gn_input(mod, name, default)
        return
    for identifier, _name, socket_type, default in iter_input_sockets(ng):
        if socket_type != 'NodeSocketGeometry' and default is not None:
            _write_modifier_input(mod, identifier, default)


def stored_socket_map(ng, key):
    """Name -> value map stored on the node group at build time, or {}."""
    try:
        raw = ng.get(key)
        return json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}


def gn_input_identifier(mod, socket_name):
    """The modifier property key ('Socket_2') for a named group input.

    Uses the map recorded when the tree was built; falls back to
    scanning the interface for node groups made by older versions.
    """
    ng = mod.node_group
    if ng is None:
        return None
    identifier = stored_socket_map(ng, SOCKET_ID_KEY).get(socket_name)
    if identifier:
        return identifier
    for identifier, name, _socket_type, _default in iter_input_sockets(ng):
        if name == socket_name:
            return identifier
    return None


def get_gn_input(mod, socket_name):
    identifier = gn_input_identifier(mod, socket_name)
    if identifier is None:
        return None
    try:
        value = mod[identifier]
    except (KeyError, TypeError):
        return None
    menu = _menu_values(mod, socket_name)
    if menu is not None:
        return menu.index(value) if value in menu else None
    return value


def find_molecule_modifier(obj):
    if obj is None:
        return None
    for mod in obj.modifiers:
        if mod.type == 'NODES' and mod.node_group is not None \
                and mod.node_group.get("xyz_molecule_tree"):
            return mod
    return None


# ---------------------------------------------------------------------------
# Small building helpers
# ---------------------------------------------------------------------------

# Frame colours (linear RGB), one per kind of stage.
_FRAME_COLORS = {
    "logic": (0.20, 0.26, 0.32),
    "color": (0.34, 0.24, 0.16),
    "atoms": (0.18, 0.30, 0.22),
    "bonds": (0.30, 0.20, 0.30),
}


class _Builder:
    """Thin wrapper that creates, labels, frames and places nodes."""

    def __init__(self, ng):
        self.ng = ng
        self.links = ng.links

    def frame(self, label, kind="logic"):
        fr = self.ng.nodes.new("NodeFrame")
        fr.label = label
        fr.label_size = 18
        fr.shrink = True
        fr.use_custom_color = True
        fr.color = _FRAME_COLORS[kind]
        return fr

    def node(self, idname, x, y, frame=None, label=None, name=None,
             **props):
        node = self.ng.nodes.new(idname)
        for key, value in props.items():    # data_type etc. come first
            setattr(node, key, value)
        if frame is not None:
            node.parent = frame
        node.location_absolute = (x, y)
        if label:
            node.label = label
        if name:
            node.name = name
        return node

    def named(self, attr_name, data_type, x, y, frame=None):
        node = self.node("GeometryNodeInputNamedAttribute", x, y, frame,
                         label=attr_name, data_type=data_type)
        node.inputs["Name"].default_value = attr_name
        return node

    def math(self, operation, x, y, frame=None, label=None, b=None):
        node = self.node("ShaderNodeMath", x, y, frame, label=label,
                         operation=operation)
        if b is not None:
            node.inputs[1].default_value = b
        return node

    def boolean(self, operation, x, y, frame=None, label=None):
        return self.node("FunctionNodeBooleanMath", x, y, frame,
                         label=label, operation=operation)

    def switch(self, input_type, x, y, frame=None, label=None):
        return self.node("GeometryNodeSwitch", x, y, frame, label=label,
                         input_type=input_type)

    def compare_int(self, a_socket, value, x, y, frame=None, label=None):
        cmp = self.node("FunctionNodeCompare", x, y, frame, label=label,
                        data_type='INT', operation='EQUAL')
        self.links.new(a_socket, _socket(cmp, "A", {'INT'}))
        _socket(cmp, "B", {'INT'}).default_value = value
        return cmp

    def link(self, from_socket, to_socket):
        self.links.new(from_socket, to_socket)


def _add_socket(ng, name, socket_type, in_out='INPUT', default=None,
                minimum=None, maximum=None, description="", parent=None):
    sock = ng.interface.new_socket(name, in_out=in_out,
                                   socket_type=socket_type,
                                   description=description, parent=parent)
    if default is not None:
        sock.default_value = default
    if minimum is not None:
        sock.min_value = minimum
    if maximum is not None:
        sock.max_value = maximum
    return sock


def _shared_group(name, build):
    """Return the shared node group ``name``, (re)building it when it is
    missing or was made by an older version of the add-on."""
    ng = bpy.data.node_groups.get(name)
    if ng is not None and ng.get(SHARED_VERSION_KEY) == SHARED_GROUP_VERSION:
        return ng
    if ng is None:
        ng = bpy.data.node_groups.new(name, 'GeometryNodeTree')
    else:
        ng.interface.clear()
        ng.nodes.clear()
    build(ng)
    ng[SHARED_VERSION_KEY] = SHARED_GROUP_VERSION
    return ng


def _group_node(b, group, x, y, frame=None, label=None, name=None):
    node = b.node("GeometryNodeGroup", x, y, frame, label=label, name=name)
    node.node_tree = group
    return node


def _tidy(ng):
    """Give every frame its own Group Input showing only the sockets that
    frame uses (no wires across the canvas), hide unused sockets and
    deselect everything."""
    group_inputs = [n for n in ng.nodes if n.bl_idname == "NodeGroupInput"]
    if len(group_inputs) == 1:
        source = group_inputs[0]
        outputs = list(source.outputs)
        by_frame = {}
        for link in list(ng.links):
            if link.from_node == source and link.to_node.parent is not None:
                by_frame.setdefault(link.to_node.parent.name, []).append(
                    (outputs.index(link.from_socket), link.to_socket))
                ng.links.remove(link)
        for frame_name, targets in by_frame.items():
            frame = ng.nodes[frame_name]
            children = [n for n in ng.nodes if n.parent == frame]
            left = min(n.location_absolute[0] for n in children)
            top = max(n.location_absolute[1] for n in children)
            gin = ng.nodes.new("NodeGroupInput")
            gin.parent = frame
            gin.location_absolute = (left - 200, top)
            for index, to_socket in targets:
                ng.links.new(gin.outputs[index], to_socket)
        if not any(link.from_node == source for link in ng.links):
            ng.nodes.remove(source)
    for node in ng.nodes:
        node.select = False
        if node.bl_idname == "NodeGroupInput":
            for sock in node.outputs:
                sock.hide = not sock.is_linked


def _io(b, in_x, out_x, y=0):
    gin = b.node("NodeGroupInput", in_x, y)
    gout = b.node("NodeGroupOutput", out_x, y)
    return gin.outputs, gout.inputs


# ---------------------------------------------------------------------------
# Automatic layout
# ---------------------------------------------------------------------------

_GAP_X = 60          # between node columns inside a frame
_GAP_Y = 30          # between stacked nodes
_FRAME_GAP_X = 160   # between stage columns of frames
_FRAME_GAP_Y = 120   # between frames stacked in one stage column


def _node_height(node):
    """Rough drawn height (node editor units) of an expanded node."""
    rows = sum(1 for s in node.outputs if s.enabled and not s.hide)
    rows += sum(1 for s in node.inputs if s.enabled and not s.hide)
    extra = 140 if node.bl_idname == "ShaderNodeValToRGB" else 0
    return 44 + 24 * rows + extra


def _layout_block(nodes, links, orig):
    """Place ``nodes`` in columns by link depth (within the block) and
    return the block's (width, height). Positions are relative to (0, 0)
    at the block's top-left; the caller offsets them."""
    members = set(nodes)
    depth = {n: 0 for n in nodes}
    for _ in range(len(nodes)):            # longest path, DAG relaxation
        changed = False
        for link in links:
            a, b = link.from_node, link.to_node
            if a in members and b in members and depth[b] <= depth[a]:
                depth[b] = depth[a] + 1
                changed = True
        if not changed:
            break
    columns = {}
    for n in nodes:
        columns.setdefault(depth[n], []).append(n)
    x, height, placed = 0, 0, {}
    for col in sorted(columns):
        # keep the vertical order the builder intended
        column = sorted(columns[col], key=lambda n: -orig[n.name][1])
        y = 0
        for n in column:
            placed[n] = (x, y)
            y -= _node_height(n) + _GAP_Y
        height = max(height, -y)
        x += max(n.width for n in column) + _GAP_X
    return x - _GAP_X, height, placed


def _auto_layout(ng, stages):
    """Arrange ``ng``: ``stages`` is a list of stage columns, each a list
    of frame labels stacked top to bottom; nodes outside frames follow in
    their own columns, ordered by the x the builder gave them."""
    links = list(ng.links)
    orig = {n.name: tuple(n.location_absolute) for n in ng.nodes}
    frames = {n.label: n for n in ng.nodes if n.bl_idname == "NodeFrame"}
    x = 0.0
    total_height = 0.0
    for stage in stages:
        y = 0.0
        width = 0.0
        for label in stage:
            frame = frames[label]
            kids = [n for n in ng.nodes if n.parent == frame]
            w, h, placed = _layout_block(kids, links, orig)
            for n, (dx, dy) in placed.items():
                n.location_absolute = (x + dx, y + dy)
            y -= h + _FRAME_GAP_Y
            width = max(width, w)
        total_height = max(total_height, -y)
        x += width + _FRAME_GAP_X
    loose = sorted((n for n in ng.nodes
                    if n.parent is None and n.bl_idname != "NodeFrame"),
                   key=lambda n: orig[n.name][0])
    if stages:
        middle = -total_height / 3
    else:
        middle = 0.0
    inputs = [n for n in loose if n.bl_idname == "NodeGroupInput"]
    others = [n for n in loose if n.bl_idname != "NodeGroupInput"]
    if inputs:                             # a leftover shared Group Input
        for n in ng.nodes:
            if n.bl_idname != "NodeFrame" and n not in inputs:
                n.location_absolute = (n.location_absolute[0]
                                       + 260, n.location_absolute[1])
        x += 260
        for n in inputs:
            n.location_absolute = (0, middle)
    for n in others:
        n.location_absolute = (x, middle)
        x += n.width + _GAP_X + 40


# ---------------------------------------------------------------------------
# Shared group: XYZ Hidden (field)
# ---------------------------------------------------------------------------

def _build_hidden(ng):
    ng.description = ("1 for atoms of hidden elements and for periodic "
                      "ghost atoms while ghosts are switched off")
    _add_socket(ng, "Show Ghost Atoms", 'NodeSocketBool', default=True)
    _add_socket(ng, "Hidden", 'NodeSocketFloat', in_out='OUTPUT')

    b = _Builder(ng)
    gi, go = _io(b, -800, 300)
    fr = b.frame("hidden = max(ElementHidden, IsGhost x ghosts off)")
    elem_hidden = b.named("ElementHidden", 'FLOAT', -550, 120, fr)
    is_ghost = b.named("IsGhost", 'FLOAT', -550, -60, fr)
    ghosts_off = b.math('SUBTRACT', -550, -240, fr, "Ghosts Off")
    ghosts_off.inputs[0].default_value = 1.0
    b.link(gi["Show Ghost Atoms"], ghosts_off.inputs[1])
    ghost_hidden = b.math('MULTIPLY', -320, -100, fr)
    b.link(is_ghost.outputs["Attribute"], ghost_hidden.inputs[0])
    b.link(ghosts_off.outputs["Value"], ghost_hidden.inputs[1])
    hidden = b.math('MAXIMUM', -120, 40, fr, "Hidden")
    b.link(elem_hidden.outputs["Attribute"], hidden.inputs[0])
    b.link(ghost_hidden.outputs["Value"], hidden.inputs[1])
    b.link(hidden.outputs["Value"], go["Hidden"])
    _tidy(ng)
    _auto_layout(ng, [[fr.label]])


# ---------------------------------------------------------------------------
# Shared group: XYZ Dynamic Bonds
# ---------------------------------------------------------------------------

def _build_dynamic_bonds(ng):
    ng.description = ("Remove bonds longer than their per-edge "
                      "BondCutoff at the current frame (trajectories)")
    _add_socket(ng, "Geometry", 'NodeSocketGeometry')
    _add_socket(ng, "Dynamic Bonds", 'NodeSocketBool', default=False)
    _add_socket(ng, "Geometry", 'NodeSocketGeometry', in_out='OUTPUT')

    b = _Builder(ng)
    gi, go = _io(b, -1000, 400)
    fr = b.frame("Bond longer than its cutoff?")
    edge_verts = b.node("GeometryNodeInputMeshEdgeVertices", -760, 0, fr)
    length = b.node("ShaderNodeVectorMath", -560, 0, fr,
                    label="Bond Length", operation='DISTANCE')
    b.link(edge_verts.outputs["Position 1"], length.inputs[0])
    b.link(edge_verts.outputs["Position 2"], length.inputs[1])
    cutoff = b.named("BondCutoff", 'FLOAT', -560, -180, fr)
    too_long = b.node("FunctionNodeCompare", -360, -60, fr,
                      label="Too Long", data_type='FLOAT',
                      operation='GREATER_THAN')
    b.link(_socket(length, "Value", output=True),
           _socket(too_long, "A", {'VALUE'}))
    b.link(cutoff.outputs["Attribute"], _socket(too_long, "B", {'VALUE'}))
    drop = b.boolean('AND', -180, -60, fr, "Drop Bond")
    b.link(gi["Dynamic Bonds"], drop.inputs[0])
    b.link(too_long.outputs["Result"], drop.inputs[1])

    delete = b.node("GeometryNodeDeleteGeometry", 120, 120,
                    label="Delete Long Bonds", domain='EDGE',
                    mode='EDGE_FACE')     # keep the vertices (atoms)
    b.link(gi["Geometry"], delete.inputs["Geometry"])
    b.link(drop.outputs["Boolean"], delete.inputs["Selection"])
    b.link(delete.outputs["Geometry"], go["Geometry"])
    _tidy(ng)
    _auto_layout(ng, [[fr.label]])


# ---------------------------------------------------------------------------
# Shared group: XYZ Atoms
# ---------------------------------------------------------------------------

def _build_atoms(ng):
    ng.description = ("Instance the per-element template objects on the "
                      "visible atoms, sized by display style")
    _add_socket(ng, "Geometry", 'NodeSocketGeometry')
    _add_socket(ng, "Templates", 'NodeSocketGeometry',
                description="Collection Info instances, one per element")
    _add_socket(ng, "Style", 'NodeSocketInt', default=0, minimum=0,
                maximum=3)
    _add_socket(ng, "Atom Scale", 'NodeSocketFloat', default=0.7,
                minimum=0.0)
    _add_socket(ng, "Bond Radius", 'NodeSocketFloat', default=0.1,
                minimum=0.0)
    _add_socket(ng, "Show Atoms", 'NodeSocketBool', default=True)
    _add_socket(ng, "Show Ghost Atoms", 'NodeSocketBool', default=True)
    _add_socket(ng, "Dynamic Bonds", 'NodeSocketBool', default=False)
    _add_socket(ng, "Random Rotation", 'NodeSocketFloat', default=0.0,
                minimum=0.0, maximum=1.0)
    _add_socket(ng, "Scale Jitter", 'NodeSocketFloat', default=0.0,
                minimum=0.0, maximum=1.0)
    _add_socket(ng, "Seed", 'NodeSocketInt', default=0)
    _add_socket(ng, "Align to Vector", 'NodeSocketBool', default=False)
    _add_socket(ng, "Vector Attribute", 'NodeSocketString',
                default="BondDir")
    _add_socket(ng, "Atoms", 'NodeSocketGeometry', in_out='OUTPUT')

    b = _Builder(ng)
    gi, go = _io(b, -1900, 1560)
    hidden_group = _shared_group(GROUP_HIDDEN, _build_hidden)

    # ---- which atoms are drawn -------------------------------------------
    fr = b.frame("Which atoms are drawn")
    hidden = _group_node(b, hidden_group, -1600, 700, fr, "Hidden")
    b.link(gi["Show Ghost Atoms"], hidden.inputs["Show Ghost Atoms"])
    hide = b.math('GREATER_THAN', -1400, 700, fr, "Hidden > 0.5", b=0.5)
    b.link(hidden.outputs["Hidden"], hide.inputs[0])
    # A ghost only terminates a periodic bond: once dynamic bonds removed
    # that bond, hide the ghost too.
    neighbors = b.node("GeometryNodeInputMeshVertexNeighbors", -1600, 500,
                       fr)
    no_bonds = b.node("FunctionNodeCompare", -1400, 500, fr,
                      label="No Bonds Left", data_type='INT',
                      operation='EQUAL')
    b.link(neighbors.outputs["Vertex Count"],
           _socket(no_bonds, "A", {'INT'}))
    _socket(no_bonds, "B", {'INT'}).default_value = 0
    is_ghost = b.named("IsGhost", 'BOOLEAN', -1400, 340, fr)
    orphan = b.boolean('AND', -1200, 520, fr, "Dynamic & No Bonds")
    b.link(gi["Dynamic Bonds"], orphan.inputs[0])
    b.link(no_bonds.outputs["Result"], orphan.inputs[1])
    orphan_ghost = b.boolean('AND', -1040, 460, fr, "Orphan Ghost")
    b.link(orphan.outputs["Boolean"], orphan_ghost.inputs[0])
    b.link(is_ghost.outputs["Attribute"], orphan_ghost.inputs[1])
    drop = b.boolean('OR', -880, 620, fr, "Drop Atom")
    b.link(hide.outputs["Value"], drop.inputs[0])
    b.link(orphan_ghost.outputs["Boolean"], drop.inputs[1])
    delete = b.node("GeometryNodeDeleteGeometry", -700, 820, fr,
                    label="Delete Hidden Atoms", domain='POINT')
    b.link(gi["Geometry"], delete.inputs["Geometry"])
    b.link(drop.outputs["Boolean"], delete.inputs["Selection"])
    points = b.node("GeometryNodeMeshToPoints", -500, 820, fr)
    b.link(delete.outputs["Geometry"], points.inputs["Mesh"])

    # ---- radius per style -------------------------------------------------
    fr = b.frame("Radius per style")
    is_sf = b.compare_int(gi["Style"], STYLE_SPACE_FILLING, -1600, 80, fr,
                          "Space-Filling?")
    is_lic = b.compare_int(gi["Style"], STYLE_LICORICE, -1600, -100, fr,
                           "Licorice?")
    covalent = b.named("AtomRadius", 'FLOAT', -1400, 80, fr)
    vdw = b.named("VdWRadius", 'FLOAT', -1400, -80, fr)
    pick = b.switch('FLOAT', -1180, 40, fr, "Covalent / vdW")
    b.link(is_sf.outputs["Result"], pick.inputs["Switch"])
    b.link(covalent.outputs["Attribute"], _socket(pick, "False", {'VALUE'}))
    b.link(vdw.outputs["Attribute"], _socket(pick, "True", {'VALUE'}))
    scaled = b.math('MULTIPLY', -1000, 40, fr, "x Atom Scale")
    b.link(_socket(pick, "Output", output=True), scaled.inputs[0])
    b.link(gi["Atom Scale"], scaled.inputs[1])
    radius = b.switch('FLOAT', -820, -20, fr, "Licorice: Bond Radius")
    b.link(is_lic.outputs["Result"], radius.inputs["Switch"])
    b.link(scaled.outputs["Value"], _socket(radius, "False", {'VALUE'}))
    b.link(gi["Bond Radius"], _socket(radius, "True", {'VALUE'}))

    # ---- orientation -----------------------------------------------------
    fr = b.frame("Orientation (align +Z to a vector attribute)")
    vector = b.node("GeometryNodeInputNamedAttribute", -1180, -320, fr,
                    label="Vector Attribute", data_type='FLOAT_VECTOR')
    b.link(gi["Vector Attribute"], vector.inputs["Name"])
    align = b.node("FunctionNodeAlignRotationToVector", -960, -320, fr,
                   axis='Z')
    b.link(gi["Align to Vector"], _socket(align, "Factor"))
    b.link(vector.outputs["Attribute"], _socket(align, "Vector"))

    # ---- instancing ------------------------------------------------------
    fr = b.frame("Instance one template per element", "atoms")
    elem_index = b.named("IndexOfElement", 'INT', -220, 640, fr)
    instance = b.node("GeometryNodeInstanceOnPoints", 20, 820, fr)
    instance.inputs["Pick Instance"].default_value = True
    b.link(points.outputs["Points"], instance.inputs["Points"])
    b.link(gi["Templates"], instance.inputs["Instance"])
    b.link(elem_index.outputs["Attribute"],
           instance.inputs["Instance Index"])
    b.link(_socket(radius, "Output", output=True), instance.inputs["Scale"])
    b.link(align.outputs["Rotation"], instance.inputs["Rotation"])
    # No Set Material on purpose: the sphere templates carry the atom
    # material, and swapped-in objects keep their own materials.

    # ---- random variation --------------------------------------------------
    fr = b.frame("Random variation (rotation, scale jitter)")
    rot_max = b.node("ShaderNodeVectorMath", -260, 300, fr,
                     label="Max Angle", operation='SCALE')
    rot_max.inputs[0].default_value = (3.14159, 3.14159, 3.14159)
    b.link(gi["Random Rotation"], _socket(rot_max, "Scale"))
    rot_min = b.node("ShaderNodeVectorMath", -260, 140, fr,
                     label="Min Angle", operation='SCALE')
    b.link(rot_max.outputs["Vector"], rot_min.inputs[0])
    _socket(rot_min, "Scale").default_value = -1.0
    rand_rot = b.node("FunctionNodeRandomValue", -60, 260, fr,
                      label="Random Rotation", data_type='FLOAT_VECTOR')
    b.link(rot_min.outputs["Vector"], _socket(rand_rot, "Min", {'VECTOR'}))
    b.link(rot_max.outputs["Vector"], _socket(rand_rot, "Max", {'VECTOR'}))
    b.link(gi["Seed"], _socket(rand_rot, "Seed"))

    seed2 = b.math('ADD', -260, -40, fr, "Seed + 1", b=1.0)
    b.link(gi["Seed"], seed2.inputs[0])
    rand_scale = b.node("FunctionNodeRandomValue", -60, -40, fr,
                        label="Random Scale", data_type='FLOAT')
    _socket(rand_scale, "Min", {'VALUE'}).default_value = -1.0
    _socket(rand_scale, "Max", {'VALUE'}).default_value = 1.0
    b.link(seed2.outputs["Value"], _socket(rand_scale, "Seed"))
    jitter = b.math('MULTIPLY', 140, -40, fr, "x Scale Jitter")
    b.link(_socket(rand_scale, "Value", {'VALUE'}, output=True),
           jitter.inputs[0])
    b.link(gi["Scale Jitter"], jitter.inputs[1])
    jitter1 = b.math('ADD', 320, -40, fr, "1 + Jitter", b=1.0)
    b.link(jitter.outputs["Value"], jitter1.inputs[0])

    fr = b.frame("Apply variation", "atoms")
    rotate = b.node("GeometryNodeRotateInstances", 280, 820, fr)
    b.link(instance.outputs["Instances"], rotate.inputs["Instances"])
    b.link(_socket(rand_rot, "Value", {'VECTOR'}, output=True),
           rotate.inputs["Rotation"])
    scale = b.node("GeometryNodeScaleInstances", 500, 820, fr)
    b.link(rotate.outputs["Instances"], scale.inputs["Instances"])
    b.link(jitter1.outputs["Value"], scale.inputs["Scale"])

    # ---- show / hide -----------------------------------------------------
    fr = b.frame("Shown unless Show Atoms is off or style is Wireframe")
    is_wire = b.compare_int(gi["Style"], STYLE_WIREFRAME, 780, 560, fr,
                            "Wireframe?")
    not_wire = b.boolean('NOT', 960, 560, fr)
    b.link(is_wire.outputs["Result"], not_wire.inputs[0])
    visible = b.boolean('AND', 1120, 600, fr, "Atoms Visible")
    b.link(gi["Show Atoms"], visible.inputs[0])
    b.link(not_wire.outputs["Boolean"], visible.inputs[1])
    out = b.switch('GEOMETRY', 1300, 820, fr, "Show Atoms")
    b.link(visible.outputs["Boolean"], out.inputs["Switch"])
    b.link(scale.outputs["Instances"], _socket(out, "True", {'GEOMETRY'}))
    b.link(_socket(out, "Output", output=True), go["Atoms"])
    _tidy(ng)
    _auto_layout(ng, [
        ["Which atoms are drawn", "Radius per style",
         "Orientation (align +Z to a vector attribute)"],
        ["Instance one template per element",
         "Random variation (rotation, scale jitter)"],
        ["Apply variation"],
        ["Shown unless Show Atoms is off or style is Wireframe"],
    ])


# ---------------------------------------------------------------------------
# Shared group: XYZ Bonds
# ---------------------------------------------------------------------------

def _build_bonds(ng):
    ng.description = "Bond tubes along the mesh edges between visible atoms"
    _add_socket(ng, "Geometry", 'NodeSocketGeometry')
    _add_socket(ng, "Style", 'NodeSocketInt', default=0, minimum=0,
                maximum=3)
    _add_socket(ng, "Bond Radius", 'NodeSocketFloat', default=0.1,
                minimum=0.0)
    _add_socket(ng, "Show Bonds", 'NodeSocketBool', default=True)
    _add_socket(ng, "Show Ghost Atoms", 'NodeSocketBool', default=True)
    _add_socket(ng, "Material", 'NodeSocketMaterial')
    _add_socket(ng, "Resolution", 'NodeSocketInt', default=32, minimum=3,
                maximum=256)
    _add_socket(ng, "Wireframe Scale", 'NodeSocketFloat', default=0.35,
                minimum=0.0, maximum=1.0)
    _add_socket(ng, "Bonds", 'NodeSocketGeometry', in_out='OUTPUT')

    b = _Builder(ng)
    gi, go = _io(b, -1500, 1100)
    hidden_group = _shared_group(GROUP_HIDDEN, _build_hidden)

    fr = b.frame("Drop bonds touching hidden atoms")
    hidden = _group_node(b, hidden_group, -1250, 120, fr, "Hidden")
    b.link(gi["Show Ghost Atoms"], hidden.inputs["Show Ghost Atoms"])
    # Evaluated on edges, so Hidden is the mean of the two end atoms.
    hide = b.math('GREATER_THAN', -1050, 120, fr, "Either End Hidden",
                  b=0.25)
    b.link(hidden.outputs["Hidden"], hide.inputs[0])
    delete = b.node("GeometryNodeDeleteGeometry", -850, 300, fr,
                    label="Delete Hidden Bonds", domain='EDGE')
    b.link(gi["Geometry"], delete.inputs["Geometry"])
    b.link(hide.outputs["Value"], delete.inputs["Selection"])

    fr = b.frame("Tube radius per style")
    is_wire = b.compare_int(gi["Style"], STYLE_WIREFRAME, -1050, -200, fr,
                            "Wireframe?")
    thin = b.math('MULTIPLY', -1050, -380, fr, "x Wireframe Scale")
    b.link(gi["Bond Radius"], thin.inputs[0])
    b.link(gi["Wireframe Scale"], thin.inputs[1])
    radius = b.switch('FLOAT', -850, -260, fr, "Radius")
    b.link(is_wire.outputs["Result"], radius.inputs["Switch"])
    b.link(gi["Bond Radius"], _socket(radius, "False", {'VALUE'}))
    b.link(thin.outputs["Value"], _socket(radius, "True", {'VALUE'}))

    fr = b.frame("Bond tubes", "bonds")
    to_curve = b.node("GeometryNodeMeshToCurve", -600, 300, fr)
    b.link(delete.outputs["Geometry"], to_curve.inputs["Mesh"])
    circle = b.node("GeometryNodeCurvePrimitiveCircle", -600, 60, fr,
                    label="Profile")
    b.link(gi["Resolution"], circle.inputs["Resolution"])
    b.link(_socket(radius, "Output", output=True), circle.inputs["Radius"])
    to_mesh = b.node("GeometryNodeCurveToMesh", -380, 300, fr)
    to_mesh.inputs["Fill Caps"].default_value = True
    b.link(to_curve.outputs["Curve"], to_mesh.inputs["Curve"])
    b.link(circle.outputs["Curve"], to_mesh.inputs["Profile Curve"])
    smooth = b.node("GeometryNodeSetShadeSmooth", -180, 300, fr)
    b.link(to_mesh.outputs["Mesh"], smooth.inputs["Geometry"])
    material = b.node("GeometryNodeSetMaterial", 20, 300, fr)
    b.link(smooth.outputs["Geometry"], material.inputs["Geometry"])
    b.link(gi["Material"], material.inputs["Material"])

    fr = b.frame("Shown unless Show Bonds is off or style is Space-Filling")
    is_sf = b.compare_int(gi["Style"], STYLE_SPACE_FILLING, 260, 100, fr,
                          "Space-Filling?")
    not_sf = b.boolean('NOT', 440, 100, fr)
    b.link(is_sf.outputs["Result"], not_sf.inputs[0])
    visible = b.boolean('AND', 600, 140, fr, "Bonds Visible")
    b.link(gi["Show Bonds"], visible.inputs[0])
    b.link(not_sf.outputs["Boolean"], visible.inputs[1])
    out = b.switch('GEOMETRY', 800, 300, fr, "Show Bonds")
    b.link(visible.outputs["Boolean"], out.inputs["Switch"])
    b.link(material.outputs["Geometry"], _socket(out, "True", {'GEOMETRY'}))
    b.link(_socket(out, "Output", output=True), go["Bonds"])
    _tidy(ng)
    _auto_layout(ng, [
        ["Drop bonds touching hidden atoms", "Tube radius per style"],
        ["Bond tubes"],
        ["Shown unless Show Bonds is off or style is Space-Filling"],
    ])


# ---------------------------------------------------------------------------
# Per-molecule tree
# ---------------------------------------------------------------------------

def _molecule_interface(ng, atom_scale, bond_radius):
    """Modifier inputs, grouped into collapsible panels. Returns
    (name -> identifier, name -> default)."""
    ids, defaults = {}, {}

    def add(name, socket_type, default, parent, **kw):
        sock = _add_socket(ng, name, socket_type, default=default,
                           parent=parent, **kw)
        ids[name] = sock.identifier
        defaults[name] = default

    iface = ng.interface
    _add_socket(ng, "Geometry", 'NodeSocketGeometry')
    _add_socket(ng, "Geometry", 'NodeSocketGeometry', in_out='OUTPUT')

    p = iface.new_panel("Style")
    add("Style", 'NodeSocketMenu', None, p,
        description="Display style of atoms and bonds")
    defaults["Style"] = STYLE_BALL_AND_STICK
    add("Atom Scale", 'NodeSocketFloat', atom_scale, p, minimum=0.0,
        description="Sphere radius as a fraction of the element radius")
    add("Bond Radius", 'NodeSocketFloat', bond_radius, p, minimum=0.0,
        description="Radius of the bond cylinders (Angstrom)")

    p = iface.new_panel("Visibility")
    add("Show Atoms", 'NodeSocketBool', True, p,
        description="Display atom spheres")
    add("Show Bonds", 'NodeSocketBool', True, p, description="Display bonds")
    add("Show Ghost Atoms", 'NodeSocketBool', True, p,
        description="Display periodic-image atoms at cell boundaries")

    p = iface.new_panel("Color", default_closed=True)
    add("Color by Attribute", 'NodeSocketBool', False, p,
        description="Colour atoms and bonds through the Color Ramp in the "
                    "'Color by Attribute' frame instead of by element")
    add("Color Attribute", 'NodeSocketString', "AtomicNumber", p,
        description="Scalar point attribute to colour by (charge, "
                    "AtomicNumber, ...)")
    add("Auto Range", 'NodeSocketBool', True, p,
        description="Map the attribute's own min..max onto the ramp")
    add("Color Min", 'NodeSocketFloat', 0.0, p,
        description="Value at the left end of the ramp (Auto Range off)")
    add("Color Max", 'NodeSocketFloat', 1.0, p,
        description="Value at the right end of the ramp (Auto Range off)")

    p = iface.new_panel("Bonds", default_closed=True)
    add("Bond Resolution", 'NodeSocketInt', 32, p, minimum=3, maximum=256,
        description="Segments around each bond tube")
    add("Wireframe Bond Scale", 'NodeSocketFloat', 0.35, p, minimum=0.0,
        maximum=1.0, description="Bond radius factor in Wireframe style")

    p = iface.new_panel("Instances", default_closed=True)
    add("Random Rotation", 'NodeSocketFloat', 0.0, p, minimum=0.0,
        maximum=1.0,
        description="Random per-instance rotation (0 = none, 1 = fully "
                    "random)")
    add("Scale Jitter", 'NodeSocketFloat', 0.0, p, minimum=0.0, maximum=1.0,
        description="Random per-instance scale variation")
    add("Seed", 'NodeSocketInt', 0, p,
        description="Random seed for rotation/scale variation")
    add("Align to Vector", 'NodeSocketBool', False, p,
        description="Align instance +Z to the vector attribute below")
    add("Vector Attribute", 'NodeSocketString', "BondDir", p,
        description="Per-point vector attribute used for alignment "
                    "(e.g. BondDir, forces)")

    p = iface.new_panel("Animation", default_closed=True)
    add("Dynamic Bonds", 'NodeSocketBool', False, p,
        description="Hide bonds longer than their per-edge 'BondCutoff' "
                    "at the current frame (animated trajectories)")
    return ids, defaults


def create_molecule_geometry_nodes(obj, atom_material, bond_material,
                                   atom_collection, group_name,
                                   atom_scale=0.7, bond_radius=0.1,
                                   colormap='VIRIDIS'):
    """Build the molecule's Geometry Nodes tree and modifier on ``obj``."""
    assert obj.type == 'MESH'

    ng = bpy.data.node_groups.new(group_name, 'GeometryNodeTree')
    ng["xyz_molecule_tree"] = True
    ids, defaults = _molecule_interface(ng, atom_scale, bond_radius)
    ng[SOCKET_ID_KEY] = json.dumps(ids)
    ng[SOCKET_DEFAULT_KEY] = json.dumps(defaults)

    dyn_group = _shared_group(GROUP_DYNAMIC_BONDS, _build_dynamic_bonds)
    atoms_group = _shared_group(GROUP_ATOMS, _build_atoms)
    bonds_group = _shared_group(GROUP_BONDS, _build_bonds)

    b = _Builder(ng)
    gi, go = _io(b, -1800, 2000)

    # ---- display style dropdown ----------------------------------------
    fr = b.frame("Display style")
    menu = b.node("GeometryNodeMenuSwitch", -1500, -300, fr,
                  label="Style", data_type='INT')
    menu.enum_items.clear()
    for _key, label, description in STYLE_ITEMS:
        item = menu.enum_items.new(label)
        item.description = description
    item_sockets = [s for s in menu.inputs if s.name != "Menu"
                    and s.identifier.startswith("Item_")]
    for code, sock in enumerate(item_sockets):
        sock.default_value = code
    b.link(gi["Style"], menu.inputs["Menu"])
    style = menu.outputs[0]
    # The modifier stores a dropdown choice as the item's number, which
    # Blender only exposes through the item socket's "Item_<n>" name.
    ng[SOCKET_MENU_KEY] = json.dumps(
        {"Style": [int(s.identifier.split("_")[1]) for s in item_sockets]})
    for item in ng.interface.items_tree:
        if item.item_type == 'SOCKET' and item.name == "Style":
            item.default_value = STYLE_ITEMS[0][1]

    # ---- dynamic bonds ---------------------------------------------------
    fr = b.frame("1  Dynamic bonds (trajectories)")
    dyn = _group_node(b, dyn_group, -1500, 0, fr, "Dynamic Bonds")
    b.link(gi["Geometry"], dyn.inputs["Geometry"])
    b.link(gi["Dynamic Bonds"], dyn.inputs["Dynamic Bonds"])
    geometry = dyn.outputs["Geometry"]

    # ---- color by attribute ----------------------------------------------
    fr = b.frame("2  Color by Attribute (edit the Colormap ramp freely)",
                 "color")
    value = b.node("GeometryNodeInputNamedAttribute", -950, -260, fr,
                   label="Color Attribute", data_type='FLOAT')
    b.link(gi["Color Attribute"], value.inputs["Name"])
    stats = b.node("GeometryNodeAttributeStatistic", -750, -420, fr,
                   label="Attribute Range", data_type='FLOAT',
                   domain='POINT')
    b.link(geometry, stats.inputs["Geometry"])
    b.link(value.outputs["Attribute"], _socket(stats, "Attribute"))
    lo = b.switch('FLOAT', -540, -360, fr, "Min (auto / manual)")
    b.link(gi["Auto Range"], lo.inputs["Switch"])
    b.link(gi["Color Min"], _socket(lo, "False", {'VALUE'}))
    b.link(_socket(stats, "Min", output=True),
           _socket(lo, "True", {'VALUE'}))
    hi = b.switch('FLOAT', -540, -540, fr, "Max (auto / manual)")
    b.link(gi["Auto Range"], hi.inputs["Switch"])
    b.link(gi["Color Max"], _socket(hi, "False", {'VALUE'}))
    b.link(_socket(stats, "Max", output=True),
           _socket(hi, "True", {'VALUE'}))
    normalise = b.node("ShaderNodeMapRange", -340, -260, fr,
                       label="Normalise to 0..1", data_type='FLOAT',
                       clamp=True)
    b.link(value.outputs["Attribute"], _socket(normalise, "Value"))
    b.link(_socket(lo, "Output", output=True),
           _socket(normalise, "From Min", {'VALUE'}))
    b.link(_socket(hi, "Output", output=True),
           _socket(normalise, "From Max", {'VALUE'}))
    # A constant attribute has no range: use the middle of the ramp.
    flat = b.node("FunctionNodeCompare", -340, -500, fr,
                  label="Constant?", data_type='FLOAT', operation='EQUAL')
    b.link(_socket(lo, "Output", output=True),
           _socket(flat, "A", {'VALUE'}))
    b.link(_socket(hi, "Output", output=True),
           _socket(flat, "B", {'VALUE'}))
    _socket(flat, "Epsilon").default_value = 1e-12
    factor = b.switch('FLOAT', -140, -340, fr, "Factor")
    b.link(flat.outputs["Result"], factor.inputs["Switch"])
    b.link(_socket(normalise, "Result", output=True),
           _socket(factor, "False", {'VALUE'}))
    _socket(factor, "True", {'VALUE'}).default_value = 0.5
    ramp = b.node("ShaderNodeValToRGB", 60, -260, fr, label="Colormap",
                  name=COLORMAP_NODE_NAME)
    materials.set_ramp_colormap(ramp, colormap)
    b.link(_socket(factor, "Output", output=True), ramp.inputs["Fac"])
    store = b.node("GeometryNodeStoreNamedAttribute", 360, 0, fr,
                   label="Store ElementColor", data_type='FLOAT_VECTOR',
                   domain='POINT')
    store.inputs["Name"].default_value = "ElementColor"
    b.link(geometry, store.inputs["Geometry"])
    b.link(ramp.outputs["Color"], _socket(store, "Value"))
    use = b.switch('GEOMETRY', 580, 0, fr, "Element / Attribute Colors")
    b.link(gi["Color by Attribute"], use.inputs["Switch"])
    b.link(geometry, _socket(use, "False", {'GEOMETRY'}))
    b.link(store.outputs["Geometry"], _socket(use, "True", {'GEOMETRY'}))
    colored = _socket(use, "Output", output=True)

    # ---- atoms -----------------------------------------------------------
    fr = b.frame("3  Atoms", "atoms")
    templates = b.node("GeometryNodeCollectionInfo", 1120, 420, fr,
                       label="Atom Templates", name=TEMPLATES_NODE_NAME)
    templates.inputs["Collection"].default_value = atom_collection
    templates.inputs["Separate Children"].default_value = True
    templates.inputs["Reset Children"].default_value = True
    atoms = _group_node(b, atoms_group, 1380, 260, fr, "Atoms")
    b.link(colored, atoms.inputs["Geometry"])
    b.link(templates.outputs["Instances"], atoms.inputs["Templates"])
    b.link(style, atoms.inputs["Style"])
    for name in ("Atom Scale", "Bond Radius", "Show Atoms",
                 "Show Ghost Atoms", "Dynamic Bonds", "Random Rotation",
                 "Scale Jitter", "Seed", "Align to Vector",
                 "Vector Attribute"):
        b.link(gi[name], atoms.inputs[name])

    # ---- bonds -----------------------------------------------------------
    fr = b.frame("4  Bonds", "bonds")
    bonds = _group_node(b, bonds_group, 1380, -300, fr, "Bonds")
    b.link(colored, bonds.inputs["Geometry"])
    bonds.inputs["Material"].default_value = bond_material
    b.link(style, bonds.inputs["Style"])
    for src, dst in (("Bond Radius", "Bond Radius"),
                     ("Show Bonds", "Show Bonds"),
                     ("Show Ghost Atoms", "Show Ghost Atoms"),
                     ("Bond Resolution", "Resolution"),
                     ("Wireframe Bond Scale", "Wireframe Scale")):
        b.link(gi[src], bonds.inputs[dst])

    join = b.node("GeometryNodeJoinGeometry", 1700, 0)
    b.link(atoms.outputs["Atoms"], join.inputs["Geometry"])
    b.link(bonds.outputs["Bonds"], join.inputs["Geometry"])
    b.link(join.outputs["Geometry"], go["Geometry"])
    _tidy(ng)
    _auto_layout(ng, [
        ["1  Dynamic bonds (trajectories)", "Display style"],
        ["2  Color by Attribute (edit the Colormap ramp freely)"],
        ["3  Atoms", "4  Bonds"],
    ])

    # Assign the finished group only now, so the modifier is seeded from
    # a complete interface, then push every default explicitly.
    mod = obj.modifiers.new("Molecule", 'NODES')
    mod.node_group = ng
    push_interface_defaults(mod)
    return mod


def needs_upgrade(mod):
    """True for a tree made by add-on 2.2.0 or older (no colour stage)."""
    return mod is not None and gn_input_identifier(
        mod, "Color by Attribute") is None


def find_colormap_node(mod):
    if mod is None or mod.node_group is None:
        return None
    return mod.node_group.nodes.get(COLORMAP_NODE_NAME)
