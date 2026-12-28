# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

"""Check what validate.py does not check about the example documents."""

import json
from pathlib import Path

import yaml

_EXAMPLES = Path(__file__).parents[2] / "examples"


def test_minimal_examples_are_the_same_model() -> None:
    """examples/README.md says minimal.yaml and minimal.json contain the same model.

    json.loads also checks that minimal.json is JSON: validate.py reads every
    document with the YAML loader, which accepts comments and trailing commas.
    """
    from_yaml = yaml.safe_load((_EXAMPLES / "minimal.yaml").read_text(encoding="utf-8"))
    from_json = json.loads((_EXAMPLES / "minimal.json").read_text(encoding="utf-8"))
    assert from_json == from_yaml
