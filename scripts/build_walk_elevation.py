"""Sample the Seongnam 5 m GeoTIFF along the NightCare walking graph."""

import argparse
import csv
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import networkx as nx
import numpy as np
from PIL import Image
from pyproj import Transformer

ROOT = Path(__file__).resolve().parents[1]
WEB_DATA = ROOT / "웹연동데이터"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dem_zip", type=Path)
    args = parser.parse_args()
    with ZipFile(args.dem_zip) as package, Image.open(
        BytesIO(package.read("dem/dem_seongnam_5m.tif"))
    ) as image:
        cell_x, cell_y, _ = image.tag_v2[33550]
        i, j, _, left, top, _ = image.tag_v2[33922]
        cs = image.tag_v2[34737]
        if (cell_x, cell_y, i, j) != (5, 5, 0, 0) or "Korea_2000_Central_Belt_2010" not in cs:
            raise ValueError("Expected the 5 m Central Belt 2010 DEM")
        nodata = float(image.tag_v2[42113])
        raster = np.array(image)

    graph = nx.read_graphml(WEB_DATA / "20_walking_network_graph.graphml")
    project = Transformer.from_crs(5179, 5186, always_xy=True)
    points = {node: np.array(project.transform(attrs["x"], attrs["y"]))
              for node, attrs in graph.nodes(data=True)}
    profiles = {}
    for u, v, data in graph.edges(data=True):
        if data["highway"] == "connector" or data["steps"] or any(
            data.get(tag) not in ("", None, "no", "0") for tag in ("bridge", "tunnel", "layer")
        ):
            continue
        start, end = sorted((u, v))
        if (start, end) in profiles:
            continue
        a, b = points[start], points[end]
        intervals = max(1, int(np.ceil(np.linalg.norm(b - a) / 5)))
        x, y = np.linspace(a, b, intervals + 1).T
        col, row = (x - left) / cell_x - 0.5, (top - y) / cell_y - 0.5
        c, r = np.floor(col).astype(int), np.floor(row).astype(int)
        if ((c < 0) | (r < 0) | (c + 1 >= raster.shape[1]) | (r + 1 >= raster.shape[0])).any():
            continue
        corners = np.stack((raster[r, c], raster[r, c + 1], raster[r + 1, c], raster[r + 1, c + 1]))
        if not np.isfinite(corners).all() or (corners == nodata).any():
            continue
        dx, dy = col - c, row - r
        heights = ((1 - dx) * (1 - dy) * corners[0] + dx * (1 - dy) * corners[1]
                   + (1 - dx) * dy * corners[2] + dx * dy * corners[3])
        changes = np.diff(heights)
        profiles[start, end] = (changes.clip(min=0).sum(), -changes.clip(max=0).sum())

    output = WEB_DATA / "29_walk_elevation.csv"
    with output.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(("start", "end", "ascent_m", "descent_m"))
        writer.writerows((start, end, f"{up:.3f}", f"{down:.3f}")
                         for (start, end), (up, down) in sorted(profiles.items()))
    print(f"{len(profiles):,} walking segments exported to {output.name}")


if __name__ == "__main__":
    main()
