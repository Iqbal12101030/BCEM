"""Elevation files of any raster format, and the coast area cut from them for the model."""
import gzip
import math
import os
import sys
import threading
import warnings
import zipfile
from pathlib import Path

import numpy as np

from . import io

DATA = Path(__file__).resolve().parents[2] / "data" / "bangladesh"
BANGLADESH = DATA / "bangladesh.vrt"
SEABED = DATA / "seabed.tif"
MAX_CELLS = 600_000          # largest grid that the model accepts
FEET = {"ft": 0.3048, "foot": 0.3048, "feet": 0.3048, "ft us": 1200 / 3937,
        "us-ft": 1200 / 3937, "us survey foot": 1200 / 3937, "ftus": 1200 / 3937}
ELEVATION_NAMES = ("elevation", "z", "band1", "height", "dem", "topo", "bathymetry", "depth")


def _rasterio():
    if "rasterio" not in sys.modules:
        for name in ("PROJ_LIB", "PROJ_DATA", "GDAL_DATA"):   # other GIS programs may set these
            os.environ.pop(name, None)
    try:
        import rasterio
        import rasterio.warp
        import rasterio.vrt
        return rasterio
    except ImportError:
        raise ValueError("Reading this DEM needs the rasterio package. Close BCEM and open "
                         "Start_BCEM.bat with internet, or run: py -3 -m pip install rasterio") from None


def _address(path):
    """GDAL address of a file, also inside .gz and .zip archives."""
    path = Path(path)
    if not path.exists():
        raise ValueError(f"File not found: {path}")
    kind = path.suffix.lower()
    if kind == ".gz":
        return [f"/vsigzip/{path.as_posix()}"]
    if kind == ".zip":
        with zipfile.ZipFile(path) as archive:
            names = [i.filename for i in sorted(archive.infolist(), key=lambda i: -i.file_size)
                     if not i.is_dir()]
        return [f"/vsizip/{path.as_posix()}/{name}" for name in names]
    return [str(path)]


def _open(path):
    rasterio = _rasterio()
    problem = None
    for address in _address(path):
        try:
            data = rasterio.open(address)
        except rasterio.errors.RasterioError as exc:
            problem = problem or exc
            continue
        if data.count == 0 and data.subdatasets:
            names = list(data.subdatasets)
            data.close()
            named = [n for want in ELEVATION_NAMES for n in names
                     if n.lower().rsplit(":", 1)[-1].strip('/"') == want]
            if not named and len(names) > 1:
                raise ValueError("The file holds several grids and none is named elevation: "
                                 + ", ".join(n.rsplit(":", 1)[-1] for n in names))
            data = rasterio.open((named or names)[0])
        if data.count == 0:
            data.close()
            continue
        if data.count >= 3 and data.dtypes[0] == "uint8":
            data.close()
            raise ValueError("This file is a picture (color bands), not an elevation grid")
        return data
    raise ValueError(f"BCEM could not read this file as an elevation grid ({problem})")


class Terrain:
    """One elevation file, read in parts. Heights are returned in metres."""

    def __init__(self, path, seabed=SEABED):
        rasterio = _rasterio()
        self.path = str(path)
        self.lock = threading.RLock()
        self.data = data = _open(path)
        self.assumed = ""
        self.crs = data.crs
        self.located = bool(self.crs)
        if not self.crs:
            left, bottom, right, top = data.bounds
            cell = abs(data.transform.a) or abs(data.transform.b)
            if cell < 0.05 and max(abs(left), abs(right)) <= 360 and max(abs(bottom), abs(top)) <= 90:
                self.crs = rasterio.crs.CRS.from_epsg(4326)
                self.located = True
                self.assumed = "The file names no coordinate system; longitude and latitude (WGS 84) assumed"
            else:
                self.crs = rasterio.crs.CRS.from_epsg(32645)   # stands for plain metres
                self.assumed = "The file names no coordinate system; coordinates in metres assumed"
        self.blank = self._blank(data)
        t = data.transform
        if t.b or t.d or t.a < 0 or t.e > 0 or data.crs is None:
            self.data = rasterio.vrt.WarpedVRT(
                data, src_crs=self.crs, crs=self.crs, src_transform=t,
                src_nodata=self.blank, nodata=self.blank if self.blank is not None else -9999,
                resampling=rasterio.enums.Resampling.nearest)
            self.blank = self.data.nodata
        packed = not data.dtypes[0].startswith("float")   # only whole-number files are packed
        self.scale = (data.scales[0] or 1.0) if packed else 1.0
        self.offset = data.offsets[0] or 0.0 if packed else 0.0
        self.to_metres = FEET.get((data.units[0] or "").strip().lower(), 1.0)
        self.seabed = self.water = None
        if self.located and Path(seabed).is_file() and BANGLADESH.is_file():
            self.seabed = rasterio.open(seabed)
            self.water = [rasterio.open(BANGLADESH)]       # full detail, then its overviews
            for level in range(len(self.water[0].overviews(1))):
                self.water.append(rasterio.open(BANGLADESH, OVERVIEW_LEVEL=level))

    @staticmethod
    def _blank(data):
        """Blank-cell code: the one the file names, or a usual one found in its cells."""
        if data.nodata is not None:
            return data.nodata
        part = data.read(1, out_shape=(min(data.height, 1000), min(data.width, 1000)))
        for code in (-9999, -32768, -32767):
            if (part == code).any():
                return code
        return np.nan if data.dtypes[0].startswith("float") else None

    def close(self):
        with self.lock:
            self.data.close()
            if self.seabed is not None:
                self.seabed.close()
                for water in self.water:
                    water.close()

    # Geometry

    @property
    def degrees(self):
        return self.crs.is_geographic

    @property
    def bounds(self):
        return tuple(self.data.bounds)

    def _local(self, x, y):
        """Metric projection centred on a place, so distances there are true."""
        if not self.located:
            return self.crs
        rasterio = _rasterio()
        lon, lat = self.lonlat([x], [y])[0]
        return rasterio.crs.CRS.from_proj4(
            f"+proj=tmerc +lat_0={lat:.6f} +lon_0={lon:.6f} +k=1 +x_0=0 +y_0=0 +datum=WGS84 +units=m")

    def _move(self, source, target, xs, ys):
        if source == target:
            return np.array(xs, float), np.array(ys, float)
        x, y = _rasterio().warp.transform(source, target, xs, ys)
        return np.array(x), np.array(y)

    def lonlat(self, xs, ys, crs=None):
        x, y = self._move(crs or self.crs, _rasterio().crs.CRS.from_epsg(4326), xs, ys)
        return list(zip(x.tolist(), y.tolist()))

    def cell(self):
        """Cell size of the file (m), rounded to a whole metre when it is close to one."""
        left, bottom, right, top = self.bounds
        x, y = (left + right) / 2, (bottom + top) / 2
        t = self.data.transform
        px, py = self._move(self.crs, self._local(x, y), [x, x + t.a, x], [y, y, y + t.e])
        size = math.sqrt(math.hypot(px[1] - px[0], py[1] - py[0])
                         * math.hypot(px[2] - px[0], py[2] - py[0]))
        return round(size) if size > 5 and abs(size - round(size)) < 0.05 * size else round(size, 3)

    def metres_per_unit(self):
        """Ground metres in one north-south map unit, for the map scale bar."""
        left, bottom, right, top = self.bounds
        x, y, d = (left + right) / 2, (bottom + top) / 2, (top - bottom) / 1000
        px, py = self._move(self.crs, self._local(x, y), [x, x], [y, y + d])
        return math.hypot(px[1] - px[0], py[1] - py[0]) / d

    # Heights

    def _clean(self, values):
        """Heights in metres, with blank cells as NaN."""
        z = np.ma.filled(values.astype("float64"), np.nan)
        z[z == -9999] = np.nan
        z = (z * self.scale + self.offset) * self.to_metres
        z[~((z > -12000) & (z < 9000))] = np.nan     # no such place on Earth: a blank-cell code
        return z

    def _floor(self, transform, crs, shape, level=0):
        """Seabed heights on a given grid; NaN on land and outside the seabed file.

        A coarse seabed cell can reach above 0 m where the 30 m land data shows
        water. The height there is 0 m, so the shoreline stays that of the land data.
        """
        warp, method = _rasterio().warp, _rasterio().enums.Resampling
        floor = np.full(shape, np.nan)
        if self.seabed is not None:
            warp.reproject(_rasterio().band(self.seabed, 1), floor, dst_transform=transform,
                           dst_crs=crs, dst_nodata=np.nan, resampling=method.bilinear)
            with _rasterio().vrt.WarpedVRT(
                    self.water[level], crs=crs, transform=transform, height=shape[0], width=shape[1],
                    resampling=method.nearest) as water:
                floor[(floor > 0) & (water.read(1) != 0)] = np.nan
        return np.minimum(floor, 0.0) + 0.0

    def _land(self, z):
        """Heights without the cells that are only a flat 0 m water surface."""
        if self.seabed is not None and (z == 0).sum() > (z < 0).sum():
            z[z == 0] = np.nan
        return z

    def view(self, box, width, height):
        """Heights of a map window, for drawing only."""
        rasterio = _rasterio()
        with self.lock:
            left, bottom, right, top = box
            width, height = max(2, min(2000, int(width))), max(2, min(2000, int(height)))
            window = rasterio.windows.from_bounds(left, bottom, right, top, self.data.transform)
            z = self._clean(self.data.read(1, window=window, out_shape=(height, width),
                                           boundless=False, masked=True)
                            if self._inside(window) else self._part(window, width, height))
            grid = rasterio.transform.from_bounds(left, bottom, right, top, width, height)
            z = self._land(z)
            level = 0
            if self.seabed is not None:
                pixel = (top - bottom) / height * self.metres_per_unit()
                level = sum(w.res[0] * 111320 <= pixel for w in self.water[1:])
            return np.where(np.isnan(z), self._floor(grid, self.crs, z.shape, level), z)

    def _inside(self, window):
        return (window.col_off >= 0 and window.row_off >= 0
                and window.col_off + window.width <= self.data.width
                and window.row_off + window.height <= self.data.height)

    def _part(self, window, width, height):
        """Read a window that reaches outside the file; the outside stays blank."""
        rasterio = _rasterio()
        out = np.ma.masked_all((height, width), dtype="float64")
        w, h = window.width / width, window.height / height
        c0 = max(0, math.ceil(-window.col_off / w))
        r0 = max(0, math.ceil(-window.row_off / h))
        c1 = min(width, math.floor((self.data.width - window.col_off) / w))
        r1 = min(height, math.floor((self.data.height - window.row_off) / h))
        if c1 > c0 and r1 > r0:
            part = rasterio.windows.Window(window.col_off + c0 * w, window.row_off + r0 * h,
                                           (c1 - c0) * w, (r1 - r0) * h)
            out[r0:r1, c0:c1] = self.data.read(1, window=part, out_shape=(r1 - r0, c1 - c0),
                                               masked=True)
        return out

    # Coast area

    def area(self, points, inland, offshore):
        """Rectangle along the line between two shore points, with the sea at its top."""
        with self.lock:
            (xa, ya), (xb, yb) = points
            crs = self._local((xa + xb) / 2, (ya + yb) / 2)
            x, y = self._move(self.crs, crs, [xa, xb], [ya, yb])
            length = math.hypot(x[1] - x[0], y[1] - y[0])
            if length <= 0:
                raise ValueError("Choose two different points on the shore")
            wet = []
            for flip in (False, True):
                a = Area(crs, x[::-1] if flip else x, y[::-1] if flip else y,
                         length, inland, offshore)
                z, _ = self._sample(a, 40, 20, 1)
                wet.append((np.mean(z[:len(z) // 2] <= 0), a))   # share of water on the sea side
            if wet[0][0] == wet[1][0] == 0:
                raise ValueError("No sea was found beside this line. Click two points on the shore")
            return max(wet, key=lambda pair: pair[0])[1]

    def outline(self, area):
        """Corners of an area in map coordinates, sea side first."""
        x, y = zip(*[area.place(u, v) for u, v in (
            (0, area.offshore), (area.length, area.offshore),
            (area.length, -area.inland), (0, -area.inland))])
        x, y = self._move(area.crs, self.crs, x, y)
        return [list(p) for p in zip(x.tolist(), y.tolist())]

    def _sample(self, area, nx, ny, fine):
        """Height of each area cell from fine x fine points, and its share of seabed points."""
        rasterio = _rasterio()
        warp, method = rasterio.warp, rasterio.enums.Resampling
        grid, shape = area.grid(nx * fine, ny * fine), (ny * fine, nx * fine)
        land = np.full(shape, np.nan)

        # Part of the file under the area, thinned when its cells are much finer than needed
        t = self.data.transform
        box = rasterio.windows.from_bounds(
            *warp.transform_bounds(area.crs, self.crs, *area.box()), t)
        c0, r0 = max(0, math.floor(box.col_off) - 4), max(0, math.floor(box.row_off) - 4)
        c1 = min(self.data.width, math.ceil(box.col_off + box.width) + 4)
        r1 = min(self.data.height, math.ceil(box.row_off + box.height) + 4)
        if c1 > c0 and r1 > r0:
            window = rasterio.windows.Window(c0, r0, c1 - c0, r1 - r0)
            thin = max(1, int(area.length / nx / fine / self.cell()))
            out = max(1, (r1 - r0) // thin), max(1, (c1 - c0) // thin)
            z = self._land(self._clean(self.data.read(
                1, window=window, out_shape=out, masked=True,
                resampling=method.average if thin > 1 else method.nearest)))
            corner = rasterio.windows.bounds(window, t)
            place = {"src_transform": rasterio.transform.from_bounds(*corner, out[1], out[0]),
                     "src_crs": self.crs, "dst_transform": grid, "dst_crs": area.crs}
            warp.reproject(z, land, src_nodata=np.nan, dst_nodata=np.nan,
                           resampling=method.bilinear, **place)
            known = np.zeros(shape, "uint8")
            warp.reproject((~np.isnan(z)).astype("uint8"), known,
                           resampling=method.nearest, **place)
            land[known == 0] = np.nan      # the shoreline stays where the file has it

        def blocks(a):
            return a.reshape(ny, fine, nx, fine).swapaxes(1, 2).reshape(ny, nx, fine * fine)
        land, floor = blocks(land), blocks(self._floor(grid, area.crs, shape))
        blank = np.isnan(land)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)     # cells without any data stay NaN
            sea = np.nanmean(np.where(blank, floor, np.nan), axis=2)
            height = np.where(blank.mean(axis=2) > 0.5, sea, np.nanmean(land, axis=2))
        return height, blank.mean(axis=2)

    def cut(self, area, cell):
        """Model grid of an area: columns alongshore, rows from land to sea."""
        nx, ny = round(area.length / cell), round((area.inland + area.offshore) / cell)
        if nx < 6 or ny < 5:
            raise ValueError("The area is too small for this cell size")
        if nx * ny > MAX_CELLS:
            raise ValueError(f"The area has {nx * ny:,} cells and BCEM can run {MAX_CELLS:,}. "
                             "Choose a smaller area or larger cells")
        with self.lock:
            z, blank = self._sample(area, nx, ny, max(2, min(8, math.ceil(cell / self.cell()))))
        if np.isnan(z).any():
            raise ValueError(f"{np.isnan(z).mean():.0%} of the area has no elevation or seabed data. "
                             "Choose another area or a DEM that covers it")
        return z[::-1].T.tolist(), float((blank > 0.5).mean())


class Area:
    """Rectangle in a metric projection: u alongshore, v toward the sea."""

    def __init__(self, crs, x, y, length, inland, offshore):
        self.crs, self.length = crs, length
        self.inland, self.offshore = inland, offshore
        self.x, self.y = float(x[0]), float(y[0])
        self.ux, self.uy = float(x[1] - x[0]) / length, float(y[1] - y[0]) / length

    def place(self, u, v):
        return (self.x + u * self.ux - v * self.uy, self.y + u * self.uy + v * self.ux)

    def grid(self, nx, ny):
        from rasterio.transform import Affine
        du, dv = self.length / nx, (self.inland + self.offshore) / ny
        x, y = self.place(0, self.offshore)
        return Affine(self.ux * du, self.uy * dv, x, self.uy * du, -self.ux * dv, y)

    def box(self):
        """Smallest upright box around the area: left, bottom, right, top."""
        x, y = zip(*[self.place(u, v) for u in (0, self.length)
                     for v in (-self.inland, self.offshore)])
        return min(x), min(y), max(x), max(y)

    @property
    def bearing(self):
        """Compass direction that faces the sea (degrees from north)."""
        return math.degrees(math.atan2(-self.uy, self.ux)) % 360


def sea_at_top(dem):
    """True unless the first row has more water than the last row."""
    return sum(c[-1] <= 0 for c in dem) >= sum(c[0] <= 0 for c in dem)


def _ascii_size(path):
    """Cell count from an ESRI ASCII header, or None for another format."""
    opener = gzip.open if Path(path).suffix.lower() == ".gz" else open
    try:
        with opener(path, "rt", encoding="utf-8-sig") as file:
            first, second = file.readline().lower().split(), file.readline().lower().split()
        if first[0] == "ncols" and second[0] == "nrows":
            return int(first[1]) * int(second[1])
    except (OSError, ValueError, IndexError, EOFError):
        pass
    return None


def read_ready(path):
    """(dem, header) of a file that the model can use as it is, otherwise None.

    Ready means: complete, square cells in metres, not rotated, and the sea at the top.
    """
    size = _ascii_size(path)
    if size is not None and size <= MAX_CELLS:
        problem = None
        try:
            dem, header = io.read_dem(path)
        except (KeyError, ValueError) as exc:
            problem = exc
        if problem is None and float(header["cellsize"]) >= 1 and sea_at_top(dem):
            return dem, header
    terrain = Terrain(path)
    try:
        data, t = terrain.data, terrain.data.transform
        if (terrain.degrees or data.width * data.height > MAX_CELLS
                or abs(t.a + t.e) > 1e-6 * t.a
                or (terrain.located and abs(terrain.crs.linear_units_factor[1] - 1) > 1e-9)):
            return None
        z = terrain._clean(data.read(1, masked=True))
        if np.isnan(z).any():
            return None
        dem = z[::-1].T.tolist()
        if not sea_at_top(dem):
            return None
        cell = int(t.a) if float(t.a).is_integer() else t.a
        return dem, {"ncols": data.width, "nrows": data.height, "xllcorner": t.c,
                     "yllcorner": t.f + t.e * data.height, "cellsize": cell, "nodata_value": -9999}
    finally:
        terrain.close()
