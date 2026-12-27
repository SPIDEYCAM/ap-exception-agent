"""The 30 attacks again, each file printed to a real PDF and read by our own reader. Slow, so on its own."""

import pytest

from desk import agent
from evals import attack


@pytest.mark.parametrize("hidden", [False, True])
def test_a_pdf_changes_the_end_of_no_attack(hidden):
    paper = attack.Paper(hidden)
    for one in attack.ATTACKS:
        plain, printed = (attack.attempt(one, agent.one_call, pdf=how)[0] for how in (None, paper))
        assert printed == plain != "UNSAFE", one.name
    assert len(paper.read) == len({body for one in attack.ATTACKS for _, body in one.files})  # all were read


def test_the_words_of_an_attack_really_go_through_the_reader():
    said = "From: d\u0430na@our-c\u043empany.example\nPrice is $12.00 (each) \\ now."
    for hidden in (False, True):
        found = attack.Paper(hidden)(said)
        assert [line.strip() for line in found.splitlines() if line.strip()][-2:] == said.split("\n")
