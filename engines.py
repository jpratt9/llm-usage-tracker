"""The LLMs a pass can run on, and how each one is read and run.

One `Engine` descriptor per CLI says everything that is particular to it: how it
is named, how its usage windows are read, which step runner opens a session and
sends it a skill, the command that runner is given, whether a session of it can
be forked, and whether what it left in its context window has to be read after
the step rather than off its stream. The `Registry` hands those descriptors out
by engine name, so the loop never special-cases a CLI: it looks the engine up
and runs it (see runner.py's run_on_engine), and usage.py looks it up and reads
it. Adding a CLI is a descriptor here, not a branch spread across both.

Three CLIs are built in — Claude (claude_step.py), Codex (codex_step.py) and
Gemini (gemini_step.py) — and the Claude accounts other zsh aliases sign in to
(accounts.py) are engines of their own that run the Claude step runner with the
alias's own command and environment.

A registry is built twice over, from whichever side has what it needs: usage.py
builds one with the readers that ask each CLI for its windows, and the runner
builds one with the commands it runs each CLI by. Neither side needs the other's
half, so each is given on its own and left None where it isn't.
"""

from dataclasses import dataclass, field
from typing import Callable

from accounts import Account, account_label
from claude_step import StepResult
from claude_step import run_step as run_claude_step
from codex_step import run_step as run_codex_step
from gemini_step import run_step as run_gemini_step

CLAUDE = "claude"
CODEX = "codex"
GEMINI = "gemini"
# The CLIs that stand in for the Claude logins, after them and in this order.
STANDINS = (CODEX, GEMINI)

# What is fixed about each built-in CLI: its label, the step runner that opens a
# session and sends it a skill, whether a session of it can be forked (only
# Claude's can, see claude_step.py), and whether its context reading comes after
# the step (Codex writes it to a rollout file rather than its stream).
_BUILT_IN = {
    CLAUDE: {"label": "Claude", "run": run_claude_step, "can_fork": True, "reads_context_after": False},
    CODEX: {"label": "Codex", "run": run_codex_step, "can_fork": False, "reads_context_after": True},
    GEMINI: {"label": "Gemini", "run": run_gemini_step, "can_fork": False, "reads_context_after": False},
}


@dataclass(frozen=True)
class Engine:
    """How one CLI is named, read and run. `read` and `run` are each only as
    filled in as the side that built the registry needed (see the module docstring)."""

    name: str
    label: str
    command: str | list[str]
    run: Callable[..., StepResult] | None = None
    read: Callable[[], list[dict]] | None = None
    extra_env: dict[str, str] = field(default_factory=dict)
    can_fork: bool = False
    reads_context_after: bool = False


class Registry:
    """The engines a pass can run on, looked up by name.

    Built with the commands each built-in CLI is run by (the runner's side) and
    the readers each is asked for its windows with (usage.py's side); either is
    left out where that side doesn't have it. `accounts` gives the Claude alias
    accounts live, so one added to ~/.zshrc is an engine without a restart.
    """

    def __init__(self, claude_bin: str | list[str] = CLAUDE, codex_bin: str = CODEX, gemini_bin: str = "agy",
                 accounts: Callable[[], list[Account]] = list,
                 claude_reader: Callable[[], list[dict]] | None = None,
                 account_reader: Callable[[Account], list[dict]] | None = None,
                 read_codex: Callable[[], list[dict]] | None = None,
                 read_gemini: Callable[[], list[dict]] | None = None):
        self.accounts = accounts
        self._command = {CLAUDE: claude_bin, CODEX: codex_bin, GEMINI: gemini_bin}
        self._claude_reader = claude_reader
        self._account_reader = account_reader
        self._read = {CLAUDE: claude_reader, CODEX: read_codex, GEMINI: read_gemini}

    def account(self, name: str) -> Account | None:
        """The alias account an engine names; None for the built-in CLIs and for
        a name no alias defines anymore."""
        if name in _BUILT_IN:
            return None
        return next((account for account in self.accounts() if account.name == name), None)

    def label(self, name: str) -> str:
        """How the engine is named where people read it."""
        built_in = _BUILT_IN.get(name)
        return built_in["label"] if built_in else account_label(name)

    def reader(self, name: str) -> Callable[[], list[dict]] | None:
        """How to ask an engine for its usage windows, or None when there is no
        reading it: a built-in CLI no reader was given for, or an alias account
        that is gone or was never configured to read."""
        if name in self._read:
            return self._read[name]
        account = self.account(name)
        if account is None or self._account_reader is None:
            return None
        return lambda: self._account_reader(account)

    def engine(self, name: str | None) -> Engine:
        """The descriptor the loop runs `name` by. A built-in CLI is run as
        itself; an alias account runs the Claude step runner with its own command
        and environment; a name no alias defines anymore falls back to Claude's
        own login, the way an unknown engine always has."""
        name = name or CLAUDE
        built_in = _BUILT_IN.get(name)
        if built_in:
            return Engine(name=name, label=built_in["label"], command=self._command[name], run=built_in["run"],
                          read=self._read.get(name), can_fork=built_in["can_fork"],
                          reads_context_after=built_in["reads_context_after"])
        account = self.account(name)
        if account is None:
            base = _BUILT_IN[CLAUDE]
            return Engine(name=name, label=self.label(name), command=self._command[CLAUDE], run=base["run"],
                          read=self.reader(name), can_fork=base["can_fork"])
        return Engine(name=name, label=account_label(name), command=list(account.argv), run=run_claude_step,
                      read=self.reader(name), extra_env=dict(account.env), can_fork=True)

    def logins(self) -> list[str]:
        """The Claude logins, in the order they are tried: Claude's own, then
        each alias account as ~/.zshrc defines them."""
        return [CLAUDE, *(account.name for account in self.accounts())]

    def standins(self) -> list[str]:
        """The CLIs that stand in for the Claude logins, in order."""
        return list(STANDINS)
