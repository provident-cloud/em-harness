import pytest

from em_harness.collectors.http import (GraphQLError, HttpClient, HttpError, PaginationLimit, TransportError,
                                        graphql_pages, link_pages, next_link, paginate, Response)

from http_fake import FakeTransport, Steps, transport_error


@pytest.fixture
def sleeps():
    return []


def client(fake, sleeps, **kw):
    return HttpClient("https://api.example.com", transport=fake, sleep=sleeps.append, **kw)


def test_retries_503_then_succeeds(sleeps):
    fake = FakeTransport()
    fake.add("GET", "/x", Steps([(503, {}), (503, {}), {"ok": 1}]))
    assert client(fake, sleeps).get("/x") == {"ok": 1}
    assert sleeps == [2.0, 4.0]


def test_gives_up_after_attempts_with_exponential_backoff(sleeps):
    fake = FakeTransport()
    fake.add("GET", "/x", (502, {"message": "bad gateway"}))
    with pytest.raises(HttpError) as e:
        client(fake, sleeps).get("/x", params={"q": "secret search"})
    assert e.value.status == 502
    assert "secret" not in str(e.value)  # query strings stay out of messages
    assert sleeps == [2.0, 4.0, 8.0]
    assert len(fake.seen) == 4


def test_connection_errors_and_timeouts_are_retried(sleeps):
    fake = FakeTransport()
    fake.add("GET", "/x", Steps([transport_error(), transport_error("timed out"), {"ok": 1}]))
    assert client(fake, sleeps).get("/x") == {"ok": 1}
    fake2 = FakeTransport()
    fake2.add("GET", "/x", transport_error())
    with pytest.raises(TransportError):
        client(fake2, sleeps).get("/x")


def test_retry_after_is_honored_and_capped(sleeps):
    fake = FakeTransport()
    fake.add("GET", "/x", Steps([(429, {}, {"Retry-After": "7"}), (429, {}, {"Retry-After": "600"}), {"ok": 1}]))
    assert client(fake, sleeps, retry_after_cap=60).get("/x") == {"ok": 1}
    assert sleeps == [7.0, 60.0]


def test_403_with_retry_after_is_a_rate_limit(sleeps):
    fake = FakeTransport()
    fake.add("GET", "/x", Steps([(403, {}, {"Retry-After": "3"}), {"ok": 1}]))
    assert client(fake, sleeps).get("/x") == {"ok": 1}
    fake2 = FakeTransport()
    fake2.add("GET", "/x", (403, {"message": "forbidden"}))
    with pytest.raises(HttpError):
        client(fake2, sleeps).get("/x")
    assert len(fake2.seen) == 1


def test_client_errors_are_not_retried(sleeps):
    fake = FakeTransport()
    fake.add("GET", "/x", (404, {"message": "nope"}))
    with pytest.raises(HttpError) as e:
        client(fake, sleeps).get("/x")
    assert e.value.status == 404 and len(fake.seen) == 1 and sleeps == []


def test_graphql_errors_body_is_not_retried(sleeps):
    fake = FakeTransport()
    fake.add("POST", "/graphql", {"errors": [{"message": "Cannot query field"}]})
    c = HttpClient("https://api.example.com/graphql", transport=fake, sleep=sleeps.append)
    with pytest.raises(GraphQLError):
        c.graphql("query { x }")
    assert len(fake.seen) == 1


def test_mutation_is_sent_exactly_once(sleeps):
    fake = FakeTransport()
    fake.add("POST", "/graphql", (503, {}))
    c = HttpClient("https://api.example.com/graphql", transport=fake, sleep=sleeps.append)
    with pytest.raises(HttpError):
        c.graphql("  mutation { doThing }")
    assert len(fake.seen) == 1
    fake2 = FakeTransport()
    fake2.add("POST", "/graphql", transport_error())
    c2 = HttpClient("https://api.example.com/graphql", transport=fake2, sleep=sleeps.append)
    with pytest.raises(TransportError):
        c2.graphql("mutation { doThing }")
    assert len(fake2.seen) == 1


def test_params_repeat_lists_and_drop_none(sleeps):
    fake = FakeTransport()
    fake.add("GET", "/x", {})
    client(fake, sleeps).get("/x", params=[("ids[]", "a"), ("ids[]", "b"), ("skip", None), ("flag", True)])
    seen = fake.seen[0]
    assert seen.query == {"ids[]": ["a", "b"], "flag": ["true"]}
    client(fake, sleeps).get("/x", params={"states": ["open", "closed"]})
    assert fake.seen[1].query == {"states": ["open", "closed"]}


def test_pacing_spaces_calls(sleeps):
    fake = FakeTransport()
    fake.add("GET", "/x", {})
    t = [100.0]
    c = HttpClient("https://api.example.com", transport=fake, sleep=sleeps.append,
                   min_interval=1.0, monotonic=lambda: t[0])
    c.get("/x")
    t[0] += 0.25
    c.get("/x")
    assert sleeps == [0.75]


def test_next_link_and_link_pages(sleeps):
    r = Response(200, {"link": '<https://api.example.com/x?page=2>; rel="next", <https://api.example.com/x?page=9>; rel="last"'}, b"[]")
    assert next_link(r) == "https://api.example.com/x?page=2"
    assert next_link(Response(200, {}, b"[]")) is None
    fake = FakeTransport()
    fake.add("GET", "/x", lambda s: (200, [2], {}) if s.q("page") == "2" else
             (200, [1], {"Link": '<https://api.example.com/x?page=2>; rel="next"'}))
    assert link_pages(client(fake, sleeps), "/x", params={"per_page": 1}) == [1, 2]


def test_paginate_refuses_to_clip():
    assert paginate(lambda tok: ([tok or 0], (tok or 0) + 1 if (tok or 0) < 2 else None)) == [0, 1, 2]
    with pytest.raises(PaginationLimit):
        paginate(lambda tok: ([1], "more"), max_pages=3)


def test_graphql_pages(sleeps):
    fake = FakeTransport()
    def page(seen):
        after = seen.json["variables"]["after"]
        if after is None:
            return {"data": {"things": {"pageInfo": {"hasNextPage": True, "endCursor": "c1"}, "nodes": [1, 2]}}}
        return {"data": {"things": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [3]}}}
    fake.add("POST", "/graphql", page)
    c = HttpClient("https://api.example.com/graphql", transport=fake, sleep=sleeps.append)
    assert graphql_pages(c, "query($after: String) { things }", {}, lambda d: d["things"]) == [1, 2, 3]
