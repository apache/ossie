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

# Apache Ossie - Ontology Specification

**Version:** 0.3.0.dev0

## Table of Contents

1. [Enumerations](#enumerations)
2. [Ontologies](#ontologies)
3. [Ontology mappings](#ontology-mappings)
4. [Version History](#version-history)
5. [License](#license)

---

## Enumerations

Standard enumeration values used throughout the specification.

### Concept types

Ontologies distinguish two different kinds of concepts:

| ConceptType | Description |
|---------|-------------|
| `EntityType` | Real-world concept that must be referenced using other information |
| `ValueType` | A datatype with additional semantics |

An entity type is a concept that represents real-world objects that must be referenced using other
information. For instance, a person might be referenced by their social security number or private
e-mail address. In some modeling languages these are called either entities or object types.

A value type is a concept that represents instances of some data type (i.e SQL types like Integer
or String) with additional semantics. For instance, a social-security number is a string or positive
integer that comprises exactly nine digits. In some modeling languages these are called data types
or domains.

### Built-in concepts

Ontologies come with several built in concepts that can be referred to by name:

| BuiltInConcept | Description |
|---------|-------------|
| `Any` | Most general entity type |
| `Boolean` | Most general boolean value type |
| `Date` | Most general date value type |
| `DateTime` | Most general datetime value type |
| `Decimal` | Most general decimal value type |
| `Float` | Most general floating point value type |
| `Integer` | Most general integer value type |
| `String` | Most general string value type |


### Multiplicities

The allowable multiplicities of relationships defined in the [Relationships](#relationships) section.

| Multiplicity | Description |
|---------|-------------|
| `ManyToOne` | The last role of a relationship is uniquely determined by the other roles |
| `OneToOne` | The relationship is ManyToOne in both directions (only for binary relationships) |

## Ontologies

Ontologies are conceptual models of enterprise data that describe the enterprise in terms
of concepts, relationships, and business rules. This specification represents an ontology
hierarchically, grouping each relationship under the concept that plays its first role.

A field described below as non-empty cannot be the empty string `""`. This applies to every
string that names or references something, to IRIs, and to expressions. Descriptions are free
text and may be empty.

A list whose entries are described below as listed once cannot repeat one. A supertype, an
identifying relationship, a constraint or a verbalization pattern given twice says nothing
the first one does not already say.

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | Yes | Unique name of this specification; must be non-empty |
| `description` | string | No | Human-readable description |
| `language` | string | No | [Language](#language) of the document's natural-language text, as a BCP 47 tag |
| `ai_context` | string/object | No | Additional context for AI tools |
| `requires` | list | No | Expressions that constrain the population of this ontology; each must be non-empty and listed once |
| `concepts` | list | Yes | Concepts and relationships they group that form this ontology |
| `prefixes` | object | No | Namespace prefixes used to abbreviate [IRIs](#global-identifiers); each prefix's IRI must be non-empty |
| `ontology_mappings` | list | No | Deprecated; accepted only so existing documents continue to validate. Write mappings as [mapping documents](#mapping-documents) instead |
| `annotations` | object | No | Open set of annotations for data not covered by this spec (see [Annotations](#annotations)) |

Each entry of `concepts` declares a concept and lists the relationships where that concept
plays the first role. The concept's name is the value of the `name` field, and the concept's
remaining fields are declared alongside it.

### Concepts

Concepts represent the types of things that have meaning in a business setting, e.g., person, company,
or salary. Every ontology implicitly includes all of the [built-in concepts](#built-in-concepts) and
may refer to them by name without declaring them.

Concepts have the following schema:

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | Yes | Unique name of this concept; must be non-empty |
| `type` | ConceptType | Yes | Entity type or value type |
| `description` | string | No | Human-readable description |
| `extends` | list | No | Names of this concept's supertypes; each must be non-empty and listed once |
| `derived_by` | list | No | Expressions that derive this concept's population; each must be non-empty and listed once |
| `identify_by` | list | No | Names of relationships that uniquely reference objects of this concept; each must be non-empty and listed once |
| `requires` | list | No | Expressions that constrain this concept's population; each must be non-empty and listed once |
| `relationships` | list | No | Relationships where this concept plays the first role |
| `iri` | string | No | Optional [global identifier](#global-identifiers) of this concept; must be non-empty when present |
| `annotations` | object | No | Open set of annotations for data not covered by this spec (see [Annotations](#annotations)) |

Each concept is either an entity type or a value type.

### Extends

Every user-declared concept extends one or more concepts in the ontology. The new concept
is a subtype of each concept that it extends, and the extended concepts are its supertypes.

Any value type concept must either directly or indirectly extend one of the built-in value
types like `Integer` and `String`.

Entity type concepts can only extend other entity type concepts, and every entity type
implicitly extends the built-in concept `Any`.

This ontology snippet:
```yaml
name: EnterpriseOntology
concepts:
  - name: SocialSecurityNr
    type: ValueType
    extends: [Integer]
  - name: Employee
    type: EntityType
    extends: [Person]
```
declares two concepts that extend other concepts.

### Relationships

Relationships relate objects of one or more concepts and declare how to verbalize links among
those objects. Relationships have set (as opposed to bag) semantics, and links do not contain
nulls.

Each relationship that is declared under a concept conforms to the following schema:

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | Yes | Part of the identifier for this relationship; must be non-empty |
| `description` | string | No | Human-readable description |
| `multiplicity` | enum | No | Multiplicity constraint |
| `roles` | list | No | List of additional roles in this relationship |
| `derived_by` | list | No | Expressions that derive links of this relationship; each must be non-empty and listed once |
| `requires` | list | No | Expressions that constrain this relationship's population; each must be non-empty and listed once |
| `verbalizes` | list | Yes | Patterns describing how to verbalize links; each must be non-empty and listed once |
| `iri` | string | No | Optional [global identifier](#global-identifiers) of this relationship; must be non-empty when present |
| `annotations` | object | No | Open set of annotations for data not covered by this spec (see [Annotations](#annotations)) |

Each relationship is uniquely identified by prepending its declared name with that of the containing
concept. For instance, in:

```yaml
concepts:
  - name: Person
    type: EntityType
    identify_by: [ nr ]
    relationships:
      - name: nr
        roles:
          - concept: SocialSecurityNr
        verbalizes: [ '{Person} is identified by {SocialSecurityNr}' ]
        multiplicity: OneToOne
      - name: earns
        roles:
          - concept: Salary
        multiplicity: ManyToOne
        verbalizes: [ "{Person} earns {Salary}" ]
      # ...
```

the relationship is identified by the string `Person.earns`. This convention naturally supports
expressions that navigate over the links of relationships using the “dot-join” operator in a
manner that is familiar to object-oriented programming languages. This relationship links
`Person` and `Salary` objects and verbalizes each link as “Person earns Salary.”

#### Roles

Objects play roles in the links of a relationship. If you think of a relationship as a narrow table,
then its links are like rows and its roles are like columns. Each role is played by a concept that
constrains the type of objects that can play that role in any link. In `Person.earns`, `Person` and
`Salary` play the first and second roles respectively.

By convention, the first role of any relationship is played by the concept under which the
relationship is declared. Any additional roles are enumerated in order in the roles list
using this schema:

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `concept` | string | Yes | Name of the concept that plays this role; must be non-empty |
| `name` | string | No | Optional role name; must be non-empty when present |
| `annotations` | object | No | Open set of annotations for data not covered by this spec (see [Annotations](#annotations)) |

For instance, in:

```yaml
concepts:
  - name: Person
    type: EntityType
    relationships:
      - name: files_married_joint
        verbalizes: [ "{Person} files married filing joint" ]
      - name: purchased_on
        roles:
          - concept: Vehicle
          - concept: Date
        multiplicity: ManyToOne
        verbalizes: [ "{Person} purchased {Vehicle} on {Date}" ]
```

the unary relationship `Person.files_married_joint` has an empty roles list, while the
ternary relationship `Person.purchased_on` declares two additional roles played by
`Vehicle` and `Date` respectively,

The role player often suffices to distinguish the role within its relationship, but when
the same concept plays more than one role, the user must declare a distinguishing name for
any additional role whose player's name does not distinguish it from other roles in
the same relationship. For instance, in:

```yaml
concepts:
  - name: Store
    type: EntityType
    relationships:
      - name: ships_to_in_days
        roles:
          - concept: Store
            name: destination
          - concept: NrDays
        multiplicity: ManyToOne
        verbalizes: [ "{Store} ships to {Store:destination} in {NrDays}" ]
```

the role name `destination` distinguishes the second `Store`-playing role from the first in
this relationship.

Expressions that are used to define derived_by rules and requires constraints will refer to
roles by name -- the name defaulting to the concept that plays the role unless an explicit
role name is provided. In any expression that involving links of the `Store.ships_to_in_days`
relationship can then use the variables `Store` and `destination` to refer to objects that
play these two `Store`-playing roles without ambiguity.

#### Multiplicities

If a relationship comprises more than one role, objects that play the last role could be functionally
determined by a tuple of objects that play the other roles. This knowledge is declared using a `ManyToOne`
multiplicity constraint. In the examples above, the constraint declares that each person earns at most
one salary and that for each pair of stores, the former ships to the latter in at most one number of
days. For relationships of ternary and higher arity, the multiplicity applies to the n-th role, meaning
the object that plays the n-th role is functionally determined by the tuple of objects that play
the first n-1 roles.

In the special case of a binary relationship, one might declare a `OneToOne` multiplicity, which
indicates the relationship is many-to-one in both directions. For instance, the `Person.nr`
relationship is one-to-one because each person is identified by at most one social security number
and each social security number identifies at most one person.

### Identifying relationships

Entity-type objects cannot be referenced directly but must instead be referenced using one or more
relationships whose use allows to reference an entity type using other kinds of objects. Some modeling
methods distinguish a preferred identifier to use when referencing an entity type. For instance, the
`Person.nr` relationship can be used to reference a person by their social security number; while
the pair of relationships `License.acct` and `License.seat_nr` can be used to reference a license by
its associated account and seat number. These relationships are always binary, and their first role
is always played by the referent concept, i.e., the concept that the relationship is used to reference.
The `identify_by` array allows modelers to list the names of relationships that form the preferred
identifier of a concept.

### Derivation expressions

Concepts and relationships may be derived using expressions. Think of a derived concept or
relationship as a view whose objects or links are derived from those of other concepts or
relationships. For instance:

```yaml
concepts:
  - name: Person
    type: EntityType
    relationships:
      - name: parent_of
        roles:
          - concept: Person
            name: "child"
        verbalizes: [ "{Person} is a parent of {Person:child}", "{Person:child} is a child of {Person}" ]
      - name: ancestor_of
        roles:
          - concept: Person
            name: "descendant"
        verbalizes: [ "{Person} is an ancestor of {Person:descendant}", "{Person:descendant} is a descendant of {Person}" ]
        derived_by:
          - "Person.parent_of(descendant)"
          - "Person.ancestor_of.parent_of(descendant)"
      - name: taxed_at
        roles:
          - concept: TaxRate
        verbalizes: [ "{Person} is taxed at {TaxRate}" ]
        derived_by:
          - "Person.files_single AND Person.earns <= 11925 AND TaxRate == 10.0"
          - "Person.files_married_joint AND Person.earns <= 23850 AND TaxRate == 10.0"
          # ...
```

declares two derived relationships -- `ancestor_of` and `taxed_at`. Each link of `Person.ancestor_of`
relates a person to one of its descendants. The two expressions form the base and recursive cases for
this calculation. In the base case, a `Person` is an ancestor of some `descendant` if that `Person`
is the parent of that descendant. And in the recursive case, a `Person` is an ancestor of some
`descendant` if that `Person` is an ancestor of the parent of that `descendant`. Notice in this
example how role names are used to disambiguate the two `Person` roles in this relationship.

Each link of `Person.taxed_at` links a `Person` object to a `TaxRate` that is derived using
expressions that determine the rate based on the person's filing status and how much they earn.
If, for some person, none of the expressions can be evaluated, then the relationship will
not link that person.

Expressions that derive a relationship are interpreted as rules for constructing the links of the
relationship in the same way that a SQL query is interpreted as a rule for constructing the rows
of a new table. Each expression must therefore reference each role of the relationship, either
explicitly or implicitly. If an expression evaluates to some object then that object will implicitly
play the last role, and the expression must reference each of the other roles explicitly.
If an expression does not evaluate to any object, then it must explicitly reference each role.

The entries of a relationship's `derived_by` list are alternative rules, like the rules that
define one predicate in datalog. Each entry derives links on its own, and the list derives the
union of those links. Conditions that must hold together belong in one entry, joined by `AND`.

A derived concept is one whose population is derived from that of its supertype concepts
using one or more expressions. For instance:

```yaml
concepts:
  - name: Employee
    type: EntityType
    extends: [Person]
    derived_by: [ "EXISTS ( Person.earns )" ]
```

declares that the population of Employee is derived from the population of Person by
classifying each Person who earns some salary as an Employee.

A concept's `derived_by` entries are alternative rules as well: the derived population is the
union of the objects that the individual entries select. Every derived object is also an object
of each concept that the derived concept extends, because the derived concept is a subtype of
each of them.

### Requires

The requires list contains expressions that give additional semantics to a concept or relationship
by declaring conditions that must hold over their populations. When applied to a concept, each
expression must reference the concept, as in:

```yaml
concepts:
  - name: SocialSecurityNr
    type: ValueType
    extends: [Integer]
    requires: [ "0 < SocialSecurityNr", "SocialSecurityNr <= 999999999" ]
```

When applied to a relationship, each expression must reference one or more roles of the
relationship. For instance, in:

```yaml
concepts:
  - name: Item
    type: EntityType
    relationships:
      - name: offers_in
        roles:
          - concept: Store
        verbalizes: [ "{Item} is offered for sale in {Store}", "{Store} offers sale of {Item}" ]
      - name: total_sales_in
        roles:
          - concept: Store
          - concept: Amount
        verbalizes: [ "{Item} sold for cumulative {Amount} in {Store}" ]
        requires:
          - "Amount > 0.0"
          - "Item.offers_in(Store)"
```

the first expression requires any value that plays the `Amount` role to be positive while the second
requires any item that has sales in some store to be offered in that store.

Each entry of a `requires` list is a separate constraint, and all of them must hold: the entries
combine by conjunction. This applies to the `requires` list of the ontology, of a concept, and of
a relationship. To require that at least one of several conditions holds, write them in one entry,
joined by `OR`.

### Global identifiers

Concept and relationship names are local to the ontology that declares them. To relate a concept
or relationship to a definition outside the ontology, for instance a class or property in an
existing RDF or OWL vocabulary, it can carry an optional `iri` field that holds a globally unique
identifier. An IRI (Internationalized Resource Identifier, [RFC 3987](https://www.rfc-editor.org/info/rfc3987/))
is a generalization of a URI that permits characters beyond ASCII. Any URI is also a valid IRI.

The `iri` field accepts two forms:

- A full IRI, e.g. `http://xmlns.com/foaf/0.1/Agent`.
- A QName of the form `prefix:local`, e.g. `foaf:Agent`, where `prefix` is declared in the
  ontology-level `prefixes` map. The QName expands to the prefix's IRI followed by the local
  part, so `foaf:Agent` expands to `http://xmlns.com/foaf/0.1/Agent`.

The `prefixes` map is declared at the top level of the specification. Each key is a prefix and each
value is the IRI that the prefix abbreviates:

```yaml
name: OrganizationOntology
prefixes:
  foaf: http://xmlns.com/foaf/0.1/
  org: http://www.w3.org/ns/org#
concepts:
  - name: Agent
    type: EntityType
    iri: foaf:Agent
    description: "A generic agent (person, organization, etc.)"
    relationships:
      - name: has_homepage
        iri: foaf:homepage
        roles:
          - concept: Homepage
        multiplicity: ManyToOne
        verbalizes: [ "{Agent} has {Homepage}" ]
  - name: Homepage
    type: ValueType
    extends: [String]
  - name: Organization
    type: EntityType
    extends: [Agent]
    iri: http://www.w3.org/ns/org#Organization
```

Here `Agent` and `Agent.has_homepage` are identified by QNames that resolve against the `foaf`
prefix, while `Organization` is identified by a full IRI. Both forms denote the same kind of
identifier; the QName is merely shorthand. A QName whose prefix is not declared in `prefixes`
is invalid.

An IRI does not change how a concept or relationship is referenced within its own ontology.
Expressions, roles, and mappings continue to use local names. The IRI serves tools that translate
between this specification and IRI-based languages and lets multiple ontologies state that they
refer to the same externally defined concept or relationship.

### Annotations

The ontology root, concepts, relationships, and roles may each carry an `annotations` object: an
open set of key-value pairs for data that the core spec does not model. This gives tools a place to
attach their own metadata, or to preserve information when importing an ontology from an external
format so that it can be round-tripped.

Keys are free-form, and values may be any JSON. The spec does not interpret or constrain the structure of
`annotations`; tools that do not understand a given annotation should preserve it as-is.

Use `annotations` only for data that the spec cannot express. Data that has a home in the spec,
such as a description, a supertype (`extends`), a derivation (`derived_by`), a constraint (`requires`),
or a verbalization (`verbalizes`), belongs in that field.

For example, an importer from the OWL version of the [FOAF](http://xmlns.com/foaf/0.1/) vocabulary
writes `rdfs:comment` to `description` and keeps the RDF data that has no home in the spec, keyed by
the source predicate's qualified name:

```yaml
prefixes:
  foaf: "http://xmlns.com/foaf/0.1/"
  rdfs: "http://www.w3.org/2000/01/rdf-schema#"
  owl: "http://www.w3.org/2002/07/owl#"
  vs: "http://www.w3.org/2003/06/sw-vocab-status/ns#"
concepts:
  - name: Person
    type: EntityType
    description: A person.
    iri: foaf:Person
    annotations:
      rdfs:label: Person
      owl:equivalentClass: http://schema.org/Person
      vs:term_status: stable
```

The full document is in [`examples/foaf_owl_import.yaml`](../examples/foaf_owl_import.yaml). Keying
annotations by qualified name is this importer's convention. The choice of keys belongs to the tool that
writes them.

### Language

An ontology is written in a natural language: its descriptions explain concepts in prose, and its
verbalizations read links as sentences (`"{Person} earns {Salary}"`). The optional top-level
`language` field states which language that is, so that tools can label, select and translate the
text without guessing:

```yaml
name: OrganizationOntology
language: en
ontology:
  - concept: Agent
    type: EntityType
    description: "A generic agent (person, organization, etc.)"
```

The value is a well-formed [BCP 47](https://www.rfc-editor.org/info/bcp47) language tag
([RFC 5646](https://www.rfc-editor.org/info/rfc5646/)), restricted to a language subtag followed by
an optional script and an optional region, in canonical case: `en`, `pt-BR`, `zh-Hant-TW`,
`es-419`. Canonical case lets tools compare two tags as plain strings. Subtags are not checked
against the [IANA registry](https://www.iana.org/assignments/language-subtag-registry), so a
well-formed tag may still use an unregistered subtag, such as `xx`. Tags that name no single
language are invalid: `und` (undetermined; omit the field instead), `mul` (multiple languages),
`zxx` (no linguistic content), `mis` (uncoded languages) and the private-use range `qaa`–`qtz`.

The language covers the natural-language text in these fields:

- `description`, on the ontology, its concepts and its relationships;
- `verbalizes`, on every relationship;
- `ai_context`, wherever it occurs.

It does not cover identifiers. Concept, relationship and role names, prefixes, IRIs and expressions
are the same in every language, and the field does not change how any of them is written or
resolved. Nor does it cover [`annotations`](#annotations), whose content the spec does not
interpret; imported annotations may be in any language.

When `language` is omitted, the document's language is not stated, which is how every document
written before this field existed is read.

A document has one language. This specification does not define how translations of an ontology
relate to each other.

## Ontology mappings

Ontology mappings declare how to map the values of fields at the logical level to objects and links
in the ontology. Just as ontologies are partitioned by concept, ontology maps partition into concept
mappings that group by some concept.

### Mapping documents

A mapping is written as its own document, validated against `ontology/mapping.json`. It maps the
constructs of one semantic model onto one ontology, and references both rather than embedding
either:

| Field | Type | Required | Description |
|---------------|---------|-----|-------|
| `version` | string | Yes | Mapping specification version |
| `name` | string | Yes | Unique identifier for this mapping; must be non-empty |
| `description` | string | No | Human-readable description of this mapping |
| `ontology_ref` | object | Yes | Reference to the ontology document this mapping targets (see below) |
| `semantic_model_ref` | object | Yes | Reference to the semantic model document this mapping draws from (see below) |
| `concept_mappings` | list | Yes | Maps logical model constructs to concepts and relationships in the referenced ontology |
| `nonportable_extensions` | list | No | Vendor-specific attributes for extensibility, matching the core specification's mechanism |

Both `ontology_ref` and `semantic_model_ref` are references with the following schema, mirroring
`DocumentReference` in `mapping.json`:

| Field | Type | Required | Description |
|---------------|---------|-----|-------|
| `name` | string | Yes | Must be non-empty and equal the referenced document's own `name`; this is the reference's identity |
| `iri` | string | No | Where to resolve the referenced document from. A relative reference such as `./flights.ontology.yaml` is resolved against the mapping document's own location or base IRI; an absolute IRI identifies the location directly. May be omitted where a catalog resolves documents by `name`. Must be non-empty when present |

A mapping document references exactly one ontology and exactly one semantic model. When more than
one semantic model maps to an ontology, each mapping is its own document. A semantic model and an
ontology are related by at most one mapping document, so a consumer never chooses between two
mappings of the same model to the same ontology. Two mapping documents relate the same pair when
their `ontology_ref` and `semantic_model_ref` have the same `name`.

A mapping document is recognized by the combination of `concept_mappings`, `ontology_ref`, and
`semantic_model_ref`. These reference keys do not overlap with the root keys of ontology or
semantic model documents; there is no separate field declaring a document's kind.

See `examples/flights.ontology.yaml`, `examples/flights.semantic_model.yaml`, and
`examples/flights.mapping.yaml` for a complete example.

**Deprecated:** mappings were originally embedded in the ontology document's `ontology_mappings`
list (`OntologyMap` in `ontology.json`), each carrying a complete
[core document](../core-spec/spec.md#semantic-model), with its own `version`, `name`, and at
least one dataset, as its `semantic_model`. That list is still accepted so existing documents
continue to validate, but it is deprecated and will be removed in a future version. New mappings
should be written as mapping documents; use embedded mappings only when a converter or tool has
not yet adopted standalone mapping documents.

### Concept mappings

Each concept mapping declares how to populate a concept with objects and how to populate the relationships
that group under that concept with links. These declarations are formed from patterns of expressions that
reference fields in a logical model that is declared using the Ossie core semantic model spec.

Concept mappings have the following schema:

| Field | Type | Required | Description |
|---------------|---------|-----|-------|
| `concept`         | string  | Yes | Names the concept whose part of the ontology is covered by this concept mapping; must be non-empty |
| `object_mappings` | list  | if no `link_mappings` | Mappings that populate this concept |
| `link_mappings`   | list  | if no `object_mappings` | Mappings that populate the relationships grouped under this concept |

### Object mappings

An object mapping describes how to map to the objects of some concept using a pattern of SQL
expressions over the fields of one or more datasets.

An object mapping has the following schema:

| Field | Type | Required | Description |
|---------------|---------|-----|-------|
| `concept`     | string  | No | Names the concept being mapped to using this object map; must be non-empty when present |
| `expression`  | string  | if no `referent_mappings` | SQL expression that computes a value from fields; must be non-empty when present |
| `referent_mappings` | list  | if no `expression` | Referent mappings that find entity objects using identifying relationships |

When the concept is a value type or an entity type with a simple identifier, then an object mapping is just
a SQL expression. For instance, given this ontology snippet:

```yaml
concepts:
  - name: SocialSecurityNr
    type: ValueType
    extends: [ Integer ]
    requires: [ "0 < SocialSecurityNr", "SocialSecurityNr <= 999999999" ]
  - name: Person
    type: EntityType
    identify_by: [ nr ]
    relationships:
      - name: nr
        roles:
          - concept: SocialSecurityNr
        multiplicity: OneToOne
        verbalizes: [ "{Person} is identified by {SocialSecurityNr}" ]
```

an object mapping that computes `SocialSecurityNr` values would use a SQL expression to retrieve or
stitch together an integer value and check that the value satisfies the constraints on that concept.

Because `Person` uses a simple identifier -- one that involves one relationship that uses some
value type to uniquely reference the concept -- an object mapping can map to its objects using a
SQL expression that computes the values of its identifying value type (`SocialSecurityNr`) and
then mapping those values to `Person` objects using the declared identifier. The object mapping in:

```yaml
concept_mappings:
  - concept: Person
    object_mappings:
      - expression: PERSONS.SSN
  # ...
```
maps values from the `SSN` field of dataset `PERSONS` into `Person` objects.

When an entity-type concept does not provide a simple identifier, the object mapping uses
an array of referent mappings, each of which declares how to use one of the concept's
identifying relationships to map to its objects from other objects.

Referent mappings have the following schema:

| Field | Type | Required | Description |
|----------------|--------|-----|-------|
| `relationship` | string | Yes | Name of an identifying relationship; must be non-empty |
| `expression`  | string  | if no `referent_mappings` | SQL expression that computes a value from fields; must be non-empty when present |
| `referent_mappings` | list  | if no `expression` | Referent mappings that find entity objects using identifying relationships |

For instance, consider this ontology snippet:

```yaml
concepts:
  - name: OrderLineItem
    type: EntityType
    identify_by: [ "nr", "order" ]
    requires: [ "OrderLineItem.nr", "OrderLineItem.order" ]
    relationships:
      - name: nr
        roles: [ concept: LineNr ]
        multiplicity: ManyToOne
        verbalizes: [ "{OrderLineItem} has line number {LineNr}" ]
      - name: order
        roles: [ concept: CustOrder ]
        multiplicity: ManyToOne
        verbalizes: [ "{OrderLineItem} belongs to {CustOrder}" ]
```

and notice that `OrderLineItem` has a compound identifier. This concept mapping:

```yaml
concept_mappings:
  - concept: OrderLineItem
    object_mappings:
      - referent_mappings:
          - relationship: nr
            expression: LINEITEMS.L_LINENUMBER
          - relationship: order
            referent_mappings:
              - relationship: CustOrder.nr
                expression: LINEITEMS.L_ORDERKEY
```

contains a single object mapping that uses two referent mappings, which use:
1. an expression to map the `L_LINENUMBER` field to `LineNr` values to provide to the `nr` relationship, and
2. a nested referent mapping that maps to `CustOrder` objects to provide to the `order` relationship.
The nested referent mapping is needed because `CustOrder` is an entity type.

#### Link mappings

A concept mapping's link mappings describe how to map logical field schema to the relationships that
group under the concept associated with the mapping.

These mappings are organized into tree structures to avoid duplication and clarify mapping intent in
the typical case when fields map to objects that play roles in many different relationships. Semantically,
each link mapping uses a pattern of SQL expressions to map to object tuples, which can then form the links
of some relationship or can form the prefixes of longer tuples that are mapped to by the mapping's
children.

Link mappings have the following schema:

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `object_mapping` | object | Yes | Maps to objects in the last position of mapped tuples |
| `relationship` | string | No | Relationship whose links include the tuples mapped to by this mapping; must be non-empty when present |
| `children` | list | No | List of child nodes in the tree |

The level of a link mapping must coincide with the arity of the relationship it names. So a
top-level mapping could name a unary relationship, a mapping at level 2 could name to a binary
relationship, and so forth.

For instance, this ontology snippet:

```yaml
concepts:
  - name: Item
    type: EntityType
    identify_by: [ nr ]
    relationships:
      - name: nr
        roles: [ concept: SkuNr ]
        multiplicity: OneToOne
        verbalizes: [ "{Item} is identified by {SkuNr}" ]
      - name: active     # A unary relationship
        verbalizes: [ "{Item} is actively sold" ]
      - name: active_in
        roles: [ concept: Store ]
        verbalizes: [ "{Item} is actively sold in {Store}" ]
      - name: returned_in_for
        roles: [ concept: Store, concept: Amount ]
        verbalizes: [ "{Item} returned in {Store} for {Amount}" ]
        multiplicity: ManyToOne
      - name: sold_in_for
        roles: [ concept: Store, concept: Amount ]
        verbalizes: [ "{Item} sells in {Store} for {Amount}" ]
        multiplicity: ManyToOne
```
declares one unary, one binary, and two ternary relationships whose links would be tuples
of the form (Item), (Item, Store), and (Item, Store, Amount) respectively. And suppose a
logical model declares a dataset called `METRICS` with fields like `SKU`, `STORE`, `SALES`,
and `RETURNS` among many others. This link mapping populates the relationships using these
fields:

```yaml
    concept_mappings:
      - concept: Item
        link_mappings:
          - object_mapping:
              referent_mappings:
                - relationship: Item.nr
                  expression: METRICS.SKU
            relationship: active
            children:
              - object_mapping:
                  concept: Store
                  expression: METRICS.STORE
                relationship: active_in
                children:
                  - object_mapping:
                      concept: Amount
                      expression: METRICS.SALES
                    relationship: sold_in_for
                  - object_mapping:
                      concept: Amount
                      expression: METRICS.RETURNS
                    relationship: returned_in_for
```
The top level mapping is a tree with one root node, one node at level 2, and two nodes at
level 3. Each node maps fields of the `METRICS` dataset to links of four different relationships,
and notice how the mapping to `Item` objects is declared once even though `Item` plays a role in
all four of the relationships and that the mapping to `Store` objects is declared once even
though `Store` plays a role in three of the relationships.

## Version History

- **0.3.0.dev0** (Unreleased; started as 0.2.0.dev0 on 2026-05-29): Basic support for ontologies and logical schema mappings
  - Breaking: the root `ontology` list is renamed to `concepts`.
  - Breaking: a concept declares its name in `name`, not `concept`, like relationships, roles
    and the ontology itself. `concept` keeps its meaning wherever it refers to a concept: a role's
    player, and the concept a concept mapping or object mapping maps to.
  - Breaking: each ontology map's `semantic_model` now requires its own `version`.
  - Breaking: names, IRIs, prefix IRIs and expressions can no longer be empty strings.
  - Breaking: `extends`, `identify_by`, `verbalizes`, and `requires` and `derived_by` wherever
    they appear, list each entry once; a repeated name or expression is no longer accepted.
  - Core ontology structure: Concepts, relationships, and business rules (requires and derived_by)
  - Schema mappings from one or more logical models into an ontology
  - Optional IRIs on concepts and relationships, with namespace prefixes declared at the top level
  - Mapping documents (`ontology/mapping.json`) that reference one ontology and one semantic
    model, with at most one mapping document per semantic model and ontology; embedded
    `ontology_mappings` is deprecated
  - `annotations` on the ontology root, concepts, relationships, and roles for carrying
    data not covered by the core spec (e.g. when importing from OWL/RDF)
  - Optional top-level `language`, a BCP 47 tag naming the language of the document's text

---

## License

See LICENSE file for details.
