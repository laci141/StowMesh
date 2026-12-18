"""The flow graphs in docs/flows match the scanner app: every stage, button and question of a screen is in its graph,
and every one drawn is in the code. Conventions: docs/flows/README.md."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FLOWS = ROOT / "docs" / "flows"
SCREENS = ROOT / "app" / "lib" / "screens"

# work screens with a stage enum whose graph is not drawn yet
NOT_DRAWN = {"cart_run.dart", "merge.dart", "receive_free.dart"}

BLOCK = re.compile(r"<!-- code: (\S+)(?: (\w+))? -->\s*```mermaid\n(.*?)```", re.S)
DART_STR = r"'((?:[^'\\$]|\\.|\$\{[^}]*\}|\$\w*)*)'"
KEY = re.compile(r"Key\(\s*(?:" + DART_STR + r"|switch\b[^{]*\{([^}]*)\})\s*\)")
ACTION_ARG = re.compile(r"\bon(?:Pressed|Tap|Selected|Changed|LongPress)\s*:")
ASK = re.compile(r"askYesNo\(\s*t\('([^']+)'")
TRANSITION = re.compile(r"^\s*(\S+)\s*-->\s*(\S+)\s*(?::\s*(.*))?$")
STATE = re.compile(r'^\s*state\s+"([^"]*)"\s+as\s+(\w+)')
KEY_IN_LABEL = re.compile(r"\(([a-z_]+\.[a-z_.*]+(?:\s*,\s*[a-z_]+\.[a-z_.*]+)*)\)")


def _norm(key):
    return re.sub(r"\$\{[^}]*\}|\$\w+", "*", key)


def _call_args(src, pos):
    """The argument list of the call around pos, nested calls blanked: only its own named arguments are left."""
    depth, i = 0, pos
    while i > 0:
        i -= 1
        if src[i] in ")]}":
            depth += 1
        elif src[i] in "([{":
            if depth == 0:
                break
            depth -= 1
    out, depth = [], 0
    for c in src[i:]:
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                break
        out.append(c if depth == 1 else " ")
    return "".join(out)


def code_actions(src):
    """Keys of the widgets a person presses: a Key given as `key:` to a widget with onPressed/onTap/…"""
    found = set()
    for m in KEY.finditer(src):
        if not re.search(r"key:\s*(const\s+)?$", src[max(0, m.start() - 20):m.start()]):
            continue
        if not ACTION_ARG.search(_call_args(src, m.start())):
            continue
        keys = [m.group(1)] if m.group(1) is not None else re.findall(r"=>\s*'([^']+)'", m.group(2))
        found |= {_norm(k) for k in keys}
    return found


def code_questions(src):
    return set(ASK.findall(src))


def code_stages(src, enum):
    m = re.search(rf"enum {enum} \{{([^}}]*)\}}", src)
    assert m, f"enum {enum} not found"
    return {s.strip() for s in m.group(1).split(",") if s.strip()}


def parse_graph(text):
    """States, keys on transitions and keys of questions (states ask_*) of one mermaid stateDiagram."""
    states, actions, questions = set(), set(), set()
    for line in text.replace("#42;", "*").splitlines():  # #42; = "*" (two bare ones make italics in Mermaid)
        if m := STATE.match(line):
            states.add(m.group(2))
            keys = {k.strip() for g in KEY_IN_LABEL.findall(m.group(1)) for k in g.split(",")}
            (questions if m.group(2).startswith("ask_") else actions).update(keys)
        elif m := TRANSITION.match(line):
            states |= {m.group(1), m.group(2)}
            actions |= {k.strip() for g in KEY_IN_LABEL.findall(m.group(3) or "") for k in g.split(",")}
    states.discard("[*]")
    return states, actions, questions


def blocks():
    for md in sorted(p for p in FLOWS.glob("*.md") if p.name != "README.md"):  # README: only an example
        for m in BLOCK.finditer(md.read_text(encoding="utf-8")):
            yield md.name, m.group(1), m.group(2), m.group(3)


def by_code_file():
    files = {}
    for md, code, enum, graph in blocks():
        files.setdefault(code, []).append((md, enum, graph))
    return files


def test_there_are_graphs_for_the_main_flows():
    drawn = {Path(c).name for c in by_code_file()}
    assert {"pick_order.dart", "receive.dart", "putaway.dart", "count.dart", "issue.dart", "loans.dart",
            "returns.dart"} <= drawn


def test_every_work_screen_with_stages_is_drawn():
    with_stages = {p.name for p in SCREENS.glob("*.dart") if re.search(r"^enum \w+Stage\b", p.read_text("utf-8"), re.M)}
    drawn = {Path(c).name for c in by_code_file()}
    assert with_stages - drawn - NOT_DRAWN == set(), "draw the flow in docs/flows (README there)"
    assert NOT_DRAWN & drawn == set(), "drawn now: remove it from NOT_DRAWN"


@pytest.mark.parametrize("code", sorted(by_code_file()))
def test_graph_matches_code(code):
    src = (ROOT / code).read_text(encoding="utf-8")
    actions, questions = set(), set()
    for md, enum, graph in by_code_file()[code]:
        states, a, q = parse_graph(graph)
        actions |= a
        questions |= q
        own = {s for s in states if not s.startswith(("ask_", "scr_"))}
        if enum:
            stages = code_stages(src, enum)
            assert own == stages, (f"{md}: {enum} in the code {sorted(stages)}, in the graph {sorted(own)} — "
                                   f"missing {sorted(stages - own)}, not in the code {sorted(own - stages)}")
        else:
            assert own == set(), f"{md}: a graph without an enum has only scr_* and ask_* states: {sorted(own)}"
    in_code = code_actions(src)
    assert actions == in_code, (f"{code}: buttons not in the graph {sorted(in_code - actions)}, "
                                f"in the graph but not in the code {sorted(actions - in_code)}")
    asked = code_questions(src)
    assert questions == asked, (f"{code}: questions not in the graph {sorted(asked - questions)}, "
                                f"in the graph but not in the code {sorted(questions - asked)}")


def test_the_check_sees_what_it_should():
    src = """
      OutlinedButton(key: const Key('a.go'), onPressed: _go, child: Text('x')),
      ListCard(key: Key('a.row.${r['id']}'), onTap: () => _open(r), child: Text('y')),
      ListCard(key: Key('a.line.$i'), trailing: IconButton(key: Key('a.remove.$i'), onPressed: _rm), child: Text('z')),
      Text('n', key: const Key('a.label')),
      FilledButton(key: Key(switch (mode) { 'x' => 'a.x', _ => 'a.y' }), onPressed: _ok, child: Text('w')),
      final yes = await askYesNo(t('a.sure_q', {'n': 1}));
    """
    assert code_actions(src) == {"a.go", "a.row.*", "a.remove.*", "a.x", "a.y"}
    assert code_questions(src) == {"a.sure_q"}
    states, actions, questions = parse_graph("""stateDiagram-v2
    [*] --> place
    state "Sure? (a.sure_q)" as ask_sure
    place --> item : scan the place
    item --> ask_sure : Go (a.go, a.row.#42;)
    ask_sure --> scr_list : yes
    """)
    assert states == {"place", "item", "ask_sure", "scr_list"}
    assert actions == {"a.go", "a.row.*"}
    assert questions == {"a.sure_q"}
