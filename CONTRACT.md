# Target SDL contract — stock `@refinedev/hasura`

What the **stock** refine `@refinedev/hasura` data provider (v7.0.1,
`namingConvention: "hasura-default"`) expects from the GraphQL schema. Extracted
from refine source `packages/hasura/src` (2026-06-23).
The `strawberry-django-hasura` adapter must emit exactly this shape per model so
the provider needs **no patching**. Running example: model `Note`, refine
resource `notes`, singular field stem `notes`.

The wire convention is **snake_case** (Hasura-default) — install
`hasura_config()` (a `StrawberryConfig` name converter) on the schema so every
column / argument name is verbatim, not camelCased.

The aggregate and group types of a resource start with its name, such as
`notes_aggregate_fields` and `notes_group_key`.

## Queries

- **List** —
  `notes(where: notes_bool_exp, order_by: [notes_order_by!], limit: Int, offset: Int): [Note!]!`
  - provider reads `data.notes` directly (the rows); the list total rides the
    aggregate below (`data.notes_aggregate.aggregate.count`).
- **By-pk** — `notes_by_pk(id: String!): Note`
- **Aggregate** — `notes_aggregate(where: notes_bool_exp): notes_aggregate!`
  - `type notes_aggregate { aggregate: notes_aggregate_fields!  nodes: [Note!]! }`
  - `aggregate` is the **native** `<res>_aggregate_fields` from
    `strawberry-django-aggregates` — `{ count: Int!, sum { <field> },
    avg { <field> }, min { <field> }, max { <field> }, … }`. **No reshape.**
    `sum`/`avg`/`min`/`max` over a `DecimalField` stay exact `Decimal` (the
    aggregates library types them straight from the column) — only the
    statistical `stddev`/`variance` are `Float`, as their result is.
- **Delete preview** —
  `notes_delete_preview(where: notes_bool_exp!): DeletePreview!`, when the
  resource has `delete`. Not part of Hasura.
  - `type DeletePreview { deletes: [RecordCount!]!, blocked: [RecordCount!]! }`
  - `type RecordCount { model: String!, count: Int! }`, where `model` is
    Django's label, such as `notes.Note`.
  - When `blocked` isn't empty the delete would be refused, and `deletes` is
    empty.

## Mutations (provider derives these operation names)

- `insert_notes_one(object: notes_insert_input!): Note`
- `update_notes_by_pk(pk_columns: notes_pk_columns_input!, _set: notes_set_input!): Note`
- `delete_notes_by_pk(id: String!): Note`

### A row with its lines (opt-in)

`hasura_resource(..., lines={"lines": ["title", "price"]})` maps to-many child
relations to their writable columns. Both inputs then take the rows:

```graphql
update_invoices_by_pk(pk_columns: {id: "1"}, _set: {
  lines: {data: [{id: "7", price: 5}, {title: "New"}]}
}) { lines { id title price } }
```

- The client sends all the rows. One with an `id` is changed, one without is
  added, and a missing one is deleted. Leave the relation out, or send `null`,
  to keep the rows as they are.
- An `id` that isn't a row of this parent is refused, and so is giving one
  twice. A row the reader can't see, by the `get_queryset` of its type, is
  neither changed nor deleted.
- The order of the list is kept when the child model has Django's
  `order_with_respect_to` for this parent.
- All rows are validated, and the `ValidationError` has a key for each error,
  such as `lines.0.price`, or `lines.0` when it isn't about one field.
- Everything is saved together or not at all. Each row is saved with
  `full_clean()` and `save()`, except those that didn't change.
- `HasuraResource.extend(lines={...})` adds columns.
- The rows can also point to their parent with a `GenericForeignKey`. Name the
  parent's `GenericRelation`; the two columns of the link are set for each row.
- The key is the `related_name`, or `line` and `line_set` without one. A name
  that isn't such a link is refused while the resource is built, and
  so is listing the foreign key back to the parent.
- With your own `write_backend`, the rows are passed to it as nested dicts:
  `{"lines": {"data": [{...}]}}`.

## Filter — `notes_bool_exp`

Per filterable field a `<scalar>_comparison_exp` object, plus boolean
composition:

- comparators: `_eq, _neq, _gt, _gte, _lt, _lte, _in, _nin, _is_null`
- string: `_like, _nlike, _ilike, _nilike, _similar, _nsimilar, _iregex`
- decimal: a `DecimalField` column takes the exact `Decimal_comparison_exp`
  (the full numeric operator set above, with strawberry `Decimal` operands —
  exact strings on the wire), **not** `Float_comparison_exp`; a
  high-precision money/quantity value round-trips without a lossy double
- choices: a django-choices-field column takes `<Enum>_comparison_exp`, for
  example `status: NoteStatus_comparison_exp`, with `_eq, _neq, _in, _nin,
  _is_null` over the enum its node field returns (`DRAFT`, not the stored
  `draft`); its insert and `_set` inputs take the same enum. A plain
  `choices=` column stays `String`
- JSON: `_contains` for object/list containment, plus equality/null operators
- date / time: `Date_comparison_exp` and `Time_comparison_exp` preserve the
  output scalar (`Date` / `Time`) for equality, ordering, and membership
- explicit null comparison operands raise, including `_is_null: null`; omit
  an operator to leave it unconstrained or use `_is_null: true` / `false`
- composition: `_and: [notes_bool_exp!]`, `_or: [notes_bool_exp!]`,
  `_not: notes_bool_exp`

The adapter's direct-relation convention is a scalar comparison on the related
key: a direct FK such as `project` emits `project: ID_comparison_exp` for
Django's default auto pk, whose operands are GraphQL `String`. A direct
single-segment to-many field keeps the same convention. For example,
`filterable=["groups"]` on a many-to-many relation emits
`groups: ID_comparison_exp` and applies `_eq` as Django `Q(groups=<operand>)`,
matching rows that contain that related value.
The resource composes a parent-key subquery for to-many predicates so matching
multiple related values still yields one parent row. Lists, aggregate nodes,
measures, groups, and group counts all preserve that parent cardinality.

A path through relations filters by the linked record, as in Hasura.
`filterable=["project__id", "project__title"]` gives:

```graphql
input tasks_bool_exp {
  project: tasks_project_bool_exp
  # ... _and / _or / _not
}

input tasks_project_bool_exp {
  id: ID_comparison_exp
  title: String_comparison_exp
  # ... _and / _or / _not
}
```

`where: {project: {title: {_eq: "A"}}}` is the Django lookup `project__title`.
refine sends this for a filter on the field `project.title`. `id` is the
resource's `id_column` on the linked record too: with `id_column="sqid"`,
declare `project__sqid`. Declaring the database key instead is refused.

A path can also go through a relation to many rows, such as a many-to-many
field, a reverse foreign key or a `GenericRelation`. As in Hasura, the filter
then asks if there is such a row, among those that the linked model's default
manager returns. With `filterable=["labels__tag__name"]`:

| `where` | Finds |
| --- | --- |
| `{labels: {tag: {name: {_eq: "red"}}}}` | Rows labelled red |
| `{_and: [{labels: {…red}}, {labels: {…blue}}]}` | Rows with both labels |
| `{_not: {labels: {…red}}}` | Rows without the label red |
| `{_not: {labels: {}}}` | Rows without any label |

Conditions inside one `labels: {…}` are about the same row.

These paths raise `FilterablePathError` while the resource is built:

- one with an unknown field,
- one of several segments that ends at a relation to many rows,
- one that ends at a relation when `id_column` isn't the primary key, because
  it would compare database keys. Declare `labels__sqid` instead.

A relation can't be filterable both as a value (`project`) and by its fields
(`project__title`).

Grouping by a foreign key gives a key with the attname suffix, such as
`project__owner_id`. It can be passed to
`where: {project: {owner: {_eq: <group key>}}}`.

An `id` that names no record matches nothing. With a field such as `SqidsField`,
neither does a text that isn't an id; for a number key it is an error.

refine's `hasuraFilterOperatorMappings` sends `eq→_eq`, `ne→_neq`,
`lt/gt/lte/gte`, `in→_in`, `nin→_nin`, `contains→_ilike`, `containss→_like`,
`null/nnull→_is_null` `startswith/endswith→_iregex`, `startswiths/endswiths→_similar`.
Maps to Django `Q`: `_eq→exact`, `_neq→~exact`, `_in→in`, `_nin→~in`,
`_like`/`_ilike` accept Hasura SQL-LIKE patterns and map common
leading/trailing `%` forms to portable `contains`/`startswith`/`endswith`
lookups (`contains` from stock refine arrives as `_ilike: "%term%"`),
`_gt→gt`, …, `_is_null:true→isnull`; JSON `_contains` maps to Django
`JSONField__contains`. As in SQL, a pattern without `%` must match the whole
text.

`_similar` takes the same `%` and `_` patterns as `_like`; SQL's other
`SIMILAR TO` characters are ordinary text. `_iregex` is Django's `iregex`. A
pattern that isn't valid is refused as `BAD_USER_INPUT`. refine doesn't escape
what a person types, so a client escapes it for `startswith` and `endswith`.

## order_by — `notes_order_by`

- `input notes_order_by { <field>: order_by }` — a per-field input of the
  `order_by` enum (a client may pass `[{ word_count: desc }, { title: asc }]`).
- `enum order_by { asc asc_nulls_first asc_nulls_last desc
  desc_nulls_first desc_nulls_last }`. `asc` and `asc_nulls_last` put nulls
  last; `desc` and `desc_nulls_first` put nulls first. The other two members
  request the opposite placement. The stock provider continues to send
  `asc` / `desc`.
- Maps to Django `.order_by()` using `F(column).asc()` / `.desc()` with
  explicit `nulls_first` or `nulls_last`, so placement is the same on SQLite
  and Postgres. Clause order follows the list and the fields within each input.
- The public `id` ordering column maps to `id_column`, including custom primary
  keys. Unknown paths and to-many ordering paths fail at resource construction.
- `hasura_resource(sortable=["sender_name"],
  sortable_aliases={"sender_name": "_sender_name"}, …)` exposes an explicit
  wire field mapped to an existing native queryset annotation. The mapping is
  copied at construction. Every alias key must be in the
  sortable allowlist. Wire names and annotation targets must be identifiers
  without `__`, and may not collide with model fields, `pk`, or public `id`.
  A selected alias whose target is absent from `queryset.query.annotations`
  fails before execution; an unselected alias needs no annotation.
- `SortAlias("_sender_name", expression_provider)` is the lazy form of the same
  declaration. `prepare_sort_aliases` calls `expression_provider(info,
  queryset)` only when the resolved `order_by` selects `sender_name` and
  installs the returned Django expression with `.alias()` (never selected);
  omitted, null, empty, and unrelated ordering inputs do not prepare it. The
  queryset is the request's already-scoped and `where`-filtered source, so the
  expression must be per-row (`F`, `Func`, an `OuterRef`-correlated
  `Subquery`); deriving data from the queryset itself would make the sort key
  depend on the request. A non-callable provider, a lazy path shared by another
  alias, or a bare callable without the `SortAlias` wrapper fails at
  construction; a provider that returns a non-expression, or targets an
  annotation the source already installed, fails before execution. Plain
  string aliases remain the compatibility form for annotations already
  installed by `get_queryset`.
- `get_queryset` owns annotation expressions, authorization, and
  one-row-per-object cardinality; a lazy alias expression must preserve
  that scoped source and its authorization boundary. `apply_ordering` only
  translates names and placement; lazy preparation is a separate step
  composed before it. Aliases do not add filters, aggregate fields, grouped
  dimensions or output fields. Aggregate nodes retain their existing
  source-order behavior.
- An explicit ORM `order_by` appends the model primary key ascending with
  nulls last when it is not already selected, including after annotation
  aliases. This makes tied values stable across offset pages; an explicit PK
  direction is kept.

## Paging

- bare `limit: Int` / `offset: Int` args → queryset slice. An unordered page
  gets a deterministic `pk` tiebreaker. Explicit ORM wire ordering also gets
  the PK tie breaker described above. When no wire order is passed, existing
  source queryset ordering is preserved and must itself be total for stable
  paging.
- Negative limits and offsets raise consistently for ORM and row sources.
  Optional `max_rows` caps lists and aggregate nodes; optional `max_groups`
  caps group rows. Both default to `None`. Counts and aggregate math always
  use the complete scoped, filtered source rather than the capped page.

## sqid / idType boundary

- The public `id` field on `Note` is the **sqid** (the DB pk is hidden); the
  output type stays `id: ID!` (`ID` serializes a string fine).
- Every **pk-arg surface** — `notes_by_pk(id:)`, `notes_pk_columns_input.id`,
  `notes_bool_exp.id._eq` — is typed GraphQL **`String`**, NOT `ID`. refine's
  `getIdType(resource, idType)` returns the configured `idType` verbatim and
  declares the id variable `$id: <idType>!`; its `idType` enum is
  `uuid | Int | String | Numeric` (no `ID`), and the **default is `uuid`**. A
  sqid project therefore MUST construct the provider with
  `dataProvider(client, { idType: "String" })` so the opaque sqid binds as
  `$id: String!` (an `ID` arg would reject a `String!` variable).
- The Django field behind `id` converts the values itself. With the
  `SqidsField` of django-sqids, pass its name as `id_column="sqid"`. Filters,
  links, `_by_pk` and group keys then all use it.

## Boundary notes

- The provider also honors `meta.gqlQuery` to override the document (the
  aggregate rides this custom path); the default path builds via
  `gql-query-builder` from `meta.fields`.
- Resource name → the list/aggregate/by-pk field stems and the
  insert/update/delete mutation names above are all keyed off the **plural**
  resource (`notes`, `notes_aggregate`, `insert_notes_one`, …).
- **Empty boolean operands** (`_or: []`, `_not: {}`) follow Django `Q` algebra
  — an empty expression is a no-op (matches every row in the already-scoped
  queryset), not Hasura's "matches none". The stock provider never emits these;
  a hand-written `meta.gqlQuery` that relies on the empty-operand edge should
  not assume Hasura semantics. Row scoping remains the consumer's `get_queryset`
  concern regardless (this library is permission-naive).

## Non-model resources (`hasura_run_query_resource`)

A resource whose rows are computed/foreign (no Django table) is built with
`hasura_run_query_resource(node, *, name, filterable, sortable, source)`. It
emits the **same** stock surface as a model resource — the `<res>` list (with
`where` / `order_by` / `limit` / `offset`), `<res>_by_pk(id)`, and
`<res>_aggregate { aggregate { count } nodes }` — with two differences:

- **Read-only.** No `insert`/`update`/`delete` roots (an empty mutation holder
  that merges to nothing).
- **Count-only aggregate.** `<res>_aggregate_fields` carries only `count: Int!` (a
  computed source needs the row total for pagination, not the SQL aggregate
  compiler).

`source` is a `RowSource` — `query(info, *, where, order_by, limit, offset)` and
`count(info, *, where)` — the pushdown seam. The default `InMemoryRowSource`
evaluates the filter, order and paging in Python. A source that reads another
system can pass the filter on to it. The same `_bool_exp`
operators work as for a model.

In-memory NULL ordering follows the same Hasura enum semantics as the ORM:
NULLs sort **last on `asc`, first on `desc`**; a positive `_like`/`_ilike` does **not**
match a NULL row (the negated family does, like Django's `~Q`). An explicit
`null` comparison operand raises in both paths — use `_is_null`. A null
`where` or null column comparison object still represents an absent filter.

Enum rows compare and sort by their stringified underlying values. JSON
equality is structural and distinguishes booleans from numbers; `_contains`
uses recursive object/array containment, with missing keys distinct from null.
Plain JSON strings use equality for containment rather than substring matching.
Date and Time inputs round-trip their corresponding scalar values.

`InMemoryRowSource` does not cache rows on the request context: contexts can
span operations, particularly over WebSockets. It materializes `get_rows` for
each query/count resolution. A caller can memoize inside an explicitly
operation-scoped source. `max_rows` works here too.

**Grouping (opt-in).** `groupable=[...]` emits the same `<res>_groups` /
`<res>_groups_count` roots, arguments and types as a model resource (see
[Grouping](#grouping--ndc-preview-not-stock-refinedevhasura)), so a client
drives both through one query shape. Each groupable entry must be a node field holding a
str, int, float, Decimal, bool, date, datetime, time, UUID or enum value;
lists, JSON, `ID` and unknown fields fail at construction. The groupable
columns become the aggregates library's row model (`make_row_model`), so the
group types come from the same `AggregateBuilder` as on the model path, and the group `aggregate` is this resource's count-only aggregate type.

Execution reads every row `source.query` returns for the request's `where`
(no `order_by`, `limit` or `offset`; `max_rows` does not apply) and groups
them with the aggregates library's `compute_row_aggregation`. A source must
therefore return every matching row when `limit` is `None`; a source that
caps an unlimited page undercounts groups. Execution differs from the SQL path
in three documented ways: strings order by Python code point (not a database
collation), default NULL placement follows Postgres (`asc` last, `desc` first)
on every backend, and timezone conversion follows Django's `USE_TZ` reading.

- NULL and `""` are distinct buckets; an enum column groups by its stored
  value into a typed enum key named after the enum's members.
- Date and datetime columns accept granularity. With `USE_TZ`, datetimes
  convert to the server `TIME_ZONE` before truncating, and naive ones are
  read in the default timezone, as Django reads a `DateTimeField`. Time-of-day
  granularity on a date column fails.
- `having` filters on `count`; `order_by` takes `count` or a group key;
  `limit` / `offset` page the groups, capped by `max_groups`. Groups without
  `order_by` come back sorted by key, NULLs last.
- `<res>_groups_count` is the exact number of groups after `having`.

A groupable resource needs a ready Django app registry at construction.

## Write and execution boundaries

Non-editable fields, including forward M2M relations, are excluded from
generated writes and rejected when explicitly allowlisted. Forward one-to-one
inputs use the target scalar like FKs. File and image inputs use the native
Strawberry Django `Upload` mapping; transport configuration, authorization,
and file validation remain consumer concerns. Columns with `db_default` can
be omitted from inserts so Django applies the database default.

Public values set on a converted input instance beyond its declared fields
(input extensions) are forwarded in create/update and in lines
after declared fields, recursively reduced and omitting `UNSET` and
underscore-prefixed extras.

ORM roots compose Strawberry Django's resolver and optimizer facilities for
sync and async execution. Sources supplied to the builder define root row
scope, and the node type's `get_queryset` does when none is supplied; the
builder does not apply a second node-level `get_queryset` policy
after pagination. Backend authorization, validation, relation-ID checks and
transactionality remain in the caller's `WriteBackend`. Without one,
strawberry-django validates (`full_clean`) and saves in a transaction: update
and delete reach only the rows `get_queryset` returns (an unknown id raises
`DoesNotExist` on update and returns `null` on delete), and a linked row is
named by its own `id_column` and must be one its type's `get_queryset`
returns (a `ValidationError` on that field otherwise). The saved row is read
again for the client's selection. GraphQL meta fields
such as `__typename` are never forwarded as ORM aggregate measures.

## Grouping — NDC preview (NOT stock `@refinedev/hasura`)

`<res>_groups` is a **preview** surface emitted **only** when the resource is
built with `groupable=[...]`. It is *not* part of the stock `@refinedev/hasura`
contract above — that provider never sends `group_by`. It is shaped to the
Hasura v3 / NDC (Native Data Connector) `groups` semantics so a custom client
(or a future DDN-compatible provider) can drive grouped analytics:

```graphql
notes_groups(
  group_by: [notes_group_by!]!   # dimensions: { field, granularity }
  where:    notes_bool_exp         # pre-group filter (the outer predicate)
  having:   notes_having             # predicate over AGGREGATES only
  order_by: [notes_group_order_by!]      # by a dimension alias or an aggregate
  limit: Int  offset: Int          # offset paging
): [notes_group!]!

notes_groups_count(
  group_by: [notes_group_by!]!   # same dimensions as notes_groups
  where:    notes_bool_exp         # same pre-group filter
  having:   notes_having             # same post-aggregate predicate
): Int!                            # exact total before limit / offset

type notes_group {
  key:       notes_group_key!   # typed composite key — one field per dimension,
                             #   choices→enum, date buckets + `_range` siblings
  aggregate: notes_aggregate_fields!  # the SAME free aggregate type — no reshape
}
```

- **Composed, not forked.** The whole surface composes
  `strawberry-django-aggregates` through its public API only: one
  `AggregateBuilder` emits `notes_group_key` / `notes_group_by` / `notes_having` /
  `notes_group_order_by` (and the free `notes_aggregate_fields`); `translate_group_by` /
  `translate_having` / `translate_order_by` parse the wire inputs; and the row
  shapers `shape_group_key` + `shape_aggregate_row` fill `{ key, aggregate }`.
  The `aggregate` field IS the free `notes_aggregate_fields` — the aggregate stays free.
- `having` has the shape of the `aggregate` it filters:
  `having: {count: {_gt: 5}, sum: {word_count: {_gt: 100}}}`. It takes `_eq`,
  `_neq`, `_gt`, `_gte`, `_lt`, `_lte`, `_in` and `_nin`; other operators are
  refused.
- A linked record's id is `folder_id` in the key and in `order_by`, and
  `FOLDER_ID` in `group_by`, whatever its column is called.
- A choices column in the key is the same enum as on the record. A column that
  may be blank, whose enum has no blank value, gets an enum of its own.
- **Granularity** uses the aggregates `Granularity` enum (TIME `date_trunc` +
  NUMBER `date_part` tracks). NDC models granularity as connector-declared
  `extraction` functions; aligning to that naming is a forward step for when
  DDN ships its GraphQL `group_by`.
- Offset paging is **non-deterministic without `order_by`** (group rows have no
  intrinsic order) — pass `order_by` for stable pages; build the resource with
  `hasura_resource(max_groups=…)` to cap an unbounded high-cardinality grouping
  (default uncapped). Reads run on the caller's scoped queryset
  (permission-naive), with the Hasura `where` applied before grouping.
- **Row sources.** `hasura_run_query_resource(groupable=...)` emits this same
  surface over computed rows, grouped in memory (see
  [Non-model resources](#non-model-resources-hasura_run_query_resource)).
- **Exact cardinality.** `<res>_groups_count` shares `group_by`, `where`, and
  `having` semantics with `<res>_groups`, but deliberately has no ordering,
  limit, or offset. It delegates to the aggregation owner's database-side
  count path and never materializes every group row in Python.
- **Caller expressions.** `get_group_by_expressions(info, queryset, spec)`
  receives every translated selected axis. It may return ORM overrides only
  for selected forward to-one scalar or date paths. The same hook and filtered
  queryset feed grouped rows and exact counts; the aggregate owner retains
  validation, aliases, HAVING, ordering, and paging. Expression authorization
  remains caller-owned.
- **Caller group fields (opt-in, additive).** `group_fields={name:
  GroupField(type, resolve, arguments={...}, defaults={...})}` adds
  `<res>_group.<name>(<arguments>): <type>` on both resource builders.
  `arguments` may instead be a callable receiving `GroupFieldInputs(order_by)`,
  the resource's own `<res>_order_by`, so a field can take the ordering its
  list root takes. The first group of a page that resolves the field calls
  `resolve` once with a `GroupFieldBatch(info, groups, where, group_by,
  arguments)`, where `group_by` is the translated `[(path, granularity)]` the
  groups were computed with, and must get one value per group, in order; every
  other group of that page reads its value. The outcome is kept either way: a
  raised error or a wrong value count is re-raised for every group of the page
  without calling `resolve` again. Each selected response name (alias) is one
  batch, so two aliases with different arguments are two batches, and an
  unselected field costs nothing. Field and argument wire names are the
  declared names; argument names, annotations and `defaults` are checked
  while the resource is built. The adapter stays permission-naive: the callback reads through
  its own scoped source. `key` and `aggregate` are reserved. Without
  `group_fields` the SDL is unchanged.
- **Preview:** the DDN GraphQL `group_by` SDL is unpublished (Hasura
  `graphql-engine#10786`), so these field/argument names may change to track it.
  The stock list / aggregate / CRUD SDL above is unaffected (grouping is purely
  additive).


## Mutations that call a model method

A handwritten mutation can leave loading, saving and reading back to the
resource:

```python
@strawberry.type
class Mutation(posts.mutation):
    @strawberry.mutation
    def publish_post(self, info: Info, id: strawberry.ID) -> Post | None:
        return posts.change(info, id, models.Post.publish)
```

The row is loaded within `get_queryset`, so an id outside it raises
`DoesNotExist`. The method and the save share a transaction. The answer is
`null` when `get_queryset` no longer returns the saved row. Keyword arguments
are set on the row before the method is called.

## Extending a resource from another app

An app that adds fields to another app's model adds them to its resource too:

```python
from notes.schema import notes

notes.extend(filterable=["rating"], sortable=["rating"], writable=["rating"])
```

The lists have the same names and meaning as those of `hasura_resource`, and are
added to the owner's. Call `extend` before the schema is built, for example in the
app's own `schema.py`. `groupable` needs a resource that already has a groups root.
The output type is extended separately, with
`strawberry_django.type(..., name="...", extend=True)`.

## JSON paths in totals and groups

`json_paths={"metadata.region": "str", "metadata.amount": "int"}` gives the
types of paths inside JSON columns. List them in `groupable` or `aggregatable`
to expose them. A client uses the name `metadata__amount`, in totals, groups,
`having` and `order_by`. Two paths that would get the same name are refused
while the resource is built.

### Lazy filter queryset preparation

`hasura_resource(prepare_filter_queryset=callback)` optionally calls
`callback(scoped_queryset, translated_q)` before applying each filter. This
allows installing Django aliases only when the predicate references them. The
callback returns a queryset preserving the supplied source scope; it receives
Django's `Q`, including nested boolean conditions.
Lists, aggregate math, aggregate nodes, grouped rows and group counts share
this boundary, including an empty `Q` when `where` is omitted. Preparation runs
once per filtered queryset, before membership deduplication and pagination.
With no callback, filtering behavior is unchanged.
