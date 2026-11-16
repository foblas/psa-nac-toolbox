# Navigation: map data format, custom maps and POIs (research notes)

Bench NAC, firmware 42.01.72.32. Looked at read-only (file listings,
headers, strings; three NavKit databases copied to the PC to read).

## The engine

- **TomTom NavKit:** `/usr/bin/NavKitApp` (the engine), with
  `/usr/bin/ovip/Nav/NavigationApp` as the HMI screen.
- Working folder: `/mnt/mmc_ovip_rw/media/datastore_rw/nav/navengine`
  (writable eMMC partition `/dev/mmcblk1p3`, ext4).

## The map: NDS 2.4.3, Europe, TomTom 2019.12

`/media/nav` is `/dev/mmcblk1p4` (ext4, **read-only**, 23.5 GB, 16.7 GB
used). `/media/nav/map/current` → the map package's `DATA/`.

Package `02200d4a-…/`:

| File | What |
|---|---|
| `…_1_arm.ipk` | the package descriptor |
| `files.sha256sum` + `files.sha256sum.p7s` | SHA-256 of every file, **signed** (PKCS#7) |
| `package.id` | |
| `…_1_arm_data/CG-TT-PSA.P6CNS.U-MAP.EUR.NDS-7.0.0.meta.xml` | TomTom content metadata |
| `…/DATA/CI-…meta.xml` | item metadata: NDS, Europe (50 countries), release cycle 2019.12, `databaseModelVersion 2.4.3`, `databaseFormatVersion SQLite 3.24.0_1, 3.17.0_1`, compatible nav software versions |
| `…/DATA/ROOT.NDS` | NDS root database |
| `…/DATA/Europe.md5` | checksums |
| `/media/nav/map/PSA.NKS` | same wrapper as the NDS files (keys? 16 KB) |

**NDS products** (`DATA/00000028/<baseline map>/<product>/`; 28 = the NDS
supplier id):

| Folder | Product type | Size |
|---|---|---|
| `00011846/00000407` | **DTM**: the road map | 1.35 GB |
| `00020810/00075636` | **NAVIGATION POI** (`isComplete=0`) | ~2 MB |
| `00020811/…` | OBJECTS_3D | 2.45 GB |
| `00020823/…` | DISPLAY_ONLY WORLD_OVERVIEW | 13 MB |

Each product has `PRODUCT.NDS` and **update regions** `UR_<n>/` (roughly
countries / parts of countries) with building-block databases: `NAME.NDS`,
`POI.NDS`, `ROUTE.NDS`, `BMD.NDS` (basic map display), `FTS.NDS` (full-text
search), `ASR.NDS` (speech recognition), `LHPLUS.NDS`, `SHARED.NDS`.

**File format:** NDS databases are SQLite, but these files start with a
16-byte magic **`ZV-zlib`** or **`ZV-none`** instead of `SQLite format 3`:
a page wrapper (compression), not encryption:

- `ZV-none` files contain plain SQLite pages: the NDS schema is readable,
  e.g. `CREATE TABLE asrPoiAttrIndexTable (updateRegionId INTEGER …, data
  BLOB not null, …)`.
- `ZV-zlib` files have zlib-compressed pages (no readable text).
- The table contents are NDS **BLOBs** encoded per the NDS DataScript
  schemas (NDS is a members-only standard).

## Custom maps?

Not realistically:

- Building NDS data needs NDS compilers and the (members-only) format
  specs; the BLOBs are NDS-specific binary encodings.
- The package is signed (`files.sha256sum.p7s`) and sits on a read-only
  partition; official updates go through the signed-package path. Whether
  NavKit checks the files at run time (not only at installation) isn't
  known.
- Possible, but a large reverse-engineering project: unwrap the `ZV`
  pages to plain SQLite, decode the NDS BLOBs, change them, wrap them
  again.

## Custom POIs: the promising route (OV2)

NavKitApp contains TomTom **`.ov2`** file names: `Custom_charging_stations.ov2`,
`Favorites.ov2`, `mobile safety cameras.ov2`, `reported safety cameras.ov2`
(near `currentmap.dat`, `settings.tlv`, `nccommand.txt`, `crpoi.dat`,
`routepool.txt`, `ttn_config-`, `postal_SGP.ttd`). **OV2** is TomTom's
simple, openly documented POI format (records: type, length, longitude and
latitude ×100000, name). So NavKit can read OV2 POI lists; safety cameras
and custom charging stations come that way.

**Where:** NavKitApp's `CDefaultResourceLayout` lists the folders under its
home (`navengine/home/`): `resources/`, `owned_content/`,
`ContentProducerRepository/`, `fav/`, `itn/`, `localsearch/`, `local/`,
`locations/`, `mapupdates/`, `nds/`, **`personal/pois/`**, `richpoiimages/`,
`tracks/`, `UserProfile/`, … then the file names (`poi.dat`,
`Custom_charging_stations.ov2`, `Favorites.ov2`, …). `home/personal/pois/`
exists and is empty: the likely place for user OV2 files.

- The OV2 reader is in `/usr/lib/navkit/libNavKit.NDS.so` (`OV2PoiStreamer`,
  messages: "poi category can be associated with <= 1 different ov2 files",
  "Ov2 file %s is already present; can't overwrite it", `ov2_icons`): **one
  OV2 file = one POI category**, with an icon.
- The HMI (`/usr/lib/ovip/Nav/libNavigationAppLogicLib.so`) has a
  **personal POI** feature: `POI_TYPE_PERSONAL`, `aPersonalPOICategories`,
  `personalPoiListModel`, `setUpdatePersonalPoiIcon`, "show nearby personal
  POIs" (`CScenarioShowNearByPersonalPOIs`), a personal POI list in the map
  theme panel.
- NavKit's API also has `iLocationSetExchange.ImportFromFile` /
  `ExportToFile` (location sets from/to a file) and `iContentProvisioning`
  (content owned/leased by a producer: probably safety cameras);
  `iPoiCategoryInfo.Query/Subscribe`. The HMI binaries checked don't call
  `ImportFromFile` themselves.

**Test (2026-11-16):** a one-POI OV2 file `NAC test.ov2` ("NAC test POI",
47.50720 N 19.04580 E; record: `02`, length LE32 = 26, lon×100000 LE32,
lat×100000 LE32, name, `00`) put in `home/personal/pois/`, then
`systemctl restart navkit.service` (NavKit and NavigationApp came back in a
few seconds). NavKit didn't keep the file open and wrote nothing new
besides its usual files, so whether it was read isn't known: check on the
screen (a "NAC test" personal POI category / the POI near Budapest).

**Result: nothing showed on the screen** (checked by the owner). So a file in
`personal/pois/` alone isn't picked up.

### NavKit's log (how to get it)

`home/logCfg.xml` (writable) configures NavKit's logging; a `filename`
attribute on a log tag writes that tag's logs to a file in the navengine
folder. Release build: only levels ≤ 39 (notice and above) are printed.
Used for the tests below, then put back:

```sh
H=/mnt/mmc_ovip_rw/media/datastore_rw/nav/navengine/home
cp -p $H/logCfg.xml $H/logCfg.xml.nacbak
sed -i 's|<log name="all" loglevel="39" directory="" |<log name="all" loglevel="39" filename="navkit-test.log" directory="" |' $H/logCfg.xml
systemctl restart navkit.service     # log: navengine/navkit-test.log
```

Seen at start-up (relevant lines):

```
STATIC_SL_PROVIDER: Loading SafetyLocation files from …/navengine/content
STATIC_SL_PROVIDER: No offline SL files found in directory …/navengine/content
STATIC_SL_PROVIDER: Loading SafetyLocation files from …/navengine/home
MAP_LISTERNDS: Looking recursively for maps in: …/navengine/content
ContentConsumerExtension: CContentConsumerExtension::ValidateRequestAndContent:
  error, path '/media/nav/map/current/POIs/Dealers/Peugeot' does not exist
NKWPoiStreamer: CNkwPoiStreamer received an empty URL - won't load online POI categories
CCategoryMapper: Found duplicated category id: …
```

- **Safety cameras** are loaded from files in `navengine/content/` and
  `navengine/home/`, but not as OV2: a test copy named
  `mobile safety cameras.ov2` in `content/` gave "No offline SL files found"
  (removed again). The format is probably TomTom's own (the library has
  protobuf SafetyLocation code).
- **POI layers come through the content consumer:** something (the HMI side)
  asks NavKit to load content from a `file://` path with a content type;
  NavKit checks the URI, that the path exists, and the type (types in the
  library: `POIs`, `SafetyLocations`). The **Peugeot dealers** POI layer is
  requested from **`/media/nav/map/current/POIs/Dealers/Peugeot`**, which
  doesn't exist in this map package. Not found yet: what that folder must
  contain (OV2 files? a TomTom content package?), and who sends the request
  (the path isn't in the nav binaries as a string; built at run time).
- NavKit also reads **GPX** (topografix namespaces) and has
  `iLocationSetExchange.ImportFromFile` (location sets from a file).

### Decompiled (libNavKit.NDS.so, Ghidra, no full analysis)

Found by searching the code for the log strings (PC-relative loads), then
decompiling just those functions (`DecompAt.java` / `StrRefs.java` in
`%TEMP%\gh-navkit`; the library is mapped at file offset + `0x2E9E0000`).

- **`ValidateRequestAndContent`** (`0x2F22D030`): for each requested
  (content type, URI): the URI must be well formed (error 2); its path must
  be an existing **directory** (error 3); the type must have a registered
  handler (error 4: "invalid type"); the handler validates the directory's
  contents (error 5: "no validator" / "invalid item" / its own reason).
- **Adding an OV2 file** (`0x2EED7070`): copies a given file into the POI
  component's OV2 folder and registers it ("Ov2 file %s is already present;
  can't overwrite it", "Ov2Streamer %s is already present in poi
  component"): an API path.
- **NavKit start-up** (`0x2ECFD2D4`) takes named directories from the
  adaptation layer: `Shared`, `Temporary`, `Configuration`, `State`,
  `Runtime`, `Maps`, **`POIs`**, `SpeedCameras` ("Invalid %s directory [%s]
  was specified"). NavKitApp creates `./home`, `./persistent`, `./content`,
  `./sharedContent`, `./temporary` under its working folder and passes them;
  `content/` is the Maps directory, and SpeedCameras are looked for in
  `content/` and `home/`.

### OV2 files ARE scanned from NavKit's folders

With `NAC test.ov2` in `content/`, `home/` and `home/personal/pois/` at the
same time, the log showed, for the first time:

```
CPoiCategory: poi category can be associated with <= 1 different ov2 files
```

i.e. NavKit made POI categories from the OV2 files it found (one category per
file name) and complained that "NAC test" had several files. With only
`content/NAC test.ov2` left, the warning is gone. `personal/pois/` alone gave
no reaction, so at least `content/` or `home/` is scanned. To check on the
screen: the "NAC test" POI category / the POI near Budapest.

**On the screen nothing showed** (owner): the HMI's POI menu offers only the
map's fixed category tree (Travel, Leisure, Commercial, Public, Geographic,
each with subcategories), so a new category made from an OV2 file has no
place there. **Travel → Peugeot** exists in that tree (the dealers layer).
`content/Custom_charging_stations.ov2` (the test POI under that name)
didn't show as a charging station either.

### What a POI content folder must contain: `.ov2` files

The content consumer's validators (`CContentTypeValidator`,
`CContentTypeValidatorWithExtension`, `CContentTypeValidatorMap`) are
registered per content type in `0x2F233ED0`; the type names are globals set
by a start-up initializer (`0x2EC5C408`):

| Content type | Validator: required extension |
|---|---|
| **`navigation/poi`** | **`.ov2`** |
| `navigation/dynamic_poi_parking` | `.sqlite` |
| `navigation/dynamic_poi_fuel` | `.sqlite` |
| `navigation/dynamic_poi_evs` | `.sqlite` |
| `navigation/safety_locations` | `.sar` |
| `navigation/map` | (map validator) |
| `navigation/map_share` | `.mapshare` |

(also `navigation_log/search`, `navigation_log/traces`,
`navigation_log/safety_location_corrections`.)

So the **Peugeot dealers layer** (requested from
`/media/nav/map/current/POIs/Dealers/Peugeot`, a `navigation/poi` request)
is a folder of **OV2 files**: custom POIs placed there should show under
**Travel → Peugeot**. That folder belongs in the map package on the
read-only map partition.

### Test: the dealers folder through a temporary overlay (2026-11-16)

Done without writing the map partition, in memory only:

1. `mount --bind /media/nav /tmp/navro`, then **`mount --make-private
   /tmp/navro`** (the mounts are shared: without this, the overlay below is
   mirrored into `/tmp/navro` too and the links loop: "Too many levels of
   symbolic links", and NavKit starts without a map).
2. A tmpfs copy of `/media/nav/map` whose package path
   `02200d4a-…/02200d4a-…_1_arm_data/DATA/` consists of **real folders**
   with links to the real files in `/tmp/navro/map/…`, plus
   `DATA/POIs/Dealers/Peugeot/<file>.ov2`. (NavKit **rewrites
   `/media/nav/map/current`** at start-up to point to that package path, so
   a folder hung off a different `current` drops out of view.)
3. `mount --bind <copy> /media/nav/map`, `systemctl restart navkit.service`.

Results:

- NavKit loaded the map normally (145–163 NDS files open) and the
  "path … does not exist" error for the dealers folder was gone: the folder
  passed validation (`contentconsumer.sqlite` was updated).
- **No POI on the screen**, with the file named `NAC test.ov2` or
  `Peugeot.ov2`. Opening Travel → Peugeot makes the HMI ask NavKit for
  **POI category 1282**, and NavKit logs every time:
  `CPoiCategoryInfo: Category 1282 couldn't be loaded …` /
  `POIsModeler: Failed to retrieve POI category 1282 from POI category info,
  category doesn't exist in the map`.
- So accepted OV2 content doesn't become category 1282 by itself. What ties
  content to a category ID isn't known: probably metadata the content
  provider registers with it (in the encrypted `contentconsumer.sqlite` /
  `contentproducerrepository.sqlite`), or a category definition in the map.
- Undone afterwards: overlay unmounted, NavKit restarted on the real map,
  original `logCfg.xml` back, test files removed.

**Where this leaves custom POIs:** OV2 files are read (from NavKit's own
folders, and as `navigation/poi` content), but the HMI's POI menu shows only
the map's category tree, and nothing found so far makes an OV2 file fill one
of those categories. Possible next steps, each a bigger job: decompile how
`POIsModeler` / `CPoiCategoryInfo` build their categories (where 1282 comes
from, and whether content can add to it); or find the HMI's own personal POI
path (`POI_TYPE_PERSONAL`, the personal POI list) and what feeds it.

### Next experiment (needs the map partition)

Create `/media/nav/map/current/POIs/Dealers/Peugeot/` with a test OV2 inside
and see whether a "dealers" layer appears. `/media/nav` is a separate
partition (`/dev/mmcblk1p4`, ext4, mounted read-only): it would have to be
remounted read-write for that. The folder is outside the signed package's
file list, but whether anything checks the partition isn't known. Before
that: find the expected contents (decompile `CContentConsumerExtension`
and the POI content loader in `libNavKit.NDS.so`).

NavKit's unit: `navkit.service`, `WorkingDirectory=/media/datastore_rw/nav/navengine`
(= `/mnt/mmc_ovip_rw/media/datastore_rw/nav/navengine`), `Restart=on-failure`,
API on `uds:///run/navkit;3000` (`NAVKIT_REFLECTION_PORT`).

## User data (TTCONTAINER)

In `navengine/home/`: `fav/markers.sqlite` (favourites/markers),
`itn/itineraries.sqlite`, `tracks/tracks.sqlite`,
`ContentProducerRepository/contentproducerrepository.sqlite`,
`contentconsumer.sqlite`, `mapmatching.sqlite`, `SettingsStorage.sqlite`,
`PersonalNetworkConfig.sqlite`, `UserProfile/…`; `sharedContent/owned_content`,
`mapupdates`, `mapupdatesCache`.

Despite the `.sqlite` names, these start with **`TTCONTAINER`** (+ a byte
pattern 01 02 … 10, then random-looking data): TomTom's container, most
likely encrypted. Not editable directly.
