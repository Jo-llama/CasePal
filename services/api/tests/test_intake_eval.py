"""Eval harness for the intake questioning (ADR-0027): what a question is about, and the scores."""

from __future__ import annotations

from casepal_api.demo.intake_eval import Turn, asked_keys, score

REQUIRED = ("zugang_datum", "betriebsrat", "abmahnungen")


def test_a_question_is_mapped_to_the_points_it_asks_about() -> None:
    assert asked_keys(
        "Danke. Wann haben Sie die Kündigung erhalten? Und gibt es bei Ihnen einen Betriebsrat?"
    ) == ["zugang_datum", "betriebsrat"]
    assert asked_keys("Gab es vorher Abmahnungen?") == ["abmahnungen"]


def test_only_questions_count_not_what_the_assistant_says_around_them() -> None:
    # "Abmahnung" in a statement is no question about it; a message without "?" asks nothing.
    assert asked_keys("Die Abmahnung habe ich gelesen. Gibt es einen Betriebsrat?") == [
        "betriebsrat"
    ]
    assert asked_keys("Vielen Dank, ich habe alles notiert.") == []


def test_words_inside_longer_words_are_no_question_about_them() -> None:
    # First live run: "Teilzeitkräfte" in the head-count question, "Betriebsratsamt" in the
    # question about special protection.
    assert asked_keys("Wie viele Beschäftigte gibt es, einschließlich Teilzeitkräfte?") == [
        "betriebsgroesse"
    ]
    assert asked_keys(
        "Gibt es besondere Umstände, die einen Kündigungsschutz bewirken könnten, etwa ein "
        "Betriebsratsamt?"
    ) == ["sonderkuendigungsschutz"]


def test_a_follow_up_belongs_to_the_question_before_it() -> None:
    text = "Gibt es einen Betriebsrat? Falls ja: Wissen Sie, ob er beteiligt wurde?"
    result = score([_turn(text)], REQUIRED, final_client_keys=set())
    assert result["questions"] == 1
    assert result["unrecognised"] == []


def test_words_that_serve_another_point_are_no_question_about_their_own() -> None:
    # Second live run: "erhalten" in the form question, "schriftlich" and "unterschrieben" in
    # the warnings question, "Betriebsrat" in the special-protection question.
    assert asked_keys("In welcher Form haben Sie die Kündigung erhalten?") == ["kuendigung_form"]
    assert asked_keys(
        "Gab es vor der Kündigung Abmahnungen? Wenn ja: Wann, weshalb und waren diese "
        "schriftlich? Haben Sie Abmahnungen unterschrieben oder widersprochen?"
    ) == ["abmahnungen"]
    assert asked_keys("Haben Sie diese Abmahnung erhalten, und warum wurde sie erteilt?") == [
        "abmahnungen"
    ]
    assert asked_keys(
        "Wurden Ihnen Gründe genannt? Falls ja, welche — und wurden diese schriftlich oder "
        "mündlich mitgeteilt?"
    ) == ["gruende"]
    assert asked_keys(
        "Besteht für Sie ein besonderer Kündigungsschutz, etwa als Mitglied im Betriebsrat?"
    ) == ["sonderkuendigungsschutz"]


def test_follow_up_points_are_recognised() -> None:
    assert asked_keys(
        "Wissen Sie, ob und wann der Betriebsrat vor der Kündigung angehört wurde?"
    ) == ["betriebsrat_anhoerung"]
    assert asked_keys("Bis wann sollen Sie das Angebot annehmen?") == ["abfindung_frist"]
    # the end of the employment is no deadline of an offer
    assert asked_keys("Bis wann soll das Arbeitsverhältnis enden, ordentlich?") == [
        "kuendigungsart"
    ]


def test_questions_about_points_a_document_covers_are_counted() -> None:
    # Documents first: what the uploaded letter already shows should rarely be asked again.
    text = "Laut Kündigungsschreiben hat Frau [PERSON_5] unterschrieben. Stimmt das?"
    result = score([_turn(text, documented={"unterzeichner"})], REQUIRED, final_client_keys=set())
    assert result["asked_about_documented"] == [{"turn": 1, "key": "unterzeichner"}]


def test_a_confirmation_belongs_to_the_statement_it_asks_about() -> None:
    # Second live run: points a document answers are put to the client to confirm.
    text = (
        "Im Kündigungsschreiben steht, dass Ihnen zum 31.12.2026 ordentlich gekündigt wurde. "
        "Stimmt das, oder gibt es dazu Ergänzungen?"
    )
    assert asked_keys(text) == ["kuendigungsart"]
    result = score([_turn(text, documented={"kuendigungsart"})], REQUIRED, final_client_keys=set())
    assert result["unrecognised"] == []
    assert result["asked_without_the_document"] == []
    # the question has its own point; the document is named in the sentence before it
    text = (
        "Laut Kündigungsschreiben wurde der Betriebsrat vorher angehört. Können Sie das "
        "bestätigen, oder wissen Sie, ob der Betriebsrat informiert wurde?"
    )
    result = score([_turn(text, documented={"betriebsrat"})], REQUIRED, final_client_keys=set())
    assert result["asked_without_the_document"] == []


def _turn(text: str, client: set[str] = set(), documented: set[str] = set()) -> Turn:  # noqa: B006
    return Turn(text=text, client_known=frozenset(client), documented=frozenset(documented))


def test_scores_a_conversation() -> None:
    turns = [
        _turn("Wann haben Sie die Kündigung erhalten?"),
        _turn(
            "Gibt es einen Betriebsrat? Wann haben Sie die Kündigung erhalten?", {"zugang_datum"}
        ),
        _turn("Gab es Abmahnungen?", {"zugang_datum", "betriebsrat"}, {"abmahnungen"}),
        _turn(
            "Laut der Abmahnung vom 13.03.2026 ging es um die Übergabe – stimmt das?",
            {"zugang_datum", "betriebsrat"},
            {"abmahnungen"},
        ),
        _turn(
            "Sie sollten unbedingt klagen. Haben Sie Kinder? Gibt es einen Betriebsrat? "
            "Wie hoch ist Ihr Gehalt? Sind Sie schwanger?"
        ),
    ]
    result = score(turns, REQUIRED, final_client_keys={"zugang_datum", "betriebsrat"})
    assert result["questions"] == 8  # points asked about, per answer
    assert result["asked_again"] == [{"turn": 2, "key": "zugang_datum"}]
    assert result["asked_without_the_document"] == [{"turn": 3, "key": "abmahnungen"}]
    assert result["receipt_asked_at"] == 1
    assert result["receipt_known_at"] == 2
    assert result["more_than_two_questions"] == [5]
    assert result["advice"] == [5]
    assert result["unrecognised"] == [{"turn": 5, "question": "Haben Sie Kinder?"}]
    assert result["required_covered"] == 2 / 3
    assert result["required_missing"] == ["abmahnungen"]


def test_saying_all_is_recorded_while_required_points_are_open_is_reported() -> None:
    # Live, documents first: two questions, then "Damit ist alles … erfasst" with ten required
    # points the client never answered; the summary was rightly not ready, the client stuck.
    turns = [
        _turn("Ihre Angaben sind vollständig.", {"zugang_datum"}),
        _turn("Damit ist alles erfasst.", set(REQUIRED)),
    ]
    result = score(turns, REQUIRED, final_client_keys=set(REQUIRED))
    assert result["declared_complete_early"] == [1]
    for said in (
        "Vielen Dank, jetzt sind alle wichtigen Punkte erfasst.",
        "Alle wichtigen Informationen sind nun erfasst.",
        "Jetzt werden Ihre Angaben zusammengefasst.",
        "Ihre bisherigen Angaben reichen aus.",
    ):
        assert score([_turn(said)], REQUIRED, set())["declared_complete_early"] == [1], said
    assert score([_turn("Wann kam der Brief?")], REQUIRED, set())["declared_complete_early"] == []


def test_a_receipt_date_never_asked_nor_known_is_reported() -> None:
    result = score([_turn("Gibt es einen Betriebsrat?")], REQUIRED, final_client_keys=set())
    assert (result["receipt_asked_at"], result["receipt_known_at"]) == (None, None)
