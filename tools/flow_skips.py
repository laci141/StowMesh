"""Write app/test/flow_skips.txt: the combinations of the systematic flows where an action is not offered.

    python -m tools.flow_skips

Runs the flows (tools.app_gate.FLOWS and the flows in the simulator files) on the phone and on the Zebra screen with FLOW_SKIPS_RECORD=1
and writes every printed skip, sorted. Review the diff: a new line means a button is no longer offered somewhere
(review v17 S6). Without the record mode an undeclared skip fails its test.
"""
import os
import re
import subprocess
import sys

from tools.app_gate import APP, FLOWS, FLUTTER, SCREENS, SIMULATORS

OUT = APP / "test" / "flow_skips.txt"
TESTS = (*FLOWS, *(f for _, f in SIMULATORS))   # the simulators carry flows of their screens too
LINE = re.compile(r"FLOW-SKIP (.+?)\s*$")


def record(screen):
    env = {**os.environ, "FLOW_SKIPS_RECORD": "1", "MONKEY_SCREEN": screen, "MONKEY_SEEDS": "1"}
    r = subprocess.run([FLUTTER, "test", "--name", "^flow", *TESTS], cwd=APP, env=env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        sys.exit(f"flows on {screen} failed:\n{r.stdout[-4000:]}")
    return {m.group(1) for line in r.stdout.splitlines() if (m := LINE.search(line))}


def main():
    skips = set()
    for screen in SCREENS:
        skips |= record(screen)
    OUT.write_text("# Not offered in a systematic flow (python -m tools.flow_skips; review v17 S6): flow | state | "
                   "action [| zebra]\n" + "".join(f"{s}\n" for s in sorted(skips)), encoding="utf-8", newline="\n")
    print(f"{len(skips)} skips -> {OUT}")


if __name__ == "__main__":
    main()
