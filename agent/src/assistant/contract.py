"""Entradas e respostas das tools, como em docs/contrato-das-tools.md.

Cada seção de audiência é um tipo próprio, derivado de ForCustomer ou de
ForManager. Quem redige a fala para a cliente recebe só ForCustomer, então
misturar as audiências passa a ser erro de tipo, e não só de convenção.

Os modelos recusam campos que não conhecem: um campo novo no servidor quebra
a validação aqui, em vez de passar despercebido sem classificação.
"""

from datetime import date
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, Strict, StringConstraints

type CaseID = Annotated[str, StringConstraints(pattern=r"^case_[A-Za-z0-9]{1,32}$")]
type CustomerID = Annotated[str, StringConstraints(pattern=r"^cus_[A-Za-z0-9]{1,32}$")]
type PaymentID = Annotated[str, StringConstraints(pattern=r"^pay_[A-Za-z0-9]{1,32}$")]
type PassageID = Annotated[str, StringConstraints(pattern=r"^gdn_[A-Za-z0-9]{1,32}$")]
# Strict: um valor em centavos que chegue como texto ou fração é erro de
# contrato, não algo a converter em silêncio.
type Cents = Annotated[int, Strict(), Field(ge=0)]
type PaymentStatus = Literal["held", "released", "cancelled", "returned"]
type CaseResolution = Literal["payment_kept", "payment_cancelled", "no_decision"]
# Notas do gerente: audiência gerente, limite do schema do servidor.
type CaseNotes = Annotated[str, StringConstraints(min_length=1, max_length=2000)]
# Limites do schema de search_guidance no servidor.
type GuidanceQuery = Annotated[str, StringConstraints(min_length=3, max_length=300)]
type GuidanceLimit = Annotated[int, Field(ge=1, le=8)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ForCustomer(_Model):
    """Base das seções que podem ser ditas à cliente."""


class ForManager(_Model):
    """Base das seções só para o gerente. Nunca vão à cliente."""


class Message(_Model):
    author: Literal["customer", "app"]
    sent_at: AwareDatetime
    text: str


class HandoffForCustomer(ForCustomer):
    messages: tuple[Message, ...]


class HandoffForManager(ForManager):
    status: Literal["open", "closed"]
    opened_at: AwareDatetime
    customer_id: CustomerID
    payment_id: PaymentID


class Handoff(_Model):
    """Saída de get_handoff: o caso encaminhado pelo app."""

    id: CaseID
    for_customer: HandoffForCustomer
    for_manager: HandoffForManager


class CaseSummaryForManager(ForManager):
    status: Literal["open", "closed"]
    opened_at: AwareDatetime
    customer_name: str
    amount_cents: Cents


class CaseSummary(_Model):
    """Item de list_cases. Não tem for_customer: a fila é do gerente."""

    id: CaseID
    for_manager: CaseSummaryForManager


class CaseList(_Model):
    """Saída de list_cases, do caso encaminhado há mais tempo para o mais recente."""

    cases: tuple[CaseSummary, ...]


class CustomerForCustomer(ForCustomer):
    name: str
    account_status: Literal["active", "blocked"]


class CustomerForManager(ForManager):
    segment: str
    customer_since: date


class Customer(_Model):
    """Saída de get_customer."""

    id: CustomerID
    for_customer: CustomerForCustomer
    for_manager: CustomerForManager


class PaymentForCustomer(ForCustomer):
    amount_cents: Cents
    recipient_name: str
    paid_at: AwareDatetime
    status_label: str
    review_deadline: AwareDatetime | None = None


class PaymentForManager(ForManager):
    status: PaymentStatus
    hold_reason: str | None = None


class Payment(_Model):
    """Saída de get_payment e item de list_recent_payments."""

    id: PaymentID
    for_customer: PaymentForCustomer
    for_manager: PaymentForManager


class RecentPayments(_Model):
    """Saída de list_recent_payments, da mais recente para a mais antiga."""

    customer_id: CustomerID
    payments: tuple[Payment, ...]


class CancelResult(_Model):
    """Saída de cancel_held_payment. Uma recusa é resultado, não erro."""

    outcome: Literal["cancelled", "not_held", "over_limit", "case_closed", "not_in_case"]
    current_status: PaymentStatus
    replayed: bool


class RecordResult(_Model):
    """Saída de record_case."""

    outcome: Literal["recorded", "case_closed"]
    replayed: bool


class Passage(_Model):
    id: PassageID
    title: str
    text: str
    rank: Annotated[int, Strict(), Field(ge=1)]


class GuidanceForCustomer(ForCustomer):
    passages: tuple[Passage, ...]


class GuidanceForManager(ForManager):
    passages: tuple[Passage, ...]


class Guidance(_Model):
    """Saída de search_guidance. Sem trecho relevante, found é False e as listas vêm vazias."""

    found: bool
    for_customer: GuidanceForCustomer
    for_manager: GuidanceForManager
