"""Sample dated CEMS GDO GeoTIFFs. WMS PNGs are reference images only."""
import hashlib
import io
import math
import re
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.request import Request, urlopen

BASE = "https://drought.emergency.copernicus.eu/data/Drought_Observatories_datasets/GDO_"
PRODUCTS = {
    "shortTerm": ("ERA5_Standardized_Precipitation_Index_SPI1/ver2-0-0/", "spa01", "t", "200", 1440),
    "longTerm": ("ERA5_Standardized_Precipitation_Index_SPI6/ver2-0-0/", "spa06", "m", "200", 1440),
    "impactRisk": ("Risk_of_Drought_Impacts_for_Agriculture/ver4-0-1/", "rdria", "t", "401", 360),
}
LIMIT = 8 * 1024 * 1024


def download(url, tail=False):
    headers = {"User-Agent": "WorldFoodLens/1.1"}
    if tail:
        # Latest member and central directory are at the end of the annual ZIP.
        headers["Range"] = f"bytes=-{LIMIT}"
    with urlopen(Request(url, headers=headers), timeout=45) as response:
        data = response.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("GDO archive response exceeds budget")
    return data


def latest(key, today, fetch=download):
    folder, code, freq, version, width = PRODUCTS[key]
    url = BASE + folder
    index = fetch(url).decode()
    pattern = rf'href="({code}_m_gdo_(\d{{8}})_(\d{{8}})_{freq}\.zip)"'
    dates = [(datetime.strptime(end, "%Y%m%d").date(), name)
             for name, start, end in re.findall(pattern, index)
             if start <= end and start[:4] == end[:4]]
    if not dates:
        raise ValueError(f"No dated {code} archive")
    day, name = max(dates)
    if day > today or day.day not in ((1,) if freq == "m" else (1, 11, 21)):
        raise ValueError(f"Invalid {code} observation date")
    member = f"{code}_m_gdo_{day:%Y%m%d}_{freq}_{version}_z01.tif"
    with zipfile.ZipFile(io.BytesIO(fetch(url + name, True))) as archive:
        matches = [x for x in archive.infolist() if x.filename == member]
        if len(matches) != 1 or matches[0].header_offset < 0 or matches[0].file_size > 16000000:
            raise ValueError(f"Missing, duplicate or oversized {code} observation")
        data = archive.read(matches[0])
    return day.isoformat(), url + name, member, data


def classify(key, value):
    if math.isnan(value):
        return "no-data"
    if key == "impactRisk":
        if value not in (0, 1, 2, 3):
            raise ValueError("Unknown GDO risk category")
        return ("no-hotspot", "low", "medium", "high")[int(value)]
    if not math.isfinite(value) or abs(value) > 10:
        raise ValueError("Invalid GDO SPI")
    for bound, dry, wet in [(2, "extremely-dry", "extremely-wet"),
                            (1.5, "severely-dry", "very-wet"),
                            (1, "moderately-dry", "moderately-wet")]:
        if abs(value) >= bound:
            return dry if value < 0 else wet
    return "near-normal"


def sample(key, data, points):
    from rasterio.io import MemoryFile
    from rasterio.transform import from_origin

    width = PRODUCTS[key][-1]
    step = 360 / width
    with MemoryFile(data) as mem, mem.open() as ds:
        if (ds.driver != "GTiff" or ds.crs is None or ds.crs.to_epsg() != 4326 or
                (ds.width, ds.height, ds.count) != (width, width // 2, 1) or
                not ds.transform.almost_equals(from_origin(-180, 90, step, step)) or
                ds.dtypes != ("float32",) or ds.nodata is None or not math.isnan(ds.nodata)):
            raise ValueError(f"Unexpected {key} raster geometry or encoding")
        grid = ds.read(1)
        result = {}
        for p in points:
            y, x = ds.index(p["lon"], p["lat"])
            if not (0 <= x < width and 0 <= y < ds.height):
                raise ValueError("Point outside GDO grid")
            result[p["id"]] = classify(key, float(grid[y, x]))
        if not result or all(v == "no-data" for v in result.values()):
            raise ValueError(f"Empty {key} sample")
        return result


def collect(points, layers, map_url, fetch=download):
    now = datetime.now(timezone.utc)
    maps, samples = {}, {p["id"]: {} for p in points}
    with ThreadPoolExecutor(max_workers=3) as pool:
        files = {k: pool.submit(latest, k, now.date(), fetch) for k in PRODUCTS}
        for key, task in files.items():
            period, url, member, data = task.result()
            for pid, value in sample(key, data, points).items():
                samples[pid][key] = value
            config = layers[key]
            maps[key] = dict(period=period, layer=config["id"], title=config["title"],
                             url=map_url(config, period), archiveUrl=url, member=member,
                             sha256=hashlib.sha256(data).hexdigest(), periodBasis="gdo-dated-geotiff",
                             downloaded=True, imageParsed=True, availablePeriodVerified=True,
                             productPeriodVerified=True, periodVerified=True)
    return dict(maps=maps, points=samples, periodVerified=True,
                periodVerification=dict(checkedAt=now.isoformat(), sourceUrl=maps["shortTerm"]["archiveUrl"],
                                        reason="dated-archive-member"))
