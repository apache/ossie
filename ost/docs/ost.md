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

# ost(1)

## NAME

`ost` - run Ossie SQL Test (`.ost`) scripts

## SYNOPSIS

```
ost [option...] file...
```

## DESCRIPTION

An `.ost` script is a sequence of commands, each followed by the
output it is expected to produce. `ost` runs each command, compares
its output with the expected output, and writes a *regenerated*
script: the same commands and comments, with each command's output
replaced by what the command actually produced.

Scripts are *idempotent*: if every command's output matches, the
regenerated script is identical to the original; if not, the
regenerated script would pass if copied over the original (unless a
command had a fatal error; see *Errors*). You must still check that
the new output is correct.

Matching is lenient: row order, column widths and padding may
differ, and when the output matches, the regenerated script keeps
the expected output as written. When in doubt, `ost` reports a
mismatch; a false mismatch costs a regenerated line, but a false
match would hide a bug.

Each *file* argument is a script, a directory, or `-`. For a
directory, `ost` runs every file under it whose name ends in `.ost`,
skipping the output directory. `-` reads a script from standard
input, writes the regenerated script to standard output, and
reports fatal errors on standard error.

This document is also the specification of the format. An
implementation of `ost` in another language must accept the same
scripts and generate the same output.

## OPTIONS

`--help`
: Print a usage message and exit.

`--update`
: Overwrite each script that fails with its regenerated script.

`-d` *dir*
: Write each regenerated script at the script's path relative to
  *dir* (default `.`), under the output directory; so `ost a/b/c.ost`
  in a directory and `ost -d .. b/c.ost` in its subdirectory `a`
  write the same file. A script outside *dir* is regenerated in a
  temporary directory (see *FILES*). A script may access files only
  under *dir* (see *FILE ACCESS*).

`--output-dir` *dir*
: Write each regenerated script under *dir* (default `target/ost`),
  which, if relative, is relative to the `-d` directory. If a
  script's regenerated script would be the script itself (the same
  file, perhaps by way of a symbolic link, a hard link or a
  case-insensitive file system), `ost` does not run the script, and
  the script fails.

`--echo`
: Write the regenerated script to standard output as each command
  completes. Useful for finding a command that hangs.

`-v`, `--verbose`
: Print each script's path, and whether it `passed`, `failed`, or
  was `malformed`, after any failure output for it; and at the end,
  a summary such as `ost: 3 scripts, 2 passed, 1 failed`. The
  summary mentions malformed scripts only if there are any. If a
  script skips commands, its status includes the count, for example
  `passed (1 skipped)`, and the summary includes the total, such as
  `2 commands skipped`. This includes commands skipped inside `ost`
  calls. Skipping a command does not change the exit status. For
  `-`, whose standard output is the regenerated script, these lines
  go to standard error. If `-` is one of several inputs, verbose lines
  for every script and the summary go to standard error.

`--timeout` *seconds*
: Interrupt any command that runs for longer than *seconds* (default
  60). *seconds* must be finite, non-negative, and at most Python's
  [`threading.TIMEOUT_MAX`](https://docs.python.org/3/library/threading.html#threading.TIMEOUT_MAX),
  which is 9223372036 (about 292 years) on Linux and macOS. A timeout
  is a fatal error (see *Errors*).

If any script fails, `ost` prints `ost: there were failures`, then,
for each script that fails, its fatal errors (see *Errors*), and a
`diff -u` command that compares the script with the regenerated
script, followed by that command's output; with `--update`, it
also prints `ost: updated` and the script's path.

## EXIT STATUS

* 0 - every script passed.
* 1 - at least one script failed.
* 2 - a usage error, or at least one script is malformed, and was
  not run.

For a malformed script, `ost` prints one line per problem, of the
form *path*`:`*line*`:`*column*`: `*message*:

```
tests/basic.ost:12:31: trailing space
tests/basic.ost:38:1: unterminated command (open '(' at 38:6)
```

A script read from standard input has path `-`.

## FILE FORMAT

### Example

```
# An example .ost (Ossie SQL Test) file.

# Connect to the SCOTT schema.
connect("scott");

# A SQL query. Because there is no ORDER BY clause, the rows may be
# in any order. Column widths and padding may also differ.
select *
from emp
where job = 'CLERK';
+-------+--------+-------+------+------------+---------+------+--------+
| empno | ename  | job   | mgr  | hiredate   | sal     | comm | deptno |
+-------+--------+-------+------+------------+---------+------+--------+
|  7934 | MILLER | CLERK | 7782 | 1982-01-23 | 1300.00 |      |     10 |
|  7369 | SMITH  | CLERK | 7902 | 1980-12-17 |  800.00 |      |     20 |
|  7876 | ADAMS  | CLERK | 7788 | 1987-05-23 | 1100.00 |      |     20 |
|  7900 | JAMES  | CLERK | 7698 | 1981-12-03 |  950.00 |      |     30 |
+-------+--------+-------+------+------------+---------+------+--------+

# A function call. A value that is not a set of rows is printed
# with a '> ' prefix, followed by its type.
plus(1, 2);
> 3 : int

# A function call that fails prints the first line of its error.
plus(1, "x");
> error: ost: plus: expected an integer

# End example.ost
```

### Lines and whitespace

A script is UTF-8 text with LF line endings, and must not begin with a
byte-order mark. It must not contain a tab, a carriage return, or a
space at the end of a line, which are invisible and easily lost or
added by an editor; `ost` reports each, with its line and column, and
does not run the script. Bytes that are not valid UTF-8 are reported
the same way.

A script is a sequence of blank lines, *comments* (lines that start
with `#`), and *commands*, each followed by its *expected output*,
which may be empty. Blank lines and comments are copied to the
regenerated script unchanged. A `#` line inside a command is part of
the command.

### Commands

A command starts at the first line that is not blank, a comment, or
output. It ends at a `;` that is followed on its line only by
spaces, and that is outside all of the following:

| Construct            | Notes                                         |
| -------------------- | --------------------------------------------- |
| `(` ... `)`          | Nested to any depth.                          |
| `'` ... `'`          | Within, `''` is a quote.                      |
| `"` ... `"`          | Within, `""` is a quote.                      |
| `E'...'` or `e'...'` | DuckDB escape string. Within, `\` escapes the next character and `''` is a quote. |
| `$$...$$`            | DuckDB dollar-quoted string.                  |
| `$tag$...$tag$`      | Tag starts with a letter, `_` or non-ASCII character, then any of those or digits; the closing tag must match exactly. |
| `/*` ... `*/`        | Not nested.                                   |
| `--` ... end of line |                                               |
| `{\|` ... `\|}`      | A raw string; also `{id\|` ... `\|id}`.      |

The `E` or `e` of an escape string, and the `$` that opens a
dollar-quoted string, count only when they do not follow a *name
character*: an ASCII letter or digit, `_`, `$`, or any non-ASCII
character. So `foo$bar$` and `x€$y$` are names, and in
`escape'\'`, the `'\'` is an ordinary string.

So neither a `;` in the middle of a line nor one followed by a
comment, as in `select 1; -- one`, ends a command. A `)` that has no
matching `(`, or a construct that is open at the end of the script,
makes the script malformed.

A command is a *function call* if it starts with the name of a
function (see *FUNCTIONS*), optionally followed by spaces and line
breaks, and then `(`. Function names are case-sensitive. The
arguments run to the matching `)`, which must be followed only by
the terminating `;`.

Any other command is a *SQL command*, equivalent to a call to
`query`: its text, up to the terminating `;`, is executed by the
database. If it contains several statements, the output is that of
the last.

### Arguments

The arguments of a function call are separated by commas. An
argument is one of:

* An integer, such as `3` or `-12`.
* A floating-point number, such as `1.5` or `-2.5e3`.
* `true` or `false`.
* A string, `"..."`, in which `""` is a quote, as in a SQL quoted
  identifier. There are no other escapes, so `"a\nb"` is four
  characters, one of which is `\`.
* A raw string (see *Raw strings*).
* A query: the text of a SQL command. A query must be the last
  argument, because it may contain commas; it runs to the closing
  `)`, without surrounding spaces and line breaks.

Each function declares the kind of each parameter. An argument of
the wrong kind, or the wrong number of arguments, is an error (see
*Errors*).

### Output

A command's expected output immediately follows the line on which
the command ends, and consists of the lines that start with `+`, `|`
or `>`, and the lines of any raw string they contain. It is one of:

* Nothing, for a command that produces nothing, such as `connect`
  or `create table`.
* A table, if the command returns rows.
* A value, if a function returns a value.
* An error, if the command fails.

An `INSERT`, `UPDATE`, `DELETE` or `MERGE` without `RETURNING` produces
no output. With `RETURNING`, the returned rows are a table, even when
the column is named `Count`; the implicit affected-row count is not a
table.

Expected output that contains more than one table, value or error
does not match. An output line that does not follow a command or
another output line makes the script malformed.

A function may have several outputs, one after another, such as
`executeExpand`'s value and table; each part of the expected output
must match the corresponding part of the actual output.

A command with no expected output is still run, and its output is
written to the regenerated script. To write a test, write the
commands without output, run `ost --update`, and check the output.

### Tables

A table is a border line, a header line, a border line, a line for
each row, and a border line:

```
+-------+--------+
| empno | ename  |
+-------+--------+
|  7934 | MILLER |
|  7369 | SMITH  |
+-------+--------+
```

`ost` makes each column as wide as its widest cell or header, with a
space of padding at each side. A header is written as the database
returns it, left-aligned, and quoted by the same rules as a string
cell when it needs quotes. A cell is right-aligned if its column is
in the integer, decimal, real or double family (see *Types*), and
left-aligned otherwise.

### Types

`ost` works over the common core of SQL types: those that DuckDB and
Postgres share. It formats each value itself, by the rules below,
which depend only on the *family* of a column's type, because
databases differ in which type of a family an expression returns.
(DuckDB's `sum` of an `INTEGER` column is a `HUGEINT`; Postgres's is
a `bigint`.)

| Family      | DuckDB types                                 | Postgres types                    |
| ----------- | -------------------------------------------- | --------------------------------- |
| boolean     | `BOOLEAN`                                    | `boolean`                         |
| integer     | `TINYINT` ... `HUGEINT`, `UTINYINT` ... `UHUGEINT` | `smallint`, `integer`, `bigint` |
| decimal     | `DECIMAL(p, s)`                              | `numeric(p, s)`                   |
| real        | `REAL`                                       | `real`                            |
| double      | `DOUBLE`                                     | `double precision`                |
| string      | `VARCHAR`                                    | `varchar`, `text`                 |
| date        | `DATE`                                       | `date`                            |
| time        | `TIME`                                       | `time`                            |
| timestamp   | `TIMESTAMP`                                  | `timestamp`                       |
| timestamptz | `TIMESTAMPTZ`                                | `timestamptz`                     |
| interval    | `INTERVAL`                                   | `interval`                        |

A value of any other type (such as a list, struct, `BLOB` or `UUID`)
cannot be printed, and is an error, such as
`> error: ost: unsupported type STRUCT(a INTEGER)`. Tests of features
outside the common core do not belong in `.ost` scripts.

A cell is written as follows:

* `NULL` is an empty cell.
* A boolean is `true` or `false`.
* An integer is written in decimal, with `-` if it is negative.
* A decimal of scale *s* has exactly *s* digits after the point, and
  at least one before it: `800.00`, `0.50`, `-0.50`. If *s* is 0
  there is no point.
* A double is the shortest decimal that converts back to the same
  double, as written by Python's
  [`repr`](https://docs.python.org/3/library/functions.html#repr):
  `0.1`, `0.30000000000000004`, `1e+16`, `1e-07`, `-0.0`, `inf`,
  `nan`. If the property `doubleDigits` (see `set`) is *n*, 0 or
  more, a finite double is instead rounded to *n* digits after the
  point, halves away from zero, as SQL's `ROUND` does: `2073.21`,
  `5.00`.
* A real (32-bit) is the shortest decimal that converts back to the
  same real, written the same way; so `0.1::REAL` is `0.1`.
* A string is written verbatim, unless it is empty, starts or ends
  with a space, starts with `"`, contains `|`, or contains a control
  character or whitespace other than a space. Then it is written in
  quotes, with the escapes of JSON: `""`, `" a"`, `"a|b"`, `"a\nb"`.
  Control characters, U+2028 and U+2029 are written as `\uXXXX`.
* A date is `YYYY-MM-DD`, as in `2024-03-10`.
* A time is `HH:MM:SS`, with a fraction of a second only if it is not
  zero, without trailing zeros: `12:34:56`, `12:34:56.5`.
* A timestamp is a date, a space, and a time: `2024-03-10 12:34:56.5`.
* A timestamptz is written in UTC, as a timestamp followed by `+00`.
* An interval is an ISO 8601 duration: `P`, the days followed by
  `D`, then `T` and the hours, minutes and seconds followed by `H`,
  `M` and `S`, omitting each part that is zero; seconds may have a
  fraction. A day is 24 hours. So `INTERVAL '3 days 04:05:06.5'` is
  `P3DT4H5M6.5S`, `INTERVAL '25 hours'` is `P1DT1H`, a negative
  interval is `-` followed by its absolute value, as in `-PT1H`, and
  a zero interval is `PT0S`.

Numbers have no thousands separator, and their decimal point is `.`.
Dates and timestamps before 1 AD or after 9999 AD, infinite dates and
timestamps, and intervals with a month or year component are outside
the common core, and how they are printed is not specified.

### Values

A value is a line `> `, the value, ` : `, and its type:

```
> 3 : int
> 2.5 : double
> false : boolean
> "abc" : string
```

A number or boolean is written as in a table cell. A string is
written in quotes, with the escapes of JSON, and non-ASCII
characters verbatim except for control characters, U+2028 and
U+2029, which are written as `\uXXXX`. A function that returns
nothing has no output.

### Raw strings

A string that contains a line break is written as a *raw string*,
whose content is verbatim, without escapes. The content starts
immediately after the opening fence `{|`, and ends immediately
before the closing fence `|}`; lines after the first have no `> `
prefix:

```
> {|first line
second line|} : string
```

A fence tag that starts with an underscore means that the line break
after the opening fence is not content. `ost` uses one if the
content's second line starts with a space, so that the content's
lines line up:

```
> {_|
select deptno,
  avg(sal) as avg_sal
from scott.emp
|_} : string
```

If the content contains the closing fence, the fences carry a tag:
`{a|` ... `|a}`, or `{_a|` ... `|_a}`. A tag consists of the letters
`a` to `z` and underscores; `ost` uses the first tag in the sequence
`a`, `b`, ..., `z`, `aa`, `ab`, ... whose closing fence does not
occur in the content.

`ost` writes a string as a raw string only if it is a function's
value, contains a line break, has no space before a line break, and
consists of printable ASCII characters and line breaks. A raw string
in the expected output matches the quoted string with the same
content. Raw strings may also be function arguments, such as the
script that the `ost` function runs.

### Errors

If a command fails, its output is `> error: ` followed by the first
line of the error message, such as
`> error: ost: plus: expected an integer`. A command fails if its
function raises an error, including for arguments of the wrong
number or kind. `ost` continues with the next command.

A script may expect an error that `ost` raises, which is the same on
every database. Two kinds of error are *fatal*:

* A *database error*. Database errors are not portable: for a table
  that does not exist, DuckDB reports
  `Catalog Error: Table with name nonexistent does not exist!`, and
  PostgreSQL reports `ERROR:  relation "nonexistent" does not exist`.
  A function that accesses the database fails if the database raises
  an error. All of the built-in functions do so, and any function
  added to the harness should (see `README.md`).
* A *timeout* (see `--timeout`), which depends on the machine and its
  load.

A fatal error is written as the command's output, so that the author
can see it, but it never matches, even if the expected output is the
same error, and it fails the script. `ost` reports it with the
script's path and the line on which the command starts, with the
whole message:

```
tests/a.ost:1: database error: Parser Error: syntax error at or near "emp"

LINE 1: select * fro emp
                     ^^^
```

## MATCHING

Unless `matchStrict` is set (see `set`), the actual output matches
the expected output if they are equivalent:

* Two tables are equivalent if their headers are the same, ignoring
  case, and their rows are the same. Cells are compared without
  their padding, and without the quotes and escapes of quoted cells;
  the comparison is exact, so `x y` does not match `x  y`, nor
  `800.00` `800.0`. Border lines may differ in width.
* Rows are compared as a multiset - the same rows, in any order -
  unless the command is ordered (see `query`).
* Two values are equivalent if their types and values are the same.
  Spaces around ` : ` are ignored. A raw string is equivalent to the
  quoted string with the same content.
* Two errors are equivalent if their messages are the same, unless
  one is fatal (see *Errors*).
* Outputs of different kinds are not equivalent, nor is expected
  output that `ost` cannot parse equivalent to anything.

If the output matches, the regenerated script contains the expected
output exactly as it was written; if not, the actual output, written
as described in *FILE FORMAT*. In an unordered table, the rows that
match an expected row come first, in the order of the expected
output, followed by the other rows in the order the database
returned them, so that the diff shows only the rows that changed;
but if `matchStrict` is set, all rows are in the order the database
returned them.

### Deterministic tests

A test must give the same output on every run, and on every
database. `ost` does not check this, because many queries that look
nondeterministic always give the same output: a query that returns
at most one row, or whose sort key has no ties in the data, has only
one order. The author of a test is responsible for writing queries
that are deterministic:

* Make each sort key unique, for example `order by deptno, empno`,
  not `order by deptno`; likewise for `LIMIT` and for `ORDER BY` in
  a window function. Or remove `ORDER BY`, so that the rows are
  compared in any order.
* Do not use functions whose result changes from run to run, such as
  `now()`, `current_date` or `random()`.
* Do not depend on the session time zone, for example by casting a
  timestamptz to a date or timestamp, or by writing a timestamptz
  literal without an offset.

## FUNCTIONS

`connect(name)`
: Closes the current database, and opens a new in-memory database,
  loaded with the fixture *name*:
  * `"empty"` - no tables.
  * `"scott"` - the SCOTT schema: tables `dept`, `emp`, `bonus`,
    `salgrade` and `pet` in schema `scott`, which is on the search
    path, so both `emp` and `scott.emp` work.
  * `"retail"` - tables `customers`, `orders`, `returns`, `visits`
    and `tickets` in schema `retail`, as in
    `compliance/wide_table/retail/retail.sql`.
  * `"stores"` - tables `store_sales`, `store_returns`, `item`,
    `date_dim`, `store` and `customers` in schema `stores`, as in
    `compliance/wide_table/stores/stores.sql`.
  * `"history"` - tables `customers` and `orders` in schema `history`,
    as in `compliance/wide_table/history/history.sql`.

  Each script starts as if it began with `connect("empty")`.
  `connect` also forgets the models and views that the script has
  defined.

  In the database that `connect` opens, an `ORDER BY` item that says
  neither `NULLS FIRST` nor `NULLS LAST` sorts NULL as the largest
  value: last for `ASC` and first for `DESC`, as *Window ORDER BY NULL
  Placement* in `core-spec/expression_language.md` requires. DuckDB
  puts NULL last in both directions by default, so `connect` sets
  `default_null_order` to `nulls_last_on_asc_first_on_desc`. The
  setting also applies to the `ORDER BY` of an aggregate function, and
  to DuckDB functions that sort in descending order, such as
  `list_sort(l, 'DESC')`.

`createView(name, sql)`
: Defines a view *name* whose query is *sql*. A query that reads the
  view is expanded before it is executed (see `expand`).

`expand(sql)`
: Returns the expansion of the query *sql*: an equivalent query
  without measures, over the tables beneath the models and views
  that *sql* reads. A query that reads a model or a view is expanded
  before it is executed; other queries are executed as written.

  The view expander replaces each view with its query, as a
  subquery. It replaces each relation of a model with its dataset's
  source (a table, or a query as a derived table), and each
  `AGG(m)`, or its synonym `MEASURE(m)`, with the
  expression of *m*'s metric: its `sql`, or else its expression in
  dialect `ANSI_SQL`. A `metrics` entry already marks its expression
  as a measure, so that expression is `METRIC`'s operand and must not
  call `METRIC` itself; one that does is an error when a query
  evaluates that metric, and no error for a query that does not. The
  name is reserved in `OSSIE_SQL_2026` alone, so an expression read
  from a vendor dialect may call a function of that name, and a
  dataset's `source` may too, since a source is read by the consumer:
  the expansion passes such a call through to the database, which
  answers it or reports that it has no such function. Only a call is
  reserved: a field, metric, column or view may be named `metric`. The
  construct is an unqualified call, so a query may call a qualified
  one, such as `main.metric(x)` or the table function
  `main.metric(5)`, which is a function of the database; an
  `OSSIE_SQL_2026` expression must not call the name however it is
  written, which is what the document validator reports for one too. A
  subquery or CTE that
  projects a measure without evaluating it passes the measure
  through: it projects, instead, the columns that the measure's
  expression needs, and the enclosing query evaluates the measure.
  A `SELECT DISTINCT` that passes a measure through is an error, as
  the specification requires. A set operator (`UNION`, `UNION ALL`,
  `INTERSECT`, `EXCEPT`, and their `ALL` forms) whose input still
  carries an unevaluated measure is likewise an error.

  If a field's expression is other than its name, or a metric reads a
  source column as `source.column`, the expander replaces the relation
  with a derived table over the dataset's source. The derived table
  projects each field as its expression, under the field's name,
  with each column of the expression qualified by the source, since
  a field reads columns of the source and not other fields; and
  each source column that a metric reads as `source.column` under a
  name that no field can have, `"$source.column"`. A `*` in a CTE,
  or in a derived table in `FROM` or `JOIN`, keeps these columns, so that a measure over a
  source column can pass through it; any other `*` excludes them
  (`* EXCLUDE ("$source.column")`), so that a query returns only the
  relation's fields. A `"$source.column"` column that the expanded
  query does not read is removed, so that a metric the query does not
  evaluate cannot fail it when the source lacks the column. A query,
  or a view it reads, that uses a name beginning `$source.` is an
  error, since the relation's columns are its fields and metrics.

  A query that joins relations and evaluates measures is expanded by
  the reference evaluation strategy of Section 9 of the Relational
  Query Interface specification, so that a join that repeats a row of
  a measure's relation does not repeat it in the measure. A CTE
  `joined` has the query's `FROM`, `JOIN` and `WHERE` clauses; a CTE
  `spine` has one row per group; and each `AGG(m)` becomes a
  correlated subquery that reduces the group's joined rows to one
  per row-identity key of *m*'s relation (its dataset's
  `primary_key`), then applies *m*'s aggregate.

  The expander does not support, yet: `METRIC()`, the construct that
  defines a measure in a query; in a join, measures of a subquery, plain
  aggregates, `GROUP BY ALL`, `ROLLUP`, `CUBE` and `GROUPING SETS`;
  and a query that passes measures through a join without
  evaluating them. A query that reads a view whose query calls
  `METRIC()` is rejected with it, however deeply the views nest.
  `expand` and `executeExpand` expand the query they are given,
  whatever it reads, so they report this error for a query over
  tables alone; a SQL command is expanded only if it reads a model
  or a view, so one that calls `METRIC()` over tables alone is
  executed as written, and the database answers it.

  In a join that evaluates measures, a bare `GROUP BY` name refers
  to an input column before a SELECT alias. When the input columns
  are unknown, for example with `JOIN (SELECT * FROM scott.dept) d`,
  the expander keeps the name as an input reference. An output-only
  alias such as `label` in `SELECT 'all' AS label, AGG(e.sum_sal)`
  can then fail to bind. Use `GROUP BY 1` or repeat the expression
  as `GROUP BY 'all'` in that case.

  The OST session looks up physical columns on its DuckDB connection.
  When calling Python's `expand(sql, catalog)` directly, you can supply
  the same information before opening a connection. The lookup receives
  a quoted table name and returns its complete column list in order, or
  `None` if the columns are unknown. Run this example from the repository root.

  ```python
  from pathlib import Path
  from ossie_ost.expander import Catalog, expand

  model = Path("compliance/query/scott/scott_model.ossie.yaml").read_text()
  query = """
      SELECT d.dname AS n, AGG(e.sum_sal) AS total
      FROM scott_model.emp e JOIN scott.dept d ON e.deptno = d.deptno
  """

  columns = {'"scott"."dept"': ["deptno", "dname", "loc"]}
  catalog = Catalog(table_columns=columns.get)
  catalog.add_model("scott_model", model)
  by_alias = expand(query + " GROUP BY n ORDER BY 1", catalog)

  # Without a lookup, qualify the column used for grouping.
  catalog = Catalog()
  catalog.add_model("scott_model", model)
  by_column = expand(query + " GROUP BY d.dname ORDER BY 1", catalog)
  ```

  Executing either expanded query on the SCOTT fixture gives the same
  department totals as the OST session for ACCOUNTING (8750.00),
  RESEARCH (10875.00) and SALES (9400.00).

`executeExpand(sql)`
: Expands the query *sql*, as `expand` does, and executes the
  expansion. The output has two parts: the expansion, as a string,
  followed by the result of executing it (rows, or an error). If the
  expansion fails, the output is just the error. The rows are
  ordered if *sql* contains `order by` (see `query`). For example:

  ```
  executeExpand(
    SELECT AGG(sum_sal) AS sum_sal
    FROM scott_model.emp);
  > {_|
  SELECT
    SUM(sal) AS sum_sal
  FROM scott.emp
  |_} : string
  +----------+
  | sum_sal  |
  +----------+
  | 29025.00 |
  +----------+
  ```

`lower(model, query)`
: Returns the lowering of *query*, a query of the Wide Table Query
  Interface (Layer 3) over the model *model*, in the JSON query
  representation of Section 3.7 of `core-spec/wide_table_semantics.md`. The lowering is
  the Layer 2 query of Section 5 of that specification: a `SELECT`
  over the relations of *model*, with a `LEFT JOIN` for each step of
  each path, that evaluates each metric with `AGG()`. A query whose
  metrics have several home datasets has a CTE for each branch, named
  `b_` and the home dataset, and a CTE `keys`, and combines the
  branches as Section 5.5 describes.

  Each component of a model-scoped metric that is not
  `AGG(dataset.metric)` becomes a measure of its home dataset, with a
  name such as `c1` that the dataset and the query do not use, so the
  lowering evaluates it with `AGG()`. A comment at the start of the
  lowering defines each such measure, as in
  `-- orders.c1 is SUM(amount)`. `executeLower` expands the lowering
  over the model with these measures. A measure taken from a metric of
  a vendor dialect keeps that dialect, since the expression is opaque
  to the specification, and `METRIC` is not reserved in the lowering:
  such a metric may call a function of that name, and the call reaches
  the lowering, or the measure it adds, as written. A metric whose
  `sql` calls `METRIC` is rejected in either scope, as an
  `OSSIE_SQL_2026` expression that must not, and so is a filter that
  calls it, with `E_INVALID_QUERY`: a filter is a Layer 1 expression
  written by the caller, not by the lowering. A view whose query calls
  `METRIC()` is rejected as ever, including a view that the lowering
  reads through a subquery of a metric: a view holds a query that a
  person wrote.

  If *query* raises an error of Section 8, the result is an error
  whose message starts with its code, such as
  `> error: E_NO_PATH: metric ...`.

`executeLower(model, query)`
: Lowers *query*, as `lower` does, expands the lowering, as `expand`
  does, and executes the expansion. The output has two parts: the
  lowering, as a string, followed by the result of executing it (rows,
  or an error). If the lowering fails, the output is just the error.
  The rows are unordered. For example:

  ```
  executeLower("retail_model", {
    "dimensions": ["customers.region"],
    "metrics": ["orders.total_revenue"]
  });
  > {_|
  SELECT
    customers.region,
    AGG(orders.total_revenue) AS total_revenue
  FROM retail_model.orders
  LEFT JOIN retail_model.customers
    ON orders.customer_id = customers.customer_id
  GROUP BY
    customers.region
  |_} : string
  +--------+---------------+
  | region | total_revenue |
  +--------+---------------+
  | EAST   |           350 |
  | WEST   |           300 |
  +--------+---------------+
  ```

`executeJson(model, query)`
: Lowers and executes *query*, as `executeLower` does, and returns
  the result in the JSON result binding of Section 3.8.2 of
  `core-spec/wide_table_semantics.md`, as a string: one line for each
  column and each row, with the rows sorted. A column without an alias
  is named by its expression: in this version, its reference. Its
  `sql_name`, which the binding makes optional and `executeJson` always
  writes, is the name of its field or metric. Both take the spelling of
  *model*. If two columns have the
  same name, the result is an error that starts with
  `E_NAME_COLLISION`; it is raised only if the lowering raises no
  error. For example:

  ```
  executeJson("retail_model", {
    "dimensions": ["customers.region"],
    "metrics": ["orders.total_amount"]
  });
  > {_|
  {
    "columns": [
      {"name": "customers.region", "expression": "customers.region", "sql_name": "region"},
      {"name": "orders.total_amount", "expression": "orders.total_amount", "sql_name": "total_amount"}
    ],
    "rows": [
      {"customers.region": "EAST", "orders.total_amount": 350},
      {"customers.region": "WEST", "orders.total_amount": 300}
    ]
  }
  |_} : string
  ```

`modelFile(name, path)`
: Defines a model *name*, as `modelInline` does, from the file
  *path*, which is subject to the rules of *FILE ACCESS*. A path with
  a `.json` suffix is parsed as JSON. Other files are parsed as YAML.

`modelInline(name, yaml)`
: Defines a model *name* from *yaml*, an Ossie semantic model in
  YAML, typically written as a raw string. The model's `name` must
  be *name*. Each dataset of the model is a relation in schema
  *name*, so a query can read dataset `emp` of model `scott_model`
  as `scott_model.emp`. A query may also qualify the model schema with
  the current DuckDB catalog, such as `memory.scott_model.emp`. This
  qualification applies to the table reference only. Column references
  qualified by their schema and table, such as `scott_model.emp.empno`
  or `memory.scott_model.emp.empno`, are not supported.

`query(sql)`
: Executes *sql*, as a SQL command does. The rows are ordered
  (compared in order) if and only if *sql* contains `order by`, in
  any case, with any spaces or line breaks between the words. The
  rule is a search of the text, not a parse, so `order by` in a
  window, a subquery, a comment or a string literal makes the rows
  ordered. When the rule is wrong, use `queryOrdered` or
  `queryUnordered`.

`queryOrdered(sql)`
: Executes *sql*; its rows are ordered.

`queryUnordered(sql)`
: Executes *sql*; its rows are unordered, even if *sql* contains
  `order by`.

`plus(a, b)`
: Returns the sum of integers *a* and *b*. (An example of a function
  that returns a value.)

`set(name, value)`
: Sets the property *name* to *value*, for the rest of the script.
  *value* is a literal of the property's type. The properties are:
  * `"matchStrict"` (boolean, default `false`): if `true`, the actual
    output matches the expected output only if they are identical,
    character for character. Use it to test the layout of output.
  * `"showTypes"` (boolean, default `false`): if `true`, write and check
    a second header row with the lowercase type family of each column
    (see *Types*). This distinguishes a date from the same text in a
    string, even when the result has no rows or all values are NULL.
    Types in the same family, such as INTEGER and BIGINT, match.

    ```text
    set("showTypes", true);
    select date '2024-02-29' as d, null::timestamp as t;
    +------------+-----------+
    | d          | t         |
    | date       | timestamp |
    +------------+-----------+
    | 2024-02-29 |           |
    +------------+-----------+
    set("showTypes", false);
    ```

  * `"doubleDigits"` (integer, default `-1`): if 0 or more, the
    number of digits after the point of each double in a table (see
    *Types*); if negative, a double is written in full.

`skip(reason)`
: Does not run the next command of the script, after any blank lines
  and comments, even if that command is another `skip`. The
  regenerated script keeps that command's expected output as written,
  so a script can hold a test that cannot run yet, with the output
  that it should produce. *reason* says why the command cannot run,
  typically with the URL of the issue whose fix will remove the skip.
  `skip` has no output. It fails, and skips nothing, if *reason* has
  no character other than a space, or if no command follows it. For
  example:

  ```
  skip("https://github.com/apache/ossie/issues/1");
  plus(1, 2);
  > 3 : int
  ```

`ost(script)`
: Runs *script*, a string, as a separate script, with its own
  database (as if it began with `connect("empty")`) and properties,
  but the same file access (see *FILE ACCESS*), and returns the
  regenerated script. A fatal error in *script* fails the script
  that calls `ost`. If *script* is malformed, the result is an error
  that describes the first problem, with path `<string>`, such as
  `> error: <string>:2:1: unterminated command (open '(' at 1:6)`.

  `ost` is how a script tests `ost`. Lenient matching keeps expected
  output as written, so a script cannot test the output that `ost`
  generates directly; but the result of `ost` is a string, which
  must match exactly. For example, this shows that `x  y` does not
  match `x y`, because the regenerated script differs from the
  original:

  ```
  ost({|select 'x y' as c;
  +------+
  | c    |
  +------+
  | x  y |
  +------+
  |});
  > {|select 'x y' as c;
  +-----+
  | c   |
  +-----+
  | x y |
  +-----+
  |} : string
  ```

## FILE ACCESS

A script may read and write files, for example with DuckDB's
`read_csv` or `COPY`, or with `modelFile`, only under the `-d`
directory. A relative path, such as `read_csv('emp.csv')`, is looked
up in the current directory, then in the script's directory, so a
script can read a file beside it. (DuckDB refuses every relative path
if the current directory is not under the `-d` directory; `modelFile`
does not.) A path that contains `..`, or a file outside the `-d`
directory, even through a symbolic link, is refused: by DuckDB, with
a database error (see *Errors*), or by `modelFile`, with an error. A
script cannot lift the restriction, which also prevents it from
attaching a database or installing an extension.

## PYTHON API

The Python implementation can run a script held in a string, which
is useful in unit tests and in programs that generate scripts:

```python
import ossie_ost

result = ossie_ost.run(text, path="<string>")
result.passed   # True if output == text, with no fatal errors
result.output   # the regenerated script
```

`run(text, path="<string>", *, timeout=60, functions=None,
root=None, script_dir=None)` runs *text* as a script, as the command
line would, and returns a `Result` with fields `path`, `input`,
`output`, `fatal_errors` (a line and message for each fatal error),
`skipped` (number of commands skipped) and `passed`. It writes no files. *path* is used only in messages,
and need not exist. *functions* adds functions to the built-in ones
(see `README.md`). *root* is the directory under which the script
may access files (default: the current directory), and *script_dir*
the script's directory, if any (see *FILE ACCESS*).

If *text* is malformed, `run` raises `ossie_ost.ScriptError`, whose
`problems` field is a list of `Problem(line, column, message)`, and
whose string form is the lines that the command line would print.
If *timeout* is not a number of seconds that `--timeout` accepts,
`run` raises `ValueError` before it parses *text*.

## FILES

`target/ost/`
: The default output directory, under the `-d` directory.

A temporary directory, such as `/tmp/ost-k2j3h4ab/`
: Regenerated scripts that are outside the `-d` directory, at their
  absolute paths. A run creates the directory when it first needs
  it, in the system's temporary directory, so that only the user can
  write to it (for example, as Python's `tempfile.mkdtemp` does in
  `tempfile.gettempdir()`), and does not delete it; the `diff`
  command names each file in it. A fixed, shared directory would let
  another user plant a symbolic link that makes `ost` overwrite one
  of the user's files, and would let two runs overwrite each other's
  files.

## SEE ALSO

* [apache/ossie#501](https://github.com/apache/ossie/issues/501),
  the proposal for this format.
* [Sql Logic Test](https://sqlite.org/sqllogictest/doc/trunk/about.wiki)
  (`.slt`), [Quidem](https://github.com/hydromatic/quidem) (`.iq`),
  and Morel's
  [`.smli`](https://github.com/hydromatic/morel/blob/main/docs/script-format.md),
  earlier idempotent test formats.
