"""Elevation files, the built-in Bangladesh DEM and the cell size of the model."""
import math
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path

import numpy as np
import rasterio
import rasterio.shutil
from rasterio.transform import Affine, from_origin

from test_cem2d_core import m
from cem2d_python import fast, io, session, terrain

warnings.filterwarnings("ignore", category=rasterio.errors.NotGeoreferencedWarning)
COX = ((91.980, 21.41), (92.017, 21.34))


def coast(nx, ny, cell, land_rows):
    """Grid (rows from north) with the sea in the north and a 1:100 slope."""
    y = (ny - np.arange(ny) - 0.5 - land_rows) * cell
    return np.repeat((-y * 0.01)[:, None], nx, 1) + np.linspace(0, 0.004, nx)


class FormatTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def write(self, name, z, transform=None, crs="EPSG:32646", driver="GTiff", tags=(), **extra):
        path = self.folder / name
        with rasterio.open(path, "w", driver=driver, width=z.shape[1], height=z.shape[0], count=1,
                           dtype=z.dtype, crs=crs, transform=transform or
                           from_origin(500000, 2400000, 30, 30), **extra) as file:
            file.write(z, 1)
            for name, value in tags:
                setattr(file, name, value)
        return path

    def test_common_formats_give_the_same_heights(self):
        z = coast(20, 24, 30, 10).astype("float32")
        expected = z[::-1].T
        for name, driver in (("a.tif", "GTiff"), ("a.img", "HFA"), ("a.bil", "EHdr"),
                             ("a.grd", "GSBG"), ("a.asc", "AAIGrid"), ("a.nc", "netCDF"),
                             ("a.rst", "RST"), ("a.sdat", "SAGA"), ("a.xyz", "XYZ")):
            with self.subTest(name), rasterio.Env() as env:
                if driver not in env.drivers():
                    self.skipTest(driver + " is not in this rasterio")
                source = self.write("source.tif", z)
                path = self.folder / name
                rasterio.shutil.copy(source, path, driver=driver)
                dem, header = terrain.read_ready(path)
                self.assertEqual(float(header["cellsize"]), 30)
                np.testing.assert_allclose(np.array(dem), expected, atol=2e-3)

    def test_zip_and_gzip(self):
        import gzip
        z = coast(20, 24, 30, 10).astype("float32")
        path = self.write("a.tif", z)
        packed = self.folder / "a.zip"
        with zipfile.ZipFile(packed, "w") as file:
            file.writestr("readme.txt", "x" * 10)
            file.write(path, "dem/a.tif")
        (self.folder / "a.tif.gz").write_bytes(gzip.compress(path.read_bytes()))
        for name in ("a.zip", "a.tif.gz"):
            np.testing.assert_allclose(terrain.read_ready(self.folder / name)[0], z[::-1].T)

    def test_packed_heights_feet_and_unnamed_blank_code(self):
        z = coast(20, 24, 30, 10)
        packed = self.write("p.tif", np.rint(z * 100).astype("int16"), tags=[("scales", (0.01,))])
        np.testing.assert_allclose(terrain.read_ready(packed)[0], z[::-1].T, atol=0.0051)
        feet = self.write("f.tif", (z / 0.3048), tags=[("units", ("ft",))])
        np.testing.assert_allclose(terrain.read_ready(feet)[0], z[::-1].T, atol=1e-9)
        # Decimal files hold real heights, even when a scale was left in the file.
        plain = self.write("g.tif", z, tags=[("scales", (0.1,))])
        np.testing.assert_allclose(terrain.read_ready(plain)[0], z[::-1].T)
        blank = np.where(z < -2, -9999, z)
        self.assertIsNone(terrain.read_ready(self.write("b.tif", blank)))

    def test_files_that_are_not_ready_need_an_area(self):
        z = coast(20, 24, 30, 10)
        self.assertIsNone(terrain.read_ready(self.write("south.tif", z[::-1].copy())))
        degrees = from_origin(91, 22, 1 / 3600, 1 / 3600)
        self.assertIsNone(terrain.read_ready(self.write("d.tif", z, degrees, "EPSG:4326")))
        turned = Affine.translation(500000, 2400000) * Affine.rotation(20) * Affine.scale(30, -30)
        self.assertIsNone(terrain.read_ready(self.write("r.tif", z, turned)))

    def test_pictures_and_other_files_are_refused(self):
        path = self.folder / "rgb.tif"
        with rasterio.open(path, "w", driver="GTiff", width=8, height=8, count=3, dtype="uint8") as f:
            f.write(np.zeros((3, 8, 8), "uint8"))
        with self.assertRaisesRegex(ValueError, "picture"):
            terrain.read_ready(path)
        note = self.folder / "note.txt"
        note.write_text("hello")
        with self.assertRaisesRegex(ValueError, "could not read"):
            terrain.read_ready(note)

    def test_area_puts_the_sea_on_top_without_mirroring(self):
        # Plane coast in a rotated frame: height falls toward the compass bearing 240 degrees.
        b = math.radians(240)
        nx = ny = 400
        x = (np.arange(nx) + 0.5 - nx / 2) * 30
        y = (ny / 2 - np.arange(ny) - 0.5) * 30
        sea = x[None, :] * math.sin(b) + y[:, None] * math.cos(b)
        along = x[None, :] * math.cos(b) - y[:, None] * math.sin(b)   # to the right, facing the sea
        z = -sea * 0.01 + along * 0.0001
        path = self.write("plane.tif", z, from_origin(500000 - 6000, 2400000 + 6000, 30, 30))
        t = terrain.Terrain(path, seabed=self.folder / "none.tif")
        self.addCleanup(t.close)
        right = math.cos(b), -math.sin(b)
        ends = [(500000 + s * 2000 * right[0], 2400000 + s * 2000 * right[1]) for s in (-1, 1)]
        for points in (ends, ends[::-1]):
            area = t.area(points, 1500, 1500)
            self.assertAlmostEqual((area.bearing - 240 + 180) % 360 - 180, 0, delta=1.5)
            dem, filled = t.cut(area, 30)
            dem = np.array(dem)
            v = (np.arange(dem.shape[1]) + 0.5) * 30 - 1500
            u = (np.arange(dem.shape[0]) + 0.5) * area.length / dem.shape[0] - area.length / 2
            np.testing.assert_allclose(dem, -v[None] * 0.01 + u[:, None] * 0.0001, atol=0.03)
            self.assertEqual(filled, 0)


@unittest.skipUnless(terrain.BANGLADESH.is_file(), "Bangladesh DEM is not in this copy")
class BangladeshTests(unittest.TestCase):
    def setUp(self):
        self.t = terrain.Terrain(terrain.BANGLADESH)
        self.addCleanup(self.t.close)

    def test_covers_bangladesh_at_30_m(self):
        self.assertEqual(self.t.cell(), 30)
        for lon, lat, low, high in ((90.40, 23.75, 0, 25), (88.45, 26.35, 60, 110),
                                    (92.3, 20.86, 0, 10), (91.87, 24.89, 5, 50)):
            z = self.t.view((lon - 0.01, lat - 0.01, lon + 0.01, lat + 0.01), 60, 60)
            self.assertTrue(low <= np.nanmedian(z) <= high, (lon, lat, np.nanmedian(z)))

    def test_islands_and_chars_are_included(self):
        for name, lon, lat in (("St. Martin's", 92.325, 20.625), ("Bhasan Char", 91.39, 22.375),
                               ("Nijhum Dwip", 91.02, 22.06), ("Kutubdia", 91.86, 21.82)):
            z = self.t.view((lon - 0.01, lat - 0.01, lon + 0.01, lat + 0.01), 60, 60)
            self.assertGreater(np.nanmax(z), 1, name)

    def test_coast_area_runs_at_30_m_and_keeps_its_sand(self):
        dem, seabed = self.t.cut(self.t.area(COX, 3000, 2000), 30)
        session.check_shoreline(dem, 30)
        self.assertTrue(0.3 < seabed < 0.95)
        s = m.create_state(len(dem), len(dem[0]), cell_width=30, reference_version="executable")
        fast.use(s)
        s.WaveIn, s.StopAfter = 3, 10 ** 9
        m.load_dem(s, dem)
        middle = slice(s.xDisplayStart, s.xDisplayEnd)
        before = s.Volume[middle].sum()
        for _ in range(5):
            m.advance_wave_cycle(s, draw=lambda: 0.6)
        self.assertEqual(s.counter, 5 * s.Duration)
        self.assertAlmostEqual(s.Volume[middle].sum() / before, 1, places=12)

    def test_window_flow_from_map_to_simulation(self):
        s = session.Session()
        self.addCleanup(s.close)
        s.load({"dem_source": "bangladesh"})
        self.assertEqual((s.phase, s.state), ("choose", None))
        with self.assertRaisesRegex(ValueError, "area"):
            s.run({})
        values = {"inland": "3", "offshore": "2", "cell": "100"}
        self.assertEqual(len(s.outline(COX, values)["outline"]), 4)
        s.use_area(COX, values)
        self.assertEqual((s.phase, s.chooser(), s.state.CellWidth), ("ready", None, 100))
        lat, lon = s.place(0, len(s.dem[0]))["NW"]
        self.assertTrue(21.2 < lat < 21.5 and 91.8 < lon < 92.1)


class CellSizeTests(unittest.TestCase):
    def test_100_m_cells_keep_the_original_settings(self):
        s = m.create_state(12, 12)
        self.assertEqual((s.TimeStepValue, s.Duration, s.InitBeach), (1, 1, 25))

    def test_smaller_cells_get_shorter_steps(self):
        s = m.create_state(12, 12, cell_width=30)
        self.assertEqual(s.Duration, 12)
        self.assertAlmostEqual(s.TimeStepValue * s.Duration, 1)
        self.assertAlmostEqual(s.InitBeach * s.CellWidth, 2500)
        s.DoTides = s.DoSLR = 1
        m.configure_water_levels(s, -1, 2, 1, 1)
        self.assertEqual((len(s.WLArray), len(s.SLRArray)), (8760 * 12 + 1, 365 * 12 + 1))

    def test_bump_spreads_alike_with_100_m_and_50_m_cells(self):
        def bump(cell, days=60):
            nx, ny = 6000 // cell, 5000 // cell
            x, y = (np.arange(nx) + 0.5) * cell, (np.arange(ny) + 0.5) * cell
            shore = 2500 + 400 * np.exp(-((x - 3000) / 900) ** 2)
            s = m.create_state(nx, ny, cell_width=cell, reference_version="executable")
            fast.use(s)
            s.WaveIn, s.StopAfter = 3, 10 ** 9
            s.manual_angle, s.manual_height, s.manual_period = 10.0, 0.8, 8.0
            m.load_dem(s, np.clip((shore[:, None] - y) * 0.01, -10, 30).tolist())
            for day in range(days):
                m.advance_wave_cycle(s, draw=lambda: 0.3 + 0.4 * (day % 2))
            land = s.AboveWater[s.xDisplayStart:s.xDisplayEnd]
            edge = np.array([np.nonzero(c)[0].max() + 0.5 for c in land]) * cell
            return edge.max() - np.median(edge)
        self.assertAlmostEqual(bump(50), bump(100), delta=100)

    def test_shoreline_passes_a_one_cell_spit(self):
        dem = [[2.0 if y <= 5 or (x == 6 and y <= 8) else -3.0 for y in range(14)]
               for x in range(12)]
        session.check_shoreline(dem, 30)
        with self.assertRaisesRegex(ValueError, "continuous shoreline"):   # as in the 100 m code
            session.check_shoreline(dem, 100)


class QuickFormTests(unittest.TestCase):
    def test_every_quick_form_matches_the_model_code(self):
        self.assertEqual(fast.LEFT_OUT, [])

    def test_quick_and_line_by_line_runs_are_identical(self):
        dem = [[max(-10.0, (12 + 2 * math.sin(x) - y) * 1.5) for y in range(30)] for x in range(24)]
        for cell, angle, version in ((100, 30.0, "executable"), (30, -50.0, "archive"),
                                     (30, 20.0, "executable")):
            runs = []
            for quick in (False, True):
                s = m.create_state(24, 30, cell_width=cell, reference_version=version)
                if quick:
                    fast.use(s)
                s.WaveIn, s.StopAfter = 3, 10 ** 9
                s.manual_angle, s.manual_height, s.manual_period = angle, 1.0, 8.0
                m.load_dem(s, dem)
                for _ in range(120 // int(s.Duration)):
                    m.advance_wave_cycle(s, draw=lambda: 0.4)
                runs.append(s)
            slow, quick = runs
            self.assertGreaterEqual(slow.counter, 100)
            self.assertEqual(slow.counter, quick.counter)
            for name in ("TElevationDomain", "TElevationCS", "Volume", "AboveWater"):
                self.assertEqual(getattr(slow, name), getattr(quick, name).tolist(), name)
            for name in ("X", "Y", "InShadow", "ShorelineAngle", "ActualVolumeAcross"):
                self.assertEqual(getattr(slow, name), getattr(quick, name), name)


if __name__ == "__main__":
    unittest.main()
