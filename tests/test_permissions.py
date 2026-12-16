from discord_mcp.permissions import ADMINISTRATOR, ALL, READ, READ_MESSAGE_HISTORY, VIEW_CHANNEL, can_read, channel_permissions

G = "1"


def perms(user="u", roles_of_member=(), roles=None, overwrites=(), owner=None):
    return channel_permissions(
        guild_id=G, owner_id=owner, user_id=user, member_role_ids=roles_of_member,
        roles=roles if roles is not None else {G: str(READ)}, overwrites=overwrites,
    )


def test_everyone_role_applies():
    assert can_read(perms())
    assert not can_read(perms(roles={G: "0"}))


def test_owner_and_admin_get_everything():
    assert perms(owner="u", roles={G: "0"}) == ALL
    assert perms(roles_of_member=["a"], roles={G: "0", "a": str(ADMINISTRATOR)}) == ALL


def test_overwrite_order_everyone_then_roles_then_member():
    ovs = [
        {"id": G, "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)},
        {"id": "a", "type": 0, "allow": str(VIEW_CHANNEL), "deny": "0"},
        {"id": "b", "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)},
    ]
    # role allow beats role deny when both apply (allow is applied after deny)
    assert can_read(perms(roles_of_member=["a", "b"], roles={G: str(READ), "a": "0", "b": "0"}, overwrites=ovs))
    assert not can_read(perms(roles_of_member=["b"], roles={G: str(READ), "b": "0"}, overwrites=ovs))
    member_deny = ovs + [{"id": "u", "type": 1, "allow": "0", "deny": str(VIEW_CHANNEL)}]
    assert not can_read(perms(roles_of_member=["a"], roles={G: str(READ), "a": "0"}, overwrites=member_deny))


def test_member_overwrite_type_must_match():
    # an overwrite with a role type but the user's ID must not apply to the user
    ovs = [{"id": "u", "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)}]
    assert can_read(perms(overwrites=ovs))


def test_needs_both_view_and_history():
    assert not can_read(VIEW_CHANNEL)
    assert not can_read(READ_MESSAGE_HISTORY)
    assert can_read(READ)


def test_malformed_values_grant_nothing():
    assert perms(roles={G: "not-a-number"}) == 0
