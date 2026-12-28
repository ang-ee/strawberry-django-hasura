# strawberry-django-hasura

Expose Django models over GraphQL in the **Hasura** convention, so the **stock**
[`@refinedev/hasura`](https://refine.dev/docs/data/packages/hasura/) refine data
provider drives a Strawberry/Django backend with **no patching**.

It is a thin adapter: it *composes*
[`strawberry-django`](https://strawberry-django.readthedocs.io) (types, the ORM
seam) and
[`strawberry-django-aggregates`](https://github.com/ang-ee/strawberry-django-aggregates)
and emits the exact GraphQL shape the refine provider speaks. One unmodified
frontend data provider, any Django model. The precise target SDL is in
[`CONTRACT.md`](./CONTRACT.md).

## Why

refine's Hasura provider expects a specific GraphQL shape per resource: a
`notes(where, order_by, limit, offset): [Note!]` list, a `notes_by_pk(id): Note`
detail, `insert_notes_one` / `update_notes_by_pk` / `delete_notes_by_pk`
mutations, `notes_bool_exp` operator objects, `notes_order_by` + the `order_by`
enum, and a `notes_aggregate { aggregate, nodes }` surface. This library emits
all of it from your Strawberry types — you keep the stock provider, no custom
mapping layer.

**The aggregate is free.** Hasura's `aggregate { count, sum {…}, avg {…},
min {…}, max {…} }` *is* the native `<resource>_aggregate_fields` type that
`strawberry-django-aggregates` already emits — so there is **no reshape layer**
(no flat→nested glue to maintain). You wire it; you don't rebuild it.

## Install

```sh
pip install strawberry-django-hasura
# or
uv add strawberry-django-hasura
```

Requires Python 3.14+, Django 6.0+, and a Strawberry/strawberry-django stack
(installed transitively).

## The frontend side — one provider option

Construct the stock provider with `idType: "String"` and the Hasura naming
convention. `idType` declares the id variable type verbatim (`$id: String!`), so
an opaque string id (a sqid) binds through every pk-centric op without a patch;
the refine default is `uuid`, so this option is required for a string id:

```ts
import dataProvider, { GraphQLClient } from "@refinedev/hasura";

const client = new GraphQLClient("https://your.api/graphql");
const dp = dataProvider(client, {
  idType: "String",            // opaque sqid binds as $id: String!
  namingConvention: "hasura-default",
});
```

## Quickstart (backend)

Define your Strawberry type, then call
`hasura_resource(...)` once — it assembles the *whole* Hasura surface (inputs,
the `notes` / `notes_aggregate` / `notes_by_pk` queries, the
`insert`/`update`/`delete`-by-pk mutations, and the free `<resource>_aggregate_fields`).
[`examples/demo_schema.py`](./examples/demo_schema.py) is a complete example.

```python
import strawberry, strawberry_django
from strawberry import auto

from strawberry_django_hasura import hasura_config, hasura_resource
from .models import Note  # your Django model


@strawberry_django.type(Note, name="Note")
class NoteType:
    id: auto
    title: auto
    word_count: auto
    status: auto

    @classmethod
    def get_queryset(cls, queryset, info):
        # The rows this person may read, change, delete and link to.
        return queryset.filter(owner=info.context.request.user)


notes = hasura_resource(
    NoteType,
    model=Note,
    name="notes",
    filterable=["id", "title", "word_count", "status"],
    sortable=["title", "word_count"],
    aggregatable=["word_count"],
    writable=["title", "word_count", "status"],
    max_rows=100,
)

schema = strawberry.Schema(
    query=notes.query, mutation=notes.mutation, config=hasura_config()
)
```

`hasura_config()` keeps names such as `order_by` as they are. Without it
Strawberry sends `orderBy`, and the refine provider's queries fail.

strawberry-django validates the model (`full_clean()`) and saves it. To save in
another way, or to set `owner` on a new note, pass a `write_backend` with
`create(info, data)`, `update(info, pk, data)` and `delete(info, pk)`. It then
checks itself who may write, and which rows may be linked.

`hasura_resource` derives the comparison / order scalar of each column from the
**Django field**, and the `insert` / `_set` writable fields from the model's
editable, non-pk, non-auto concrete fields plus editable many-to-many relation
arrays.

For list ordering, the `order_by` enum supports `asc`, `asc_nulls_first`,
`asc_nulls_last`, `desc`, `desc_nulls_first`, and `desc_nulls_last`. Hasura's
`asc` places nulls last and `desc` places them first on every database; the
stock provider still sends those two members. An authored query can select
the other placements, for example
`order_by: [{title: asc_nulls_first}]`.

See the [input-extension forwarding contract](./CONTRACT.md#write-and-execution-boundaries)
for values added to converted mutation inputs.

### Execution and resource limits

Generated ORM roots support synchronous and asynchronous Strawberry execution
through Strawberry Django's resolver facilities. Enable
`DjangoOptimizerExtension` for nested selections. Authorization still belongs
in the source and backend callbacks.

`max_rows` optionally caps lists and aggregate `nodes`; `max_groups` caps group
rows. Aggregate math and group counts remain exact and unpaged. Negative
limits, offsets, or configured maxima raise. Both limits default to `None`, so
configure them for externally exposed resources and enforce document/input
size, depth, alias, filter cardinality, and execution budgets in your app.

For caller-owned computed or authorization-aware group axes, pass
`get_group_by_expressions(info, queryset, spec)`. The adapter calls it after
translating every selected `group_by` input and forwards its mapping to the
aggregate owner for both grouped rows and exact group counts. Mapping keys may
override only selected forward to-one scalar or date paths. Permissions and
expression semantics remain the caller's responsibility. Resources without
the hook are unchanged.

To carry per-group data in the same response (for example each group's first
rows), declare `group_fields={"rows": GroupField(type=..., resolve=...,
arguments={"limit": int})}`. The adapter adds `<res>_group.rows(limit: Int!)`
and fills it for a whole page of groups with one `resolve(batch)` call, where
`batch` is a `GroupFieldBatch(info, groups, where, group_by, arguments)` with
`group_by` the translated `[(path, granularity)]` spec; `resolve` returns one
value per group in order and reads through its own scoped source, and its
outcome (an error included) is kept for the whole page. `arguments` may also be
a callable receiving the resource's own inputs (`GroupFieldInputs(order_by)`),
so a field can take the list root's ordering. Resources without
`group_fields` are unchanged.

`InMemoryRowSource` calls its source for each list/count resolution and does
not retain rows on a context that may span multiple operations. A consumer
may memoize within a source whose lifetime is explicitly one operation.

Computed resources group too: `hasura_run_query_resource(groupable=[...])`
emits the same `<res>_groups` / `<res>_groups_count` surface as a model
resource and groups the rows its source returns for `where` in memory, with
`max_groups` as on `hasura_resource`. See the
[wire contract](./CONTRACT.md#non-model-resources-hasura_run_query_resource).

### The primitives (custom assembly)

For a resolver of your own, `where_to_q`, `apply_ordering`, `paginate` and
`input_to_dict` do one step each, and the `*Comparison` inputs and the
`OrderBy` enum give it the same inputs.

### Opaque ids (sqid)

To show ids such as `Xk3dP9` instead of the primary key, add a field that
converts its own values, such as the `SqidsField` of
[django-sqids](https://github.com/julianwachholz/django-sqids), and name it:

```python
class Note(models.Model):
    sqid = SqidsField(real_field_name="id")

notes = hasura_resource(..., id_column="sqid")
```

Filters, links, groups, `notes_by_pk` and the mutations then all take that id.
`folder__sqid` in `filterable` is the client's `folder: {id: ...}`. Give the
type an `id` that returns the same field:

```python
id: strawberry.ID = strawberry_django.field(field_name="sqid")
```

On Django 6.1, also register this lookup. `SqidsField` turns an unknown id into
`None`, and Django then drops the rows without a link from
`folder: {id: {_neq: "unknown"}}`:

```python
from django.db.models.lookups import In

@SqidsField.register_lookup
class KnownIds(In):
    def get_prep_lookup(self):
        ids = super().get_prep_lookup()
        if not self.rhs_is_direct_value():
            return ids
        return [id for id in ids if id is not None]
```

## The surfaces

| Surface | Module | What it emits / does |
| --- | --- | --- |
| **Resource builder** | `resource` | `hasura_resource(...)` — assembles the whole surface in one call |
| Filtering | `comparisons`, `filtering` | `<resource>_bool_exp` operator objects → a Django `Q` |
| Ordering | `ordering` | `[<resource>_order_by!]` + the `order_by` enum → `.order_by()` |
| Pagination | `connection` | bare `limit` / `offset` → a queryset slice |
| Aggregation | `aggregation`, `connection` | the **free** `<resource>_aggregate { aggregate, nodes }` — the native `<resource>_aggregate_fields`, zero reshape |
| Grouping | `grouping` | preview `<resource>_groups` rows plus exact `<resource>_groups_count(group_by, where, having): Int!` before paging |
| Mutations | `mutations` | `insert`/`update`/`delete`-by-pk envelope → model kwargs |
| Naming | `naming` | `hasura_config()` — snake_case verbatim on the wire |

## Proof: the stock provider drives it

[`examples/`](./examples/) is a runnable proof that the unmodified
`@refinedev/hasura` provider drives a schema built with this library (`getList`
filter + sort + paging, `getOne`, `create`, `update`, `deleteOne`, and the
aggregate), no patching — using only the `idType: "String"` option.

## Status

Beta. The public API (`__init__` exports) and the emitted SDL shape
follow [`CONTRACT.md`](./CONTRACT.md) and are stable for early adopters; minor
iteration is expected before a 1.0 stability commitment. Runtime: Python 3.14,
Django 6.0.

## Documentation

- Target SDL contract: [`CONTRACT.md`](./CONTRACT.md)
- Architecture and contributor guide: [`AGENTS.md`](./AGENTS.md)

## License

AGPL-3.0-or-later. See [`LICENSE`](./LICENSE).
