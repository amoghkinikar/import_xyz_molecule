"""XYZ Molecule Importer: import .xyz / extended-xyz structures,
trajectories and point CSVs into Blender as Geometry Nodes molecules.

Package metadata (version, Blender minimum, license) lives in
blender_manifest.toml; user documentation is in the README at
https://github.com/amoghkinikar/import_xyz_molecule.
"""

# Support add-on reloading: re-import submodules on repeated registration.
if "bpy" in locals():
    import importlib
    for _mod_name in ("elements", "parsing", "bonds", "trajectory",
                      "framing", "materials", "nodes", "builder", "scene",
                      "properties", "operators", "ui"):
        if _mod_name in locals():
            importlib.reload(locals()[_mod_name])

try:
    import bpy
except ImportError:
    # Outside Blender (e.g. unit tests importing the pure-Python
    # submodules); register()/unregister() are unavailable there.
    bpy = None

if bpy is not None:
    from . import (  # noqa: E402,F401
        bonds, builder, elements, framing, materials, nodes, operators,
        parsing, properties, scene, trajectory, ui,
    )

    def register():
        properties.register()
        for cls in operators.classes:
            bpy.utils.register_class(cls)
        for cls in ui.classes:
            bpy.utils.register_class(cls)
        bpy.types.TOPBAR_MT_file_import.append(ui.menu_func_import)

    def unregister():
        bpy.types.TOPBAR_MT_file_import.remove(ui.menu_func_import)
        for cls in reversed(ui.classes):
            bpy.utils.unregister_class(cls)
        for cls in reversed(operators.classes):
            bpy.utils.unregister_class(cls)
        properties.unregister()


if __name__ == "__main__":
    register()
