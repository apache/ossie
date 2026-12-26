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

# Apache Ossie Semantic Model Visualizer (`ossie-viz`)

An offline, self-contained HTML visualizer for `.ossie.yaml` semantic contracts, built on top of `apache-ossie` (`OssieDocument`) with zero third-party frontend dependencies.

## Features
- **Fact -> Dimension Auto-Layout:** Automatically arranges datasets left-to-right from relationship foreign keys with column-level directional arrows.
- **Role-Playing & Self-Join Routing:** Separates parallel relationships between the same pair of datasets onto distinct curve lanes and renders self-joins cleanly.
- **Live Dialect Switcher:** Toggles field and metric expressions in place across `OSSIE_SQL_2026` and all declared engine dialects (`TRINO`, `CLICKHOUSE`, etc.).
- **AI Context & Dependency Auditing:** Displays global instructions, field synonyms, and highlights touched datasets/edges when inspecting a metric.

## Usage
```bash
ossie-viz path/to/model.ossie.yaml --out model.html --open
```
