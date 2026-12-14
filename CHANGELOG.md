# Changelog

## 2.3.0

### Added
- The Geometry Nodes tree is organised for editing: four numbered,
  labelled frames in the molecule's tree, with the work done by shared
  node groups (`XYZ Dynamic Bonds`, `XYZ Hidden`, `XYZ Atoms`,
  `XYZ Bonds`) that are laid out in frames too.
- Color by Attribute now runs in Geometry Nodes through an editable
  **Colormap** Color Ramp (also shown in the sidebar Color panel), with
  an automatic or manual range. New presets: Magma, Cividis, Grayscale,
  and *Keep Node Ramp*.
- Modifier inputs are grouped into collapsible panels; Style is a
  dropdown instead of a number.
- New inputs that were hard-coded before: Bond Resolution and Wireframe
  Bond Scale.
- Reload From File upgrades molecules made by older versions to the new
  node tree.

### Changed
- Color by Attribute no longer overwrites the imported element colours;
  Color by Element simply switches it off.
- Choosing a colormap loads it immediately; Apply no longer resets a
  hand-edited ramp.
- Hide Hydrogens no longer runs a nested operator.
- Render Figure reports failed setting restores on the console instead
  of ignoring them.

### Removed
- `bl_info` and code paths for Blender 4.x (the add-on requires 5.1+).
  This also drops two EEVEE ambient-occlusion settings that no longer
  exist in 5.1 and were already being skipped.

### Development
- ruff configuration, a smoke test covering every sidebar operator, CSV
  import, the node tree and the upgrade path (71 checks), and GitHub
  Actions for tests and releases.

## 2.2.0

### Added
- Multi-frame `.xyz` / extxyz files import as an animation (one shape key
  per frame). Bonds and periodic ghost atoms are the union over all
  frames; the node tree hides bonds longer than their per-edge
  `BondCutoff` at the current frame, and ghosts left without a bond.
  Import options: Frames (All / First / Last), Frame Step, Unwrap
  Periodic Jumps. A changing cell is animated too.
- Atom labels such as `C1`, `Au_s`, `Cu12` map to their element, with a
  report of the mapping.
- Figure panel: **Frame** option (whole object / adsorbate only).
- `blender_manifest.toml` (Blender 4.2+ extension), LICENSE (GPL-3.0).

### Changed
- Requires Blender 5.1 or newer (the version it is tested on).
- **Render Figure** now renders a top-down orthographic view framed on
  the visible atoms and their drawn radii. Resolution is the longer
  side; the image aspect follows the structure's footprint.
- Render Figure no longer leaves anything behind: its camera and sun are
  removed after the render, and the scene camera, engine, EEVEE AO /
  raytracing, Cycles samples, and view transform / look are restored.
  The render uses the Standard view transform so element colours are
  not washed out.

### Removed
- The angled perspective figure camera.
