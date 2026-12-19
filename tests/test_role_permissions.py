"""The commands of each role match the approved list docs/role-permissions.txt (review v17 B2): the client list and the
registration of commands both come from one map, so only a list kept apart shows a changed competence."""
from tools.role_permissions import FILE, current, diff, parse


def test_roles_match_the_approved_list():
    changed = diff(parse(FILE.read_text(encoding="utf-8")), current())
    report = "\n".join(f"{role}: added {added or '-'}, removed {removed or '-'}"
                       for role, (added, removed) in changed.items())
    assert not changed, ("competences changed against docs/role-permissions.txt — approve them and write the list "
                         "(python -m tools.role_permissions --write):\n" + report)


def test_diff_names_added_and_removed():
    assert diff({"picker": {"pick", "putaway"}}, {"picker": {"pick", "issue_stock"}, "packer": {"pack"}}) == {
        "packer": (["pack"], []), "picker": (["issue_stock"], ["putaway"])}
