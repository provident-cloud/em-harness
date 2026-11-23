"""Refuse commits that carry instance data or identifying text into the engine repo.

Two layers:
- Generic patterns (credentials, IDs, workspace URLs, home paths, real email
  addresses, forbidden paths). These run everywhere, including CI.
- Instance rules, kept in the instance home because the lists themselves are sensitive:
    config/denylist.txt   blocking. One rule per line:
                            plain text  whole word, case-insensitive
                            cs:<text>   whole word, case-sensitive
                            re:<regex>  Python regex, case-sensitive
    config/watchlist.txt  same syntax, but findings are warnings, not failures.
                          For terms that are also ordinary words.
    config/identity.allow the owner's own name, handles and emails. Allowed in
                          IDENTITY_FILES and as commit author; nowhere else.

A line containing `leakcheck: allow` is skipped. Use it sparingly, for pattern
definitions like the ones below.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

ALLOW_MARK = "leakcheck: allow"

FORBIDDEN_DIRS = ("state", "data", "memory", "instance", "private", "store")
FORBIDDEN_SUFFIXES = (".duckdb", ".duckdb.wal", ".sqlite", ".db")
JSONL_ALLOWED_UNDER = "tests/fixtures/"
IDENTITY_FILES = ("LICENSE", "pyproject.toml", "COMMIT_MSG")
_EXAMPLE = r"(?!(?:example|acme|your-?workspace|<)[\w>-]*)"  # placeholders are fine

PATTERNS: dict[str, re.Pattern[str]] = {
    "1password-ref": re.compile(r"\bop://(?!vault/item\b)[^\s'\"`]+"),  # leakcheck: allow
    "slack-token": re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),  # leakcheck: allow
    "slack-id": re.compile(r"\b(?:[CDGU]0[A-Z0-9]{7,10}|G(?=[A-Z0-9]{0,9}\d)[A-Z0-9]{8,10})\b"),  # leakcheck: allow
    "github-token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),  # leakcheck: allow
    "aws-key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),  # leakcheck: allow
    "home-path": re.compile(r"/(?:Users|home)/(?!alice\b|you\b|me\b|user\b)[a-z][\w.-]*/"),  # leakcheck: allow
    "email": re.compile(r"\b[\w.+-]+@(?!example\.(?:com|org|net)\b|users\.noreply\.github\.com\b)[A-Za-z0-9-]+\.[A-Za-z0-9.-]+\b"),  # leakcheck: allow
    "workspace-url": re.compile(  # leakcheck: allow
        rf"\b(?:{_EXAMPLE}[\w-]+\.slack\.com|(?<![\w.-])linear\.app/{_EXAMPLE}[\w-]+|{_EXAMPLE}[\w-]+\.atlassian\.net"  # leakcheck: allow
        r"|docs\.google\.com/\w+/d/[\w-]{20,}|p\.datadoghq\.\w+/sb/)"  # leakcheck: allow
    ),
}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int  # 0 for path-level findings
    rule: str
    detail: str
    warn: bool = False

    def __str__(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        tag = "warn" if self.warn else "block"
        return f"{where}: [{tag}] {self.rule}: {self.detail}"


@dataclass
class Rules:
    deny: list[str] = field(default_factory=list)
    watch: list[str] = field(default_factory=list)
    identity: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.deny or self.watch)


def _read_lines(path: Path | None) -> list[str]:
    if path is None or not path.exists():
        return []
    out = []
    for raw in path.read_text().splitlines():
        t = raw.strip()
        if t and not t.startswith("#"):
            out.append(t)
    return out


load_denylist = _read_lines  # kept for callers that only need the raw list


def load_rules(config_dir: Path) -> Rules:
    return Rules(
        deny=_read_lines(config_dir / "denylist.txt"),
        watch=_read_lines(config_dir / "watchlist.txt"),
        identity=_read_lines(config_dir / "identity.allow"),
    )


def compile_terms(terms: list[str]) -> list[re.Pattern[str]]:
    """Turn rule lines into patterns: plain (ci, whole word), cs:, re:."""
    plain, cs, out = [], [], []
    for t in terms:
        if t.startswith("re:"):
            out.append(re.compile(t[3:]))
        elif t.startswith("cs:"):
            cs.append(t[3:])
        else:
            plain.append(t)

    def alt(words: list[str]) -> str:
        return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))

    if plain:
        out.append(re.compile(rf"(?<![\w])(?:{alt(plain)})(?![\w])", re.IGNORECASE))
    if cs:
        out.append(re.compile(rf"(?<![\w])(?:{alt(cs)})(?![\w])"))
    return out


class Checker:
    def __init__(self, rules: Rules | list[str] | None = None):
        if rules is None:
            rules = Rules()
        elif isinstance(rules, (list, tuple)):
            rules = Rules(deny=list(rules))
        self.rules = rules
        self.deny = compile_terms(rules.deny)
        self.watch = compile_terms(rules.watch)
        ident = sorted(rules.identity, key=len, reverse=True)
        self.identity = re.compile("|".join(re.escape(i) for i in ident), re.IGNORECASE) if ident else None

    def check_text(self, path: str, text: str) -> list[Finding]:
        identity_ok = Path(path).name in IDENTITY_FILES
        out: list[Finding] = []
        for n, line in enumerate(text.splitlines(), 1):
            if ALLOW_MARK in line:
                continue
            if identity_ok and self.identity is not None:
                line = self.identity.sub("", line)
            for rule, pat in PATTERNS.items():
                m = pat.search(line)
                if m:
                    out.append(Finding(path, n, rule, m.group(0)))
            for pat in self.deny:
                m = pat.search(line)
                if m:
                    out.append(Finding(path, n, "denylist", m.group(0)))
                    break
            for pat in self.watch:
                m = pat.search(line)
                if m:
                    out.append(Finding(path, n, "watchlist", m.group(0), warn=True))
                    break
        return out

    def check_identity(self, who: str) -> bool:
        """True if an author/committer string is made only of allowed identity parts."""
        if self.identity is None:
            return False
        rest = self.identity.sub("", who)
        return re.sub(r"[\s<>]", "", rest) == ""


def check_path(path: str) -> list[Finding]:
    parts = Path(path).parts
    out = []
    for d in FORBIDDEN_DIRS:
        if d in parts[:-1]:
            out.append(Finding(path, 0, "forbidden-dir", f"'{d}/' holds instance data"))
    if path.endswith(FORBIDDEN_SUFFIXES):
        out.append(Finding(path, 0, "forbidden-file", "database files belong in the instance store"))
    if path.endswith(".jsonl") and not path.startswith(JSONL_ALLOWED_UNDER):
        out.append(Finding(path, 0, "forbidden-file", f"JSONL outside {JSONL_ALLOWED_UNDER}"))
    return out


def check_text(path: str, text: str, terms: list[str] | Rules = ()) -> list[Finding]:
    return Checker(terms if isinstance(terms, Rules) else list(terms)).check_text(path, text)


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def scan(repo: Path, *, staged: bool, terms: list[str] | Rules) -> list[Finding]:
    """Tracked files (or the staged index) of a work tree."""
    checker = Checker(terms)
    if staged:
        paths = _git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z", cwd=repo).split("\0")
    else:
        paths = _git("ls-files", "-z", cwd=repo).split("\0")
    findings: list[Finding] = []
    for p in filter(None, paths):
        findings += check_path(p)
        try:
            text = _git("show", f":{p}", cwd=repo) if staged else (repo / p).read_text()
        except (UnicodeDecodeError, subprocess.CalledProcessError, FileNotFoundError):
            continue  # binary or vanished; the path rules above still applied
        findings += checker.check_text(p, text)
    return findings


def scan_dir(root: Path, terms: list[str] | Rules) -> list[Finding]:
    """Any directory, git or not. Used to test a denylist's recall against a source tree."""
    checker = Checker(terms)
    skip = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache"}
    findings: list[Finding] = []
    for f in sorted(root.rglob("*")):
        if not f.is_file() or skip & set(f.relative_to(root).parts):
            continue
        try:
            text = f.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        findings += checker.check_text(str(f.relative_to(root)), text)
    return findings


def scan_message(text: str, terms: list[str] | Rules) -> list[Finding]:
    body = "\n".join(l for l in text.splitlines() if not l.startswith("#"))
    return Checker(terms).check_text("COMMIT_MSG", body)


def scan_history(repo: Path, terms: list[str] | Rules) -> list[Finding]:
    """Every blob reachable from any ref, every commit message, author, and ref name."""
    checker = Checker(terms)
    findings: list[Finding] = []
    seen: set[str] = set()
    for line in _git("rev-list", "--objects", "--all", cwd=repo).splitlines():
        sha, _, path = line.partition(" ")
        if not path or sha in seen:
            continue
        if _git("cat-file", "-t", sha, cwd=repo).strip() != "blob":
            continue
        seen.add(sha)
        findings += check_path(path)
        try:
            text = _git("cat-file", "-p", sha, cwd=repo)
        except (UnicodeDecodeError, subprocess.CalledProcessError):
            continue
        findings += [Finding(f"{f.path}@{sha[:8]}", f.line, f.rule, f.detail, f.warn)
                     for f in checker.check_text(path, text)]
    log = _git("log", "--all", "--format=%H%x1f%an <%ae>%x1f%cn <%ce>%x1f%B%x1e", cwd=repo)
    for rec in filter(None, (r.strip("\n") for r in log.split("\x1e"))):
        sha, author, committer, body = rec.split("\x1f", 3)
        for who in {author, committer}:
            if not checker.check_identity(who):
                findings.append(Finding(f"commit {sha[:8]}", 0, "identity", who))
        findings += [Finding(f"commit {sha[:8]}", f.line, f.rule, f.detail, f.warn)
                     for f in checker.check_text("COMMIT_MSG", body)]
    for ref in _git("for-each-ref", "--format=%(refname)", cwd=repo).splitlines():
        findings += [Finding("ref", 0, f.rule, ref, f.warn) for f in checker.check_text("ref", ref)]
    return findings
