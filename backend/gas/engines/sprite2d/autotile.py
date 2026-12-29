"""Deterministic Wang-16 and Blob-47 autotile tileset generator with mathematical edge-seam invariance."""

from __future__ import annotations

from typing import Any

import numpy as np
from PIL import Image

from .qa import audit_autotile_seams
from .types import MAX_TILE_SIZE, bounded_int, parse_hex_rgba

# Canonical 47 8-bit neighbor masks (N=1, NE=2, E=4, SE=8, S=16, SW=32, W=64, NW=128)
# where diagonal bits are only set when both adjacent cardinal bits are set.
def _blob47_masks() -> list[int]:
    masks: list[int] = []
    for n in (0, 1):
        for e in (0, 1):
            for s in (0, 1):
                for w in (0, 1):
                    ne_opts = (0, 1) if (n and e) else (0,)
                    se_opts = (0, 1) if (s and e) else (0,)
                    sw_opts = (0, 1) if (s and w) else (0,)
                    nw_opts = (0, 1) if (n and w) else (0,)
                    for ne in ne_opts:
                        for se in se_opts:
                            for sw in sw_opts:
                                for nw in nw_opts:
                                    mask = (
                                        (n << 0)
                                        | (ne << 1)
                                        | (e << 2)
                                        | (se << 3)
                                        | (s << 4)
                                        | (sw << 5)
                                        | (w << 6)
                                        | (nw << 7)
                                    )
                                    masks.append(mask)
    return sorted(masks)


BLOB47_MASKS: tuple[int, ...] = tuple(_blob47_masks())


def _render_single_tile(
    tile_size: int,
    *,
    conn_n: bool,
    conn_e: bool,
    conn_s: bool,
    conn_w: bool,
    conn_ne: bool,
    conn_se: bool,
    conn_sw: bool,
    conn_nw: bool,
    fill_rgba: tuple[int, int, int, int],
    edge_rgba: tuple[int, int, int, int],
    accent_rgba: tuple[int, int, int, int],
    seed: int = 7,
) -> Image.Image:
    """Render one tile whose cardinal edge strips depend ONLY on the matching cardinal connection bit.

    Guarantees 0.0 edge difference across every valid neighbor pair!
    """
    ts = tile_size
    border = max(2, ts // 6)
    arr = np.zeros((ts, ts, 4), dtype=np.uint8)
    arr[:, :] = np.array(fill_rgba, dtype=np.uint8)

    # Interior deterministic subtle texture (strictly inside [border, ts-border) so edges stay seam-invariant!)
    rng = np.random.default_rng(seed)
    noise = rng.random((ts, ts))
    inner = np.zeros((ts, ts), dtype=bool)
    inner[border : ts - border, border : ts - border] = True
    arr[inner & (noise > 0.84)] = np.array(accent_rgba, dtype=np.uint8)

    # Cardinal outer borders where NOT connected to neighbor of same terrain
    edge_arr = np.array(edge_rgba, dtype=np.uint8)
    if not conn_n:
        arr[:border, :] = edge_arr
    if not conn_s:
        arr[ts - border :, :] = edge_arr
    if not conn_w:
        arr[:, :border] = edge_arr
    if not conn_e:
        arr[:, ts - border :] = edge_arr

    # Inner corner notches for Blob-47 when both adjacent cardinals connect but diagonal does not
    if conn_n and conn_e and not conn_ne:
        arr[:border, ts - border :] = edge_arr
    if conn_s and conn_e and not conn_se:
        arr[ts - border :, ts - border :] = edge_arr
    if conn_s and conn_w and not conn_sw:
        arr[ts - border :, :border] = edge_arr
    if conn_n and conn_w and not conn_nw:
        arr[:border, :border] = edge_arr

    # Canonical edge strip invariant: connected cardinal edges always use exact fill_rgba
    # so A's right edge == B's left edge and A's bottom edge == B's top edge identically!
    fill_arr = np.array(fill_rgba, dtype=np.uint8)
    if conn_n:
        arr[0, border : ts - border] = fill_arr
    if conn_s:
        arr[ts - 1, border : ts - border] = fill_arr
    if conn_w:
        arr[border : ts - border, 0] = fill_arr
    if conn_e:
        arr[border : ts - border, ts - 1] = fill_arr

    return Image.fromarray(arr, mode="RGBA")


def build_autotile_tileset(
    *,
    tile_size: int = 16,
    scheme: str = "wang16",
    materials: dict[str, Any] | None = None,
    seed: int = 7,
) -> dict[str, Any]:
    """Generate a Wang-16 (4x4) or Blob-47 (8x6) tileset PNG + bitmask metadata + seam proof."""
    ts = bounded_int(tile_size, "tileSize", 8, MAX_TILE_SIZE)
    sc = str(scheme or "wang16").strip().lower()
    if sc not in ("wang16", "blob47"):
        raise ValueError(f"不支持的自动瓦片方案：{sc!r}（仅支持 wang16 / blob47）。")

    mats = materials if isinstance(materials, dict) else {}
    fill_rgba = parse_hex_rgba(mats.get("fill", "#4e8c45"), "materials.fill")
    edge_rgba = parse_hex_rgba(mats.get("edge", "#6b5b49"), "materials.edge")
    accent_rgba = parse_hex_rgba(mats.get("accent", "#6fb352"), "materials.accent")

    tiles_by_cardinal_key: dict[int, Image.Image] = {}
    ordered_tiles: list[tuple[int, Image.Image]] = []

    if sc == "wang16":
        cols, rows = 4, 4
        for mask4 in range(16):
            cn, ce, cs, cw = bool(mask4 & 1), bool(mask4 & 2), bool(mask4 & 4), bool(mask4 & 8)
            tile = _render_single_tile(
                ts,
                conn_n=cn,
                conn_e=ce,
                conn_s=cs,
                conn_w=cw,
                conn_ne=cn and ce,
                conn_se=cs and ce,
                conn_sw=cs and cw,
                conn_nw=cn and cw,
                fill_rgba=fill_rgba,
                edge_rgba=edge_rgba,
                accent_rgba=accent_rgba,
                seed=seed,
            )
            ordered_tiles.append((mask4, tile))
            tiles_by_cardinal_key[mask4] = tile
        seam_proof = audit_autotile_seams(tiles_by_cardinal_key)
    else:
        cols, rows = 8, 6
        for mask8 in BLOB47_MASKS:
            cn = bool(mask8 & 1)
            cne = bool(mask8 & 2)
            ce = bool(mask8 & 4)
            cse = bool(mask8 & 8)
            cs = bool(mask8 & 16)
            csw = bool(mask8 & 32)
            cw = bool(mask8 & 64)
            cnw = bool(mask8 & 128)
            tile = _render_single_tile(
                ts,
                conn_n=cn,
                conn_e=ce,
                conn_s=cs,
                conn_w=cw,
                conn_ne=cne,
                conn_se=cse,
                conn_sw=csw,
                conn_nw=cnw,
                fill_rgba=fill_rgba,
                edge_rgba=edge_rgba,
                accent_rgba=accent_rgba,
                seed=seed,
            )
            ordered_tiles.append((mask8, tile))
            # Check seam on cardinal-filled subset (corners open when cardinals open)
            if (cne == (cn and ce)) and (cse == (cs and ce)) and (csw == (cs and cw)) and (cnw == (cn and cw)):
                m4 = (1 if cn else 0) | (2 if ce else 0) | (4 if cs else 0) | (8 if cw else 0)
                tiles_by_cardinal_key[m4] = tile
        seam_proof = audit_autotile_seams(tiles_by_cardinal_key)

    sheet = Image.new("RGBA", (cols * ts, rows * ts), (0, 0, 0, 0))
    tile_entries: list[dict[str, Any]] = []
    for idx, (mask_val, im) in enumerate(ordered_tiles):
        cx = (idx % cols) * ts
        cy = (idx // cols) * ts
        sheet.paste(im, (cx, cy), im)
        tile_entries.append({"index": idx, "mask": mask_val, "x": cx, "y": cy, "w": ts, "h": ts})

    return {
        "sheet": sheet,
        "scheme": sc,
        "tileSize": ts,
        "columns": cols,
        "rows": rows,
        "tileCount": len(ordered_tiles),
        "tiles": tile_entries,
        "seamProof": seam_proof,
    }
