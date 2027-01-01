# Lens measurements from the Lensfun database

`index.jsonl` is adapted from the database of [Lensfun](https://lensfun.github.io/), made by the Lensfun
contributors, and is shared under the same licence: Creative Commons Attribution-ShareAlike 3.0 Unported
(`LICENSE-CC-BY-SA-3.0.txt`, or <https://creativecommons.org/licenses/by-sa/3.0/>). It is data that Fotothiki reads; it
is not part of Fotothiki's program, whose licence is GPL-3.0-or-later.

- Source: <https://github.com/lensfun/lensfun>, folder `data/db`, commit `87f8212fb2378b23f40b02cb9c826894970ebb3a`
  (27 December 2026).
- Changes: `scripts/build_lensfun_index.py` of Fotothiki put the XML files into one file with a list in front, joined the
  entries of a lens that was measured on several sensors, and left out what Fotothiki does not use (names in other
  languages, lens types, fields of view, crops, real focal lengths). Where a lens has two rows for the same setting, the later one
  is kept. The measurements themselves are unchanged.

To correct or add a measurement, contribute it to Lensfun: everybody's photos then profit from it.
