"""Resolve credential references from the config into secret values.

The config never holds a secret, only a reference to one:

    env:VAR                    an environment variable
    cmd:<shell command>        stdout of a command (e.g. `gh auth token`)
    op://vault/item/field      a 1Password reference, read with `op read`
    op:<ref>                   the same, spelled with the scheme prefix
    keychain:<service>/<account>  a macOS keychain item

Values that come from a subprocess are cached for the life of the process, so a
run that needs the same token in five places asks once. Password-manager reads
are retried with a growing pause, because a locked vault usually answers with an
error while it shows an approval prompt, and a person needs a few seconds to
approve it. Call `warm_up()` before a run so that prompt is paid once, up front.

Error messages name the scheme and the caller's label, never the reference body
or any value, so they are safe to log.
"""
from __future__ import annotations

import os
import subprocess
import time
from typing import Iterable

SCHEMES = ("env", "cmd", "op", "keychain")
ATTEMPT_TIMEOUT_S = 20
CMD_RETRY_S = (1.0,)
OP_BACKOFF_S = (1.0, 2.0, 4.0, 8.0)
KEYCHAIN_RETRY_S = (0.5,)

_AUTH_HINTS = ("not signed in", "no active session", "session expired", "authorization",
               "authentication", "locked", "unlock")

# Indirection points for tests.
_run = subprocess.run
_sleep = time.sleep
_cache: dict[str, str] = {}


class SecretError(RuntimeError):
    pass


def clear_cache() -> None:
    _cache.clear()


def parse(ref: str) -> tuple[str, str]:
    """Split a reference into (scheme, body). Raises SecretError on a bad reference."""
    if ref.startswith("op://"):
        return "op", ref
    scheme, sep, body = ref.partition(":")
    if not sep or scheme not in SCHEMES:
        raise SecretError(f"unknown credential scheme in reference (expected one of {', '.join(s + ':' for s in SCHEMES)})")
    if not body.strip():
        raise SecretError(f"empty {scheme}: reference")
    return scheme, body


def _attempts(argv: list[str] | str, *, shell: bool, pauses: tuple[float, ...]) -> tuple[str | None, str]:
    """Run until success or the pauses run out. Returns (stdout or None, last stderr)."""
    last = ""
    for pause in (0.0, *pauses):
        if pause:
            _sleep(pause)
        try:
            res = _run(argv, shell=shell, capture_output=True, text=True, timeout=ATTEMPT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            last = f"timed out after {ATTEMPT_TIMEOUT_S}s"
            continue
        except FileNotFoundError as e:
            return None, f"command not found: {e.filename}"
        if res.returncode == 0:
            out = res.stdout.strip()
            if out:
                return out, ""
            last = "command printed nothing"
            continue
        last = (res.stderr or "").strip()
    return None, last


def _label(label: str | None) -> str:
    return f" for {label}" if label else ""


def _resolve_env(body: str, label: str | None) -> str:
    val = os.environ.get(body)
    if not val:
        raise SecretError(f"environment variable {body} is not set{_label(label)}")
    return val


def _resolve_cmd(body: str, label: str | None) -> str:
    out, err = _attempts(body, shell=True, pauses=CMD_RETRY_S)
    if out is None:
        raise SecretError(f"cmd: reference failed{_label(label)}: {err[:200]}")
    return out


def _resolve_op(body: str, label: str | None) -> str:
    out, err = _attempts(["op", "read", body], shell=False, pauses=OP_BACKOFF_S)
    if out is None:
        hint = ""
        if any(h in err.lower() for h in _AUTH_HINTS):
            hint = " (the password manager looks locked: unlock your password manager or approve its prompt, then re-run)"
        raise SecretError(f"op: reference failed after {len(OP_BACKOFF_S) + 1} attempts{_label(label)}: {err[:200]}{hint}")
    return out


def _resolve_keychain(body: str, label: str | None) -> str:
    service, sep, account = body.partition("/")
    if not sep or not service or not account:
        raise SecretError(f"keychain: reference must be keychain:<service>/<account>{_label(label)}")
    argv = ["security", "find-generic-password", "-s", service, "-a", account, "-w"]
    out, err = _attempts(argv, shell=False, pauses=KEYCHAIN_RETRY_S)
    if out is None:
        raise SecretError(f"keychain: item not readable{_label(label)}: {err[:200]}")
    return out


_RESOLVERS = {"env": _resolve_env, "cmd": _resolve_cmd, "op": _resolve_op, "keychain": _resolve_keychain}


def resolve(ref: str, *, label: str | None = None) -> str:
    """Return the secret a reference points at. `label` (e.g. the config path) only
    improves error messages."""
    scheme, body = parse(ref)
    if scheme == "env":
        return _resolve_env(body, label)  # cheap and may change under a test; never cached
    if ref in _cache:
        return _cache[ref]
    val = _RESOLVERS[scheme](body, label)
    _cache[ref] = val
    return val


def warm_up(refs: Iterable[str]) -> int:
    """Resolve every distinct reference once. Raises on the first that fails."""
    unique = sorted(set(refs))
    for ref in unique:
        resolve(ref)
    return len(unique)
