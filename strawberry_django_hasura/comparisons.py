"""Hasura ``<scalar>_comparison_exp`` inputs (model-independent).

Each comparison carries the operator set Hasura exposes for a scalar type. The
operator *field names* (``_eq``/``_neq``/``_ilike``/…) are the wire contract
the stock ``@refinedev/hasura`` provider sends; the input *type names*
(``String_comparison_exp`` etc.) are the real Hasura names — refine references
a ``<field>_comparison_exp`` per column in its generated
``<resource>_bool_exp``, so keeping the canonical names makes the SDL read like
a Hasura schema. One translator (``filtering.comparison_to_q``) reads any of
these via ``getattr``, so a scalar that omits an operator simply lacks the
attribute.

The operator names mirror refine's ``hasuraFilterOperatorMappings``:
``eq→_eq``, ``ne→_neq``, ``lt/gt/lte/gte``, ``in→_in``, ``nin→_nin``,
``contains→_ilike``, ``containss→_like``, ``null→_is_null``,
``startswith``/``endswith→_iregex``, ``startswiths``/``endswiths→_similar``.
``filtering._LOOKUPS`` maps them to Django.
"""

import datetime
import decimal
from enum import Enum

import strawberry
from strawberry import UNSET
from strawberry.scalars import JSON
from strawberry_django_aggregates import BigInt


@strawberry.input(name="String_comparison_exp")
class StringComparison:
    eq: str | None = strawberry.field(name="_eq", default=UNSET)
    neq: str | None = strawberry.field(name="_neq", default=UNSET)
    gt: str | None = strawberry.field(name="_gt", default=UNSET)
    gte: str | None = strawberry.field(name="_gte", default=UNSET)
    lt: str | None = strawberry.field(name="_lt", default=UNSET)
    lte: str | None = strawberry.field(name="_lte", default=UNSET)
    in_: list[str] | None = strawberry.field(name="_in", default=UNSET)
    nin: list[str] | None = strawberry.field(name="_nin", default=UNSET)
    like: str | None = strawberry.field(name="_like", default=UNSET)
    nlike: str | None = strawberry.field(name="_nlike", default=UNSET)
    ilike: str | None = strawberry.field(name="_ilike", default=UNSET)
    nilike: str | None = strawberry.field(name="_nilike", default=UNSET)
    iregex: str | None = strawberry.field(name="_iregex", default=UNSET)
    similar: str | None = strawberry.field(name="_similar", default=UNSET)
    nsimilar: str | None = strawberry.field(name="_nsimilar", default=UNSET)
    is_null: bool | None = strawberry.field(name="_is_null", default=UNSET)


@strawberry.input(name="Int_comparison_exp")
class IntComparison:
    eq: int | None = strawberry.field(name="_eq", default=UNSET)
    neq: int | None = strawberry.field(name="_neq", default=UNSET)
    gt: int | None = strawberry.field(name="_gt", default=UNSET)
    gte: int | None = strawberry.field(name="_gte", default=UNSET)
    lt: int | None = strawberry.field(name="_lt", default=UNSET)
    lte: int | None = strawberry.field(name="_lte", default=UNSET)
    in_: list[int] | None = strawberry.field(name="_in", default=UNSET)
    nin: list[int] | None = strawberry.field(name="_nin", default=UNSET)
    is_null: bool | None = strawberry.field(name="_is_null", default=UNSET)


@strawberry.input(name="BigInt_comparison_exp")
class BigIntComparison:
    eq: BigInt | None = strawberry.field(name="_eq", default=UNSET)
    neq: BigInt | None = strawberry.field(name="_neq", default=UNSET)
    gt: BigInt | None = strawberry.field(name="_gt", default=UNSET)
    gte: BigInt | None = strawberry.field(name="_gte", default=UNSET)
    lt: BigInt | None = strawberry.field(name="_lt", default=UNSET)
    lte: BigInt | None = strawberry.field(name="_lte", default=UNSET)
    in_: list[BigInt] | None = strawberry.field(name="_in", default=UNSET)
    nin: list[BigInt] | None = strawberry.field(name="_nin", default=UNSET)
    is_null: bool | None = strawberry.field(name="_is_null", default=UNSET)


@strawberry.input(name="Float_comparison_exp")
class FloatComparison:
    eq: float | None = strawberry.field(name="_eq", default=UNSET)
    neq: float | None = strawberry.field(name="_neq", default=UNSET)
    gt: float | None = strawberry.field(name="_gt", default=UNSET)
    gte: float | None = strawberry.field(name="_gte", default=UNSET)
    lt: float | None = strawberry.field(name="_lt", default=UNSET)
    lte: float | None = strawberry.field(name="_lte", default=UNSET)
    in_: list[float] | None = strawberry.field(name="_in", default=UNSET)
    nin: list[float] | None = strawberry.field(name="_nin", default=UNSET)
    is_null: bool | None = strawberry.field(name="_is_null", default=UNSET)


@strawberry.input(name="Decimal_comparison_exp")
class DecimalComparison:
    """Exact fixed-point comparison for ``DecimalField`` columns.

    Same operator set as the other numeric comparisons, but the operands are
    strawberry ``Decimal`` scalars — exact strings on the wire — so a
    high-precision money/quantity value round-trips without the double-rounding
    a ``Float`` operand would introduce (``inputs`` maps ``decimal.Decimal``
    here, not to :class:`FloatComparison`).
    """

    eq: decimal.Decimal | None = strawberry.field(name="_eq", default=UNSET)
    neq: decimal.Decimal | None = strawberry.field(name="_neq", default=UNSET)
    gt: decimal.Decimal | None = strawberry.field(name="_gt", default=UNSET)
    gte: decimal.Decimal | None = strawberry.field(name="_gte", default=UNSET)
    lt: decimal.Decimal | None = strawberry.field(name="_lt", default=UNSET)
    lte: decimal.Decimal | None = strawberry.field(name="_lte", default=UNSET)
    in_: list[decimal.Decimal] | None = strawberry.field(
        name="_in", default=UNSET
    )
    nin: list[decimal.Decimal] | None = strawberry.field(
        name="_nin", default=UNSET
    )
    is_null: bool | None = strawberry.field(name="_is_null", default=UNSET)


@strawberry.input(name="Boolean_comparison_exp")
class BooleanComparison:
    eq: bool | None = strawberry.field(name="_eq", default=UNSET)
    neq: bool | None = strawberry.field(name="_neq", default=UNSET)
    is_null: bool | None = strawberry.field(name="_is_null", default=UNSET)


@strawberry.input(name="DateTime_comparison_exp")
class DateTimeComparison:
    eq: datetime.datetime | None = strawberry.field(name="_eq", default=UNSET)
    neq: datetime.datetime | None = strawberry.field(
        name="_neq", default=UNSET
    )
    gt: datetime.datetime | None = strawberry.field(name="_gt", default=UNSET)
    gte: datetime.datetime | None = strawberry.field(
        name="_gte", default=UNSET
    )
    lt: datetime.datetime | None = strawberry.field(name="_lt", default=UNSET)
    lte: datetime.datetime | None = strawberry.field(
        name="_lte", default=UNSET
    )
    in_: list[datetime.datetime] | None = strawberry.field(
        name="_in", default=UNSET
    )
    nin: list[datetime.datetime] | None = strawberry.field(
        name="_nin", default=UNSET
    )
    is_null: bool | None = strawberry.field(name="_is_null", default=UNSET)


@strawberry.input(name="Date_comparison_exp")
class DateComparison:
    eq: datetime.date | None = strawberry.field(name="_eq", default=UNSET)
    neq: datetime.date | None = strawberry.field(name="_neq", default=UNSET)
    gt: datetime.date | None = strawberry.field(name="_gt", default=UNSET)
    gte: datetime.date | None = strawberry.field(name="_gte", default=UNSET)
    lt: datetime.date | None = strawberry.field(name="_lt", default=UNSET)
    lte: datetime.date | None = strawberry.field(name="_lte", default=UNSET)
    in_: list[datetime.date] | None = strawberry.field(
        name="_in", default=UNSET
    )
    nin: list[datetime.date] | None = strawberry.field(
        name="_nin", default=UNSET
    )
    is_null: bool | None = strawberry.field(name="_is_null", default=UNSET)


@strawberry.input(name="Time_comparison_exp")
class TimeComparison:
    eq: datetime.time | None = strawberry.field(name="_eq", default=UNSET)
    neq: datetime.time | None = strawberry.field(name="_neq", default=UNSET)
    gt: datetime.time | None = strawberry.field(name="_gt", default=UNSET)
    gte: datetime.time | None = strawberry.field(name="_gte", default=UNSET)
    lt: datetime.time | None = strawberry.field(name="_lt", default=UNSET)
    lte: datetime.time | None = strawberry.field(name="_lte", default=UNSET)
    in_: list[datetime.time] | None = strawberry.field(
        name="_in", default=UNSET
    )
    nin: list[datetime.time] | None = strawberry.field(
        name="_nin", default=UNSET
    )
    is_null: bool | None = strawberry.field(name="_is_null", default=UNSET)


@strawberry.input(name="JSON_comparison_exp")
class JSONComparison:
    eq: JSON | None = strawberry.field(name="_eq", default=UNSET)
    neq: JSON | None = strawberry.field(name="_neq", default=UNSET)
    contains: JSON | None = strawberry.field(name="_contains", default=UNSET)
    is_null: bool | None = strawberry.field(name="_is_null", default=UNSET)


@strawberry.input(name="ID_comparison_exp")
class IDComparison:
    """Comparison for the public ``id`` column.

    The pk surface is GraphQL ``String`` (see ``AGENTS.md`` — refine's
    ``idType`` declares the id variable type verbatim, never ``ID``), so the
    operand fields are typed ``str``. A consumer whose ``id`` is an opaque sqid
    decodes the value before the ORM lookup (see ``filtering``); for a raw-pk
    project the value passes straight through.
    """

    eq: str | None = strawberry.field(name="_eq", default=UNSET)
    neq: str | None = strawberry.field(name="_neq", default=UNSET)
    in_: list[str] | None = strawberry.field(name="_in", default=UNSET)
    nin: list[str] | None = strawberry.field(name="_nin", default=UNSET)
    is_null: bool | None = strawberry.field(name="_is_null", default=UNSET)


@strawberry.input(name="_comparison_exp")
class EnumComparison[EnumT: Enum]:
    """Comparison for a choices column, over the column's own GraphQL enum.

    Strawberry puts the enum's name in front: ``EnumComparison[NoteStatus]`` is
    ``NoteStatus_comparison_exp``. An enum has no order or text pattern, so
    only equality, membership and null apply.
    """

    eq: EnumT | None = strawberry.field(name="_eq", default=UNSET)
    neq: EnumT | None = strawberry.field(name="_neq", default=UNSET)
    in_: list[EnumT] | None = strawberry.field(name="_in", default=UNSET)
    nin: list[EnumT] | None = strawberry.field(name="_nin", default=UNSET)
    is_null: bool | None = strawberry.field(name="_is_null", default=UNSET)
