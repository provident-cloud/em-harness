import subprocess
from types import SimpleNamespace

import pytest

from em_harness import secrets

OP_REF = "op://vault/item/field"


@pytest.fixture(autouse=True)
def fake_proc(monkeypatch):
    """Replace subprocess.run with a scripted fake; no real commands ever run."""
    calls = []
    script = []

    def run(argv, **kw):
        calls.append(argv)
        step = script.pop(0) if script else (0, "default", "")
        if isinstance(step, BaseException):
            raise step
        code, out, err = step
        return SimpleNamespace(returncode=code, stdout=out, stderr=err)

    sleeps = []
    monkeypatch.setattr(secrets, "_run", run)
    monkeypatch.setattr(secrets, "_sleep", sleeps.append)
    secrets.clear_cache()
    yield SimpleNamespace(calls=calls, script=script, sleeps=sleeps)
    secrets.clear_cache()


def test_env(monkeypatch):
    monkeypatch.setenv("EMH_TEST_TOKEN", "abc")
    assert secrets.resolve("env:EMH_TEST_TOKEN") == "abc"


def test_env_missing_names_var_and_label(monkeypatch):
    monkeypatch.delenv("EMH_TEST_TOKEN", raising=False)
    with pytest.raises(secrets.SecretError, match="EMH_TEST_TOKEN is not set for sources.code.credential"):
        secrets.resolve("env:EMH_TEST_TOKEN", label="sources.code.credential")


@pytest.mark.parametrize("ref", ["plain-value", "ftp:thing", "env:", "cmd:  "])
def test_bad_references(ref):
    with pytest.raises(secrets.SecretError):
        secrets.resolve(ref)


def test_cmd_cached_per_process(fake_proc):
    fake_proc.script.append((0, "tok\n", ""))
    assert secrets.resolve("cmd:print-token") == "tok"
    assert secrets.resolve("cmd:print-token") == "tok"
    assert fake_proc.calls == ["print-token"]


def test_cmd_retries_once_then_fails(fake_proc):
    fake_proc.script += [(1, "", "boom"), (1, "", "boom again")]
    with pytest.raises(secrets.SecretError, match="boom again"):
        secrets.resolve("cmd:flaky")
    assert len(fake_proc.calls) == 2 and fake_proc.sleeps == [1.0]


def test_cmd_retry_recovers(fake_proc):
    fake_proc.script += [(1, "", "transient"), (0, "ok", "")]
    assert secrets.resolve("cmd:flaky") == "ok"


def test_op_both_spellings(fake_proc):
    fake_proc.script += [(0, "s1", ""), (0, "s2", "")]
    assert secrets.resolve(OP_REF) == "s1"
    assert secrets.resolve("op:" + OP_REF + "2") == "s2"
    assert fake_proc.calls == [["op", "read", OP_REF], ["op", "read", OP_REF + "2"]]


def test_op_locked_gives_unlock_hint(fake_proc):
    fake_proc.script += [(1, "", "[ERROR] account is not signed in")] * 5
    with pytest.raises(secrets.SecretError, match="unlock your password manager") as e:
        secrets.resolve(OP_REF, label="sources.chat.credential")
    assert OP_REF not in str(e.value)  # the reference body never reaches a message
    assert fake_proc.sleeps == list(secrets.OP_BACKOFF_S)


def test_op_recovers_after_prompt(fake_proc):
    fake_proc.script += [(1, "", "authorization prompt dismissed"), (0, "s", "")]
    assert secrets.resolve(OP_REF) == "s"


def test_timeout_is_retried(fake_proc):
    fake_proc.script += [subprocess.TimeoutExpired("op", 20), (0, "s", "")]
    assert secrets.resolve(OP_REF) == "s"


def test_keychain(fake_proc):
    fake_proc.script.append((0, "kc-secret\n", ""))
    assert secrets.resolve("keychain:em-harness/pager") == "kc-secret"
    assert fake_proc.calls == [["security", "find-generic-password", "-s", "em-harness", "-a", "pager", "-w"]]


def test_keychain_needs_service_and_account():
    with pytest.raises(secrets.SecretError, match="keychain:<service>/<account>"):
        secrets.resolve("keychain:only-service")


def test_missing_binary(fake_proc):
    fake_proc.script.append(FileNotFoundError(2, "No such file", "op"))
    with pytest.raises(secrets.SecretError, match="command not found: op"):
        secrets.resolve(OP_REF)


def test_warm_up_dedupes(fake_proc, monkeypatch):
    monkeypatch.setenv("EMH_TEST_TOKEN", "x")
    fake_proc.script.append((0, "s", ""))
    assert secrets.warm_up([OP_REF, OP_REF, "env:EMH_TEST_TOKEN"]) == 2
    assert len(fake_proc.calls) == 1
