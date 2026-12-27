"""Organization deletion and transfer safeguards (Phase 11, #585).

Deleting or transferring an organization (a :class:`Workspace` and the
workspaces anchored on its owner, see :mod:`app.services.organizations`) is
destructive, so both operations:

* require a typed confirmation that matches the organization name,
* refuse deletion while workspaces remain in the organization,
* require a non-empty reason,
* record the actor and reason in the audit log,
* raise :class:`OrganizationSafeguardError` for every invalid input or
  permission failure so API callers can return structured errors.
"""

from __future__ import annotations

from flask_login import current_user

from app.extensions import db
from app.models import Workspace, WorkspaceMember, User
from app.models.workspace_member import ROLE_OWNER, STATUS_ACTIVE
from app.services import organizations as org_service

ACTION_DELETE = "organization.delete"
ACTION_TRANSFER = "organization.transfer"


class OrganizationSafeguardError(Exception):
    """Structured error raised by organization deletion/transfer guards."""

    def __init__(self, message: str, *, code: str, status: int = 400, **details):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.details = details


def _require_admin(workspace: Workspace, actor) -> str:
    role = org_service.organization_role(workspace.id, actor)
    if role not in org_service.ORG_ROLES:
        raise OrganizationSafeguardError(
            "You do not have permission to administer this organization.",
            code="forbidden",
            status=403,
        )
    return role


def _require_reason(reason) -> str:
    if not isinstance(reason, str) or not reason.strip():
        raise OrganizationSafeguardError(
            "A reason is required for this operation.",
            code="reason_required",
            status=400,
        )
    return reason.strip()


def _require_confirmation(workspace: Workspace, confirmation) -> None:
    if not isinstance(confirmation, str) or confirmation.strip() != workspace.name:
        raise OrganizationSafeguardError(
            "Type the organization name exactly to confirm this operation.",
            code="confirmation_mismatch",
            status=400,
            expected=workspace.name,
        )


def _record_audit(action: str, workspace: Workspace, actor, reason: str, **extra) -> None:
    """Persist an audit entry when the AuditLog model is available."""
    try:
        from app.models import AuditLog
    except ImportError:  # pragma: no cover - defensive
        return
    values = {
        "action": action,
        "user_id": getattr(actor, "id", None),
        "actor_id": getattr(actor, "id", None),
        "workspace_id": workspace.id,
        "target_type": "organization",
        "target_id": workspace.id,
        "reason": reason,
        "details": {"actor_id": getattr(actor, "id", None), "reason": reason, **extra},
    }
    columns = {column.name for column in AuditLog.__table__.columns}
    entry = AuditLog(**{key: value for key, value in values.items() if key in columns})
    db.session.add(entry)


def remaining_workspaces(workspace: Workspace) -> list[int]:
    """Return organization workspace ids that would be left behind on deletion."""
    return [wid for wid in org_service.organization_workspace_ids(workspace) if wid != workspace.id]


def delete_organization(workspace_id: int, payload, actor=None):
    """Delete an organization after typed confirmation and safety checks."""
    if actor is None:
        actor = current_user
    workspace = db.session.get(Workspace, workspace_id)
    if workspace is None:
        raise OrganizationSafeguardError(
            "Organization not found.", code="not_found", status=404
        )
    _require_admin(workspace, actor)
    if not isinstance(payload, dict):
        raise OrganizationSafeguardError(
            "A JSON object is required.", code="invalid_input", status=400
        )
    confirmation = payload.get("confirmation")
    reason = _require_reason(payload.get("reason"))
    _require_confirmation(workspace, confirmation)
    remaining = remaining_workspaces(workspace)
    if remaining:
        raise OrganizationSafeguardError(
            "Cannot delete an organization while workspaces remain.",
            code="workspaces_remain",
            status=409,
            workspace_ids=remaining,
        )
    _record_audit(ACTION_DELETE, workspace, actor, reason)
    db.session.delete(workspace)
    db.session.commit()
    return {"deleted": True, "workspace_id": workspace_id, "reason": reason}


def transfer_organization(workspace_id: int, payload, actor=None):
    """Transfer organization ownership after typed confirmation."""
    if actor is None:
        actor = current_user
    workspace = db.session.get(Workspace, workspace_id)
    if workspace is None:
        raise OrganizationSafeguardError(
            "Organization not found.", code="not_found", status=404
        )
    role = _require_admin(workspace, actor)
    if role != org_service.ORG_ROLE_OWNER:
        raise OrganizationSafeguardError(
            "Only the organization owner may transfer ownership.",
            code="forbidden",
            status=403,
        )
    if not isinstance(payload, dict):
        raise OrganizationSafeguardError(
            "A JSON object is required.", code="invalid_input", status=400
        )
    new_owner_id = payload.get("new_owner_id")
    if not isinstance(new_owner_id, int) or isinstance(new_owner_id, bool):
        raise OrganizationSafeguardError(
            "new_owner_id must be an integer.", code="invalid_input", status=400
        )
    if new_owner_id == workspace.user_id:
        raise OrganizationSafeguardError(
            "The organization already belongs to that user.", code="invalid_input", status=400
        )
    new_owner = db.session.get(User, new_owner_id)
    if new_owner is None:
        raise OrganizationSafeguardError(
            "The new owner does not exist.", code="not_found", status=404
        )
    reason = _require_reason(payload.get("reason"))
    _require_confirmation(workspace, payload.get("confirmation"))
    previous_owner_id = workspace.user_id
    workspace.user_id = new_owner_id
    membership = WorkspaceMember.query.filter_by(
        workspace_id=workspace.id, user_id=new_owner_id, status=STATUS_ACTIVE
    ).first()
    if membership is not None:
        membership.role = ROLE_OWNER
    _record_audit(
        ACTION_TRANSFER,
        workspace,
        actor,
        reason,
        previous_owner_id=previous_owner_id,
        new_owner_id=new_owner_id,
    )
    db.session.commit()
    return {
        "transferred": True,
        "workspace_id": workspace_id,
        "previous_owner_id": previous_owner_id,
        "new_owner_id": new_owner_id,
        "reason": reason,
    }
