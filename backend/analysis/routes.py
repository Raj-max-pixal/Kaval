"""Analysis endpoints. Each one checks the case owner, writes an audit row, and
returns exactly what the tool function returns."""

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi import Path as PathParam
from pydantic import BaseModel, Field

from backend.analysis import calls, graph, links, profile, timeline, transfers
from backend.analysis.rules import RULES
from backend.audit import log_audit_event
from backend.auth.sessions import IoUser
from backend.cases.routes import OwnCase
from backend.db.database import Db
from backend.db.models import AuditAction
from backend.errors import api_error
from backend.ingestion.parsers import RowError, phone

router = APIRouter(tags=["analysis"])
Result = dict[str, Any]


def analysed_case(request: Request, case: OwnCase, user: IoUser, db: Db) -> int:
    """Owner checked, use of the tool audited (its name only, never its input)."""
    log_audit_event(db, AuditAction.CASE_ACCESS, actor=user, case_id=case.id,
                    details={"op": request.scope["route"].name.upper()})
    db.commit()
    return case.id


CaseId = Annotated[int, Depends(analysed_case)]
Limit = Annotated[int, Query(ge=1, le=100)]


def _phone(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return phone(value.strip(), any_party=True)
    except RowError:
        raise api_error(422, "INVALID_PHONE", "This is not a valid phone number.") from None


# --- Calls -------------------------------------------------------------------
@router.get("/cases/{case_id}/analysis/top-contacts")
def top_contacts(case_id: CaseId, db: Db, limit: Limit = 5) -> Result:
    return calls.top_contacts(db, case_id, limit)


@router.get("/cases/{case_id}/analysis/busiest-days")
def busiest_days(case_id: CaseId, db: Db, limit: Limit = 5) -> Result:
    return calls.busiest_days(db, case_id, limit)


@router.get("/cases/{case_id}/analysis/night-calls")
def night_calls(case_id: CaseId, db: Db,
                start_hour: Annotated[int, Query(ge=0, le=23)] = RULES.night_start_hour,
                end_hour: Annotated[int, Query(ge=0, le=24)] = RULES.night_end_hour) -> Result:
    if start_hour == end_hour:
        raise api_error(422, "SAME_HOURS", "Start and end hour must differ.")
    return calls.night_calls(db, case_id, start_hour, end_hour)


@router.get("/cases/{case_id}/analysis/first-last-calls")
def first_last_calls(case_id: CaseId, db: Db, contact: str | None = None) -> Result:
    return calls.first_last_calls(db, case_id, _phone(contact))


@router.get("/cases/{case_id}/analysis/unique-vs-repeat")
def unique_vs_repeat_contacts(case_id: CaseId, db: Db) -> Result:
    return calls.unique_vs_repeat_contacts(db, case_id)


@router.get("/cases/{case_id}/analysis/activity-spikes")
def activity_spikes(case_id: CaseId, db: Db) -> Result:
    return calls.activity_spikes(db, case_id)


@router.get("/cases/{case_id}/analysis/call-forwarding")
def call_forwarding(case_id: CaseId, db: Db) -> Result:
    return calls.call_forwarding_indicators(db, case_id)


# --- Money -------------------------------------------------------------------
@router.get("/cases/{case_id}/analysis/rapid-transfers")
def rapid_transfers(case_id: CaseId, db: Db,
                    window_minutes: Annotated[int, Query(ge=1, le=1440)] = RULES.rapid_window_minutes
                    ) -> Result:
    return transfers.rapid_transfers(db, case_id, window_minutes)


@router.get("/cases/{case_id}/analysis/round-amounts")
def round_amounts(case_id: CaseId, db: Db) -> Result:
    return transfers.round_amount_transfers(db, case_id)


# --- Profile, Call-to-Cash, timeline -----------------------------------------
@router.get("/cases/{case_id}/analysis/profile")
def suspect_profile(case_id: CaseId, db: Db,
                    entity: Annotated[str, Query(min_length=3, max_length=100)]) -> Result:
    return profile.suspect_profile(db, case_id, entity)


@router.get("/cases/{case_id}/analysis/call-to-cash")
def call_to_cash(case_id: CaseId, db: Db,
                 window_minutes: Annotated[int, Query(ge=1, le=120)] = RULES.call_window_minutes) -> Result:
    return timeline.call_to_cash(db, case_id, window_minutes)


@router.get("/cases/{case_id}/timeline")
def case_timeline(case_id: CaseId, db: Db, date_from: date | None = None, date_to: date | None = None,
                  kind: Annotated[list[Literal["TRANSACTION", "CALL", "IP_SESSION"]] | None, Query()] = None,
                  phone: str | None = None, matched_only: bool = False, cursor: str | None = None,
                  limit: Annotated[int, Query(ge=1, le=2000)] = 500) -> Result:
    return timeline.timeline(db, case_id, date_from=date_from, date_to=date_to,
                             kinds=tuple(kind or timeline.KINDS), phone=_phone(phone),
                             matched_only=matched_only, cursor=cursor, limit=limit)


# --- Identity links ----------------------------------------------------------
class Notes(BaseModel):
    notes: str | None = Field(default=None, max_length=2000, pattern=r"^[^\x00]*$")


class NewLink(Notes):
    phone_number: str = Field(max_length=30)
    bank_account: str | None = Field(default=None, max_length=50, pattern=r"^[^\x00]*$")
    upi_id: str | None = Field(default=None, max_length=300, pattern=r"^[^\x00]*$")


LinkId = Annotated[int, PathParam(ge=1, le=2**63 - 1)]


@router.get("/cases/{case_id}/links")
def identity_links(case_id: CaseId, db: Db) -> Result:
    return links.list_links(db, case_id)


@router.post("/cases/{case_id}/links/suggest")
def suggest_links(case: OwnCase, user: IoUser, db: Db) -> Result:
    """Runs by itself after every parse; needed only for older cases."""
    links.suggest_links(db, case.id, user)
    return links.list_links(db, case.id)


@router.post("/cases/{case_id}/links", status_code=201)
def add_link(body: NewLink, case: OwnCase, user: IoUser, db: Db) -> Result:
    links.add_link(db, case.id, user, body.phone_number, body.bank_account, body.upi_id, body.notes)
    return links.list_links(db, case.id)


@router.post("/cases/{case_id}/links/{link_id}/confirm")
def confirm_link(link_id: LinkId, body: Notes, case: OwnCase, user: IoUser, db: Db) -> Result:
    links.confirm_link(db, case.id, link_id, user, body.notes)
    return links.list_links(db, case.id)


@router.post("/cases/{case_id}/links/{link_id}/reject")
def reject_link(link_id: LinkId, case: OwnCase, user: IoUser, db: Db) -> Result:
    links.reject_link(db, case.id, link_id, user)
    return links.list_links(db, case.id)


# --- Cross-case graph --------------------------------------------------------
@router.get("/graph/cross-case")
def cross_case(user: IoUser, db: Db, include_harmless: bool = False) -> Result:
    """Only this officer's own cases are ever read."""
    log_audit_event(db, AuditAction.CASE_ACCESS, actor=user, details={"op": "CROSS_CASE_GRAPH"})
    db.commit()
    return graph.cross_case_graph(db, user.id, include_harmless)
