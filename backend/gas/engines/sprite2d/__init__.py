"""Pure-Python deterministic 2D game art, sprite-sheet, autotile, parallax, and layout engine."""

from .atlas import (
    build_aseprite_json,
    build_godot_spriteframes_tres,
    build_web_animation_json,
    pack_uniform_atlas,
)
from .autotile import build_autotile_tileset
from .layout import build_tilemap_layout
from .parallax import build_parallax_bundle
from .pixelspec import (
    apply_pixel_outline,
    apply_pixelspec_patches,
    normalize_pixelspec,
    render_pixelspec_frames,
)
from .postprocess import (
    align_frames_to_anchor,
    key_background_border_connected,
    process_sprite_frames,
    quantize_palette_rgba,
    slice_grid_sheet,
)
from .qa import (
    audit_autotile_seams,
    audit_horizontal_seam,
    audit_png_integrity,
    audit_sprite_frames,
)
from .store import Sprite2DAssetStore
from .types import (
    DEFAULT_PIXEL_QA_MAX_COLORS,
    MAX_ATLAS_SIZE,
    MAX_FRAMES,
    MAX_INPUT_FRAME_SIZE,
    MAX_LAYERS,
    MAX_LAYOUT_DIM,
    MAX_PIXELSPEC_SIZE,
    SCHEMA_VERSION,
    resolve_engine_budget,
    safe_open_image,
    sanitize_slug,
)

__all__ = [
    "DEFAULT_PIXEL_QA_MAX_COLORS",
    "MAX_ATLAS_SIZE",
    "MAX_FRAMES",
    "MAX_INPUT_FRAME_SIZE",
    "MAX_LAYERS",
    "MAX_LAYOUT_DIM",
    "MAX_PIXELSPEC_SIZE",
    "SCHEMA_VERSION",
    "Sprite2DAssetStore",
    "align_frames_to_anchor",
    "apply_pixel_outline",
    "apply_pixelspec_patches",
    "audit_autotile_seams",
    "audit_horizontal_seam",
    "audit_png_integrity",
    "audit_sprite_frames",
    "build_aseprite_json",
    "build_autotile_tileset",
    "build_godot_spriteframes_tres",
    "build_parallax_bundle",
    "build_tilemap_layout",
    "build_web_animation_json",
    "key_background_border_connected",
    "normalize_pixelspec",
    "pack_uniform_atlas",
    "process_sprite_frames",
    "quantize_palette_rgba",
    "render_pixelspec_frames",
    "resolve_engine_budget",
    "safe_open_image",
    "sanitize_slug",
    "slice_grid_sheet",
]
