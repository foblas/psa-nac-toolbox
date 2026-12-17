# Speed limits from OpenStreetMap

The NAC tells the car the speed limit from its TomTom map, which gets old. The
**Speed limits** app sends the limit from an OpenStreetMap map instead. You make
that map yourself, for any country, and can renew it whenever you want. It works
without Android Auto.

## 1. Make a map on a computer

You need this repository and Python.

```
pip install osmium
python tools/make_speed_map.py hungary
```

`--list` shows the countries and `--list germany` the parts of one. The map is
`dist/nac-speedmap-hungary-<date>.dat`; Hungary's takes 18 MB. The NAC tested had
room for about 80 MB of maps, and needs room for the old and the new one while it
replaces a map. So use parts of the larger countries. You can install several.

## 2. Copy it to the NAC

Copy the `.dat` file to the top folder of a FAT32 USB stick and plug it into the car,
as for [app updates](USB_UPDATES.md). It can be next to a release. The NAC checks the file,
replaces the older map of the same country and shows the result. Updates of the
apps leave the maps alone.

- An older map than the installed one is refused, unless `nac-allow-older.txt` is
  on the stick.
- An empty file named `nac-remove-speedmap-hungary.txt` removes that map.
- The NAC UART Manager can send a map too (**Update NAC apps**), but over Wi-Fi that
  took about 8 minutes for Hungary.

## 3. Switch it on

In the NAC settings page, open **Speed limits** (under **More**) and switch it on. The
page also shows the installed maps and the limit it sends now.

## Which limit it sends

1. The map's, for the road and the direction you drive.
2. TomTom's, where the map has none, as long as TomTom has the right position.
3. None.

The limit goes out as `VITESSE_CONSEIL` (advised speed) in CAN message `0x1E9`,
where TomTom's was. Speed camera warnings in the same message stay. Replacing
TomTom's limit for good was made for the firmwares 42.01 to 44.07 listed in
[FIRMWARE_FILES.md](../research/FIRMWARE_FILES.md), but has only been tried on
42.01.72.32. On any other, both send theirs and the limit may jump between the two.

The limits are only as good as the map. In Hungary most main roads have one, many
small streets don't. If one is wrong or missing, you can correct it on
[openstreetmap.org](https://www.openstreetmap.org) and make a new map. Limits that
apply only at some times or to some vehicles are not taken into account. Always
follow the signs.

Map data © OpenStreetMap contributors, [ODbL](https://www.openstreetmap.org/copyright).
Pass that on with a map you give to others.

## If something is wrong

Switch on **Log the position and the limits**, drive, and copy the logs from the
**Logs** tile. `nac-speedlimit.log` has the position, the road and the limits for every
second, so it also shows where you drove.
