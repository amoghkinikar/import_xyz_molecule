"""Headless smoke test inside real Blender.

Run from the repository root:

    blender -b --factory-startup --python-exit-code 1 \
        -P tests/blender_smoke_test.py

On Windows, use the full path to blender.exe, e.g.
    "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" -b ...

Prints one PASS/FAIL line per check and exits with code 1 on any
failure. Paste the whole output back.
"""

import json
import os
import struct
import sys
import tempfile
import traceback

import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import import_xyz_molecule as addon  # noqa: E402
from import_xyz_molecule import builder, nodes, scene  # noqa: E402

RESULTS = []


def check(name, condition, detail=""):
    RESULTS.append(bool(condition))
    print(f"{'PASS' if condition else 'FAIL'}  {name}"
          + (f"  [{detail}]" if detail else ""))


def write(tmp, name, text):
    path = os.path.join(tmp, name)
    with open(path, "w") as fh:
        fh.write(text)
    return path


def png_size(path):
    with open(path, "rb") as fh:
        head = fh.read(24)
    return struct.unpack(">II", head[16:24])


def import_xyz(path, **kw):
    before = set(bpy.data.objects)
    result = bpy.ops.import_mesh.xyz_molecule(filepath=path, **kw)
    new = [o for o in bpy.data.objects
           if o not in before and builder.is_molecule(o)]
    return result, (new[0] if new else None)


def evaluated_counts(obj):
    """(atom instances, bond polygons) of the evaluated molecule."""
    dg = bpy.context.evaluated_depsgraph_get()
    dg.update()
    instances = sum(1 for inst in dg.object_instances
                    if inst.is_instance and inst.parent
                    and inst.parent.original == obj)
    ev = obj.evaluated_get(dg)
    mesh = ev.to_mesh()
    polys = len(mesh.polygons) if mesh else 0
    ev.to_mesh_clear()
    return instances, polys


def activate(obj):
    for other in bpy.context.selected_objects:
        other.select_set(False)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def point_values(obj, name, prop="value"):
    attr = obj.data.attributes.get(name)
    if attr is None:
        return None
    width = 3 if prop in ("vector", "color") else 1
    if prop == "color":
        width = 4
    vals = [0.0] * (width * len(attr.data))
    attr.data.foreach_get(prop, vals)
    return vals


def evaluated_bond_colors(obj):
    """ElementColor values on the evaluated (realised) bond mesh."""
    dg = bpy.context.evaluated_depsgraph_get()
    dg.update()
    ev = obj.evaluated_get(dg)
    mesh = ev.to_mesh()
    try:
        attr = mesh.attributes.get("ElementColor")
        if attr is None:
            return None
        vals = [0.0] * (3 * len(attr.data))
        attr.data.foreach_get("vector", vals)
        return [round(v, 5) for v in vals]
    finally:
        ev.to_mesh_clear()


def real_atom_count(obj):
    return sum(json.loads(obj.get(builder.PROP_COUNTS, "{}")).values())


def feature_checks(tmp):
    """Sidebar operators on a small periodic molecule with a charge
    column, plus CSV import."""
    text = (
        "5\n"
        'Lattice="6 0 0 0 6 0 0 0 6" '
        "Properties=species:S:1:pos:R:3:charge:R:1 pbc=\"T T T\"\n"
        "C 3 3 3 -0.4\n"
        "H 3.63 3.63 3.63 0.1\n"
        "H 2.37 2.37 3.63 0.1\n"
        "H 2.37 3.63 2.37 0.1\n"
        "H 3.63 2.37 2.37 0.1\n"
    )
    path = write(tmp, "ch4.extxyz", text)
    res, obj = import_xyz(path)
    check("features: CH4 import finished", res == {'FINISHED'} and obj, res)
    if obj is None:
        return
    activate(obj)
    check("features: charge column imported",
          obj.data.attributes.get("charge") is not None)
    elems = builder.get_molecule_elements(obj)
    h_index = elems.index("H")
    mod = nodes.find_molecule_modifier(obj)

    # display style
    bpy.ops.xyz_molecule.set_style(style='SPACE_FILLING')
    check("features: style Space-Filling",
          nodes.get_gn_input(mod, "Style") == nodes.STYLE_SPACE_FILLING)
    _atoms, sf_polys = evaluated_counts(obj)
    check("features: Space-Filling draws no bonds", sf_polys == 0, sf_polys)
    bpy.ops.xyz_molecule.set_style(style='BALL_AND_STICK')
    _atoms, bs_polys = evaluated_counts(obj)
    check("features: Ball-and-Stick draws bonds again", bs_polys > 0,
          bs_polys)

    # hide / show hydrogens
    index = point_values(obj, "IndexOfElement")
    n_h = sum(1 for i in index if i == h_index)
    bpy.ops.xyz_molecule.hide_hydrogens()
    hidden = point_values(obj, "ElementHidden")
    check("features: Hide Hydrogens hides every H",
          hidden is not None and sum(hidden) == n_h and n_h >= 4,
          f"{None if hidden is None else sum(hidden)} of {n_h}")
    bpy.ops.xyz_molecule.hide_hydrogens()
    check("features: Hide Hydrogens again shows them",
          sum(point_values(obj, "ElementHidden")) == 0)
    bpy.ops.xyz_molecule.toggle_element(element="C")
    bpy.ops.xyz_molecule.show_all_elements()
    check("features: Show All", sum(point_values(obj, "ElementHidden")) == 0)

    # select element, object mode and edit mode
    bpy.ops.xyz_molecule.select_element(element="H")
    sel = [i for i, v in enumerate(obj.data.vertices) if v.select]
    check("features: select H (object mode)",
          len(sel) == n_h and all(index[i] == h_index for i in sel),
          len(sel))
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.xyz_molecule.select_element(element="C")
    bpy.ops.mesh.xyz_attribute_to_selection(
        attr_name="Tag", domain='POINT', data_type='FLOAT',
        value_float=2.0, only_selected=True)
    bpy.ops.object.mode_set(mode='OBJECT')
    sel = [i for i, v in enumerate(obj.data.vertices) if v.select]
    check("features: select C (edit mode)",
          sel and all(index[i] == elems.index("C") for i in sel), len(sel))
    tag = point_values(obj, "Tag")
    check("features: attribute stamp on selection",
          tag is not None and sum(tag) == 2.0 * len(sel), tag)

    # node tree organisation
    tree = mod.node_group
    frames = [n for n in tree.nodes if n.bl_idname == "NodeFrame"]
    groups = {n.node_tree.name for n in tree.nodes
              if n.bl_idname == "GeometryNodeGroup"}
    check("nodes: top-level tree has labelled frames",
          len(frames) >= 4 and all(f.label for f in frames), len(frames))
    check("nodes: shared Atoms / Bonds / Dynamic Bonds groups used",
          {nodes.GROUP_ATOMS, nodes.GROUP_BONDS,
           nodes.GROUP_DYNAMIC_BONDS} <= groups, sorted(groups))
    check("nodes: top-level tree is small",
          len(tree.nodes) <= 30, len(tree.nodes))
    unframed = [n.name for n in tree.nodes
                if n.parent is None and n.bl_idname not in (
                    "NodeFrame", "NodeGroupInput", "NodeGroupOutput",
                    "GeometryNodeJoinGeometry")]
    check("nodes: every working node sits in a frame", not unframed,
          unframed)
    panels = [i.name for i in tree.interface.items_tree
              if i.item_type == 'PANEL']
    check("nodes: modifier inputs grouped in panels",
          {"Style", "Visibility", "Color", "Instances"} <= set(panels),
          panels)
    check("nodes: shared groups are reused by a second molecule",
          len([g for g in bpy.data.node_groups
               if g.name.startswith(nodes.GROUP_ATOMS)]) == 1)

    # color by attribute / by element, through the node tree
    ramp = nodes.find_colormap_node(mod)
    check("color: Colormap ramp node present", ramp is not None)
    before = evaluated_bond_colors(obj)
    mesh_before = point_values(obj, "ElementColor", "vector")
    tools = bpy.context.scene.xyz_mol_tools
    tools.color_attribute = "charge"
    res = bpy.ops.xyz_molecule.color_by_attribute()
    after = evaluated_bond_colors(obj)
    check("color: color by charge changes the rendered colors",
          res == {'FINISHED'} and after is not None and after != before,
          res)
    check("color: imported element colors left untouched",
          point_values(obj, "ElementColor", "vector") == mesh_before)
    check("color: Color by Attribute input on",
          nodes.get_gn_input(mod, "Color by Attribute") in (True, 1))
    tools.colormap = 'GRAYSCALE'
    elems_ramp = ramp.color_ramp.elements
    check("color: preset loads into the ramp",
          len(elems_ramp) == 2
          and tuple(elems_ramp[0].color)[:3] == (0.0, 0.0, 0.0),
          len(elems_ramp))
    gray = evaluated_bond_colors(obj)
    check("color: rendered colors follow the ramp", gray != after)
    elems_ramp[0].color = (1.0, 0.0, 0.0, 1.0)       # user edits the ramp
    tools.colormap = 'KEEP'
    bpy.ops.xyz_molecule.color_by_attribute()
    check("color: Apply keeps a hand-edited ramp",
          tuple(ramp.color_ramp.elements[0].color)[:3] == (1.0, 0.0, 0.0))
    tools.colormap = 'VIRIDIS'
    check("color: Viridis preset has 10 stops",
          len(ramp.color_ramp.elements) == 10)
    bpy.ops.xyz_molecule.color_by_element()
    check("color: color by element restores CPK colors",
          evaluated_bond_colors(obj) == before)

    # instance swap / reset
    cube_data = bpy.data.meshes.new("SwapCube")
    cube = bpy.data.objects.new("SwapCube", cube_data)
    bpy.context.scene.collection.objects.link(cube)
    activate(obj)
    tools.swap_element = "H"
    tools.swap_object = cube
    res = bpy.ops.xyz_molecule.swap_instance()
    coll = builder.find_atom_collection(obj)
    tmpl = builder.find_template_object(coll, h_index)
    check("features: swap H instance to cube",
          res == {'FINISHED'} and tmpl is not None
          and tmpl.data == cube_data, res)
    bpy.ops.xyz_molecule.reset_instance()
    tmpl = builder.find_template_object(coll, h_index)
    check("features: reset H instance to sphere",
          tmpl is not None and tmpl.data != cube_data)

    # supercell, then reload keeps it
    res = bpy.ops.xyz_molecule.build_supercell(nx=2, ny=2, nz=1)
    obj = bpy.context.view_layer.objects.active
    check("features: 2x2x1 supercell has 20 atoms",
          res == {'FINISHED'} and real_atom_count(obj) == 20,
          real_atom_count(obj))
    res = bpy.ops.xyz_molecule.reload()
    obj = bpy.context.view_layer.objects.active
    check("features: reload keeps the supercell",
          res == {'FINISHED'} and real_atom_count(obj) == 20,
          real_atom_count(obj))
    res = bpy.ops.xyz_molecule.build_supercell(nx=1, ny=1, nz=1)
    obj = bpy.context.view_layer.objects.active
    check("features: 1x1x1 returns to the primitive cell",
          real_atom_count(obj) == 5, real_atom_count(obj))

    # upgrade of a tree made by add-on 2.2.0 (simulated: flat group
    # without the colour stage)
    old = bpy.data.node_groups.new("Old_GN", 'GeometryNodeTree')
    old["xyz_molecule_tree"] = True
    sock = old.interface.new_socket("Style", in_out='INPUT',
                                    socket_type='NodeSocketInt')
    old.interface.new_socket("Geometry", in_out='INPUT',
                             socket_type='NodeSocketGeometry')
    old.interface.new_socket("Geometry", in_out='OUTPUT',
                             socket_type='NodeSocketGeometry')
    old[nodes.SOCKET_ID_KEY] = json.dumps({"Style": sock.identifier})
    activate(obj)
    for m in list(obj.modifiers):
        obj.modifiers.remove(m)
    legacy = obj.modifiers.new("Molecule", 'NODES')
    legacy.node_group = old
    nodes.set_gn_input(legacy, "Style", nodes.STYLE_LICORICE)
    check("upgrade: old tree detected", nodes.needs_upgrade(legacy))
    res = bpy.ops.xyz_molecule.reload()
    obj = bpy.context.view_layer.objects.active
    new_mod = nodes.find_molecule_modifier(obj)
    check("upgrade: reload builds the organised tree",
          res == {'FINISHED'} and new_mod is not None
          and not nodes.needs_upgrade(new_mod), res)
    check("upgrade: style kept",
          nodes.get_gn_input(new_mod, "Style") == nodes.STYLE_LICORICE)
    check("upgrade: one molecule modifier",
          len([m for m in obj.modifiers if m.type == 'NODES']) == 1)

    # CSV import with non-element labels
    csv = write(tmp, "points.csv",
                "label,x,y,z,val\nC,0,0,0,1\nfoo,1,0,0,2\nbar,2,0,0,3\n")
    before_objs = set(bpy.data.objects)
    res = bpy.ops.import_mesh.xyz_csv_points(filepath=csv)
    new = [o for o in bpy.data.objects
           if o not in before_objs and builder.is_molecule(o)]
    pts = new[0] if new else None
    check("features: CSV import finished", res == {'FINISHED'} and pts, res)
    if pts is not None:
        check("features: CSV labels kept",
              sorted(builder.get_molecule_elements(pts))
              == ["C", "bar", "foo"],
              builder.get_molecule_elements(pts))
        check("features: CSV extra column imported",
              pts.data.attributes.get("val") is not None)


def main():
    print("Blender", bpy.app.version_string)
    addon.register()
    tmp = tempfile.mkdtemp(prefix="xyzmol_")

    # ---- 1. static molecule --------------------------------------------
    static = write(tmp, "co2.xyz",
                   "3\nCO2\nO -1.16 0 0\nC 0 0 0\nO 1.16 0 0\n")
    res, obj = import_xyz(static)
    check("static import finished", res == {'FINISHED'} and obj, res)
    mod = nodes.find_molecule_modifier(obj)
    check("static: Dynamic Bonds off",
          nodes.get_gn_input(mod, "Dynamic Bonds") in (False, 0))
    atoms, polys = evaluated_counts(obj)
    check("static: 3 atom instances", atoms == 3, atoms)
    check("static: bonds drawn", polys > 0, polys)
    check("static: BondCutoff edge attribute",
          obj.data.attributes.get("BondCutoff") is not None)

    # ---- 2. trajectory: C-C bond breaks at frame 3 ---------------------
    traj_text = ""
    for k, d in enumerate((1.40, 1.55, 3.00)):
        traj_text += f"2\nframe {k}\nC1 0 0 0\nC2 {d} 0 0\n"
    traj = write(tmp, "break.xyz", traj_text)
    bpy.context.scene.frame_start = 1
    bpy.context.scene.frame_end = 2
    res, obj = import_xyz(traj, frames='ALL')
    check("trajectory import finished", res == {'FINISHED'} and obj, res)
    key = obj.data.shape_keys
    check("trajectory: 3 shape keys",
          key is not None and len(key.key_blocks) == 3,
          None if key is None else len(key.key_blocks))
    check("trajectory: key frames increasing (absolute mode)",
          key is not None and not key.use_relative,
          None if key is None else [b.frame for b in key.key_blocks])
    check("trajectory: scene end frame extended to 3",
          bpy.context.scene.frame_end == 3, bpy.context.scene.frame_end)
    mod = nodes.find_molecule_modifier(obj)
    check("trajectory: Dynamic Bonds on",
          nodes.get_gn_input(mod, "Dynamic Bonds") in (True, 1))
    check("trajectory: labels mapped to carbon",
          builder.get_molecule_elements(obj) == ["C"],
          builder.get_molecule_elements(obj))
    for frame, dist, bonded in ((1, 1.40, True), (2, 1.55, True),
                                (3, 3.00, False)):
        bpy.context.scene.frame_set(frame)
        pos = scene.current_local_positions(bpy.context, obj)
        measured = abs(pos[1][0] - pos[0][0])
        check(f"trajectory frame {frame}: C-C distance {dist}",
              abs(measured - dist) < 1e-4, round(measured, 5))
        atoms, polys = evaluated_counts(obj)
        check(f"trajectory frame {frame}: bond "
              f"{'shown' if bonded else 'hidden'}",
              (polys > 0) == bonded, f"polys={polys}, atoms={atoms}")
    bpy.context.scene.frame_set(1)

    # ---- 3. periodic trajectory with changing cell ----------------------
    per_text = ""
    for a in (5.0, 5.2):
        per_text += (f'2\nLattice="{a} 0 0 0 20 0 0 0 20" '
                     'Properties=species:S:1:pos:R:3 pbc="T F F"\n'
                     f"C 0.5 10 10\nC {a - 0.9} 10 10\n")
    per = write(tmp, "chain.extxyz", per_text)
    res, obj = import_xyz(per, frames='ALL')
    check("periodic trajectory import finished",
          res == {'FINISHED'} and obj, res)
    ghosts = obj.data.attributes.get("IsGhost")
    n_ghost = 0
    if ghosts is not None:
        vals = [0] * len(ghosts.data)
        ghosts.data.foreach_get("value", vals)
        n_ghost = sum(vals)
    check("periodic trajectory: ghost atoms present", n_ghost > 0, n_ghost)
    cell = next((c for c in obj.children if "_cell" in c.name), None)
    check("periodic trajectory: cell box animated",
          cell is not None and cell.data.shape_keys is not None)

    # ---- 4. Last frame only ------------------------------------------------
    res, obj_last = import_xyz(traj, frames='LAST')
    check("Frames=Last: no shape keys",
          obj_last is not None and obj_last.data.shape_keys is None)
    pos = scene.current_local_positions(bpy.context, obj_last)
    check("Frames=Last: last geometry",
          abs(abs(pos[1][0] - pos[0][0]) - 3.0) < 1e-4)

    # ---- 5. top-down figure render ---------------------------------------
    ribbon = "6\nribbon\n" + "".join(
        f"C {1.4 * i:.3f} {0.7 * (i % 2):.3f} 0\n" for i in range(6))
    rib = write(tmp, "ribbon.xyz", ribbon)
    res, obj = import_xyz(rib)
    sc = bpy.context.scene
    user_cam_data = bpy.data.cameras.new("UserCam")
    user_cam = bpy.data.objects.new("UserCam", user_cam_data)
    sc.collection.objects.link(user_cam)
    sc.camera = user_cam
    before = {
        "camera": sc.camera, "engine": sc.render.engine,
        "res": (sc.render.resolution_x, sc.render.resolution_y),
        "view": sc.view_settings.view_transform,
        "film": sc.render.film_transparent,
        "objects": len(bpy.data.objects),
        "cameras": len(bpy.data.cameras), "lights": len(bpy.data.lights),
    }
    out = os.path.join(tmp, "fig.png")
    try:
        path = scene.render_figure(bpy.context, obj, filepath=out,
                                   resolution=400)
        ok = os.path.isfile(path)
        check("figure rendered", ok, path)
        if ok:
            w, h = png_size(path)
            check("figure: wide image for a ribbon", w == 400 and h < 300,
                  f"{w}x{h}")
    except Exception as exc:
        traceback.print_exc()
        check("figure rendered", False, exc)
    after = {
        "camera": sc.camera, "engine": sc.render.engine,
        "res": (sc.render.resolution_x, sc.render.resolution_y),
        "view": sc.view_settings.view_transform,
        "film": sc.render.film_transparent,
        "objects": len(bpy.data.objects),
        "cameras": len(bpy.data.cameras), "lights": len(bpy.data.lights),
    }
    for field in before:
        check(f"figure: {field} restored", before[field] == after[field],
              f"{before[field]} -> {after[field]}")

    # ---- 6. sidebar features and CSV import ------------------------------
    try:
        feature_checks(tmp)
    except Exception as exc:
        traceback.print_exc()
        check("feature checks ran", False, exc)

    # ---- 7. unregister ---------------------------------------------------
    try:
        addon.unregister()
        check("unregister", True)
    except Exception as exc:
        traceback.print_exc()
        check("unregister", False, exc)

    failed = RESULTS.count(False)
    print(f"\n{len(RESULTS) - failed} passed, {failed} failed")
    return failed


if __name__ == "__main__":
    try:
        failures = main()
    except Exception:
        traceback.print_exc()
        failures = 1
    sys.exit(1 if failures else 0)
