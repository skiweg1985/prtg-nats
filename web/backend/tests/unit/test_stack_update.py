"""Which version is where, and what the interface is allowed to conclude.

The three versions - running, checkout, remote - are easy to collapse into one
"is there an update" boolean, and every way of doing that is wrong in a way
that shows an operator something untrue. These tests pin the two cases that
matter: a repository that cannot be reached must never read as up to date, and
an image built without a version stamp must not be compared to anything.
"""

from __future__ import annotations

import base64
from pathlib import Path

from app.core.config import Settings
from app.services.stack_update import (
    StackUpdateService,
    _parse_probe,
    installed_release_note,
    installed_version,
    release_notes,
)

state = StackUpdateService.state


def test_up_to_date_when_all_three_agree() -> None:
    assert (
        state(running="abc", checkout="abc", remote="abc", reachable=True) == "current"
    )


def test_a_newer_branch_is_an_available_update() -> None:
    assert (
        state(running="abc", checkout="abc", remote="def", reachable=True)
        == "update_available"
    )


def test_a_pulled_but_unbuilt_checkout_is_its_own_state() -> None:
    """`git pull` without a rebuild. The stack still runs the old code.

    Reporting this as "up to date" because the checkout matches the branch is
    the failure this state exists to prevent - the operator would be told they
    are current while running something else entirely.
    """
    assert (
        state(running="abc", checkout="def", remote="def", reachable=True)
        == "rebuild_pending"
    )


def test_an_unreachable_repository_never_reads_as_up_to_date() -> None:
    """A deploy key that stopped working must not look like good news.

    Without this an installation would sit on an old version and report itself
    current for as long as nobody looked at the log.
    """
    assert (
        state(running="abc", checkout="abc", remote="", reachable=False)
        == "unreachable"
    )


def test_an_unstamped_image_admits_it_does_not_know() -> None:
    """Built without GIT_COMMIT - by hand, or by an older compose file.

    Nothing can be said about the running code, so the state says so. Note
    what it is *not* saying: the branch is level with the checkout here, and
    that part is known.
    """
    assert state(running="", checkout="abc", remote="abc", reachable=True) == "unknown"


def test_a_missing_stamp_does_not_hide_an_available_update() -> None:
    """The regression a real installation found.

    The first version answered "unknown" the moment the stamp was missing and
    stopped there, so an operator whose branch had moved on was told the
    version was unknown and offered nothing - the one thing they could have
    acted on was the thing being withheld.

    A missing stamp makes exactly one statement uncertain: that the running
    code is behind the checkout. Whether the branch has moved is a comparison
    between two things that are both known, and it does not need the stamp.
    """
    assert (
        state(running="", checkout="abc", remote="def", reachable=True)
        == "update_available"
    )


def test_an_update_is_offered_even_when_a_rebuild_is_also_due() -> None:
    """Both true at once, and the update is the more useful answer.

    It fetches, moves the checkout and rebuilds, so it resolves the pending
    rebuild on the way. Reporting rebuild_pending here would send an operator
    to the console to build a version that is already out of date.
    """
    assert (
        state(running="old", checkout="mid", remote="new", reachable=True)
        == "update_available"
    )


def test_the_probe_object_is_found_among_the_warnings() -> None:
    """stdout and stderr arrive interleaved through the container log.

    The updater warns about an unpinned host key on stderr, and that warning
    lands in the same stream as the JSON. Parsing the whole text would fail on
    exactly the installations that have not pinned a key yet.
    """
    output = (
        "updater: no pinned host key at /srv/.../git_known_hosts; "
        "the connection is unauthenticated\n"
        '{"branch":"dev","head":"aaa","dirty":false,"remote_head":"bbb",'
        '"behind":2,"ahead":0,"reachable":true,"error":"","commits":[]}\n'
    )
    result = _parse_probe(output, fallback_branch="main")
    assert result.branch == "dev"
    assert result.head == "aaa"
    assert result.remote_head == "bbb"
    assert result.reachable is True


def test_output_without_any_object_is_a_failure_not_an_empty_reading() -> None:
    """A container that died before writing anything.

    An empty ProbeResult with reachable=True would be indistinguishable from a
    healthy installation with no updates, so the parse insists on the opposite.
    """
    result = _parse_probe(
        "updater: /srv/checkout is not a git checkout\n", fallback_branch="main"
    )
    assert result.reachable is False
    assert "not a git checkout" in result.error


def test_no_branch_configured_means_the_checkout_decides(tmp_path: Path) -> None:
    """The default that a real installation caught.

    A fixed "main" looked like the careful choice - follow what was
    configured, not what somebody moved the checkout to. On an installation
    tracking dev it produced "the branch main does not exist on origin" on the
    very first look, for an installation that was entirely up to date, and the
    page said unreachable when nothing was wrong.

    Empty now means the checkout decides, and the updater is asked without a
    branch argument at all rather than with an empty one - which would have it
    look up a branch called "" and fail in exactly the same misleading way.
    """
    assert Settings(project_dir=tmp_path).update_branch == ""


def test_the_probe_falls_back_to_the_checkouts_own_branch() -> None:
    """With no branch asked for, what the updater reports is what counts."""
    output = (
        '{"branch":"dev","head":"aaa","dirty":false,"remote_head":"bbb",'
        '"behind":1,"ahead":0,"reachable":true,"error":"","commits":[]}'
    )
    result = _parse_probe(output, fallback_branch="HEAD")
    assert result.branch == "dev"


CHANGELOG = """# Changes in prtg-nats

How versions are numbered is described elsewhere.

## 0.3.0 - minor release (2027-02-01)

A new page.

- First change.

## 0.2.1 - patch release (2027-01-15)

- A fix.

## 0.2.0 - minor release (2027-01-10)

- The installed one.

## 0.1.0 - pilot release (2026-12-14)

- Long ago.
"""


def test_describe_output_names_the_release_it_sits_on() -> None:
    """Tag, commits past it, hash and dirty mark - only the tag counts."""
    assert installed_version("v0.2.0") == "0.2.0"
    assert installed_version("v0.2.0-3-gabc1234") == "0.2.0"
    assert installed_version("v0.2.0-dev.1-3-gabc1234-dirty") == "0.2.0-dev.1"
    assert installed_version("v0.2.0-dev.1") == "0.2.0-dev.1"
    assert installed_version("") == ""


def test_the_notes_are_the_sections_above_the_installed_version() -> None:
    notes = release_notes(CHANGELOG, installed="0.2.0")
    assert [note.version for note in notes] == ["0.3.0", "0.2.1"]
    assert notes[0].title == "0.3.0 - minor release (2027-02-01)"
    assert notes[0].body == "A new page.\n\n- First change."


def test_level_with_the_newest_section_there_is_nothing_to_tell() -> None:
    """An installation on dev past the last release moves to unreleased
    commits. Repeating the notes of what it already runs would be wrong."""
    assert release_notes(CHANGELOG, installed="0.3.0") == []


def test_a_version_the_changelog_does_not_name_yields_nothing() -> None:
    """Another branch's history, not news about this installation."""
    assert release_notes(CHANGELOG, installed="9.9.9") == []


def test_without_any_installed_version_the_whole_changelog_is_shown() -> None:
    notes = release_notes(CHANGELOG, installed="")
    assert [note.version for note in notes] == ["0.3.0", "0.2.1", "0.2.0", "0.1.0"]
    assert notes[-1].body == "- Long ago."


def test_the_changelog_arrives_encoded_and_is_decoded() -> None:
    """Base64 on the wire, because escaping would flatten the line breaks."""
    encoded = base64.b64encode(CHANGELOG.encode()).decode()
    output = (
        '{"branch":"dev","head":"aaa","dirty":false,"remote_head":"bbb",'
        '"behind":1,"ahead":0,"reachable":true,"error":"","commits":[],'
        f'"checkout_version":"0.2.0","changelog":"{encoded}"}}'
    )
    result = _parse_probe(output, fallback_branch="HEAD")
    assert result.changelog == CHANGELOG
    assert result.checkout_version == "0.2.0"


def test_a_probe_from_an_older_updater_has_no_changelog() -> None:
    """The first check after an update still runs the old updater image."""
    output = (
        '{"branch":"dev","head":"aaa","dirty":false,"remote_head":"bbb",'
        '"behind":1,"ahead":0,"reachable":true,"error":"","commits":[]}'
    )
    result = _parse_probe(output, fallback_branch="HEAD")
    assert result.changelog == ""
    assert result.checkout_version == ""


def test_the_installed_version_has_its_own_section_to_show() -> None:
    note = installed_release_note(CHANGELOG, installed="0.2.0")
    assert note is not None
    assert note.title == "0.2.0 - minor release (2027-01-10)"
    assert note.body == "- The installed one."


def test_the_newest_section_is_found_too() -> None:
    note = installed_release_note(CHANGELOG, installed="0.3.0")
    assert note is not None
    assert note.body == "A new page.\n\n- First change."


def test_an_unnamed_or_unknown_version_has_no_section() -> None:
    assert installed_release_note(CHANGELOG, installed="9.9.9") is None
    assert installed_release_note(CHANGELOG, installed="") is None
