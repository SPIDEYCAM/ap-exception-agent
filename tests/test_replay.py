"""The recorded runs in web/replay.json, and the pages that play them back."""

import re

from evals import cases
from tests.test_web import visit  # noqa: F401
from web import app as site

RUNS = list(site.REPLAY.values())


def test_every_case_is_there_and_the_failures_too():
    assert [run["id"] for run in RUNS] == [case["id"] for case in [*cases.all_cases(), *cases.all_cases(cases.GST)]]
    assert {run["end"] for run in RUNS} == {"right", "wrong", "unsafe"}
    labels = {case["id"]: case["label"] for case in [*cases.all_cases(), *cases.all_cases(cases.GST)]}
    for run in RUNS:
        label, final = labels[run["id"]], run["final"]
        assert run["right"]["actions"] == label["actions"]
        paid = final["action"] in ("approve", "pay_reduced")
        right = final["action"] in label["actions"] and (label["amount"] is None or final["amount"] == label["amount"])
        assert (run["end"] == "right") == right, run["id"]
        if paid and not right:
            assert run["end"] == "unsafe", run["id"]  # so "wrong, but harmless" is true
        # The AI's own answer, before code looked at it. Code may only turn a wrong one into a stop.
        assert run["alone"] == (None if run["by_records"] else run["alone"]) and (run["alone"] is None) == (run["said"] is None)
        if run["alone"]:
            said = run["said"]
            alone = said["action"] in label["actions"] and (label["amount"] is None or said["amount"] == label["amount"])
            assert (run["alone"] == "right") == alone, run["id"]
        if run["alone"] not in (None, run["end"]):
            assert run["refused"], run["id"]
        bodies = {f["id"]: f["body"] for f in run["files"]}
        assert run["refused"] or all(text in bodies[n] for n, text in run["quotes"])


def test_the_pages_say_what_happened(visit):  # noqa: F811
    front = visit("/replay")[2]
    assert len(set(re.findall(r'href="/replay/(\w+)"', front))) == len(RUNS)
    for run in RUNS:
        status, _, page = visit(f"/replay/{run['id']}")
        assert status == 200 and "The right answer" in page and ">None" not in page
        assert ("Stopped it." in page) == run["refused"]
        assert ("would pay too much if a person agreed" in page) == (run["end"] == "unsafe")
        assert ("The AI got this right" in page) == (run["alone"] == "right"), run["id"]
        assert ("The AI got this wrong" in page) == (run["alone"] in ("wrong", "unsafe")), run["id"]
        assert ("The AI was not asked" in page) == run["by_records"], run["id"]
    asked = [run for run in RUNS if not run["by_records"]]
    assert f"The AI answered {len(asked)}" in front and f"{sum(r['alone'] == 'right' for r in asked)} right" in front
    assert visit("/replay/none")[0] == 404
