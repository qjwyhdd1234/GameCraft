"""Deterministic 2D tilemap layout builder with merged AABB collision rects and Tiled/Web JSON export."""

from __future__ import annotations

from typing import Any

from .types import MAX_LAYOUT_DIM, MAX_TILE_SIZE, bounded_int


def _merge_collision_rects(grid: list[list[int]], tile_size: int) -> list[dict[str, int]]:
    """Greedily merge contiguous non-zero solid cells into horizontal/vertical AABB rects."""
    rows = len(grid)
    cols = len(grid[0]) if rows else 0
    visited = [[False] * cols for _ in range(rows)]
    rects: list[dict[str, int]] = []
    for y in range(rows):
        for x in range(cols):
            if visited[y][x] or grid[y][x] <= 0:
                continue
            w = 1
            while x + w < cols and not visited[y][x + w] and grid[y][x + w] > 0:
                w += 1
            h = 1
            while y + h < rows and all(not visited[y + h][x + dx] and grid[y + h][x + dx] > 0 for dx in range(w)):
                h += 1
            for dy in range(h):
                for dx in range(w):
                    visited[y + dy][x + dx] = True
            rects.append(
                {
                    "x": x * tile_size,
                    "y": y * tile_size,
                    "w": w * tile_size,
                    "h": h * tile_size,
                    "tileX": x,
                    "tileY": y,
                    "tileW": w,
                    "tileH": h,
                }
            )
    return rects


def build_tilemap_layout(
    *,
    title: str,
    grid: list[list[Any]],
    tile_size: int = 16,
    tileset_ref: str = "",
) -> dict[str, Any]:
    """Validate a 2D integer tile grid and export both Web JSON (with merged colliders) and Tiled JSON."""
    ts = bounded_int(tile_size, "tileSize", 8, MAX_TILE_SIZE)
    if not isinstance(grid, list) or not grid or len(grid) > MAX_LAYOUT_DIM:
        raise ValueError(f"grid 必须为 1..{MAX_LAYOUT_DIM} 行的二维整数矩阵。")
    row_len = len(grid[0]) if isinstance(grid[0], list) else 0
    if row_len <= 0 or row_len > MAX_LAYOUT_DIM:
        raise ValueError(f"grid 列数必须在 1..{MAX_LAYOUT_DIM} 范围内。")

    clean_grid: list[list[int]] = []
    flat_data: list[int] = []
    solid_cells = 0
    for r_idx, row in enumerate(grid):
        if not isinstance(row, list) or len(row) != row_len:
            raise ValueError(f"grid[{r_idx}] 长度必须与其他行一致（期望 {row_len}）。")
        clean_row: list[int] = []
        for c_idx, val in enumerate(row):
            iv = bounded_int(val, f"grid[{r_idx}][{c_idx}]", 0, 4096)
            clean_row.append(iv)
            flat_data.append(iv)
            if iv > 0:
                solid_cells += 1
        clean_grid.append(clean_row)

    rows = len(clean_grid)
    cols = row_len
    colliders = _merge_collision_rects(clean_grid, ts)

    web_doc = {
        "schemaVersion": "gamecraft.tilemap_layout.v1",
        "title": title,
        "tileSize": ts,
        "width": cols,
        "height": rows,
        "pixelWidth": cols * ts,
        "pixelHeight": rows * ts,
        "tilesetRef": tileset_ref,
        "grid": clean_grid,
        "colliders": colliders,
        "solidTileCount": solid_cells,
    }
    tiled_doc = {
        "compressionlevel": -1,
        "height": rows,
        "infinite": False,
        "layers": [
            {
                "data": flat_data,
                "height": rows,
                "id": 1,
                "name": "terrain",
                "opacity": 1,
                "type": "tilelayer",
                "visible": True,
                "width": cols,
                "x": 0,
                "y": 0,
            },
            {
                "draworder": "topdown",
                "id": 2,
                "name": "colliders",
                "objects": [
                    {
                        "height": c["h"],
                        "id": idx + 1,
                        "name": f"solid_{idx + 1}",
                        "rotation": 0,
                        "type": "collider",
                        "visible": True,
                        "width": c["w"],
                        "x": c["x"],
                        "y": c["y"],
                    }
                    for idx, c in enumerate(colliders)
                ],
                "opacity": 1,
                "type": "objectgroup",
                "visible": True,
                "x": 0,
                "y": 0,
            },
        ],
        "nextlayerid": 3,
        "nextobjectid": len(colliders) + 1,
        "orientation": "orthogonal",
        "renderorder": "right-down",
        "tiledversion": "1.10.2",
        "tileheight": ts,
        "tilesets": (
            [{"firstgid": 1, "source": tileset_ref}] if tileset_ref else []
        ),
        "tilewidth": ts,
        "type": "map",
        "version": "1.10",
        "width": cols,
    }
    return {
        "width": cols,
        "height": rows,
        "tileSize": ts,
        "solidTileCount": solid_cells,
        "colliderCount": len(colliders),
        "webDoc": web_doc,
        "tiledDoc": tiled_doc,
    }
