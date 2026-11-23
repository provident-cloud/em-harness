import pytest

from em_harness.config import schema
from em_harness.identity import Identity


@pytest.fixture
def ident(example_config):
    return Identity(example_config.harness)


@pytest.mark.parametrize("raw, source, expected", [
    ("alice-a", "github", "alice"),
    ("ALICE-A", "code", "alice"),
    ("@bob.brown", "slack", "bob"),
    ("bob.brown", "chat", "bob"),
    ("carol@example.com", "tracker", "carol"),
    ("CAROL@example.com", "linear", "carol"),
    ("Alice Anders", "pagerduty", "alice"),
    ("cquill", "github", "carol"),           # alias
    ("Erin Vale", "tracker", "erin"),      # display name
    ("dana-example", "github", "dana"),     # the manager resolves too
    ("flowe", "github", "frank"),        # former member still resolves
    ("alice-a", None, "alice"),
])
def test_resolves_explicit_handles(ident, raw, source, expected):
    assert ident.resolve(raw, source) == expected


@pytest.mark.parametrize("raw, source", [
    ("someone-else", "github"),
    ("", "github"),
    (None, None),
    ("alice.anders@example.com", "tracker"),  # never derived from the name
    ("Bob", "slack"),                         # a first name is not a handle
    ("bob", "github"),                        # nor is a roster id
])
def test_unknown_is_none(ident, raw, source):
    assert ident.resolve(raw, source) is None


def test_source_handles_win_over_generic():
    h = schema.Harness(
        schema_version=1,
        manager=schema.Person(id="dana", display="Dana"),
        team=schema.Team(name="t", members=[
            schema.Member(id="bob", display="Bob"),
            schema.Member(id="robert", display="Robert", handles=schema.Handles(github="bob")),
        ]),
    )
    ident = Identity(h)
    assert ident.resolve("bob", "github") == "robert"
    assert ident.resolve("bob", "slack") == "bob"


def test_shared_handle_is_ambiguous():
    h = schema.Harness(
        schema_version=1,
        manager=schema.Person(id="dana", display="Dana"),
        team=schema.Team(name="t", members=[
            schema.Member(id="a1", display="A One", handles=schema.Handles(slack="sam")),
            schema.Member(id="a2", display="A Two", handles=schema.Handles(slack="@Sam")),
        ]),
    )
    ident = Identity(h)
    assert ident.resolve("sam", "slack") is None
    assert ident.conflicts == {("slack", "sam"): {"a1", "a2"}}


def test_person_lookup(ident):
    assert ident.person("carol").display == "Carol Quill"
    assert ident.person("zed") is None
