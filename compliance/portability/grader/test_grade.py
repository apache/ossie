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

"""Outcome tests for the portability fidelity grader (apache/ossie-converters#24).

Each test builds a tiny input document and a synthetic returned document that
exercises exactly one outcome. The identity test runs the real posted M0-M8 and S1 fixtures
through a no-op converter: returned unchanged, every element must grade PORTABLE.
The manifest tests check that every element the manifest names can be found by
kind and name in each variant, and that each primary variant uses the rung's
primary reference form. The dataset-scoped tests check that a metric in
``datasets[].metrics`` is graded as ``dataset.metric``.
"""

import glob
import os

import grade

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _expression(dialect, expression):
    # OSSIE_SQL_2026 is the top-level `sql`; any other dialect is an entry.
    if dialect == "OSSIE_SQL_2026":
        return {"sql": expression}
    return {"nonportable_dialects": [{"dialect": dialect, "expression": expression}]}


def _metric(name, dialect, expression):
    return {"name": name, "expression": _expression(dialect, expression)}


def _entry_metric(name, dialect, expression):
    # A metric with one nonportable_dialects entry, whatever its dialect.
    return {"name": name, "expression": {"nonportable_dialects": [{"dialect": dialect, "expression": expression}]}}


def _field(dataset, name, dialect, expression):
    return {"name": dataset, "fields": [{"name": name, "expression": _expression(dialect, expression)}]}


def _doc(metrics=None, datasets=None):
    document = {"version": "0.3.0.dev0", "name": "t"}
    if metrics is not None:
        document["metrics"] = metrics
    if datasets is not None:
        document["datasets"] = datasets
    return document


def _by_name(report):
    return {f.name: f for f in report.findings}


def _only(report):
    assert len(report.findings) == 1, [f.outcome for f in report.findings]
    return report.findings[0]


def test_an_ansi_entry_returned_unchanged_survives_vendor_only():
    # ANSI_SQL is opaque like any other dialect (#870): it is not a portable form.
    doc = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(sales.amount)")])
    assert _only(grade.grade(doc, doc)).outcome == grade.SURVIVED_VENDOR_ONLY


def test_portable_ossiesql_sets_tag_preserved():
    doc = _doc(metrics=[_metric("total", "OSSIE_SQL_2026", "SUM(sales.amount)")])
    finding = _only(grade.grade(doc, doc))
    assert finding.outcome == grade.PORTABLE
    assert finding.tag_preserved is True


def _sql_metric(name, expression):
    return {"name": name, "expression": {"sql": expression}}


def test_portable_sql_form_is_read_as_ossiesql():
    doc = _doc(metrics=[_sql_metric("total", "SUM(sales.amount)")])
    finding = _only(grade.grade(doc, doc))
    assert finding.outcome == grade.PORTABLE
    assert finding.tag_preserved is True


def test_sql_form_returned_as_an_ossiesql_dialect_entry_is_relabeled():
    # An OSSIE_SQL_2026 entry is opaque like any other entry, not the `sql` form.
    src = _doc(metrics=[_sql_metric("total", "SUM(sales.amount)")])
    returned = _doc(metrics=[_entry_metric("total", "OSSIE_SQL_2026", "SUM(sales.amount)")])
    assert _only(grade.grade(src, returned)).outcome == grade.RELABELED


def test_ossiesql_dialect_entry_returned_in_the_sql_form_is_relabeled():
    src = _doc(metrics=[_entry_metric("total", "OSSIE_SQL_2026", "SUM(sales.amount)")])
    returned = _doc(metrics=[_sql_metric("total", "SUM(sales.amount)")])
    assert _only(grade.grade(src, returned)).outcome == grade.RELABELED


def test_an_ossiesql_dialect_entry_returned_unchanged_is_vendor_only():
    doc = _doc(metrics=[_entry_metric("total", "OSSIE_SQL_2026", "SUM(sales.amount)")])
    assert _only(grade.grade(doc, doc)).outcome == grade.SURVIVED_VENDOR_ONLY


def test_ansi_input_returned_in_the_sql_form_is_relabeled():
    src = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(sales.amount)")])
    returned = _doc(metrics=[_sql_metric("total", "SUM(sales.amount)")])
    assert _only(grade.grade(src, returned)).outcome == grade.RELABELED


def test_an_ossiesql_dialect_entry_beside_sql_is_not_read_as_sql():
    expression = {
        "sql": "SUM(sales.amount)",
        "nonportable_dialects": [{"dialect": "OSSIE_SQL_2026", "expression": "MIN(sales.amount)"}],
    }
    src = _doc(metrics=[{"name": "total", "expression": expression}])
    returned = _doc(metrics=[_sql_metric("total", "SUM(sales.amount)")])
    assert _only(grade.grade(src, returned)).outcome == grade.PORTABLE
    # The `sql` text returned under ANSI_SQL is RELABELED because `sql` is the
    # authored form; the MIN entry beside it is opaque.
    relabeled = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(sales.amount)")])
    assert _only(grade.grade(src, relabeled)).outcome == grade.RELABELED


def test_an_entry_named_like_the_ossiesql_entry_key_is_kept_apart():
    # Dialect names are free-form: an entry named with the key an OSSIE_SQL_2026
    # entry is read under must not collapse into it.
    expression = {
        "nonportable_dialects": [
            {"dialect": "OSSIE_SQL_2026", "expression": "SUM(a)"},
            {"dialect": grade.NONPORTABLE_OSSIE_SQL, "expression": "SUM(b)"},
        ],
    }
    dialects = grade._dialect_map(expression)
    assert list(dialects.values()) == ["SUM(a)", "SUM(b)"]
    assert "OSSIE_SQL_2026" not in dialects


def test_sql_form_is_the_authored_tag_next_to_an_ansi_entry():
    # The spec's examples carry `sql` plus an ANSI_SQL copy; the authored tag is the
    # primary `sql` form, so returning only `sql` is a correct, tag-preserving return.
    src = _doc(
        metrics=[
            {
                "name": "total",
                "expression": {
                    "sql": "SUM(a)",
                    "nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "SUM(a)"}],
                },
            }
        ]
    )
    returned = _doc(metrics=[_sql_metric("total", "SUM(a)")])
    finding = _only(grade.grade(src, returned))
    assert finding.outcome == grade.PORTABLE
    assert finding.tag_preserved is True


def _both_forms(sql, ansi):
    return _doc(
        metrics=[
            {
                "name": "total",
                "expression": {
                    "sql": sql,
                    "nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": ansi}],
                },
            }
        ]
    )


def test_sql_returned_only_as_an_ansi_entry_is_relabeled():
    # A converter that reads and writes only `nonportable_dialects` returns the text as an
    # ANSI_SQL entry. The text survived, but not as the portable form.
    returned = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(a)")])
    finding = _only(grade.grade(_both_forms("SUM(a)", "SUM(a)"), returned))
    assert finding.outcome == grade.RELABELED
    assert "returned ANSI_SQL" in finding.detail


def test_dropping_sql_for_a_differing_ansi_entry_is_not_portable():
    # `sql` is the portable form. A converter that drops it and returns only an ANSI_SQL
    # entry with different text no longer carries it: only an opaque entry came back.
    returned = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(b)")])
    finding = _only(grade.grade(_both_forms("SUM(a)", "SUM(b)"), returned))
    assert finding.outcome == grade.SURVIVED_VENDOR_ONLY
    assert "ANSI_SQL" in finding.detail


def _both_entries(ossiesql, ansi, ansi_first=False):
    entries = [
        {"dialect": "OSSIE_SQL_2026", "expression": ossiesql},
        {"dialect": "ANSI_SQL", "expression": ansi},
    ]
    if ansi_first:
        entries.reverse()
    return _doc(metrics=[{"name": "total", "expression": {"nonportable_dialects": entries}}])


def test_without_sql_an_entry_moved_to_another_tag_is_relabeled():
    # Without `sql` there is no portable form; the first entry is the authored one, and the
    # same text returned under another opaque tag is a relabel.
    returned = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(a)")])
    finding = _only(grade.grade(_both_entries("SUM(a)", "SUM(a)"), returned))
    assert finding.outcome == grade.RELABELED


def test_without_sql_no_entry_is_portable_whichever_is_listed_first():
    # Without `sql` both entries are opaque, so an unchanged ANSI_SQL entry survives in a
    # vendor dialect only, whichever is listed first.
    returned = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(b)")])
    for ansi_first in (False, True):
        finding = _only(grade.grade(_both_entries("SUM(a)", "SUM(b)", ansi_first), returned))
        assert finding.outcome == grade.SURVIVED_VENDOR_ONLY


def test_returning_both_forms_unchanged_preserves_the_tag():
    src = _both_forms("SUM(a)", "SUM(b)")
    finding = _only(grade.grade(src, src))
    assert finding.outcome == grade.PORTABLE
    assert finding.tag_preserved is True


def test_an_ossiesql_entry_next_to_sql_is_not_an_authored_portable_form():
    # Next to `sql`, an OSSIE_SQL_2026 entry is opaque like any other entry.
    # Returning only that entry drops the `sql` form: the text survives only in a
    # dialect Ossie does not define.
    src = _doc(
        metrics=[
            {
                "name": "total",
                "expression": {
                    "sql": "SUM(a)",
                    "nonportable_dialects": [{"dialect": "OSSIE_SQL_2026", "expression": "SUM(b)"}],
                },
            }
        ]
    )
    returned = _doc(metrics=[_entry_metric("total", "OSSIE_SQL_2026", "SUM(b)")])
    assert _only(grade.grade(src, returned)).outcome == grade.SURVIVED_VENDOR_ONLY


def test_a_changed_sql_next_to_an_unchanged_ossiesql_entry_is_rewritten():
    # The returned `sql` changed; the OSSIE_SQL_2026 entry that still holds the authored
    # text is opaque, so it does not make the return portable.
    src = _doc(metrics=[_sql_metric("total", "SUM(a)")])
    returned = _doc(
        metrics=[
            {
                "name": "total",
                "expression": {
                    "sql": "SUM(x)",
                    "nonportable_dialects": [{"dialect": "OSSIE_SQL_2026", "expression": "SUM(a)"}],
                },
            }
        ]
    )
    finding = _only(grade.grade(src, returned))
    assert finding.outcome == grade.REWRITTEN
    assert "SUM(x)" in finding.detail


def test_a_rewritten_sql_is_reported_even_when_an_ansi_copy_comes_back():
    # A converter that passes the ANSI_SQL copy through but rewrites the primary `sql`
    # form changed the element; the changed form is the one reported.
    src = _both_forms("SUM(a)", "SUM(a)")
    returned = _both_forms("SUM(x)", "SUM(a)")
    finding = _only(grade.grade(src, returned))
    assert finding.outcome == grade.REWRITTEN
    assert finding.detail.startswith("review")
    assert "SUM(x)" in finding.detail


def test_an_unchanged_ossiesql_entry_next_to_an_ansi_entry_is_not_portable():
    # Without `sql`, an OSSIE_SQL_2026 entry is not a portable form, so returning it
    # unchanged while dropping the ANSI_SQL entry keeps the text only in that dialect.
    src = _doc(
        metrics=[
            {
                "name": "total",
                "expression": {
                    "nonportable_dialects": [
                        {"dialect": "ANSI_SQL", "expression": "SUM(a)"},
                        {"dialect": "OSSIE_SQL_2026", "expression": "SUM(b)"},
                    ]
                },
            }
        ]
    )
    returned = _doc(metrics=[_entry_metric("total", "OSSIE_SQL_2026", "SUM(b)")])
    assert _only(grade.grade(src, returned)).outcome == grade.SURVIVED_VENDOR_ONLY


def test_neither_form_returned_is_vendor_only():
    returned = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(c)")])
    finding = _only(grade.grade(_both_forms("SUM(a)", "SUM(b)"), returned))
    assert finding.outcome == grade.SURVIVED_VENDOR_ONLY


def test_relabeled_when_tag_changes_but_text_is_kept():
    src = _doc(metrics=[_metric("total", "OSSIE_SQL_2026", "SUM(sales.amount)")])
    returned = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(sales.amount)")])
    assert _only(grade.grade(src, returned)).outcome == grade.RELABELED


def test_rewritten_cosmetic_requalify_is_marked_benign():
    src = _doc(metrics=[_metric("total", "OSSIE_SQL_2026", "SUM(amount)")])
    returned = _doc(metrics=[_metric("total", "OSSIE_SQL_2026", "SUM(sales.amount)")])
    finding = _only(grade.grade(src, returned))
    assert finding.outcome == grade.REWRITTEN
    # When sqlglot is present the requalify is recognised as cosmetic.
    if grade._equivalent_tree("SUM(amount)", "SUM(sales.amount)") is True:
        assert "cosmetic" in finding.detail


def test_rewritten_structural_change_is_flagged_for_review():
    src = _doc(metrics=[_metric("total", "OSSIE_SQL_2026", "SUM(sales.amount)")])
    returned = _doc(metrics=[_metric("total", "OSSIE_SQL_2026", "SUM(SUM(sales.amount))")])
    finding = _only(grade.grade(src, returned))
    assert finding.outcome == grade.REWRITTEN
    if grade._equivalent_tree("SUM(sales.amount)", "SUM(SUM(sales.amount))") is False:
        assert "review" in finding.detail


def test_survived_vendor_only_real_translation():
    src = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(sales.amount)")])
    returned = _doc(metrics=[_metric("total", "DAX", "SUM('Sales'[Amount])")])
    assert _only(grade.grade(src, returned)).outcome == grade.SURVIVED_VENDOR_ONLY


def test_placeholder_blank_stand_in():
    src = _doc(datasets=[_field("sales", "amount_with_tax", "ANSI_SQL", "amount * 1.1")])
    returned = _doc(datasets=[_field("sales", "amount_with_tax", "DAX", "BLANK()")])
    assert _only(grade.grade(src, returned)).outcome == grade.PLACEHOLDER


def test_dropped_silent_and_added():
    src = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(sales.amount)")])
    returned = _doc(metrics=[_metric("other", "ANSI_SQL", "SUM(sales.cost)")])
    outcomes = {name: f.outcome for name, f in _by_name(grade.grade(src, returned)).items()}
    assert outcomes["total"] == grade.DROPPED_SILENT
    assert outcomes["other"] == grade.ADDED


def test_dropped_diagnosed_when_warning_names_it():
    src = _doc(metrics=[_metric("margin", "ANSI_SQL", "SUM(sales.amount)")])
    returned = _doc(metrics=[_metric("keep", "ANSI_SQL", "SUM(sales.cost)")])
    report = grade.grade(src, returned, diagnostics_text="measure 'margin' excluded, preserved in stash")
    assert _by_name(report)["margin"].outcome == grade.DROPPED_DIAGNOSED


def test_dropped_silent_when_diagnostic_names_a_longer_metric():
    src = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(sales.amount)")])
    returned = _doc(metrics=[_metric("keep", "ANSI_SQL", "SUM(sales.cost)")])
    report = grade.grade(src, returned, diagnostics_text="measure 'subtotal' excluded")
    assert _by_name(report)["total"].outcome == grade.DROPPED_SILENT


def test_dropped_silent_when_diagnostic_names_a_longer_field():
    src = _doc(datasets=[_field("sales", "amount", "ANSI_SQL", "amount")])
    returned = _doc(datasets=[_field("sales", "keep", "ANSI_SQL", "cost")])
    report = grade.grade(src, returned, diagnostics_text="field amount_with_tax dropped")
    assert _by_name(report)["sales.amount"].outcome == grade.DROPPED_SILENT


def test_dropped_diagnosed_when_warning_names_field_suffix():
    src = _doc(datasets=[_field("sales", "amount", "ANSI_SQL", "amount")])
    returned = _doc(datasets=[_field("sales", "keep", "ANSI_SQL", "cost")])
    report = grade.grade(src, returned, diagnostics_text="field amount dropped")
    assert _by_name(report)["sales.amount"].outcome == grade.DROPPED_DIAGNOSED


def test_dropped_diagnosed_when_warning_qualifies_the_metric():
    src = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(sales.amount)")])
    returned = _doc(metrics=[_metric("keep", "ANSI_SQL", "SUM(sales.cost)")])
    report = grade.grade(src, returned, diagnostics_text="EXPRESSION_NOT_TRANSLATABLE: sales.total — omitted")
    assert _by_name(report)["total"].outcome == grade.DROPPED_DIAGNOSED


def test_dropped_silent_when_qualified_diagnostic_names_a_longer_metric():
    src = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(sales.amount)")])
    returned = _doc(metrics=[_metric("keep", "ANSI_SQL", "SUM(sales.cost)")])
    report = grade.grade(src, returned, diagnostics_text="sales.subtotal omitted")
    assert _by_name(report)["total"].outcome == grade.DROPPED_SILENT


def test_dropped_silent_when_diagnostic_names_a_field_of_another_dataset():
    src = _doc(datasets=[_field("sales", "amount", "ANSI_SQL", "amount")])
    returned = _doc(datasets=[_field("sales", "keep", "ANSI_SQL", "cost")])
    report = grade.grade(src, returned, diagnostics_text="field orders.amount dropped")
    assert _by_name(report)["sales.amount"].outcome == grade.DROPPED_SILENT


def test_rejected_when_no_document_is_returned():
    src = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(sales.amount)")])
    report = grade.grade(src, None)  # an empty returned file loads as None
    assert report.rejected is True
    assert _only(report).outcome == grade.REJECTED


def test_rejected_when_the_runner_passes_an_empty_mapping():
    # interop/ passes {} when the export failed and no document came back.
    src = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(sales.amount)")])
    report = grade.grade(src, {})
    assert report.rejected is True
    assert _only(report).outcome == grade.REJECTED


def test_a_valid_document_with_no_elements_drops_them():
    # An empty but valid document is a return, not a refusal: each element is dropped,
    # diagnosed when the converter's warnings name it.
    src = _doc(
        metrics=[
            _metric("total", "ANSI_SQL", "SUM(sales.amount)"),
            _metric("margin", "ANSI_SQL", "SUM(sales.cost)"),
        ]
    )
    report = grade.grade(src, {"version": "0.3.0.dev0", "name": "t"}, diagnostics_text="measure 'margin' excluded")
    assert report.rejected is False
    by_name = _by_name(report)
    assert by_name["total"].outcome == grade.DROPPED_SILENT
    assert by_name["margin"].outcome == grade.DROPPED_DIAGNOSED


def test_a_returned_sql_that_differs_from_an_ansi_only_input_is_rewritten():
    # The returned `sql` is the portable form, so it counts as changed whenever its
    # text differs from the authored one, even when the input had only an ANSI_SQL entry
    # and that entry comes back unchanged (review of #642).
    src = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(a)")])
    returned = _doc(
        metrics=[
            {
                "name": "total",
                "expression": {
                    "sql": "SUM(x)",
                    "nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "SUM(a)"}],
                },
            }
        ]
    )
    finding = _only(grade.grade(src, returned))
    assert finding.outcome == grade.REWRITTEN
    assert "SUM(x)" in finding.detail


def test_an_ansi_only_input_returned_as_sql_is_relabeled():
    # The same text promoted to `sql` is a different tag than authored.
    src = _doc(metrics=[_metric("total", "ANSI_SQL", "SUM(a)")])
    returned = _doc(
        metrics=[
            {
                "name": "total",
                "expression": {
                    "sql": "SUM(a)",
                    "nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "SUM(a)"}],
                },
            }
        ]
    )
    assert _only(grade.grade(src, returned)).outcome == grade.RELABELED


def test_identity_not_preserved_is_repaired_not_dropped_plus_added():
    # orionbelt writes a field's expression as its name on the way back.
    src = _doc(datasets=[_field("sales", "amount_with_tax", "ANSI_SQL", "amount * 1.1")])
    returned = _doc(datasets=[_field("sales", "amount * 1.1", "ANSI_SQL", "amount * 1.1")])
    report = grade.grade(src, returned)
    outcomes = [f.outcome for f in report.findings]
    assert outcomes == [grade.REWRITTEN], outcomes
    assert "identity not preserved" in report.findings[0].detail


def test_whitespace_is_not_a_difference():
    src = _doc(metrics=[_metric("total", "OSSIE_SQL_2026", "SUM(sales.amount)")])
    returned = _doc(metrics=[_metric("total", "OSSIE_SQL_2026", "SUM(  sales.amount )")])
    assert _only(grade.grade(src, returned)).outcome == grade.PORTABLE


def test_whitespace_inside_a_filter_literal_changes_which_rows_match():
    sql = "SUM(CASE WHEN sales.status = 'A, B' THEN sales.amount END)"
    src = _doc(metrics=[_sql_metric("total", sql)])
    returned = _doc(metrics=[_sql_metric("total", sql.replace("A, B", "A,B"))])
    finding = _only(grade.grade(src, returned))
    assert finding.outcome == grade.REWRITTEN
    assert finding.detail.startswith("review:")


def test_normalize_preserves_quoted_text_and_the_end_of_a_line_comment():
    sql = """COALESCE(  "a  b" , 'it''s  (ok)' ) -- don't remove the newline
+ 1"""
    assert (
        grade._normalize(sql)
        == """COALESCE("a  b",'it''s  (ok)')-- don't remove the newline
+ 1"""
    )


def test_whitespace_after_line_comment_is_cosmetic():
    for ending in ("\n", "\r\n", "\r"):
        for indent in (" ", "   ", "\t", ending, " " + ending + "\t", ending * 2):
            first = "SUM(sales.amount) -- net" + ending
            src = _doc(metrics=[_sql_metric("total", first + "+ 1")])
            returned = _doc(metrics=[_sql_metric("total", first + indent + "+ 1")])
            assert _only(grade.grade(src, returned)).outcome == grade.PORTABLE


def test_blank_line_after_comment_preserves_quoted_whitespace():
    first = "name = -- match the leading space\n"
    assert grade._normalize(first + "\n ' A'") == grade._normalize(first + "' A'")
    assert grade._normalize(first + "\n ' A'") != grade._normalize(first + "'A'")


def test_line_comment_still_ends_before_the_next_token():
    src = _doc(metrics=[_sql_metric("total", "SUM(sales.amount) -- net\n+ 1")])
    for sql in ("SUM(sales.amount) -- net + 1", "SUM(sales.amount) -- net\n+ 2"):
        returned = _doc(metrics=[_sql_metric("total", sql)])
        assert _only(grade.grade(src, returned)).outcome == grade.REWRITTEN


def test_identity_on_real_m0_m8_s1_fixtures_is_all_portable():
    files = sorted(
        path
        for rung in ("m0", "m1", "m2", "m3", "m4", "m5", "m6", "m7", "m8", "s1")
        for path in glob.glob(os.path.join(HERE, rung, "*.ossie.yaml"))
    )
    assert files, "no M0-M8/S1 fixtures found"
    for path in files:
        document = grade._load(path)
        report = grade.grade(document, document)
        bad = [(f.name, f.outcome) for f in report.findings if f.outcome != grade.PORTABLE]
        assert not bad, f"{os.path.basename(path)} graded non-PORTABLE: {bad}"
        graded = sum(1 for f in report.findings if f.kind == "metric")
        assert graded == len(_names(document, "metric")), f"{os.path.basename(path)}: not every metric was graded"


def _manifest_rungs():
    return grade._load(os.path.join(HERE, "manifest.yaml"))["rungs"]


def _names(document, kind):
    # The grader's own keys, so the manifest and the findings cannot drift apart.
    return {name for (element_kind, name) in grade._collect(document) if element_kind == kind}


def _reported_name(element, variant):
    if element["kind"] == "metric" and variant.get("metrics_in"):
        return f"{variant['metrics_in']}.{element['name']}"
    return element["name"]


def test_every_manifest_element_is_found_by_kind_and_name_in_each_variant():
    checked = 0
    for rung in _manifest_rungs():
        for variant in rung["variants"]:
            document = grade._load(os.path.join(HERE, variant["file"]))
            for element in rung["elements_under_test"]:
                assert element["kind"] in ("metric", "field"), (rung["id"], element)
                assert _reported_name(element, variant) in _names(document, element["kind"]), (
                    variant["id"],
                    element,
                )
                checked += 1
    assert checked, "the manifest names no elements"


def test_each_primary_variant_uses_the_rungs_primary_reference_form():
    for rung in _manifest_rungs():
        if rung["reference_form_primary"] == "n/a":
            continue
        primary = [v for v in rung["variants"] if v["role"] == "primary"]
        assert len(primary) == 1, rung["id"]
        assert primary[0]["reference_form"] == rung["reference_form_primary"], rung["id"]


def _dataset_metric_document(metric_expression="SUM(amount)"):
    return {
        "datasets": [
            {
                "name": "sales",
                "fields": [{"name": "amount", "expression": {"sql": "amount"}}],
                "metrics": [_metric("total_amount", "OSSIE_SQL_2026", metric_expression)],
            }
        ]
    }


def test_a_dataset_scoped_metric_is_graded_under_dataset_dot_name():
    document = _dataset_metric_document()
    report = grade.grade(document, document)
    outcomes = {(f.kind, f.name): f.outcome for f in report.findings}
    assert outcomes[("metric", "sales.total_amount")] == grade.PORTABLE


def test_a_dropped_dataset_scoped_metric_is_reported():
    returned = _dataset_metric_document()
    returned["datasets"][0]["metrics"] = []
    report = grade.grade(_dataset_metric_document(), returned)
    outcomes = {(f.kind, f.name): f.outcome for f in report.findings}
    assert outcomes[("metric", "sales.total_amount")] == grade.DROPPED_SILENT


def test_a_dataset_scoped_metric_moved_to_the_model_is_not_the_same_element():
    returned = _dataset_metric_document()
    returned["datasets"][0]["metrics"] = []
    returned["metrics"] = [_metric("total_amount", "ANSI_SQL", "SUM(amount)")]
    report = grade.grade(_dataset_metric_document(), returned)
    outcomes = {(f.kind, f.name): f.outcome for f in report.findings}
    # Same expression under another name: one element whose identity changed,
    # not a drop plus an unrelated addition.
    assert outcomes[("metric", "sales.total_amount")] == grade.REWRITTEN
    assert ("metric", "total_amount") not in outcomes


# M4: a field name declared by two datasets keeps its qualifier.


def _m4_document(metric_expression="SUM(sales.amount) / COUNT(DISTINCT customers.customer_id)"):
    def field(name):
        return {"name": name, "expression": {"sql": name}}

    return {
        "datasets": [
            {"name": "sales", "fields": [field("amount"), field("customer_id")]},
            {"name": "customers", "fields": [field("customer_id")]},
        ],
        "metrics": [_metric("revenue_per_customer", "OSSIE_SQL_2026", metric_expression)],
    }


def _m4_metric_finding(returned_expression):
    report = grade.grade(_m4_document(), _m4_document(returned_expression))
    return next(f for f in report.findings if f.name == "revenue_per_customer")


def test_a_field_shared_by_two_datasets_keeps_its_qualifier():
    # customer_id is declared by sales and customers, so the dataset is meaning.
    for returned in (
        "SUM(sales.amount) / COUNT(DISTINCT sales.customer_id)",
        "SUM(amount) / COUNT(DISTINCT customer_id)",
    ):
        finding = _m4_metric_finding(returned)
        assert finding.outcome == grade.REWRITTEN, returned
        assert finding.detail.startswith("review"), (returned, finding.detail)


def test_respelling_a_shared_field_is_still_cosmetic():
    finding = _m4_metric_finding('SUM("sales"."amount") / COUNT(DISTINCT "customers"."customer_id")')
    assert finding.detail.startswith("cosmetic"), finding.detail
    # amount belongs to one dataset only, so its qualifier is still spelling.
    finding = _m4_metric_finding("SUM(amount) / COUNT(DISTINCT customers.customer_id)")
    assert finding.detail.startswith("cosmetic"), finding.detail


def test_a_qualifier_on_a_field_the_dataset_does_not_declare_is_not_cosmetic():
    # Only sales declares amount, so customers.amount names a different column
    # (review of #631).
    finding = _m4_metric_finding("SUM(customers.amount) / COUNT(DISTINCT customers.customer_id)")
    assert finding.outcome == grade.REWRITTEN
    assert finding.detail.startswith("review"), finding.detail


def _m4_field_finding(field_name, returned_expression):
    returned = _m4_document()
    for field_def in returned["datasets"][0]["fields"]:
        if field_def["name"] == field_name:
            field_def["expression"]["sql"] = returned_expression
    report = grade.grade(_m4_document(), returned)
    return next(f for f in report.findings if f.name == f"sales.{field_name}")


def test_a_field_qualified_by_its_own_dataset_is_cosmetic():
    # In a field expression a bare name means the field's own dataset, so naming
    # that dataset is spelling, whether or not another dataset declares the name too
    # (review of #631).
    for field_name in ("amount", "customer_id"):
        finding = _m4_field_finding(field_name, f"sales.{field_name}")
        assert finding.outcome == grade.REWRITTEN, field_name
        assert finding.detail.startswith("cosmetic"), (field_name, finding.detail)


def test_a_field_qualified_by_another_dataset_needs_review():
    finding = _m4_field_finding("customer_id", "customers.customer_id")
    assert finding.outcome == grade.REWRITTEN
    assert finding.detail.startswith("review"), finding.detail


def test_a_renamed_metric_moved_to_another_dataset_is_not_repaired():
    returned = _m4_document()
    returned["metrics"] = [_metric("rpc", "ANSI_SQL", "SUM(sales.amount) / COUNT(DISTINCT sales.customer_id)")]
    outcomes = {f.name: f.outcome for f in grade.grade(_m4_document(), returned).findings}
    assert outcomes["revenue_per_customer"] == grade.DROPPED_SILENT
    assert outcomes["rpc"] == grade.ADDED


# A converter that names a dataset after its source table: lightdash's real return for
# M0.ansi.qualified (Interop matrix, apache/ossie-converters main, 2026-11-17; the variant
# was dropped in #870, the return is kept as recorded). The
# authored dataset sales over samples.sales.orders comes back as orders, and its metric
# as orders_total_amount = SUM(orders.amount).
_LIGHTDASH_M0_INPUT = {
    "version": "0.3.0.dev0",
    "name": "m0_sales",
    "datasets": [
        {
            "name": "sales",
            "source": "samples.sales.orders",
            "fields": [
                {
                    "name": "amount",
                    "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "amount"}]},
                    "datatype": "Decimal",
                }
            ],
        }
    ],
    "metrics": [
        {
            "name": "total_amount",
            "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "SUM(sales.amount)"}]},
            "datatype": "Decimal",
        }
    ],
}
_LIGHTDASH_M0_RETURN = {
    "version": "0.3.0.dev0",
    "name": "lightdash_semantic_model",
    "datasets": [
        {
            "name": "orders",
            "source": "samples.sales.orders",
            "fields": [
                {
                    "name": "amount",
                    "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "amount"}]},
                    "datatype": "Decimal",
                    "custom_extensions": [{"vendor_name": "LIGHTDASH", "data": '{"type": "number"}'}],
                }
            ],
        }
    ],
    "metrics": [
        {
            "name": "orders_total_amount",
            "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": "SUM(orders.amount)"}]},
            "datatype": "Decimal",
            "custom_extensions": [{"vendor_name": "LIGHTDASH", "data": '{"model": "orders", "name": "total_amount"}'}],
        }
    ],
}


def test_a_dataset_renamed_after_its_source_is_the_authored_dataset():
    report = grade.grade(_LIGHTDASH_M0_INPUT, _LIGHTDASH_M0_RETURN, converter="lightdash")
    findings = {f.name: f for f in report.findings}
    assert set(findings) == {"total_amount", "sales.amount"}  # no unrelated ADDED
    for finding in findings.values():
        assert finding.outcome == grade.REWRITTEN
        assert finding.detail.startswith("identity not preserved"), finding.detail


def test_a_renamed_datasets_qualifier_in_a_field_is_resolved():
    # lightdash's M1 return: amount * 1.1 comes back as orders.amount * 1.1.
    authored = _doc(
        datasets=[
            {**_field("sales", "amount_with_tax", "ANSI_SQL", "amount * 1.1"), "source": "samples.sales.orders"},
        ]
    )
    returned = _doc(
        datasets=[
            {**_field("orders", "amount_with_tax", "ANSI_SQL", "orders.amount * 1.1"), "source": "samples.sales.orders"},
        ]
    )
    outcomes = {f.name: f.outcome for f in grade.grade(authored, returned).findings}
    assert outcomes == {"sales.amount_with_tax": grade.REWRITTEN}


def test_a_dataset_rename_does_not_hide_a_changed_source_literal():
    def document(name, source):
        return _doc(
            metrics=[_sql_metric("profit", f"SUM({name}.v)")],
            datasets=[{**_field(name, "v", "OSSIE_SQL_2026", "v"), "source": source}],
        )

    source = "SELECT * FROM p WHERE grp = 'A'"
    authored = document("a", source)
    for returned, expected in [(source, "cosmetic"), ("SELECT * FROM p WHERE grp = 'a'", "review")]:
        finding = _by_name(grade.grade(authored, document("b", returned)))["profit"]
        assert finding.outcome == grade.REWRITTEN
        assert finding.detail.startswith(expected), finding.detail


def test_a_query_keyword_case_change_still_allows_a_dataset_rename():
    def document(name, source):
        return _doc(
            metrics=[_sql_metric("profit", f"SUM({name}.v)")],
            datasets=[{**_field(name, "v", "OSSIE_SQL_2026", "v"), "source": source}],
        )

    before = document("sales", "SELECT * FROM orders")
    for query, expected in [
        ("select * from orders", "cosmetic"),
        ("select * from returns", "review"),
    ]:
        finding = _by_name(grade.grade(before, document("orders", query)))["profit"]
        assert finding.outcome == grade.REWRITTEN
        assert finding.detail.startswith(expected), finding.detail


def test_only_unquoted_sql_names_fold_when_matching_dataset_sources():
    def aliases(before, after):
        return grade._dataset_aliases(
            _doc(datasets=[{"name": "a", "source": before}]),
            _doc(datasets=[{"name": "b", "source": after}]),
        )

    assert aliases("schema.Orders", "SCHEMA.orders") == {"b": "a"}
    assert aliases(" p ", "P") == {"b": "a"}
    assert aliases("p", "q") == {}
    assert aliases('schema."Orders"', 'schema."orders"') == {}
    for token in ["'ABC'", '"Orders"', "`Orders`", "[Orders]", "$$ABC$$", "/* A */", "-- A"]:
        assert aliases("SELECT " + token, "SELECT " + token.lower()) == {}
    # Each structured identifier part is a name as stored, like a quoted
    # SQL identifier. The order of the mapping keys is immaterial.
    table = {"kind": "table", "identifier": ["schema", "Orders"]}
    assert aliases(table, {"identifier": ["schema", "Orders"], "kind": "table"}) == {"b": "a"}
    assert aliases(table, {"kind": "table", "identifier": ["schema", "orders"]}) == {}


def test_a_returned_dataset_is_not_renamed_when_two_authored_datasets_share_its_source():
    authored = _doc(
        metrics=[_metric("total_amount", "ANSI_SQL", "SUM(sales.amount)")],
        datasets=[
            {**_field("sales", "amount", "ANSI_SQL", "amount"), "source": "samples.sales.orders"},
            {**_field("returns", "amount", "ANSI_SQL", "amount"), "source": "samples.sales.orders"},
        ],
    )
    returned = _doc(
        metrics=[_metric("orders_total_amount", "ANSI_SQL", "SUM(orders.amount)")],
        datasets=[{**_field("orders", "amount", "ANSI_SQL", "amount"), "source": "samples.sales.orders"}],
    )
    assert grade._dataset_aliases(authored, returned) == {}
    outcomes = {f.name: f.outcome for f in grade.grade(authored, returned).findings}
    assert outcomes["total_amount"] == grade.DROPPED_SILENT


def test_an_authored_dataset_name_is_never_an_alias():
    authored = _doc(
        datasets=[
            {"name": "sales", "source": "samples.sales.orders"},
            {"name": "customers", "source": "samples.sales.customers"},
        ]
    )
    returned = _doc(datasets=[{"name": "customers", "source": "samples.sales.orders"}])
    assert grade._dataset_aliases(authored, returned) == {}


# ── Window ORDER BY NULL placement (#587) ──────────────────────────────────────


def _window_field_finding(dialect, authored, returned):
    src = _doc(datasets=[_field("sales", "f", dialect, authored)])
    out = _doc(datasets=[_field("sales", "f", dialect, returned)])
    return _only(grade.grade(src, out))


def test_ossie_sql_default_null_placement_made_explicit_is_cosmetic():
    # OSSIE_SQL_2026 puts NULLs first for DESC and last for ASC when the clause is omitted.
    if grade._equivalent_tree("1", "1") is None:
        return  # sqlglot not installed: every rewrite is marked for review
    for authored, returned in [
        ("RANK() OVER (ORDER BY amount DESC)", "RANK() OVER (ORDER BY amount DESC NULLS FIRST)"),
        ("LAG(amount) OVER (ORDER BY order_date)", "LAG(amount) OVER (ORDER BY order_date NULLS LAST)"),
    ]:
        finding = _window_field_finding("OSSIE_SQL_2026", authored, returned)
        assert finding.outcome == grade.REWRITTEN
        assert "cosmetic" in finding.detail, (returned, finding.detail)


def test_ossie_sql_flipped_null_placement_needs_review():
    if grade._equivalent_tree("1", "1") is None:
        return
    for authored, returned in [
        ("RANK() OVER (ORDER BY amount DESC)", "RANK() OVER (ORDER BY amount DESC NULLS LAST)"),
        ("LAG(amount) OVER (ORDER BY order_date)", "LAG(amount) OVER (ORDER BY order_date NULLS FIRST)"),
    ]:
        finding = _window_field_finding("OSSIE_SQL_2026", authored, returned)
        assert finding.outcome == grade.REWRITTEN
        assert "review" in finding.detail, (returned, finding.detail)


def test_ansi_sql_omitted_null_placement_is_not_proven_equal_to_an_explicit_one():
    # ANSI_SQL leaves the default to the engine, so neither explicit placement is proven equal.
    # An ANSI_SQL entry is no longer graded as portable (#870), so the tree comparison is
    # checked directly: it still has to tell the dialects apart.
    if grade._equivalent_tree("1", "1") is None:
        return
    for returned in [
        "LAG(amount) OVER (ORDER BY order_date NULLS FIRST)",
        "LAG(amount) OVER (ORDER BY order_date NULLS LAST)",
    ]:
        equal = grade._equivalent_tree("LAG(amount) OVER (ORDER BY order_date)", returned, dialect="ANSI_SQL")
        assert equal is not True, returned


def test_an_agg_composition_returned_inlined_needs_review():
    # M5.agg_ref: a converter that expands AGG(sales.total_amount) into the base metric's
    # expression returned something the grader cannot prove equal, so it is review.
    authored = grade._load(os.path.join(HERE, "m5", "m5_agg_ref.ossie.yaml"))
    returned = grade._load(os.path.join(HERE, "m5", "m5_agg_ref.ossie.yaml"))
    returned["metrics"][0]["expression"]["sql"] = "SUM(sales.amount) / NULLIF(COUNT(sales.order_id), 0)"
    finding = {f.name: f for f in grade.grade(authored, returned).findings}["avg_order_value"]
    assert finding.outcome == grade.REWRITTEN
    assert finding.detail.startswith("review"), finding.detail


# --- the dataset in an AGG(dataset.metric) argument (review of #758) ---------------


def _m5_agg_finding(returned_expression, mutate=None):
    """Grade M5.agg_ref with ``avg_order_value`` returned as ``returned_expression``.

    ``mutate`` changes the authored model first (and the returned copy with it).
    """
    path = os.path.join(HERE, "m5", "m5_agg_ref.ossie.yaml")
    authored, returned = grade._load(path), grade._load(path)
    for document in (authored, returned):
        if mutate:
            mutate(document)
    returned["metrics"][0]["expression"]["sql"] = returned_expression
    return {f.name: f for f in grade.grade(authored, returned).findings}["avg_order_value"]


def test_an_agg_argument_naming_a_dataset_the_model_does_not_have_needs_review():
    # Only sales declares total_amount and order_count, so orders.total_amount names a
    # metric the model does not have. It was graded cosmetic, where SUM(orders.amount)
    # on M0 needs review.
    finding = _m5_agg_finding("AGG(orders.total_amount) / NULLIF(AGG(orders.order_count), 0)")
    assert finding.outcome == grade.REWRITTEN
    assert finding.detail.startswith("review: normalized trees differ"), finding.detail
    # One wrong qualifier is enough.
    finding = _m5_agg_finding("AGG(sales.total_amount) / NULLIF(AGG(orders.order_count), 0)")
    assert finding.detail.startswith("review: normalized trees differ"), finding.detail


def test_respelling_an_agg_argument_is_still_cosmetic():
    for returned in (
        'AGG("sales"."total_amount") / NULLIF(AGG("sales"."order_count"), 0)',
        "agg(SALES.total_amount) / nullif(agg(SALES.order_count), 0)",
        # One dataset declares the metric, so a dropped qualifier still names it.
        "AGG(total_amount) / NULLIF(AGG(order_count), 0)",
    ):
        finding = _m5_agg_finding(returned)
        assert finding.outcome == grade.REWRITTEN, returned
        assert finding.detail.startswith("cosmetic"), (returned, finding.detail)


def _add_returns_dataset(document):
    # A second dataset that declares a metric and a field named like sales' metrics.
    document["datasets"].append(
        {
            "name": "returns",
            "source": "samples.sales.returns",
            "fields": [
                {
                    "name": "order_count",
                    "expression": {"sql": "n"},
                },
            ],
            "metrics": [
                {
                    "name": "total_amount",
                    "expression": {"sql": "SUM(n)"},
                },
            ],
        }
    )


def test_an_agg_argument_two_datasets_declare_keeps_its_qualifier():
    # sales and returns both declare a metric total_amount, so the dataset is meaning:
    # the other dataset's metric, and the qualifier dropped, both need review.
    for returned in (
        "AGG(returns.total_amount) / NULLIF(AGG(sales.order_count), 0)",
        "AGG(total_amount) / NULLIF(AGG(sales.order_count), 0)",
    ):
        finding = _m5_agg_finding(returned, _add_returns_dataset)
        assert finding.detail.startswith("review: normalized trees differ"), (returned, finding.detail)
    finding = _m5_agg_finding('AGG("sales".total_amount) / NULLIF(AGG(sales.order_count), 0)', _add_returns_dataset)
    assert finding.detail.startswith("cosmetic"), finding.detail


def test_an_agg_argument_is_resolved_against_metrics_not_fields():
    # returns declares a *field* order_count; AGG(returns.order_count) names a metric,
    # which only sales declares, so it is not the authored metric.
    finding = _m5_agg_finding("AGG(sales.total_amount) / NULLIF(AGG(returns.order_count), 0)", _add_returns_dataset)
    assert finding.detail.startswith("review: normalized trees differ"), finding.detail
    # And the field's presence does not make sales.order_count ambiguous.
    finding = _m5_agg_finding("AGG(sales.total_amount) / NULLIF(AGG(order_count), 0)", _add_returns_dataset)
    assert finding.detail.startswith("cosmetic"), finding.detail


def _agg_of_a_field(dataset):
    def mutate(document):
        document["metrics"][0]["expression"]["sql"] = f"AGG({dataset}.amount)"

    return mutate


def test_an_agg_argument_that_is_not_a_metric_falls_back_to_the_fields():
    # amount is a field of sales, not a metric. Its qualifier is still checked, against
    # the datasets that declare the field, as it was before AGG arguments were resolved
    # against the metrics.
    finding = _m5_agg_finding("AGG(customers.amount)", _agg_of_a_field("sales"))
    assert finding.outcome == grade.REWRITTEN
    assert finding.detail.startswith("review: normalized trees differ"), finding.detail
    finding = _m5_agg_finding('AGG("sales".amount)', _agg_of_a_field("sales"))
    assert finding.detail.startswith("cosmetic"), finding.detail


def test_an_agg_argument_without_metric_owners_falls_back_to_the_fields():
    # A caller that passes the field owners only gets the field check, not none.
    owners = {"amount": frozenset({"sales"})}
    assert grade._equivalent_tree("AGG(sales.amount)", "AGG(customers.amount)", owners) is False
    assert grade._equivalent_tree("AGG(sales.amount)", "AGG(amount)", owners) is True


def test_metric_owners_reads_dataset_scoped_metrics_only():
    document = grade._load(os.path.join(HERE, "m5", "m5_agg_ref.ossie.yaml"))
    assert grade._metric_owners(document) == {
        "total_amount": frozenset({"sales"}),
        "order_count": frozenset({"sales"}),
    }
    assert grade._metric_owners(None) == {}
    assert grade._metric_owners({"datasets": [None, {"name": "d", "metrics": [None, {}]}]}) == {}


def test_an_agg_argument_of_a_renamed_dataset_is_resolved():
    # A converter that names the dataset after its source table (lightdash) returns
    # AGG(orders.total_amount) for the authored sales; that is the authored dataset.
    path = os.path.join(HERE, "m5", "m5_agg_ref.ossie.yaml")
    authored, returned = grade._load(path), grade._load(path)
    source = str(authored["datasets"][0]["source"])
    renamed = source.split(".")[-1]
    assert renamed != authored["datasets"][0]["name"]
    returned["datasets"][0]["name"] = renamed
    returned["metrics"][0]["expression"]["sql"] = f"AGG({renamed}.total_amount) / NULLIF(AGG({renamed}.order_count), 0)"
    finding = {f.name: f for f in grade.grade(authored, returned).findings}["avg_order_value"]
    assert finding.outcome == grade.REWRITTEN
    assert finding.detail.startswith("cosmetic"), finding.detail


def test_query_sources_preserve_quoted_content_when_keyword_case_changes():
    def rename(before, after):
        return grade._dataset_aliases(
            _doc(datasets=[{"name": "a", "source": before}]),
            _doc(datasets=[{"name": "b", "source": after}]),
        )

    for token in ["'A'", "'O''Neil'", '"Account"', '"A""B"', "`Region`", "[Name]", "'--Ab/*C*/'"]:
        before = f"SELECT {token} FROM Sales WHERE x != 1;"
        after = f"select {token} from sales where x != 1;"
        assert rename(before, after) == {"b": "a"}, token
        assert rename(before, after.lower()) == {}, token
    for token in ["'unfinished", '"unfinished', "$tag$ABC$tag$", "/* Mixed */", "-- Mixed", r"'A\'B'"]:
        assert rename("SELECT " + token, "select " + token.lower()) == {}, token


def test_query_sources_with_dialect_quoting_are_compared_as_is():
    def rename(before, after):
        return grade._dataset_aliases(
            _doc(datasets=[{"name": "a", "source": before}]),
            _doc(datasets=[{"name": "b", "source": after}]),
        )

    # Each pair differs only in case inside a literal or a path. The
    # apostrophe or bracket in the first literal used to shift the quote
    # pairing, so the second literal was folded as plain SQL.
    q = "SELECT v FROM t WHERE a = q'<It's>' AND b = "
    for before, after in [
        # An apostrophe inside a prefixed or triple-quoted string.
        (q + "q'<O'Neil>'", q + "q'<o'Neil>'"),
        ('SELECT """It\'s "X" """ FROM t', 'SELECT """It\'s "x" """ FROM t'),
        # A bracket inside an array or map key.
        ("SELECT ARRAY['X]', 'Y'] AS a, ARRAY['[W'] AS b FROM t", "SELECT ARRAY['X]', 'y'] AS a, ARRAY['[W'] AS b FROM t"),
        ("SELECT m['A]B'], 'Q[', n[1] FROM t", "SELECT m['A]b'], 'q[', n[1] FROM t"),
        # An apostrophe in a Snowflake line comment.
        ("SELECT * FROM t // don't\nWHERE g = 'A' // it's", "SELECT * FROM t // don't\nWHERE g = 'a' // it's"),
        # A case-sensitive Snowflake path.
        ("SELECT src:Customer.Name::string FROM t", "SELECT src:customer.name::string FROM t"),
    ]:
        assert rename(before, after) == {}, after
        assert rename(before, before.lower()) == {}, before
    # Each source is still its own alias.
    for source in ["SELECT N'A' FROM t", "SELECT src:Customer FROM t", "SELECT m['A'] FROM t"]:
        assert rename(source, source) == {"b": "a"}, source


def test_dialect_quoting_does_not_stop_plain_query_folding():
    def rename(before, after):
        return grade._dataset_aliases(
            _doc(datasets=[{"name": "a", "source": before}]),
            _doc(datasets=[{"name": "b", "source": after}]),
        )

    for before in [
        "SELECT a::INT, 'x' || 'Y' FROM Orders",
        "SELECT n[1], [Order Id] FROM t WHERE c = 'A' AND d = \"B\"",
        "SELECT a / 2, 'http://X' FROM t",
        "SELECT '' AS e, 'It''s' AS f FROM T",
    ]:
        after = before.replace("SELECT", "select").replace("FROM", "from")
        assert rename(before, after) == {"b": "a"}, before


def test_query_operators_allow_cosmetic_renames_without_hiding_changed_operands():
    def document(name, query):
        return _doc(
            metrics=[_sql_metric("profit", f"SUM({name}.v)")],
            datasets=[{**_field(name, "v", "OSSIE_SQL_2026", "v"), "source": query}],
        )

    for query, changed in [
        ("SELECT * FROM orders WHERE a != 1", "select * from orders where a != 2"),
        ("SELECT a || b FROM orders", "select b || a from orders"),
        ("SELECT a::INT FROM orders", "select a::text from orders"),
        ("SELECT * FROM orders;", "select * from other;"),
        ("WITH t AS (SELECT 'A' v) SELECT * FROM t", "with t as (select 'B' v) select * from t"),
    ]:
        before = document("a", query)
        for returned, expected in [(query.lower().replace("'a'", "'A'"), "cosmetic"), (changed, "review")]:
            finding = _by_name(grade.grade(before, document("b", returned)))["profit"]
            assert finding.detail.startswith(expected), (query, returned, finding.detail)
