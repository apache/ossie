# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "jsonschema>=4.26.0",
#     "pyyaml>=6.0.3",
#     "sqlglot>=30.29.0",
# ]
# ///

# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Hashable
from pathlib import Path

import yaml

from validate import UniqueKeyLoader, _retrieve_local_schema

# chmod(0o000) makes a file unreadable only under POSIX permissions, and not
# for root, which bypasses them. Elsewhere (notably Windows) chmod only toggles
# the read-only flag and the file stays readable.
_MODE_BLOCKS_READS = hasattr(os, "geteuid") and os.geteuid() != 0

_MINIMAL_MODEL = "version: 0.3.0.dev0\nname: sales\ndatasets:\n  - name: orders\n    source: analytics.orders\n"


class UniqueKeyLoaderTest(unittest.TestCase):
    def load(self, content: str):
        return yaml.load(content, Loader=UniqueKeyLoader)

    def assert_duplicate_key(self, content: str, key: Hashable):
        with self.assertRaisesRegex(
            yaml.constructor.ConstructorError,
            rf"found duplicate key {key!r}",
        ):
            self.load(content)

    def test_rejects_duplicate_top_level_key(self):
        self.assert_duplicate_key(
            "version: 0.1.0\nversion: 0.3.0.dev0\n",
            "version",
        )

    def test_rejects_duplicate_nested_key(self):
        self.assert_duplicate_key(
            "dataset:\n  name: orders\n  source: staging.orders\n  source: production.orders\n",
            "source",
        )

    def test_rejects_quoted_equivalent_key(self):
        self.assert_duplicate_key(
            'name: sales\n"name": finance\n',
            "name",
        )

    def test_rejects_explicitly_tagged_equivalent_key(self):
        self.assert_duplicate_key(
            "name: sales\n!!str name: finance\n",
            "name",
        )

    def test_rejects_duplicate_json_object_key(self):
        self.assert_duplicate_key(
            '{"name": "sales", "name": "finance"}',
            "name",
        )

    def test_rejects_duplicate_collection_key(self):
        self.assert_duplicate_key(
            "datasets:\n  - name: orders\ndatasets:\n  - name: customers\n",
            "datasets",
        )

    def test_rejects_duplicate_that_would_hide_invalid_value(self):
        self.assert_duplicate_key(
            "source:\nsource: analytics.orders\n",
            "source",
        )

    def test_rejects_explicit_duplicate_after_merge(self):
        self.assert_duplicate_key(
            "dataset:\n  <<: &defaults\n    source: staging.orders\n  source: warehouse.orders\n  source: production.orders\n",
            "source",
        )

    def test_allows_repeated_merge_keys(self):
        content = (
            "first: &first {source: staging.orders, name: orders}\n"
            "second: &second {source: production.orders}\n"
            "dataset: &dataset {<<: *first, <<: *second}\n"
            "reused: *dataset\n"
        )
        loaded = self.load(content)

        # PyYAML 6.0.5 keeps only the last of repeated merge keys; this loader merges them all.
        self.assertEqual(
            loaded,
            {
                "first": {"source": "staging.orders", "name": "orders"},
                "second": {"source": "production.orders"},
                "dataset": {"source": "production.orders", "name": "orders"},
                "reused": {"source": "production.orders", "name": "orders"},
            },
        )
        self.assertIs(loaded["dataset"], loaded["reused"])

    def test_preserves_merge_precedence(self):
        for mapping, expected in (
            ("{<<: {source: first}, <<: {source: second}}", "second"),
            ("{<<: [{source: first}, {source: second}]}", "first"),
            ("{source: local, <<: {source: first}, <<: {source: second}}", "local"),
            ("{<<: {source: first}, source: local, <<: {source: second}}", "local"),
            ("{<<: {source: first}, <<: {source: second}, source: local}", "local"),
        ):
            with self.subTest(mapping=mapping):
                self.assertEqual(self.load(mapping), {"source": expected})

    def test_rejects_explicit_duplicates_with_repeated_merges(self):
        for content in (
            "{<<: {source: a, source: b}, <<: {source: last}}",
            "{<<: {source: first}, <<: {source: a, source: b}}",
            "{source: first, <<: {}, <<: {}, source: last}",
            "{<<: [{source: a, source: b}], <<: {source: last}}",
        ):
            with self.subTest(content=content):
                self.assert_duplicate_key(content, "source")

    def test_rejects_duplicate_literal_merge_keys(self):
        self.assert_duplicate_key('{<<: {}, "<<": first, !!str <<: last}', "<<")

    def test_preserves_value_keys(self):
        self.assertEqual(self.load("{<<: {=: first}, =: second}"), {"=": "second"})
        self.assert_duplicate_key('{=: first, "=": second}', "=")

    def test_allows_same_key_in_separate_mappings(self):
        loaded = self.load(
            "datasets:\n  - name: orders\n    source: analytics.orders\n  - name: customers\n    source: analytics.customers\n"
        )

        self.assertEqual(loaded["datasets"][0]["name"], "orders")
        self.assertEqual(loaded["datasets"][1]["name"], "customers")

    def test_allows_aliases(self):
        loaded = self.load("primary: &source analytics.orders\nbackup: *source\n")

        self.assertEqual(loaded["primary"], "analytics.orders")
        self.assertEqual(loaded["backup"], "analytics.orders")

    def test_allows_merge_key_override(self):
        loaded = self.load(
            "defaults: &defaults\n  source: staging.orders\ndataset:\n  <<: *defaults\n  source: production.orders\n"
        )

        self.assertEqual(loaded["dataset"]["source"], "production.orders")

    def test_distinguishes_merge_key_from_quoted_literal(self):
        loaded = self.load('defaults: &defaults\n  source: staging.orders\ndataset:\n  <<: *defaults\n  "<<": literal\n')

        self.assertEqual(loaded["dataset"]["source"], "staging.orders")
        self.assertEqual(loaded["dataset"]["<<"], "literal")

    def test_duplicate_error_reports_both_locations(self):
        with self.assertRaises(yaml.constructor.ConstructorError) as caught:
            self.load("name: sales\nname: finance\n")

        error = caught.exception
        self.assertEqual(error.context_mark.line, 0)
        self.assertEqual(error.problem_mark.line, 1)

    def assert_unhashable_key(self, content: str):
        with self.assertRaisesRegex(
            yaml.constructor.ConstructorError,
            "found an unhashable key",
        ):
            self.load(content)

    def test_rejects_duplicate_inside_inline_merge_source(self):
        # flatten_mapping() recurses into a merge source without constructing it
        # as a mapping, so the duplicate is only visible before construction.
        self.assert_duplicate_key(
            "dataset:\n  <<: {name: orders, name: customers}\n",
            "name",
        )

    def test_rejects_duplicate_inside_anchored_merge_source(self):
        self.assert_duplicate_key(
            "defaults: &defaults\n  source: staging.orders\n  source: production.orders\ndataset:\n  <<: *defaults\n",
            "source",
        )

    def test_allows_merge_override_reused_through_alias(self):
        # flatten_mapping() rewrites the anchored mapping in place while building
        # "first"; "second" must still be judged against the authored keys.
        loaded = self.load(
            "first:\n"
            "  <<: &defaults\n"
            "    <<: &base\n"
            "      source: staging.orders\n"
            "    source: production.orders\n"
            "second: *defaults\n"
        )

        self.assertEqual(loaded["first"]["source"], "production.orders")
        self.assertEqual(loaded["second"]["source"], "production.orders")

    def test_allows_merge_override_alias_before_merge_consumer(self):
        # Same document as above with the alias resolved first: the verdict must
        # not depend on the order in which mappings are constructed.
        loaded = self.load(
            "anchors:\n"
            "  defaults: &defaults\n"
            "    <<: &base\n"
            "      source: staging.orders\n"
            "    source: production.orders\n"
            "second: *defaults\n"
            "first:\n"
            "  <<: *defaults\n"
        )

        self.assertEqual(loaded["first"]["source"], "production.orders")
        self.assertEqual(loaded["second"]["source"], "production.orders")

    def test_allows_sequence_form_merge(self):
        loaded = self.load(
            "base: &base\n  source: staging.orders\n"
            "extra: &extra\n  owner: analytics\n"
            "dataset:\n  <<: [*base, *extra]\n  name: orders\n"
        )

        self.assertEqual(loaded["dataset"]["source"], "staging.orders")
        self.assertEqual(loaded["dataset"]["owner"], "analytics")
        self.assertEqual(loaded["dataset"]["name"], "orders")

    def test_rejects_duplicate_inside_sequence_element(self):
        self.assert_duplicate_key(
            "datasets:\n  - name: orders\n    source: a\n    source: b\n",
            "source",
        )

    def test_rejects_unhashable_mapping_key(self):
        # SafeLoader cannot use a collection as a key; the loader rejects such a
        # key directly rather than constructing it during the pre-construction walk.
        self.assert_unhashable_key("? {name: orders}\n: value\n")

    def test_rejects_unhashable_sequence_key(self):
        self.assert_unhashable_key("? [orders, customers]\n: value\n")

    def test_unhashable_key_error_reports_both_locations(self):
        with self.assertRaises(yaml.constructor.ConstructorError) as caught:
            self.load("name: sales\n? {name: orders}\n: value\n")

        error = caught.exception
        self.assertEqual(error.context_mark.line, 0)
        self.assertEqual(error.problem_mark.line, 1)

    def test_rejects_equivalent_integer_spellings(self):
        # Keys are compared as constructed scalars, so 01 (octal) equals 1.
        self.assert_duplicate_key("1: first\n01: second\n", 1)

    def test_rejects_equivalent_boolean_spellings(self):
        self.assert_duplicate_key("yes: first\ntrue: second\n", True)

    def test_rejects_boolean_key_equal_to_integer_key(self):
        # Documented consequence of comparing constructed scalars: True == 1, and
        # SafeLoader would otherwise collapse the two keys into one dict entry.
        self.assert_duplicate_key("1: first\ntrue: second\n", True)

    def test_allows_quoted_and_integer_keys_that_differ(self):
        loaded = self.load('"1": quoted\n1: integer\n')

        self.assertEqual(loaded["1"], "quoted")
        self.assertEqual(loaded[1], "integer")

    def test_rejects_duplicate_in_later_document(self):
        # Loader-level coverage only: validate.py loads a single document.
        with self.assertRaisesRegex(
            yaml.constructor.ConstructorError,
            r"found duplicate key 'name'",
        ):
            list(
                yaml.load_all(
                    "name: sales\n---\nname: finance\nname: ops\n",
                    Loader=UniqueKeyLoader,
                )
            )

    def test_allows_valid_multi_document_input(self):
        loaded = list(yaml.load_all("name: sales\n---\nname: finance\n", Loader=UniqueKeyLoader))

        self.assertEqual([document["name"] for document in loaded], ["sales", "finance"])

    def test_allows_recursive_mapping_alias(self):
        # The pre-pass walks the node graph, so a self-referencing anchor must be
        # guarded by node identity or the walk would not terminate.
        loaded = self.load("root: &root\n  self: *root\n")

        self.assertIs(loaded["root"]["self"], loaded["root"])

    def test_allows_recursive_sequence_alias(self):
        loaded = self.load("root: &root [*root]\n")

        self.assertIs(loaded["root"][0], loaded["root"])

    def test_rejects_duplicate_in_recursive_mapping_alias(self):
        self.assert_duplicate_key(
            "root: &root\n  self: *root\n  self: other\n",
            "self",
        )


class ValidatorIntegrationTest(unittest.TestCase):
    def run_validator(self, content: str) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "model.yaml"
            model_path.write_text(content)
            return subprocess.run(
                [sys.executable, Path(__file__).with_name("validate.py"), model_path],
                check=False,
                capture_output=True,
                text=True,
            )

    def test_invalid_document_roots_report_schema_errors(self):
        for content in ("", "null\n", "[]\n", "42\n"):
            with self.subTest(content=content):
                result = self.run_validator(content)

                self.assertEqual(result.returncode, 1)
                self.assertIn("Validation FAILED", result.stdout)
                self.assertIn("[Schema]", result.stdout)
                self.assertNotIn("Traceback", result.stderr)

    def test_wrapped_models_report_schema_errors(self):
        model = {"name": "sales", "datasets": [{"name": "orders", "source": "orders"}]}
        for wrapped in (model, [], [model], [model, model], None):
            with self.subTest(semantic_model=wrapped):
                content = yaml.safe_dump({"version": "0.3.0.dev0", "semantic_model": wrapped})
                result = self.run_validator(content)

                self.assertEqual(result.returncode, 1)
                self.assertIn("Validation FAILED", result.stdout)
                self.assertIn("[Schema]", result.stdout)
                self.assertNotIn("Traceback", result.stderr)

    def test_malformed_datasets_report_schema_errors(self):
        for datasets in (None, {}, "orders", [None]):
            with self.subTest(datasets=datasets):
                content = yaml.safe_dump({"version": "0.3.0.dev0", "name": "sales", "datasets": datasets})
                result = self.run_validator(content)

                self.assertEqual(result.returncode, 1)
                self.assertIn("Validation FAILED", result.stdout)
                self.assertIn("[Schema]", result.stdout)
                self.assertNotIn("Traceback", result.stderr)

    def test_duplicate_key_exits_nonzero(self):
        result = self.run_validator(
            "version: 0.3.0.dev0\nname: sales\nname: finance\ndatasets:\n  - name: orders\n    source: analytics.orders\n"
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("Error: Invalid YAML", result.stdout)
        self.assertIn("found duplicate key 'name'", result.stdout)

    def test_repeated_merge_keys_pass_validation(self):
        result = self.run_validator(
            "version: 0.3.0.dev0\nname: sales\ndatasets:\n"
            "  - <<: {name: orders, source: staging.orders}\n"
            "    <<: {source: production.orders}\n"
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Validation PASSED", result.stdout)

    def test_duplicate_in_repeated_merge_source_exits_nonzero(self):
        result = self.run_validator(
            "version: 0.3.0.dev0\nname: sales\ndatasets:\n"
            "  - <<: {name: orders, source: staging.orders}\n"
            "    <<: {source: first, source: second}\n"
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("found duplicate key 'source'", result.stdout)
        self.assertIn("model.yaml", result.stdout)

    def run_validator_args(self, *args) -> subprocess.CompletedProcess[str]:
        """Run validate.py with arbitrary arguments, for bad-path cases."""
        return subprocess.run(
            [sys.executable, Path(__file__).with_name("validate.py"), *args],
            check=False,
            capture_output=True,
            text=True,
        )

    def test_directory_as_input_is_reported(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            result = self.run_validator_args(temp_dir)

        self.assertEqual(result.returncode, 1)
        self.assertIn("Error: Could not read", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    @unittest.skipUnless(
        _MODE_BLOCKS_READS,
        "chmod(0o000) only blocks reads for a non-root POSIX user",
    )
    def test_unreadable_input_is_reported(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "model.yaml"
            model_path.write_text("version: 0.3.0.dev0\n")
            model_path.chmod(0o000)
            result = self.run_validator_args(model_path)

        self.assertEqual(result.returncode, 1)
        self.assertIn("Error: Could not read", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_directory_as_schema_is_reported(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "model.yaml"
            model_path.write_text(_MINIMAL_MODEL)
            result = self.run_validator_args(model_path, "--schema", temp_dir)

        self.assertEqual(result.returncode, 1)
        self.assertIn("Error: Could not read schema", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_schema_that_is_not_json_is_reported(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "model.yaml"
            model_path.write_text(_MINIMAL_MODEL)
            schema_path = Path(temp_dir) / "schema.json"
            schema_path.write_text("not json {{{\n")
            result = self.run_validator_args(model_path, "--schema", schema_path)

        self.assertEqual(result.returncode, 1)
        self.assertIn("Error: Invalid JSON in schema", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    @unittest.skipUnless(
        _MODE_BLOCKS_READS,
        "chmod(0o000) only blocks reads for a non-root POSIX user",
    )
    def test_unreadable_schema_is_reported(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "model.yaml"
            model_path.write_text(_MINIMAL_MODEL)
            schema_path = Path(temp_dir) / "schema.json"
            schema_path.write_text("{}")
            schema_path.chmod(0o000)
            result = self.run_validator_args(model_path, "--schema", schema_path)

        self.assertEqual(result.returncode, 1)
        self.assertIn("Error: Could not read schema", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_binary_input_is_reported(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "model.yaml"
            model_path.write_bytes(b"\xff\xfe\x00binary")
            result = self.run_validator_args(model_path)

        self.assertEqual(result.returncode, 1)
        self.assertIn("is not valid UTF-8 text", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_binary_schema_is_reported(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "model.yaml"
            model_path.write_text(_MINIMAL_MODEL)
            schema_path = Path(temp_dir) / "schema.json"
            schema_path.write_bytes(b"\xff\xfe\x00binary")
            result = self.run_validator_args(model_path, "--schema", schema_path)

        self.assertEqual(result.returncode, 1)
        self.assertIn("is not valid UTF-8 text", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_missing_input_is_still_reported_as_not_found(self):
        """The existing guard keeps its own message, rather than the read error."""
        result = self.run_validator_args("no-such-file.yaml")

        self.assertEqual(result.returncode, 1)
        self.assertIn("Error: File not found", result.stdout)

    def test_valid_model_still_passes(self):
        result = self.run_validator(
            "version: 0.3.0.dev0\nname: sales\ndatasets:\n  - name: orders\n    source: analytics.orders\n"
        )

        self.assertEqual(result.returncode, 0)
        self.assertIn("Validation PASSED", result.stdout)

    def test_relationship_column_counts_are_checked_in_flat_documents(self):
        cases = (
            (["customer_id"], ["id"], 0),
            (["customer_id", "region_id"], ["id"], 1),
            (["customer_id"], ["id", "region_id"], 1),
        )
        for from_columns, to_columns, expected_code in cases:
            with self.subTest(from_columns=from_columns, to_columns=to_columns):
                document = {
                    "version": "0.3.0.dev0",
                    "name": "sales",
                    "datasets": [
                        {
                            "name": "orders",
                            "source": "analytics.orders",
                            "fields": [
                                {
                                    "name": "customer_id",
                                    "expression": {
                                        "nonportable_dialects": [
                                            {
                                                "dialect": "ANSI_SQL",
                                                "expression": "customer_id",
                                            }
                                        ]
                                    },
                                },
                                {
                                    "name": "region_id",
                                    "expression": {
                                        "nonportable_dialects": [
                                            {
                                                "dialect": "ANSI_SQL",
                                                "expression": "region_id",
                                            }
                                        ]
                                    },
                                },
                            ],
                        },
                        {
                            "name": "customers",
                            "source": "analytics.customers",
                            "primary_key": ["id"],
                            "fields": [
                                {
                                    "name": "id",
                                    "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "id"}]},
                                },
                                {
                                    "name": "region_id",
                                    "expression": {
                                        "nonportable_dialects": [
                                            {
                                                "dialect": "ANSI_SQL",
                                                "expression": "region_id",
                                            }
                                        ]
                                    },
                                },
                            ],
                        },
                    ],
                    "relationships": [
                        {
                            "name": "orders_to_customers",
                            "from": "orders",
                            "to": "customers",
                            "from_columns": from_columns,
                            "to_columns": to_columns,
                        }
                    ],
                }
                result = self.run_validator(yaml.safe_dump(document))

                self.assertEqual(result.returncode, expected_code)
                self.assertNotIn("Traceback", result.stderr)
                if expected_code:
                    self.assertIn("Validation FAILED", result.stdout)
                    self.assertIn("[Arity]", result.stdout)
                    self.assertIn("must have the same number of columns", result.stdout)
                else:
                    self.assertIn("Validation PASSED", result.stdout)

    def test_root_dialects_and_vendors_are_rejected(self):
        # Dialects and vendors belong under expression.nonportable_dialects and nonportable_extensions,
        # not alongside the model properties at the document root.
        result = self.run_validator(
            "version: 0.3.0.dev0\n"
            "dialects: [ANSI_SQL]\n"
            "vendors: [DBT]\n"
            "name: sales\n"
            "datasets:\n"
            "  - name: orders\n"
            "    source: analytics.orders\n"
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("'dialects', 'vendors' were unexpected", result.stdout)

    def test_deeply_nested_yaml_fails_cleanly(self):
        # Deeply nested flow collections exhaust the recursion limit during
        # composition, surfacing as RecursionError rather than YAMLError. The
        # validator must exit with a diagnostic, never a raw traceback.
        result = self.run_validator("[" * 3000 + "]" * 3000 + "\n")

        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("too deeply nested", result.stdout)

    def test_empty_relationship_endpoint_is_rejected_by_schema(self):
        # An empty relationship endpoint ("") is invalid data; the schema
        # (minLength: 1) rejects it end-to-end before semantic checks run,
        # rather than the model silently passing.
        result = self.run_validator(
            "version: 0.3.0.dev0\n"
            "name: sales\n"
            "datasets:\n"
            "  - name: orders\n"
            "    source: analytics.orders\n"
            "relationships:\n"
            "  - name: orders_to_missing\n"
            "    from: orders\n"
            "    to: ''\n"
            "    from_columns: [customer_id]\n"
            "    to_columns: [id]\n"
        )

        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("Validation FAILED", result.stdout)
        self.assertIn("[Schema] relationships -> 0 -> to: '' should be non-empty", result.stdout)

    def test_yaml_diagnostics_name_the_file_and_show_the_line(self):
        # A parser mark is only actionable if it names the model: a str source
        # is otherwise reported as "<unicode string>". Parsing a str also gets
        # the offending line quoted under the mark, which a stream source does
        # not record, so assert the caret wherever PyYAML produces one.
        cases = (
            ("name: x\n  bad: [\n", "mapping values are not allowed here", True),
            (
                "version: 0.3.0.dev0\nname: sales\nname: finance\n",
                "found duplicate key 'name'",
                True,
            ),
            # Raised while the loader is constructed, before it can be named,
            # and carrying a position rather than a mark with a snippet.
            ("version: 0.3.0.dev0\nname: sa\x00les\n", "special characters are not allowed", False),
        )
        for content, detail, has_snippet in cases:
            with self.subTest(detail=detail):
                result = self.run_validator(content)

                self.assertEqual(result.returncode, 1)
                self.assertIn("Error: Invalid YAML", result.stdout)
                self.assertIn(detail, result.stdout)
                self.assertIn('in "', result.stdout)
                self.assertIn("model.yaml", result.stdout)
                self.assertNotIn("<unicode string>", result.stdout)
                self.assertNotIn("Traceback", result.stderr)
                if has_snippet:
                    self.assertIn("^", result.stdout)

    def test_schema_that_is_not_an_object_is_reported(self):
        """A schema may be an object or a boolean; any other JSON value is rejected."""
        for schema_text in ("[]", '"a string"', "3", "null", "[{}]"):
            with self.subTest(schema=schema_text):
                with tempfile.TemporaryDirectory() as temp_dir:
                    model_path = Path(temp_dir) / "model.yaml"
                    model_path.write_text(_MINIMAL_MODEL)
                    schema_path = Path(temp_dir) / "schema.json"
                    schema_path.write_text(schema_text)
                    result = self.run_validator_args(model_path, "--schema", schema_path)

                self.assertEqual(result.returncode, 1)
                self.assertIn("Error: Invalid schema", result.stdout)
                self.assertIn("is not of type 'object', 'boolean'", result.stdout)
                self.assertNotIn("Traceback", result.stderr)

    def test_schema_with_a_malformed_keyword_is_reported(self):
        """`required` taking a string used to make the validator demand its characters."""
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "model.yaml"
            model_path.write_text(_MINIMAL_MODEL)
            schema_path = Path(temp_dir) / "schema.json"
            schema_path.write_text('{"type": "object", "required": "name"}')
            result = self.run_validator_args(model_path, "--schema", schema_path)

        self.assertEqual(result.returncode, 1)
        self.assertIn("Error: Invalid schema", result.stdout)
        self.assertIn("required", result.stdout)
        self.assertNotIn("'a' is a required property", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_boolean_schemas_are_still_accepted(self):
        """`true` and `false` are legal schemas, so the new check must let them through."""
        for schema_text, expected_code in (("true", 0), ("false", 1)):
            with self.subTest(schema=schema_text):
                with tempfile.TemporaryDirectory() as temp_dir:
                    model_path = Path(temp_dir) / "model.yaml"
                    model_path.write_text(_MINIMAL_MODEL)
                    schema_path = Path(temp_dir) / "schema.json"
                    schema_path.write_text(schema_text)
                    result = self.run_validator_args(model_path, "--schema", schema_path)

                self.assertEqual(result.returncode, expected_code)
                self.assertNotIn("Error: Invalid schema", result.stdout)
                self.assertNotIn("Traceback", result.stderr)


class SchemaReferenceResolutionTest(unittest.TestCase):
    def test_resolves_any_git_ref_not_only_main(self):
        for ref in (
            "main",
            "apache-ossie-0.3.0-incubating",
            "apache-ossie-0.3.0-incubating-rc1",
        ):
            uri = f"https://raw.githubusercontent.com/apache/ossie/{ref}/core-spec/ossie-schema.json"
            with self.subTest(ref=ref):
                _retrieve_local_schema(uri)

    def test_canonical_id_form_still_resolves(self):
        _retrieve_local_schema("https://raw.githubusercontent.com/apache/ossie/main/core-spec/ossie-schema.json")

    def test_still_rejects_a_foreign_repository(self):
        from referencing.exceptions import NoSuchResource

        with self.assertRaises(NoSuchResource):
            _retrieve_local_schema("https://raw.githubusercontent.com/apache/airflow/main/core-spec/ossie-schema.json")

    def test_still_rejects_a_ref_containing_a_slash(self):
        """A branch like "release/0.3" is out of scope for this resolver.

        The first path segment is misread as the whole ref, leaving a dummy
        leading component in the path. This must fail closed with
        NoSuchResource, not crash with FileNotFoundError.
        """
        from referencing.exceptions import NoSuchResource

        with self.assertRaises(NoSuchResource):
            _retrieve_local_schema("https://raw.githubusercontent.com/apache/ossie/release/0.3/core-spec/ossie-schema.json")


if __name__ == "__main__":
    unittest.main()
