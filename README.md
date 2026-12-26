# BCEM

**Coastal evolution simulation software**

BCEM is a Python desktop application for simulating coastal terrain changes from an elevation grid and wave conditions.

BCEM is a Python version of CEM2D (Leach et al., 2021).

## Run on Windows

1. Install Python 3.12 or newer with Tkinter.
2. Download and extract this repository.
3. Open **`Start_BCEM.bat`**. The first start needs internet to install NumPy and rasterio.
4. The Bangladesh map opens. Zoom with the mouse wheel, drag to move, and click two points on the shore.
5. Set the inland and offshore distances and the cell size, then select **Use this area**.
6. Choose the simulation duration and map interval, then select **Run**.

To use another file, choose **Other DEM**, **Browse** and **Load DEM**.

BCEM opens in its own Microsoft Edge window and works without internet after the first start. Closing the window stops BCEM. The map shows the initial and current shorelines, with distances in km. **Pause** finishes the current calculation safely. **Save DEM** exports the simulated grid.

## Input

- **Built-in Bangladesh DEM:** land at about 30 m (GEDTM30 v1.2) and seabed at about 450 m (GEBCO_2026). See [sources and changes](data/bangladesh/SOURCES.txt).
- **Other DEMs:** GeoTIFF, ESRI ASCII, ERDAS Imagine, ArcGIS grid, SRTM, netCDF, XYZ and other raster formats that GDAL reads, also inside `.zip` or `.gz`.
- A complete grid in metres with square cells and the sea at the top loads directly. For any other DEM, choose a coast area on its map.
- Wave conditions; optional tide and sea-level rise settings.

## Cell size

At 100 m cells BCEM gives the same result as CEM2D 1.1. Side-by-side runs with the original program and source code differ by less than 1e-11 m in every cell.

CEM2D itself works only with 100 m cells. For smaller cells BCEM keeps the same equations and critical slope and shortens the time step with the square of the cell size: 1 step per day at 100 m, 12 steps per day at 30 m. The CEM2D source code with the same changes gives the same 30 m result as BCEM. Results at other cell sizes need their own calibration and validation.

`model.py` and `grid.py` keep the line numbers of the 100 m version. Each line that differs has a note beside it that starts with `# 30 m:`. `fast.py` holds quick forms of the slow loops with the same results. If you edit one of those loops, BCEM uses your edited code, which runs slower.

## Tests

Run **`Run_Tests.bat`** or inspect the [BCEM validation workflow](.github/workflows/python-tests.yml). The regression tests preserve the numerical reference but do not establish field calibration or predictive accuracy.

## License

GPL-3.0; see [LICENSE](LICENSE). Derived scientific source retains its original © 2019 Chloe Leach notices. Changes to the numerical model require independent verification.
