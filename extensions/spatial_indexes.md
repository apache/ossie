<!--
  Licensed to the Apache Software Foundation (ASF) under one
  or more contributor license agreements.  See the NOTICE file
  distributed with this work for additional information
  regarding copyright ownership.  The ASF licenses this file
  to you under the Apache License, Version 2.0 (the
  "License"); you may not use this file except in compliance
  with the License.  You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

  Unless required by applicable law or agreed to in writing,
  software distributed under the License is distributed on an
  "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
  KIND, either express or implied.  See the License for the
  specific language governing permissions and limitations
  under the License.
-->

# Spatial Index Catalog

A field whose spatial `type` is `spatial_index` holds the identifier of a cell in a discrete
global grid (see [`core-spec/spec.md`](../core-spec/spec.md#spatial-fields)):

```yaml
dimension:
  spatial:
    type: spatial_index
    index:
      system: string       # Free-form string identifying the grid system
      resolution: integer  # Optional; resolution or zoom level of the cells
```

`system` is a free-form string. This is a registry of the `system` tokens the
community uses (see [`README.md`](README.md) for how these lists are used), so
that producers and consumers spell them the same way. Ossie records which grid a
field uses; it does not define the grids or functions over them.

`resolution` is counted in the units of the grid system, as its own
specification defines them.

## Known spatial indexes

Rows are sorted alphabetically by token. Keep new rows in order.

| Spatial index | Description |
|---------------|-------------|
| `GEOHASH` | Geohash base-32 string; `resolution` is the string length |
| `H3` | H3 hexagonal hierarchical grid; `resolution` is 0 to 15 |
| `QUADBIN` | 64-bit integer encoding of a Web Mercator tile; `resolution` is the zoom level |
| `QUADKEY` | Base-4 string key of a Web Mercator tile; `resolution` is the zoom level |
| `S2` | S2 spherical cell identifier; `resolution` is the cell level, 0 to 30 |
