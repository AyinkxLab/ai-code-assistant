"""Call-time plugin capability assertions (#407).

Capability checks now require an enabled installation whose grant list also
contains the capability, so each case seeds one.
"""

from app.models import CapabilityGrant, Plugin, PluginInstallation, Workspace
from app.services.plugins import PluginRegistry

PLUGIN_ID = "plugin-a"
CAPABILITY = "project:read"


def _workspace(db, make_user, slug):
    user = make_user(username=slug, email=f"{slug}@example.test")
    workspace = Workspace(user_id=user.id, name=slug.title(), slug=slug)
    db.session.add(workspace)
    db.session.flush()
    return workspace


def _install(db, workspace, *, granted=True, enabled=True):
    db.session.add(
        Plugin(
            id=PLUGIN_ID,
            name="Plugin A",
            version="1.0.0",
            entry_point="plugin_a:Plugin",
        )
    )
    db.session.flush()
    db.session.add(
        PluginInstallation(
            plugin_id=PLUGIN_ID,
            workspace_id=workspace.id,
            enabled=enabled,
            granted_capabilities=[CAPABILITY] if granted else [],
        )
    )
    if granted:
        db.session.add(
            CapabilityGrant(
                plugin_id=PLUGIN_ID,
                workspace_id=workspace.id,
                capability=CAPABILITY,
            )
        )
    db.session.commit()


def _dispatch(registry, calls, workspace_id=None, capability=CAPABILITY):
    registry.dispatch(
        "project.created",
        {},
        workspace_id=workspace_id,
        required_capability=capability,
    )
    return calls


class TestCallTimeCapabilities:
    def test_missing_grant_is_refused(self, db, make_user):
        workspace = _workspace(db, make_user, "no-grant")
        _install(db, workspace, granted=False)
        registry = PluginRegistry()
        calls = []
        registry.subscribe(PLUGIN_ID, "project.created", lambda **_: calls.append(1))
        assert _dispatch(registry, calls, workspace_id=workspace.id) == []

    def test_granted_capability_runs_handler(self, db, make_user):
        workspace = _workspace(db, make_user, "granted")
        _install(db, workspace)
        registry = PluginRegistry()
        calls = []
        registry.subscribe(PLUGIN_ID, "project.created", lambda **_: calls.append(1))
        assert _dispatch(registry, calls, workspace_id=workspace.id) == [1]

    def test_disabled_installation_is_refused(self, db, make_user):
        workspace = _workspace(db, make_user, "disabled")
        _install(db, workspace, enabled=False)
        registry = PluginRegistry()
        calls = []
        registry.subscribe(PLUGIN_ID, "project.created", lambda **_: calls.append(1))
        assert _dispatch(registry, calls, workspace_id=workspace.id) == []

    def test_wrong_workspace_is_refused(self, db, make_user):
        installed_in = _workspace(db, make_user, "installed")
        other = _workspace(db, make_user, "other")
        _install(db, installed_in)
        registry = PluginRegistry()
        calls = []
        registry.subscribe(PLUGIN_ID, "project.created", lambda **_: calls.append(1))
        assert _dispatch(registry, calls, workspace_id=other.id) == []

    def test_missing_workspace_fails_closed(self, db, make_user):
        workspace = _workspace(db, make_user, "no-workspace")
        _install(db, workspace)
        registry = PluginRegistry()
        calls = []
        registry.subscribe(PLUGIN_ID, "project.created", lambda **_: calls.append(1))
        registry.dispatch("project.created", {}, required_capability=CAPABILITY)
        assert calls == []
