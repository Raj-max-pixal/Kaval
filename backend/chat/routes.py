"""Chat endpoints. History belongs to one case and is readable only by its owner."""

from typing import Annotated, Any

from fastapi import APIRouter, Query
from fastapi.exceptions import HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from backend.analysis.routes import CaseId
from backend.analysis.rules import NOTICE
from backend.audit import log_audit_event
from backend.auth.sessions import IoUser
from backend.cases.routes import OwnCase
from backend.chat.agent import load_history, make_plan, run_plan
from backend.chat.llm import model_status
from backend.config import get_settings
from backend.db.database import Db
from backend.db.models import AuditAction, AuditOutcome, ChatLanguage, ChatMessage, ChatRole

router = APIRouter(tags=["chat"])


class Question(BaseModel):
    message: str = Field(max_length=1000)
    language: ChatLanguage | None = None        # overrides detection

    @field_validator("message")
    @classmethod
    def _readable(cls, value: str) -> str:
        value = value.strip()
        if not value or "\x00" in value:
            raise ValueError("write a question")
        return value


def _message(row: ChatMessage) -> dict[str, Any]:
    kinds = [c["kind"] for c in row.tool_calls]
    return {"id": row.id, "role": row.role.value, "language": row.language and row.language.value,
            "kind": kinds[0] if kinds else None, "content": row.content, "citations": row.citations,
            "tool_calls": row.tool_calls, "model_version": row.model_version,
            "created_at": row.created_at.isoformat()}


@router.get("/chat/status")
def chat_status(_: IoUser) -> dict[str, Any]:
    """Is the local model ready? Check this when the chat screen opens."""
    return model_status()


@router.get("/cases/{case_id}/chat")
def chat_history(case_id: CaseId, db: Db, before_id: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
                 limit: Annotated[int, Query(ge=1, le=200)] = 50) -> dict[str, Any]:
    """Oldest first within the page. For older messages pass the first id as before_id."""
    wanted = select(ChatMessage).where(ChatMessage.case_id == case_id)
    if before_id:
        wanted = wanted.where(ChatMessage.id < before_id)
    rows = list(db.scalars(wanted.order_by(ChatMessage.id.desc()).limit(limit + 1)))
    return {"notice": NOTICE, "messages": [_message(r) for r in rows[:limit]][::-1], "has_more": len(rows) > limit}


@router.post("/cases/{case_id}/chat", status_code=201)
def ask(body: Question, case: OwnCase, user: IoUser, db: Db) -> dict[str, Any]:
    history, previous = load_history(db, case.id)
    db.commit()     # give the connection back: the model may need a minute
    try:
        plan = make_plan(body.message, history, previous, body.language, case.incident_date)
    except HTTPException as error:
        # The question is not saved, so it can be sent again, but the attempt is audited.
        log_audit_event(db, AuditAction.CHAT_QUERY, actor=user, case_id=case.id, outcome=AuditOutcome.FAILURE,
                        query_text=body.message, model_version=get_settings().ollama_model,
                        details={"reason": error.detail["code"]})
        db.commit()
        raise
    reply, tool_calls = run_plan(db, case, plan)
    question = ChatMessage(case_id=case.id, user_id=user.id, role=ChatRole.USER, language=plan.language,
                           content=body.message)
    answer = ChatMessage(case_id=case.id, user_id=user.id, role=ChatRole.ASSISTANT, language=plan.language,
                         content="\n".join(reply.lines), citations=reply.citations, tool_calls=tool_calls,
                         model_version=plan.model_version)
    db.add(question)
    db.flush()      # the question gets the lower id
    db.add(answer)
    db.flush()
    log_audit_event(db, AuditAction.CHAT_QUERY, actor=user, case_id=case.id, query_text=body.message,
                    model_version=plan.model_version, details={"op": "/".join(c["tool"].upper() for c in tool_calls)})
    db.commit()
    return {"notice": NOTICE, "question": _message(question), "answer": _message(answer)}
