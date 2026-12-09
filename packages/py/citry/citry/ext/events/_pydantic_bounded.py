"""
Check event data and State writes against a Pydantic class with a copy of its validator.

Before a handler runs, Citry checks the call's data against the handler's
``data`` class, and a browser write to a Pydantic State is checked against the
State class. Citry limits the work it spends on data that fails: each list and
dict stops at its first bad item, and a validation stops once it holds too
many errors or has spent its request's work budget.

This module builds, once per Pydantic class, a second validator from the
class's own core schema (the dict that tells pydantic-core how to check the
class). The result is an instance of the same class, built by the same schema,
so values, validators and ``model_fields_set`` behave as with the class's own
validator. The copy differs in these ways:

1. Every collection that has Pydantic's ``fail_fast`` setting stops at its
   first bad item. Inside a wrap validator, which may read every error and
   retry, collections keep reading every item, and each item is counted
   instead. Inside ``Json[...]`` below a wrap validator, only items that
   JSON and Python read alike (numbers, strings, booleans, nulls) can be
   counted one by one, and the text as a whole is counted as it fails,
   before the wrap validator sees its errors. Each extra key of an object
   whose class gives extra keys a type is counted the same way, since
   Pydantic checks them all before the object returns.
2. Every object (model, dataclass, TypedDict) is wrapped in a small Python
   function. When the object fails, the function adds its error count to a
   total for the whole validation, and stops the validation once the total
   passes a limit (1,000 errors, lower when keys or messages are long).
3. Every place where Pydantic can throw errors away and still succeed (a
   union and its members, a default used on error, a custom error, the
   strict attempt of a lax-or-strict pair) is wrapped too, so the errors it
   threw away leave the total again. When such a part passes the limit
   while it runs, only that part fails, with one error, and the node above
   goes on (a union tries its next member). This keeps a valid request
   from being stopped.
4. An object whose class forbids extra keys refuses more than 100 undeclared
   keys with one error, before Pydantic writes an error for each.
5. Where a recursive definition (a named schema that can lead back to
   itself, such as a model that holds a list of itself) may be checked more
   than once for the same value, by the members of a union, a wrap
   validator, or a lax-or-strict pair, each check spends from the request's
   work budget (see ``WorkBudget``), and a check that parses text inside
   one spends for its characters each time it runs (see
   ``_text_spending``). Citry's own check of a plain class or dataclass
   spends the same way for a union inside another union, and a Pydantic
   class it checks there uses a copy whose text checks spend (see
   ``repeated_checks``). The validation stops once the budget, or the
   request's CPU time for checks, is spent. The budget belongs to the
   whole request.
6. Pydantic checks the items of an ``Iterable[...]`` or ``Generator[...]``
   field only when the code that got the value reads them. The copy reads
   them all before it returns (see ``_read_items_now``), so every limit
   above applies to them too, and the class gets an iterator over items
   that are already checked.

When a schema cannot produce many errors at all (no recursion, no extra keys,
a fixed and small worst case), the copy gets only the ``fail_fast`` change and
no wrappers, so a valid request costs what it costs with the class's own
validator.

A ``json`` node (``Json[...]``) hands the schema below it JSON values, and a
strict model there refuses Python objects, so below it the copy keeps
Pydantic's own nodes until a wrap validator, below which pydantic-core passes
Python objects anyway. A State that Citry reads as JSON is read with a copy
built the same way. A definition reached from both kinds of place gets one
copy for each. When a part there could still make many errors (see
``_Schema.unbounded_reason``), Citry refuses the class: when the component
class is defined if it can, and otherwise at the first call.

Pydantic's ``PydanticOmit`` and ``PydanticUseDefault`` signals reach the node
that handles them through every wrapper unchanged (see ``_signal``).

Every check and every build of a copy runs on a check thread, a thread with
a 16 MiB stack that this module starts as needed (see
``run_on_check_thread``), so the limit on how deeply data may nest
(``MAX_CHECK_DEPTH``) does not depend on the stack of the thread that serves
the request.

The copy needs ``SchemaValidator(..., _use_prebuilt=False)``, from Pydantic
2.13.0, so that nested models are rebuilt inside the copy instead of reusing
their own validators.
"""

from __future__ import annotations

import _thread
import contextlib
import contextvars
import functools
import math
import os
import re
import sys
import threading
import time
from collections import OrderedDict, deque
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple, cast
from weakref import WeakKeyDictionary

from citry.util.decimals import REQUEST_DECIMAL_MESSAGE, find_oversized_decimal
from citry.util.logger import logger

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

# Pydantic is optional: without it no class reaches this module.
try:
    import pydantic_core
    from pydantic_core import core_schema as _core_schema
except ImportError:  # pragma: no cover - exercised only without Pydantic installed
    pydantic_core = None  # type: ignore[assignment]
    _core_schema = None  # type: ignore[assignment]


def _choose_cpu_clock() -> Callable[[], float]:
    """
    Return the clock that measures the CPU time a check spends, picking one this platform has.

    The CPU time of the calling thread is the best measure, because an async
    server or a thread pool runs other requests in the same process. Some
    platforms lack it: Pyodide's ``time`` module has no ``thread_time``, and a
    platform may define it but raise ``OSError`` when it is read. The time of
    the whole process comes next, and the wall clock last, so that importing
    Citry never fails over the choice of clock. Both fallbacks also count
    the work of other threads, so they can stop a request sooner, never
    later. Linux, macOS and Windows all have the thread clock.
    """
    for name in ("thread_time", "process_time"):
        clock = getattr(time, name, None)
        if clock is None:
            continue
        # Read it once, since a defined clock may still be unsupported.
        try:
            clock()
        except OSError:
            continue
        return cast("Callable[[], float]", clock)
    return time.perf_counter


################################################
# LIMITS
################################################

# The most errors one validation may keep before Citry stops it. An ordinary
# form never comes near this.
MAX_ERRORS = 1000
# The limit never drops below this, however long the keys are, so a bad
# request with one long key and a few errors still gets its field messages
# instead of the single message.
MIN_ERRORS = 8
# An object that forbids extra keys refuses more undeclared keys than this
# with one error instead of one each.
MAX_EXTRA_KEYS = 100
# The work one request may spend checking values again, in steps (see
# `WorkBudget.spend_on`). Valid recursive data of ordinary depth fits.
WORK_BUDGET = 60_000_000
# The CPU time one request may spend inside Citry's checks, in seconds,
# read before each check that may run again. The steps above are the main
# limit; this one stops a request once its checks that may run again have
# used a fixed amount of CPU time, whatever the steps say.
WORK_SECONDS = 1.0
# The clock behind WORK_SECONDS: the CPU time of the calling thread, or,
# where the platform lacks it, the process's CPU time or the wall clock,
# which also count other threads' work (see `_choose_cpu_clock`). On
# Windows it moves in steps of about 15.6 ms, so a check that runs for less
# than one step can read no time at all, and the time counted for each check
# can be off by up to one step. It is a module-level name so that a test can
# replace it with a clock it moves by hand.
cpu_clock = _choose_cpu_clock()
# How many of Citry's counting wrappers may be checking inside each other:
# each Pydantic model, dataclass, TypedDict and wrap validator a value
# passes through counts one, and so does each union whose members can read
# it. On PyPy every other Python function the copy calls while a nested
# value is still being checked counts one too, and the limit is lower (see
# STACK_SET_BY_RECURSION_LIMIT). Data that nests deeper is refused with
# TOO_DEEP_MESSAGE. Each level takes room on the thread's stack, so the
# limit keeps a check within a fixed amount of it. On CPython two stacks
# bound the limit. Checks run on check threads with a stack of
# CHECK_STACK_BYTES (see `run_on_check_thread`), which hold far more than
# 64 levels: the heaviest shape measured, a wrap
# validator on a model and another on its field, takes about 14 KB per
# level on macOS with Python 3.11, so data at the limit needs about
# 0.9 MiB. The tighter bound is the handler, which gets the checked data on
# the server's own thread: a handler that calls `model_dump()` on a chain
# of models fits about 100 levels in 512 KiB (macOS, Python 3.14), so 64
# leaves room to spare there. Lists and dicts do not count, so a handler
# can meet a `JsonValue` nested 196 levels deep, which needed 2 MiB on
# Python 3.11 (it ended the process at 1 MiB); the docs tell servers to
# give request threads at least that.
MAX_CHECK_DEPTH = 64
# The nesting limit for a check that runs on a thread whose stack Citry did
# not choose, which happens only where no check thread can start (see
# `run_on_check_thread`), and for every check on PyPy (see
# STACK_SET_BY_RECURSION_LIMIT). It is sized so data at the limit, in the
# shapes that measured heaviest per level, is checked in 512 KiB, half the 1 MiB
# thread stack of a Windows program that embeds Python with the linker's
# default and of the official Python images for Alpine Linux.
SMALL_STACK_CHECK_DEPTH = 32
# Whether the interpreter lets each thread use only as much stack as the
# recursion limit sets, as PyPy does: about 760 KB at the default limit of
# 1000, whatever the thread's real size, so a check thread's 16 MiB does not
# help. When pydantic-core uses that amount up, PyPy ends the process
# instead of raising RecursionError. So where this is set:
# - every Python function that Citry's copy calls while a nested value is
#   still being checked counts as a level of nesting, not only the objects,
#   unions and wrap validators: Pydantic's own wrap functions (behind
#   `Sequence[...]`, for one) and Citry's wrappers for parts whose errors
#   may be thrown away (`OnErrorOmit`, union members) or that spend from
#   the work budget. Each stays on the stack until the value below it is
#   checked, and left out of the count, they let data nested less deeply
#   than the limit end the process;
# - the limit is SMALL_STACK_CHECK_DEPTH on every thread. On PyPy 7.3.23
#   the heaviest ordinary shapes measured (models whose fields nest
#   several lists, some with validators and constraints) used more than
#   80% of that stack at 64 levels, and 30% to 70% of it at 32;
# - a type that can hold itself inside `Json[...]` without an author's wrap
#   validator on the way is refused, whatever its kind
#   (`_Schema.uncounted_loop_reason`): no wrapper counts its levels there,
#   one JSON string adds up to 200 of them on top of the levels checked
#   outside it, and strings nested inside each other add up further;
# - a serializer whose return type leads into a recursive type that calls a
#   serializer function at its levels is refused (`serializer_return_loop`):
#   writing the State out walks the return type, which the check never
#   reads, so nothing counts those levels.
# Parts that pydantic-core checks without calling Python (lists, dicts,
# optional values, the author's before and after validators) still take
# stack at each level without counting, so a schema with dozens of such
# parts at each level can still end PyPy below the limit, as it does with
# Pydantic alone. CPython raises RecursionError instead, and a check
# thread's 16 MiB holds these calls, so there they do not count and the
# limit stays MAX_CHECK_DEPTH. Other Python implementations follow PyPy.
STACK_SET_BY_RECURSION_LIMIT = sys.implementation.name != "cpython"
# What one more check of a list or object costs besides the values inside it,
# in steps: the Python wrappers around it run on every check.
ENTRY_STEPS = 32
# What each list or dict inside a value costs to check again, in steps:
# pydantic-core builds a new one each time. A member that fails at once is
# charged for the whole value too, so this stays low enough that a large
# valid leaf still fits a few levels.
CONTAINER_STEPS = 2
# Steps are charged for text in steps per this many characters, so a plain
# string costs one step per 64 characters.
_TEXT_PER_STEP = 64
# How many steps per 64 characters one check of a string costs, by the kind
# of schema that reads it (see `_Schema.text_steps`).
TEXT_STEPS = {
    "plain": 1,
    "decimal": 16,
    "decimal-digits": 32,
    "fraction": 128,
    "url": 256,
    "python-re": 128,
    "function": 128,
    "json": 192,
}
# Each check of JSON text at least this long costs `_LONG_JSON_TEXT_STEPS`
# per 64 characters instead.
_LONG_JSON_TEXT = 64 * 1024
_LONG_JSON_TEXT_STEPS = 1536
# What one call of a Citry wrapper costs, in steps, when it runs inside a
# check that may run again.
PYTHON_CALL_STEPS = 64
# Citry's own check of a plain class or dataclass runs in Python, so each
# value it checks again costs this many steps.
CITRY_CHECK_STEPS = 16
# What the kept errors may cost in text. Each path character counts four
# times: pydantic-core keeps a UTF-8 copy, Python makes a string for each
# error, Citry writes the path text, and the response repeats it.
ERROR_TEXT_BUDGET = 16 * 1024 * 1024
_PATH_COPIES = 4
# About what one error costs besides its path and message text.
_ERROR_OVERHEAD = 400
# The most path parts the kept errors may hold in all, so that a deep
# payload keeps fewer errors.
_PATH_PARTS_BUDGET = 50_000
# A schema whose worst case is at most this many errors needs no wrappers,
# as long as no key the payload chooses lands in an error's path.
_FIXED_ERRORS_WITHOUT_WRAPPERS = MAX_ERRORS // 4

TOO_MANY_ERRORS_MESSAGE = "This data has too many errors to check. Correct it and send it again."
TOO_DEEP_MESSAGE = "This data is nested too deeply to check. Send it with fewer levels of nesting."
TOO_MUCH_WORK_MESSAGE = (
    "This data is too large or nested too deeply to check. Send less data, or data with fewer levels of nesting."
)
TOO_SLOW_MESSAGE = "This data took too long to check. Send less data, or data with fewer levels of nesting."
NOT_CHECKABLE_MESSAGE = "The value could not be checked."
REQUIRED_PYDANTIC = "2.13.0"
# What the log says when Citry refuses every call to a class, with the fix.
_OLD_PYDANTIC_REFUSAL = f"Events needs Pydantic {REQUIRED_PYDANTIC} or newer for Pydantic classes. Upgrade Pydantic."
_NOT_COPIED_REFUSAL = (
    "Citry could not copy the class's validator; the traceback logged before this names the cause. Check that"
    " the class builds with the installed Pydantic, and report the traceback as a bug."
)


class ValidationTooCostly(Exception):
    """
    Stop a validation from inside Pydantic.

    It is not a ``ValueError``, so pydantic-core does not record it as a
    field error: it stops at once and drops every error it holds, and the
    exception reaches the caller of the validation.

    Attributes:
        reason: ``"errors"`` when the validation kept too many errors,
            ``"work"`` when the request spent its work budget, ``"time"``
            when the request's checks used up their CPU time, ``"nesting"``
            when the data nests deeper than the nesting limit (see
            ``nesting_limit``), ``"depth"`` when the data nests deeper than
            Python can follow, ``"writing"`` when a State write passed its
            check but nests deeper than Pydantic writes as JSON on this
            platform.
        limit: For ``"nesting"``, the nesting limit the data went past,
            which the warning in the log names. ``None`` for the other
            reasons, and for ``"nesting"`` when Pydantic's JSON reader
            refused the text.

    """

    def __init__(self, reason: str, limit: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.limit = limit

    @property
    def message(self) -> str:
        """The field message for the call that was stopped."""
        if self.reason == "errors":
            return TOO_MANY_ERRORS_MESSAGE
        # Running out of time can happen on a busy server to data that is
        # large rather than deep, so it says so instead of blaming nesting.
        if self.reason == "time":
            return TOO_SLOW_MESSAGE
        # The work budget runs out for a wide value too, not only a deep one.
        return TOO_MUCH_WORK_MESSAGE if self.reason == "work" else TOO_DEEP_MESSAGE


################################################
# THE REQUEST'S WORK BUDGET
################################################


class WorkBudget:
    """The work one request may spend checking values again, and the results it keeps so it does not repeat work."""

    __slots__ = (
        "_clocks",
        "_recent",
        "_seconds_left",
        "_sizes",
        "active",
        "left",
        "restores",
        "union_depth",
        "v1_parses",
    )

    def __init__(self, amount: int = WORK_BUDGET, seconds: float | None = None) -> None:
        self.left = amount
        # How many of Citry's own union checks are running inside each other.
        # Only a union inside another union's attempt can repeat work.
        self.union_depth = 0
        # An asyncio task or a thread started during the request copies the
        # request's context, and so this budget. Once the request ends the
        # budget is closed, so later work in that task gets a budget of its own.
        self.active = True
        # The measure of each large list and dict, by id (see `measure`). The
        # value is kept too, so that its id cannot pass to another object
        # while the request runs.
        self._sizes: dict[int, tuple[Any, Measure]] = {}
        # The measures of the last values measured that were not kept, read
        # again by the members of a union and by the levels of a chain (see
        # `measure`). The value read longest ago is dropped first.
        self._recent: OrderedDict[int, tuple[Any, Measure]] = OrderedDict()
        # The States the request restored, by class and the hash of their
        # values' JSON text, so its calls can reuse a restore (see
        # `restore_state` in `state.py`).
        self.restores: OrderedDict[tuple[type, bytes], Any] = OrderedDict()
        # The Pydantic v1 States the request parsed from JSON text, by class
        # and the hash of the text, so the reads of one written State after
        # its write check reuse one parse (see `_parse_v1` in `state.py`).
        self.v1_parses: OrderedDict[tuple[type, bytes], Any] = OrderedDict()
        # The CPU time left, and for each thread running a check, when the
        # outermost check started on that thread's clock and how many checks
        # run inside each other. Only time inside checks counts: between
        # them an async server runs other requests on the same thread. Each
        # thread keeps its own start, because each thread has its own clock.
        self._seconds_left = WORK_SECONDS if seconds is None else seconds
        self._clocks: dict[int, list[Any]] = {}

    def spend(self, steps: int = 1) -> None:
        """Spend ``steps`` steps, and stop the validation once they are gone."""
        self.left -= steps
        if self.left < 0:
            raise _stopped("work")

    def spend_time(self, steps: int) -> None:
        """Spend ``steps`` steps before a check that may run long, and stop once the steps or CPU time are gone."""
        self.spend(steps)
        # Read the clock only here, before each check that may run again,
        # not at every wrapper call: reading it costs about a tenth of a call.
        clock = self._clocks.get(threading.get_ident())
        if clock is not None and cpu_clock() - clock[0] > self._seconds_left:
            raise _stopped("time")

    def spend_on(self, value: Any, times: int = 1, container_values: int = CONTAINER_STEPS) -> None:
        """
        Spend for checking ``value`` ``times`` more times: ``ENTRY_STEPS`` plus one step per value inside it.

        Each list or dict inside counts as ``container_values`` values, since
        a check builds a new one. Text costs one step per 64 characters; a
        check that parses it spends more where it runs (see
        ``_text_spending``). A number, a boolean or ``None`` costs nothing
        here: checking it again repeats no work below it, and the check of
        the list or object that holds it is charged for it already.
        """
        if isinstance(value, (str, bytes)):
            self.spend_time(times * (len(value) // _TEXT_PER_STEP))
        elif isinstance(value, _CONTAINERS):
            found = self.measure(value)
            steps = found.values + found.containers * container_values + found.characters // _TEXT_PER_STEP
            self.spend_time(times * (ENTRY_STEPS + steps))
        else:
            self.spend_time(0)

    def measure(self, value: Any) -> Measure:
        """
        Return how many values, lists and dicts, and characters of text ``value`` holds, itself and keys included.

        A check runs at every level of a tree, so measures are kept for the
        rest of the request, and a later walk reads a kept measure instead
        of walking that part again. A list or dict keeps its measure when
        it holds at least ``_MEASURED_SIZE`` items, or when the values,
        lists and dicts it holds outside its largest direct child add up
        to at least ``_BRANCH_SIZE``. So a list that splits into two large
        parts (a fork) is kept, and so is each level of a comb, where every
        level holds the next level and many small lists beside it. A chain
        of one-item lists is not kept, since each list holds only one more
        container than the list inside it.

        A kept list or dict either has a kept measure somewhere inside two
        or more of its direct children, or holds at least
        ``_BRANCH_SIZE`` values, lists and dicts that no kept measure below
        it covers. Lists of the second kind cover separate parts of the
        data, and there are no more lists of the first kind than lists of
        the second kind below them, so the request keeps at most one
        measure per ``_BRANCH_SIZE / 2`` values, lists and dicts it
        measures, whatever their shape.

        A value that is not kept goes into a store of the last
        ``_RECENT_SIZE`` such values instead, when it is the value measured
        at the top or holds at least ``_BRANCH_SIZE`` values, lists and
        dicts. The members of a union check the same value one after
        another, a union inside a union checks the levels below it again
        on each attempt, and the check of each list in a chain of one-item
        lists measures the rest of the chain, so those values are read from
        the store. The store has a fixed size, so a payload of many small
        values or long chains does not grow it.
        """
        if not isinstance(value, _CONTAINERS):
            return Measure(1, 0, len(value) if isinstance(value, (str, bytes)) else 0)
        sizes = self._sizes
        recent = self._recent
        known = sizes.get(id(value))
        if known is None:
            known = recent.get(id(value))
            if known is not None:
                # The store drops the value read longest ago first, so a
                # value read again moves to the end. A thread that shares
                # the request may have dropped it since the read above.
                with suppress(KeyError):
                    recent.move_to_end(id(value))
        if known is not None and known[0] is value:
            return known[1]
        # Each open list or dict is a frame: the value, its items still to
        # read, the values, lists and dicts, and characters counted so far,
        # whether it is a dict, and the values, lists and dicts of its
        # largest direct child (see below). An explicit stack, because a
        # value can nest deeper than Python's recursion limit.
        open_ids = {id(value)}
        stack: list[list[Any]] = [_frame(value)]
        while True:
            frame = stack[-1]
            child = None
            for entry in frame[1]:
                if frame[5]:
                    # A dict entry: its key counts as a value, with its text.
                    key, item = entry
                    frame[2] += 1
                    if isinstance(key, (str, bytes)):
                        frame[4] += len(key)
                else:
                    item = entry
                if not isinstance(item, _CONTAINERS):
                    frame[2] += 1
                    if isinstance(item, (str, bytes)):
                        frame[4] += len(item)
                    continue
                known = sizes.get(id(item)) or recent.get(id(item))
                if known is not None and known[0] is item:
                    found = known[1]
                    frame[2] += found.values
                    frame[3] += found.containers
                    frame[4] += found.characters
                    frame[6] = max(frame[6], found.values + found.containers)
                elif id(item) in open_ids:
                    # A value a validator built can hold itself; the inner
                    # copy then counts as one value.
                    frame[2] += 1
                else:
                    child = item
                    break
            if child is not None:
                # Read the child first; this frame's loop resumes after it.
                open_ids.add(id(child))
                stack.append(_frame(child))
                continue
            node, _, values, containers, characters, _, largest = stack.pop()
            open_ids.discard(id(node))
            found = Measure(values, containers, characters)
            # Keep a list or dict that holds many items, or enough beside
            # its largest child: a later walk then stops here. A chain of
            # one-item lists is not kept, because it would add one entry
            # per list however little each holds. The store of fixed size
            # takes the top value, which a union's members measure again,
            # and the large lists of a chain, which the checks of the lists
            # above them measure again. A small list inside costs about as
            # much to walk again as to look up.
            if len(node) >= _MEASURED_SIZE or values + containers - largest >= _BRANCH_SIZE:
                sizes[id(node)] = (node, found)
            elif not stack or values + containers >= _BRANCH_SIZE:
                recent[id(node)] = (node, found)
                # Another thread may empty the store between the two steps.
                with suppress(KeyError):
                    while len(recent) > _RECENT_SIZE:
                        recent.popitem(last=False)
            if not stack:
                return found
            parent = stack[-1]
            parent[2] += values
            parent[3] += containers
            parent[4] += characters
            parent[6] = max(parent[6], values + containers)

    def clock_on(self) -> None:
        """Start counting this thread's CPU time against the budget, unless a check is already counting it."""
        thread = threading.get_ident()
        clock = self._clocks.get(thread)
        if clock is None:
            self._clocks[thread] = [cpu_clock(), 1]
        else:
            clock[1] += 1

    def clock_off(self) -> None:
        """Stop counting CPU time once the outermost check ends, and keep what is left for the request's next check."""
        thread = threading.get_ident()
        clock = self._clocks.get(thread)
        if clock is None:
            return
        clock[1] -= 1
        if clock[1] == 0:
            self._seconds_left -= cpu_clock() - clock[0]
            del self._clocks[thread]

    def out_of_time(self) -> bool:
        """Return whether the request's CPU time is used up, counting what the check on this thread has used so far."""
        clock = self._clocks.get(threading.get_ident())
        used = cpu_clock() - clock[0] if clock is not None else 0.0
        return used > self._seconds_left

    def skip_time(self, seconds: float) -> None:
        """Leave ``seconds`` of CPU time just spent on this thread off the running check's clock."""
        clock = self._clocks.get(threading.get_ident())
        if clock is not None:
            # Moving the start forward is the same as pausing the clock.
            clock[0] += seconds

    def close(self) -> None:
        """Drop the measures, restored States and parsed States kept for the request once it ends."""
        self._sizes = {}
        self._recent = OrderedDict()
        self.restores = OrderedDict()
        self.v1_parses = OrderedDict()


# The values a check can descend into, and so the ones whose size is measured.
_CONTAINERS = (dict, list, tuple, set, frozenset)
# A list or dict that holds at least this many items keeps its measure for
# the rest of the request (see `WorkBudget.measure`).
_MEASURED_SIZE = 64
# A list or dict whose values, lists and dicts outside its largest direct
# child add up to at least this many keeps its measure too. A lower value
# means fewer levels of a tree are walked again and more entries are kept.
_BRANCH_SIZE = 16
# How many measures that are not kept the request still holds, dropping the
# one read longest ago. It covers the levels a union inside a union checks
# again on each attempt, and has a fixed size, so it costs the same memory
# for any payload.
_RECENT_SIZE = 256


class Measure(NamedTuple):
    """What one value holds, as ``WorkBudget.measure`` counts it."""

    # Numbers, strings, booleans, ``None`` and dict keys.
    values: int
    # Lists, dicts and other containers, the value itself included.
    containers: int
    # Characters of text in strings and keys.
    characters: int


def _frame(value: Any) -> list[Any]:
    """Return a new frame for ``WorkBudget.measure``, which counts the container itself."""
    # The last slot holds the size of the largest list or dict the value
    # holds directly.
    if isinstance(value, dict):
        return [value, iter(value.items()), 0, 1, 0, True, 0]
    return [value, iter(value), 0, 1, 0, False, 0]


_REQUEST_WORK: contextvars.ContextVar[WorkBudget | None] = contextvars.ContextVar("citry_events_work", default=None)
# Whether a validation that starts now applies MAX_CHECK_DEPTH. Only a
# restore of server-written values turns it off (see `unbudgeted`).
_LIMIT_NESTING: contextvars.ContextVar[bool] = contextvars.ContextVar("citry_events_limit_nesting", default=True)


@contextmanager
def request_work() -> Iterator[WorkBudget]:
    """
    Give the code inside one work budget, unless an outer request already has one.

    The dispatcher opens it around every call of a request, so 16 calls in
    one request share one budget. ``validate_args`` opens it too, so a direct
    caller is bounded as well.
    """
    current = current_work()
    if current is not None:
        yield current
        return
    budget = WorkBudget()
    token = _REQUEST_WORK.set(budget)
    try:
        yield budget
    finally:
        budget.active = False
        # A task or thread that copied the request's context keeps the budget
        # object alive, so the measures it holds are dropped now.
        budget.close()
        _REQUEST_WORK.reset(token)


@contextmanager
def unbudgeted() -> Iterator[None]:
    """
    Run the code inside with no work budget and its own error count, for values the server wrote.

    A State restore reads the values of a signed (or server-stored) token,
    which the app built or Citry checked when the browser wrote them, so a
    deep tree the app built must restore. The copy still stops each list at
    its first bad item and counts errors, which bounds what a failing
    restore keeps, but no work budget, CPU limit or nesting limit applies.

    A check of the request's data may already be running when this
    starts, as when a write to a dataclass State with a model validator
    builds the whole State after checking its fields. The time spent
    inside does not count toward that check's CPU limit, so later calls in
    the request keep the CPU time that the browser's data had left.
    """
    outer = current_work()
    started = cpu_clock()
    work = _REQUEST_WORK.set(None)
    tally = _TALLY.set(None)
    # The values were written by the server or checked when the browser
    # wrote them, so a tree the app built deeper than the nesting limit
    # still restores.
    nesting = _LIMIT_NESTING.set(False)
    try:
        yield
    finally:
        _LIMIT_NESTING.reset(nesting)
        _TALLY.reset(tally)
        _REQUEST_WORK.reset(work)
        if outer is not None:
            outer.skip_time(cpu_clock() - started)


def nesting_limit() -> int:
    """
    Return the nesting limit for the running thread.

    ``MAX_CHECK_DEPTH`` on a check thread, ``SMALL_STACK_CHECK_DEPTH`` elsewhere.

    Where ``STACK_SET_BY_RECURSION_LIMIT`` is set (PyPy), a check thread's
    large stack does not help, so the limit is ``SMALL_STACK_CHECK_DEPTH``
    there too.
    """
    if STACK_SET_BY_RECURSION_LIMIT or not on_check_thread():
        return SMALL_STACK_CHECK_DEPTH
    return MAX_CHECK_DEPTH


def current_work() -> WorkBudget | None:
    """Return the running request's work budget, or ``None`` outside one or after its request ended."""
    budget = _REQUEST_WORK.get()
    return budget if budget is not None and budget.active else None


################################################
# THE VALIDATION'S ERROR TALLY
################################################


class _Tally:
    """The errors one validation still keeps, and its limit, shared by every Pydantic call inside it."""

    __slots__ = (
        "_limit",
        "active",
        "budget",
        "depth",
        "depth_limit",
        "errors",
        "longest_message",
        "member_floor",
        "payload",
        "repeating",
        "stop",
        "strings_hold_keys",
        "values_read",
    )

    def __init__(self, payload: Any) -> None:
        self.errors = 0
        # How many `_counted` checks are running inside each other now, and
        # how many may: the nesting limit for the stack of the thread the
        # validation runs on, or no limit for a restore (see `unbudgeted`).
        self.depth = 0
        self.depth_limit = nesting_limit() if _LIMIT_NESTING.get() else sys.maxsize
        # The first stop for work, time or nesting. A part of the schema that
        # drops an item on any error, such as `OnErrorOmit`, would otherwise
        # swallow the stop and accept the data without that item, so
        # `_counting` raises it again when the validation returns.
        self.stop: ValidationTooCostly | None = None
        # How many values a Pydantic v1 check has read, so it reads the
        # clock once for every few hundred (see `guarding_pydantic_v1`).
        self.values_read = 0
        # The request's work budget, read once here because every wrapper
        # needs it and a context variable costs a lookup each time.
        self.budget = current_work()
        # How many checks that may run again for the same value (a member of
        # a repeating union, that is, a union whose members may check the same
        # recursive value more than once, or a wrap validator's handler) are
        # running inside each other. Inside one, each Citry wrapper call
        # spends too.
        self.repeating = 0
        # Closed when its validation ends, for the same reason as a work budget.
        self.active = True
        self.payload = payload
        # Whether a schema in this validation reads JSON out of a string, so
        # that a string's whole text can hide keys.
        self.strings_hold_keys = False
        self.longest_message = 0
        self._limit: int | None = None
        # The total when the innermost running member of a repeating union
        # started, or None outside one; see `_discarded_spending`.
        self.member_floor: int | None = None

    def limit(self) -> int:
        """Return the error limit, lowered by long paths and long messages."""
        # Measured on the first failure only, so a valid request never walks
        # its payload for this.
        if self._limit is None:
            length, depth = longest_path(self.payload, strings_hold_keys=self.strings_hold_keys)
            per_error = _PATH_COPIES * length + self.longest_message + _ERROR_OVERHEAD
            by_text = ERROR_TEXT_BUDGET // per_error
            by_depth = _PATH_PARTS_BUDGET // max(depth, 1)
            self._limit = min(MAX_ERRORS, max(MIN_ERRORS, min(by_text, by_depth)))
        return self._limit

    def check(self) -> None:
        """Stop the validation, or the running member of a repeating union, when it keeps too many errors."""
        if self.errors > self.limit() or (
            self.member_floor is not None and self.errors - self.member_floor > _MEMBER_ERRORS
        ):
            raise ValidationTooCostly("errors")


_TALLY: contextvars.ContextVar[_Tally | None] = contextvars.ContextVar("citry_events_tally", default=None)


def _stopped(reason: str, limit: int | None = None) -> ValidationTooCostly:
    """Return the stop for ``reason``, kept on the running validation's tally so it cannot be swallowed."""
    stop = ValidationTooCostly(reason, limit)
    tally = _current_tally()
    if tally is not None and tally.stop is None:
        tally.stop = stop
    return stop


@contextmanager
def validation_scope(payload: Any) -> Iterator[None]:
    """
    Count errors over everything inside as one validation, unless an outer one is already counting.

    ``validate_args`` opens it around the whole payload, so a Pydantic model
    inside a plain dataclass, called once per list item, shares one total.
    Once the app has loaded ``pydantic.v1``, the validation also has the
    ``pydantic.v1`` hooks in place (see ``guarding_pydantic_v1``), so a v1
    check that runs inside it, even one that a validator of the author
    calls, is counted and stopped.
    """
    if _current_tally() is not None:
        yield
        return
    tally = _Tally(payload)
    token = _TALLY.set(tally)
    # The request's CPU time runs while its checks do.
    budget = tally.budget
    if budget is not None:
        budget.clock_on()
    # A v1 class can exist only once `pydantic.v1` is loaded, so other apps
    # never put the hooks in.
    guard = guarding_pydantic_v1() if "pydantic.v1" in sys.modules else contextlib.nullcontext()
    try:
        with guard:
            yield
    finally:
        if budget is not None:
            budget.clock_off()
        tally.active = False
        _TALLY.reset(token)


def _current_tally() -> _Tally | None:
    tally = _TALLY.get()
    return tally if tally is not None and tally.active else None


def count_errors(count: int = 1) -> None:
    """
    Add errors Citry's own validator recorded to the validation's total, and stop past its limit.

    Citry checks a plain dataclass itself, and a Pydantic dataclass field by
    field before Pydantic builds it, so those messages share the total with
    every Pydantic call in the same validation.
    """
    tally = _current_tally()
    if tally is not None:
        tally.errors += count
        tally.check()


@contextmanager
def repeated_checks() -> Iterator[None]:
    """
    Run checks that may run again for the same value, so the wrappers inside spend from the work budget.

    Citry's own union check runs a union inside another union's attempt in
    this, since each member of the outer union may check that value again.
    A Pydantic class checked there uses the copy that spends for text its
    checks parse (see ``checker_for``).
    """
    tally = _current_tally()
    if tally is None:
        yield
        return
    tally.repeating += 1
    try:
        yield
    finally:
        tally.repeating -= 1


def in_repeated_check() -> bool:
    """Whether the running check may run again for the same value (see ``repeated_checks``)."""
    tally = _current_tally()
    return tally is not None and tally.repeating > 0


@contextmanager
def discarded_errors() -> Iterator[None]:
    """
    Run one attempt whose errors the caller throws away, so they leave the total again.

    Citry's own union check runs each member inside this. A stop for too
    many errors still goes up to the caller, which treats the attempt as a
    failure: the attempt is dropped with all it held, and the next member runs.
    """
    tally = _current_tally()
    before = tally.errors if tally is not None else 0
    try:
        yield
    finally:
        if tally is not None:
            tally.errors = before


def longest_path(payload: Any, *, strings_hold_keys: bool) -> tuple[int, int]:
    """
    Return the longest chain of keys and list indexes in ``payload``, in characters, and its deepest depth.

    With ``strings_hold_keys`` (a schema reads JSON out of strings), a string
    can hide keys, so its whole length counts too. The walk uses its own
    stack, because a payload can be deeper than Python's recursion limit.
    """
    longest = 0
    deepest = 0

    def reach(value: Any, length: int, depth: int) -> Iterator[tuple[Any, int]] | None:
        # Count one value's own text, and return its items with their path
        # lengths when it has any.
        nonlocal longest, deepest
        if isinstance(value, dict):
            deepest = max(deepest, depth + 1)
            # A key that is not text costs about what a long number does.
            return ((item, length + (len(key) if type(key) is str else 20) + 1) for key, item in value.items())
        if isinstance(value, (list, tuple)):
            deepest = max(deepest, depth + 1)
            item_length = length + len(str(len(value))) + 1
            longest = max(longest, item_length)
            return ((item, item_length) for item in value)
        if strings_hold_keys and type(value) is str:
            longest = max(longest, length + len(value))
            # Text read as JSON can nest as deep as it has brackets.
            deepest = max(deepest, depth + value.count("[") + value.count("{"))
        return None

    # One frame per open list or dict, so the walk holds no more than the
    # current path, however many items the payload has.
    stack: list[tuple[Iterator[tuple[Any, int]], int]] = []
    items = reach(payload, 0, 0)
    if items is not None:
        stack.append((items, 1))
    while stack:
        items, depth = stack[-1]
        entry = next(items, None)
        if entry is None:
            stack.pop()
            continue
        item, length = entry
        longest = max(longest, length)
        inner = reach(item, length, depth)
        if inner is not None:
            stack.append((inner, depth + 1))
    return longest, deepest


################################################
# THE WRAPPERS PUT INTO THE COPY
################################################


# The texts pydantic-core gives the SchemaError it raises when a
# PydanticOmit or PydanticUseDefault signal leaves a wrap validator's handler.
_OMIT_TEXT = "Uncaught Omit error"
_USE_DEFAULT_TEXT = "Uncaught `PydanticUseDefault` exception"


def _signal(err: Exception) -> Exception:
    """
    Return the signal a Citry wrapper must raise for a ``SchemaError`` from its handler, or ``err`` itself.

    A node below may drop a value (``PydanticOmit``, from a default with
    ``on_error="omit"`` or a validator) or ask for the field's default
    (``PydanticUseDefault``). pydantic-core turns either into a
    ``SchemaError`` when it leaves a wrap validator's handler, so a Citry
    wrapper between the node and the list or default that handles it would
    refuse valid data. The wrapper raises the signal again instead.

    Only a ``SchemaError`` raised by the handler call itself is such a
    signal. One that passed through the author's own wrap validator first
    has that function's frame in its traceback, and the class's own
    validator raises it to the caller too, so it is left as it is.
    """
    traceback = err.__traceback__
    if traceback is None or traceback.tb_next is not None:
        return err
    text = str(err)
    if text.startswith(_OMIT_TEXT):
        return pydantic_core.PydanticOmit()
    if text.startswith(_USE_DEFAULT_TEXT):
        return pydantic_core.PydanticUseDefault()
    return err


def _counted(value: Any, handler: Any) -> Any:
    """Check one object, and keep the validation's error total in step with what it keeps."""
    tally = _current_tally()
    if tally is None:
        try:
            return handler(value)
        except pydantic_core.SchemaError as err:
            raise _signal(err) from None
    # Every object and every union that can reach a value runs this, so
    # counting here bounds how deep the check goes on the thread's stack.
    if tally.depth >= tally.depth_limit:
        raise _stopped("nesting", tally.depth_limit)
    if tally.repeating and tally.budget is not None:
        tally.budget.spend(PYTHON_CALL_STEPS)
    before = tally.errors
    tally.depth += 1
    try:
        result = handler(value)
    except pydantic_core.ValidationError as err:
        # The object's own error count replaces whatever wrappers inside it
        # added, so each error Pydantic still keeps counts once.
        tally.errors = before + err.error_count()
        tally.check()
        raise
    except pydantic_core.SchemaError as err:
        # The node chose to drop the value or use its default: nothing is kept.
        tally.errors = before
        raise _signal(err) from None
    finally:
        tally.depth -= 1
    # A success throws away any errors made below it, for example by a union.
    tally.errors = before
    return result


@contextmanager
def counted_level() -> Iterator[None]:
    """
    Count one object that Citry's own Python check builds as one level of nesting, as ``_counted`` does.

    Citry checks a plain class or dataclass ``data`` class, and a Pydantic
    dataclass one, with its own code, which builds each nested object
    before the object that holds it. The Pydantic check of each such
    object then sees children that are already built, so ``_counted``
    alone never sees more than one level. Counting each object here
    refuses a chain of such objects past the nesting limit, as a chain of
    models is. Called outside a validation check, it counts nothing.
    """
    tally = _current_tally()
    if tally is None:
        yield
        return
    if tally.depth >= tally.depth_limit:
        raise _stopped("nesting", tally.depth_limit)
    tally.depth += 1
    try:
        yield
    finally:
        # Balanced on every exit, so a member of a union that fails, or a
        # stop raised below, leaves the count where it was.
        tally.depth -= 1


def _enter_level(tally: _Tally) -> int:
    """
    Count the calling wrapper as one level of nesting, or stop the check when the data is already at the limit.

    Called only where ``STACK_SET_BY_RECURSION_LIMIT`` is set: the caller stays on the
    stack while the part below it is checked. Returns how much the caller
    must take off ``tally.depth`` once its handler returns or fails.
    """
    if tally.depth >= tally.depth_limit:
        raise _stopped("nesting", tally.depth_limit)
    tally.depth += 1
    return 1


def _discarded(value: Any, handler: Any) -> Any:
    """
    Check a part whose errors the node above may throw away, so they leave the total.

    The part's errors still count while it runs. When they pass the limit,
    only this part stops: it fails with one error, and the node above goes
    on as it would after any failure (a union tries its next member, a
    default is used). So a union whose first member fails on many keys
    still accepts the value through another member, as the class does.
    """
    tally = _current_tally()
    if tally is None:
        try:
            return handler(value)
        except pydantic_core.SchemaError as err:
            raise _signal(err) from None
    if tally.repeating and tally.budget is not None:
        tally.budget.spend(PYTHON_CALL_STEPS)
    # This frame stays on the stack while the part below is checked, at every
    # level of a recursive value (see STACK_SET_BY_RECURSION_LIMIT).
    level = _enter_level(tally) if STACK_SET_BY_RECURSION_LIMIT else 0
    before = tally.errors
    try:
        return handler(value)
    except ValidationTooCostly as stop:
        # A spent work budget stops the whole request: trying the next member
        # would only spend more.
        if stop.reason != "errors":
            raise
        raise pydantic_core.PydanticCustomError("too_many_errors", TOO_MANY_ERRORS_MESSAGE) from None
    except pydantic_core.SchemaError as err:
        raise _signal(err) from None
    finally:
        tally.errors = before
        tally.depth -= level


def _spending(inner: Callable[[Any, Any], Any]) -> Callable[[Any, Any], Any]:
    """Return a wrapper that spends from the work budget for the value it checks, then calls ``inner``."""

    def spend(value: Any, handler: Any) -> Any:
        tally = _current_tally()
        if tally is None:
            return inner(value, handler)
        # This frame and `inner`'s stay on the stack while the value is
        # checked, at every level of a recursive value (see STACK_SET_BY_RECURSION_LIMIT).
        level = _enter_level(tally) if STACK_SET_BY_RECURSION_LIMIT else 0
        try:
            if tally.budget is None:
                return inner(value, handler)
            tally.budget.spend_on(value)
            tally.repeating += 1
            try:
                return inner(value, handler)
            except pydantic_core.ValidationError as err:
                # Each wrapper above copies the errors handed up, as for a union member.
                tally.budget.spend(err.error_count() * _STEPS_PER_ERROR)
                raise
            finally:
                tally.repeating -= 1
        finally:
            tally.depth -= level

    return spend


# A failed member of a union that can check a recursive value more than once
# stops once it holds more errors than this, and spends this many steps for
# each error it hands up, which every wrapper above copies. A valid tree's
# members fail on a few fields each, so the limit does not apply to them.
_MEMBER_ERRORS = 64
_STEPS_PER_ERROR = 64


def _discarded_spending(value: Any, handler: Any) -> Any:
    """
    Check a member of a repeating union like ``_discarded``, spending for the value and its errors.

    A repeating union is one whose members may check the same recursive
    value more than once (see ``_Schema.repeats_recursion``).
    """
    # The same steps as `_discarded`, written out: this runs at every level
    # of a recursive tree, where one more Python call per member shows.
    tally = _current_tally()
    if tally is None:
        try:
            return handler(value)
        except pydantic_core.SchemaError as err:
            raise _signal(err) from None
    budget = tally.budget
    if budget is not None:
        budget.spend_on(value)
    # A level, as in `_discarded`.
    level = _enter_level(tally) if STACK_SET_BY_RECURSION_LIMIT else 0
    before = tally.errors
    outer_floor = tally.member_floor
    tally.member_floor = before
    tally.repeating += 1
    try:
        return handler(value)
    except pydantic_core.ValidationError as err:
        if budget is not None:
            budget.spend(err.error_count() * _STEPS_PER_ERROR)
        raise
    except ValidationTooCostly as stop:
        if stop.reason != "errors":
            raise
        raise pydantic_core.PydanticCustomError("too_many_errors", TOO_MANY_ERRORS_MESSAGE) from None
    except pydantic_core.SchemaError as err:
        raise _signal(err) from None
    finally:
        tally.errors = before
        tally.member_floor = outer_floor
        tally.repeating -= 1
        tally.depth -= level


def _text_spending(text_steps: int, long_text_steps: int = 0) -> Callable[[Any, Any], Any]:
    """
    Return a wrapper for a check that parses text, spending ``text_steps`` per 64 characters it reads.

    With ``long_text_steps``, a string of at least ``_LONG_JSON_TEXT``
    characters spends at that rate instead.

    It spends only inside a check that may run again (``_Tally.repeating``),
    as the wrappers above it do: for its own call, and for the text, since
    they charged the values already. Elsewhere the check costs what it
    costs with the class's own validator.
    """

    def charge(value: Any, handler: Any) -> Any:
        tally = _current_tally()
        if tally is None:
            try:
                return handler(value)
            except pydantic_core.SchemaError as err:
                raise _signal(err) from None
        if tally.repeating and tally.budget is not None:
            # This wrapper is a Python call too, as `_counted` charges.
            tally.budget.spend(PYTHON_CALL_STEPS)
            if isinstance(value, (str, bytes)):
                rate = long_text_steps if long_text_steps and len(value) >= _LONG_JSON_TEXT else text_steps
                tally.budget.spend_time(len(value) * rate // _TEXT_PER_STEP)
            elif isinstance(value, _CONTAINERS):
                # An author's function may read every string inside.
                tally.budget.spend_time(tally.budget.measure(value).characters * text_steps // _TEXT_PER_STEP)
        # The node may be a function on the way down a recursive value, so
        # this frame can stay on the stack at every level (see STACK_SET_BY_RECURSION_LIMIT).
        level = _enter_level(tally) if STACK_SET_BY_RECURSION_LIMIT else 0
        try:
            return handler(value)
        except pydantic_core.SchemaError as err:
            raise _signal(err) from None
        finally:
            tally.depth -= level

    return charge


def _passed_through(value: Any, handler: Any) -> Any:
    try:
        return handler(value)
    except pydantic_core.SchemaError as err:
        raise _signal(err) from None


# The schema types whose items Pydantic checks only when the code that got
# the value reads them (`Iterable[...]` and `Generator[...]` fields).
_LAZY_ITEMS_TYPES = frozenset({"generator"})


def _read_items_now(items: Any) -> Any:
    """
    Check every item of an ``Iterable[...]`` value now, and hand on an iterator over the checked items.

    Pydantic hands the class an iterator that checks each item only when the
    handler reads it, after Citry's checks have returned, so no limit would
    apply to those items. Reading them here keeps them inside the
    validation: the counting wrappers below run with the validation's error
    total and work budget, and the first bad item fails the check, as it
    would fail the handler.
    """
    tally = _current_tally()
    if tally is None:
        return iter(_without_oversized_decimals(list(items)))
    # Each item is checked by a new call into pydantic-core on top of this
    # frame, which the counting wrappers do not see when the items are not
    # objects, so this counts as one level of nesting, as an object does.
    if tally.depth >= tally.depth_limit:
        raise _stopped("nesting", tally.depth_limit)
    tally.depth += 1
    try:
        return iter(_without_oversized_decimals(list(items)))
    finally:
        tally.depth -= 1


def _without_oversized_decimals(items: list[Any]) -> list[Any]:
    """
    Refuse checked items that hold a ``Decimal`` too large to write out, as Citry refuses one in any other field.

    The handler gets an iterator over these items, which the size check
    after Pydantic cannot read without using it up, so the items are
    checked here, while they are still a list.
    """
    if find_oversized_decimal(items) is not None:
        # A Pydantic error, so it is reported at the field's own path with
        # the same message as every other refused Decimal.
        raise pydantic_core.PydanticCustomError("decimal_size", REQUEST_DECIMAL_MESSAGE)
    return items


def _items_read_now(copied: dict[str, Any]) -> dict[str, Any]:
    """Return ``copied``, a copied ``generator`` node, behind a function that reads its items during the check."""
    reader: dict[str, Any] = {
        "type": "function-after",
        "function": {"type": "no-info", "function": _read_items_now},
        "schema": copied,
        # Marked as Citry's, so a union member that holds it keeps the label
        # the class gives it (see `_Rewriter.keep_labels`).
        "metadata": {_WRAPPER_MARK: True},
    }
    # References to the node must reach the function that reads its items.
    if "ref" in copied:
        reader["ref"] = copied.pop("ref")
    return reader


def _extras_guard(names: frozenset[str], inner: Callable[[Any, Any], Any]) -> Callable[[Any, Any], Any]:
    """Return a wrapper that refuses an object with many keys its class forbids, before Pydantic reports each."""
    allowed = len(names) + MAX_EXTRA_KEYS

    def guard(value: Any, handler: Any) -> Any:
        # Only a dict this large can hold more undeclared keys than the limit.
        if type(value) is dict and len(value) > allowed:
            extra = sum(1 for key in value if key not in names)
            if extra > MAX_EXTRA_KEYS:
                raise pydantic_core.PydanticCustomError(
                    "too_many_extra_fields",
                    "This object has {count} fields that are not declared; at most {limit} are allowed.",
                    {"count": extra, "limit": MAX_EXTRA_KEYS},
                )
        return inner(value, handler)

    return guard


################################################
# READING THE SCHEMA
################################################


def _fail_fast_types() -> frozenset[str]:
    """Read from pydantic-core which schema types accept ``fail_fast``, so a new collection type is picked up."""
    found = set()
    for value in vars(_core_schema).copy().values():
        annotations = getattr(value, "__annotations__", None)
        if isinstance(value, type) and annotations and "fail_fast" in annotations and "type" in annotations:
            match = re.search(r"Literal\[['\"]([a-z-]+)['\"]\]", str(annotations["type"]))
            if match:
                found.add(match.group(1))
    return frozenset(found)


def _mapping_types() -> frozenset[str]:
    """Read which schema types hold keys the payload chooses, which land in error paths."""
    found = set()
    for value in vars(_core_schema).copy().values():
        annotations = getattr(value, "__annotations__", None)
        if isinstance(value, type) and annotations and "keys_schema" in annotations and "type" in annotations:
            match = re.search(r"Literal\[['\"]([a-z-]+)['\"]\]", str(annotations["type"]))
            if match:
                found.add(match.group(1))
    return frozenset(found)


_FAIL_FAST_TYPES = _fail_fast_types() if _core_schema is not None else frozenset()
_MAPPING_TYPES = _mapping_types() if _core_schema is not None else frozenset()
# The keys of a collection schema that hold the schema of each item.
_ITEM_KEYS = ("items_schema", "keys_schema", "values_schema")
# Schemas that check one value and report at most one error for it.
_SCALAR_TYPES = frozenset({
    "none", "bool", "int", "float", "decimal", "str", "bytes", "date", "time", "datetime", "timedelta",
    "literal", "enum", "uuid", "url", "multi-host-url", "complex", "is-instance", "is-subclass", "callable", "any",
    "missing-sentinel", "fraction", "ellipsis",
})  # fmt: skip
# Which rate of `TEXT_STEPS` each scalar check reads a string at. A string
# with a pattern can also read at the "python-re" rate (see `_Schema.text_steps`).
_SCALAR_TEXT = {
    "none": "plain", "bool": "plain", "int": "plain", "float": "plain", "decimal": "decimal", "str": "plain",
    "bytes": "plain", "date": "plain", "time": "plain", "datetime": "plain", "timedelta": "plain",
    "literal": "plain", "enum": "plain", "uuid": "plain", "url": "url", "multi-host-url": "url",
    "complex": "plain", "is-instance": "plain", "is-subclass": "plain", "callable": "plain", "any": "plain",
    "missing-sentinel": "plain", "fraction": "fraction", "ellipsis": "plain",
}  # fmt: skip
# The schema types that run a function on the value, which may be the author's.
_FUNCTION_TYPES = frozenset({"function-before", "function-after", "function-plain", "function-wrap"})
# Scalar schema types whose checked value holds no text.
_TEXTLESS_TYPES = frozenset({
    "none", "bool", "int", "float", "decimal", "date", "time", "datetime", "timedelta", "uuid", "complex",
    "fraction",
})  # fmt: skip
# Schema types a ``strict`` flag does not change for a value that came from
# JSON: JSON writes these natively, so strict Python and JSON read them alike.
_JSON_NATIVE_TYPES = frozenset({"str", "int", "float", "bool", "none", "list", "dict", "literal", "any"})
# What kind of JSON value a schema can descend into, to tell which union
# members can read the same value.
_OBJECT = frozenset({"object"})
_ARRAY = frozenset({"array"})
_LEAF = frozenset({"leaf"})
_ANY = _OBJECT | _ARRAY | _LEAF
_OBJECT_TYPES = frozenset({"model", "dataclass", "typed-dict", "model-fields", "dataclass-args"})
_ARRAY_TYPES = frozenset({"list", "tuple", "set", "frozenset", "deque", "generator"})


def _overlap(kinds: list[frozenset[str]]) -> bool:
    """Whether two of these sets share a kind of value other than a leaf, which no member descends into."""
    seen: set[str] = set()
    for found in kinds:
        descending = found - _LEAF
        if seen & descending:
            return True
        seen |= descending
    return False


# Keys of a schema node whose values are not schemas to check: the author's
# metadata, dumping, default values, functions, classes, and the schema used
# only to write a JSON Schema.
_NOT_SCHEMA_KEYS = frozenset({
    "metadata", "serialization", "default", "default_factory", "function", "cls", "config", "expected",
    "members", "custom_error_context", "json_schema_input_schema", "computed_fields", "discriminator",
    "post_init", "ref",
})  # fmt: skip


def _kind(node: Any) -> str | None:
    # A `fields` mapping can hold a field named "type" whose value is a dict.
    if type(node) is not dict:
        return None
    kind = node.get("type")
    return kind if isinstance(kind, str) else None


def _children(node: Any) -> list[Any]:
    if type(node) is dict:
        return [value for key, value in node.items() if key not in _NOT_SCHEMA_KEYS]
    if type(node) in (list, tuple):
        return list(node)
    return []


def _definitions(root: Any) -> dict[str, Any]:
    """Return every schema node that carries a ``ref``, by that ref."""
    found: dict[str, Any] = {}
    stack: list[Any] = [root]
    seen: set[int] = set()
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        ref = node.get("ref") if type(node) is dict else None
        if isinstance(ref, str) and _kind(node) not in (None, "definition-ref"):
            found[ref] = node
        stack.extend(_children(node))
    return found


def _refs_used(node: Any) -> set[str]:
    """Return the refs a node's subtree points to, without following them."""
    found: set[str] = set()
    todo = [node]
    visited: set[int] = set()
    while todo:
        item = todo.pop()
        if id(item) in visited:
            continue
        visited.add(id(item))
        if _kind(item) == "definition-ref":
            found.add(str(item.get("schema_ref", "")))
        todo.extend(_children(item))
    return found


def _refs_used_without_wrap(node: Any, *, json_only: bool = False) -> set[str]:
    """
    Return the refs a node's subtree points to, without following them or going below an author's wrap validator.

    With ``json_only``, the Python part of a ``json-or-python`` node is
    left out, since pydantic-core never takes it for JSON input; that is
    how ``pydantic.JsonValue`` reads JSON, as ``Any``.
    """
    found: set[str] = set()
    todo = [node]
    visited: set[int] = set()
    while todo:
        item = todo.pop()
        if id(item) in visited:
            continue
        visited.add(id(item))
        if _kind(item) == "definition-ref":
            found.add(str(item.get("schema_ref", "")))
        if json_only and _kind(item) == "json-or-python":
            todo.append(item.get("json_schema"))
        # The copy wraps the author's wrap validator in a counting wrapper in
        # every context, so a recursion through it is counted at each level.
        elif not _is_authors_wrap(item):
            todo.extend(_children(item))
    return found


def _reachable(start: set[str], direct: dict[str, set[str]]) -> set[str]:
    """Return every ref reachable from ``start`` through the definitions."""
    reached: set[str] = set()
    todo = list(start)
    while todo:
        ref = todo.pop()
        if ref in reached:
            continue
        reached.add(ref)
        todo.extend(direct.get(ref, ()))
    return reached


def _top_config(root: dict[str, Any]) -> Any:
    node = root
    if node.get("type") == "definitions":
        node = node.get("schema", {})
    config = node.get("config") if type(node) is dict else None
    return config if type(config) is dict else None


def _object_names(node: dict[str, Any]) -> frozenset[str] | None:
    """Return the keys an object schema that forbids extra keys can read, or ``None`` when it allows them."""
    inner: Any = node
    if _kind(node) in ("model", "dataclass"):
        inner = node.get("schema")
        # A model or dataclass validator in "before", "after" or "wrap" mode
        # sits between the object and its fields.
        while _kind(inner) in ("function-before", "function-after", "function-wrap", "chain"):
            inner = inner.get("schema") if _kind(inner) != "chain" else (inner.get("steps") or [None])[0]
    if _kind(inner) not in ("model-fields", "typed-dict", "dataclass-args"):
        return None
    config: dict[str, Any] = node["config"] if type(node.get("config")) is dict else {}
    if inner.get("extra_behavior", config.get("extra_fields_behavior")) != "forbid":
        return None
    fields = inner.get("fields")
    entries = fields.items() if type(fields) is dict else ((f.get("name"), f) for f in fields or ())
    names: set[str] = set()
    for name, entry in entries:
        if isinstance(name, str):
            names.add(name)
        alias = entry.get("validation_alias") if type(entry) is dict else None
        # An alias is a name, a path (a list starting with a name), or a list of such paths.
        for item in alias if type(alias) is list else [alias]:
            if isinstance(item, str):
                names.add(item)
            elif type(item) is list and item and isinstance(item[0], str):
                names.add(item[0])
            elif type(item) is list and item and type(item[0]) is list and item[0] and isinstance(item[0][0], str):
                names.add(item[0][0])
    return frozenset(names)


# Schema nodes whose most errors are their own one plus those of what they
# hold, once collections stop at their first bad item.
_BOUND_FOLLOWS_CHILDREN = frozenset({
    "model", "dataclass", "model-fields", "typed-dict", "dataclass-args", "arguments", "named-tuple",
    "model-field", "typed-dict-field", "dataclass-field", "arguments-parameter", "union", "chain",
    "lax-or-strict", "json-or-python", "json", "nullable", "default", "function-before", "function-after",
    "function-plain", "definitions",
})  # fmt: skip


def _has_fixed_count(node: dict[str, Any]) -> bool:
    """Whether a node's own error count is fixed by the schema, not by how many extra keys the payload sends."""
    config: dict[str, Any] = node["config"] if type(node.get("config")) is dict else {}
    return not (
        node.get("extra_behavior") == "forbid"
        or config.get("extra_fields_behavior") == "forbid"
        or node.get("extras_schema") is not None
        or node.get("var_args_schema") is not None
        or node.get("var_kwargs_schema") is not None
    )


def _is_fixed_tuple(node: dict[str, Any]) -> bool:
    return _kind(node) == "tuple" and node.get("variadic_item_index") is None


class _Schema:
    """What one class's core schema can do, read once by walking it."""

    def __init__(self, root: dict[str, Any]) -> None:
        self.root = root
        self.definitions = _definitions(root)
        self.definitions_list = list(self.definitions.values())
        direct = {ref: _refs_used(node) for ref, node in self.definitions.items()}
        # A definition is recursive when it can reach itself.
        self.recursive_refs = frozenset(ref for ref in direct if ref in _reachable(direct[ref], direct))
        # A definition reaches recursion when it is recursive or leads to one that is.
        self._ref_reaches = {ref: bool(_reachable({ref}, direct) & self.recursive_refs) for ref in self.definitions}
        self._reaches: dict[int, bool] = {}
        self._repeats: dict[int, bool] = {}
        # A model setting can make every pattern below it use Python's `re`.
        configs = [node["config"] for node in self.nodes(root, follow_refs=False) if type(node.get("config")) is dict]
        self._python_re = any(config.get("regex_engine") == "python-re" for config in configs)
        # Settings that make some scalars read a JSON value and its decoded
        # Python value differently, read for the whole schema because a
        # nested node inherits them from any class above it.
        self._strict = any(config.get("strict") for config in configs)
        self._coerce_numbers_to_str = any(config.get("coerce_numbers_to_str") for config in configs)
        self._repeats_anywhere: bool | None = None
        # The loops no wrapper counts, by whether the PyPy rules applied (see `uncounted_loop_reason`).
        self._loop_reasons: dict[bool, dict[str, str]] = {}

    def uncounted_loop_reason(self, ref: str) -> str | None:
        """
        Return why a definition sits on a loop that no wrapper of the copy for JSON text counts, or ``None``.

        Where no wrapper may go (inside ``Json[...]``, in the copy for JSON
        text), only an author's wrap validator counts a level, so a type
        that can reach itself without passing a wrap validator nests as deep
        as the data does. A loop that passes through an ``Iterable`` field
        is still such a loop, because only a wrap validator ends it. Such a
        loop is refused:

        - when it passes through a class (model, dataclass, TypedDict;
          under the PyPy rules also a NamedTuple), which takes the most
          stack per level, so even one JSON string nests it too deeply;
        - under the PyPy rules, whatever the type. pydantic-core stops one
          JSON string at 200 nested containers, but those levels come on
          top of everything checked outside the string, and strings nested
          inside each other add up. On PyPy 7.3.23, a list alias 198 levels
          deep in one string ended the process below 31 counted models.
        """
        pypy = STACK_SET_BY_RECURSION_LIMIT
        known = self._loop_reasons.get(pypy)
        if known is None:
            known = self._loop_reasons[pypy] = self._find_uncounted_loops(pypy=pypy)
        return known.get(ref)

    def _find_uncounted_loops(self, *, pypy: bool) -> dict[str, str]:
        """Return the reason for each definition on a loop that no wrapper counts (see ``uncounted_loop_reason``)."""
        # The PyPy rules read only the part a JSON read takes; CPython keeps
        # its rule as it was.
        bare = {ref: _refs_used_without_wrap(node, json_only=pypy) for ref, node in self.definitions.items()}
        reach = {ref: _reachable(bare[ref], bare) for ref in bare}
        looping = {ref for ref in bare if ref in reach[ref]}
        found: dict[str, str] = {}
        for ref in looping:
            # The definitions on a loop with this one: each reaches the other.
            loop = {other for other in looping if (other == ref or other in reach[ref]) and ref in reach[other]}
            if any(self._is_class(self.definitions[other], named_tuples=pypy) for other in loop):
                found[ref] = _RECURSIVE_CLASS_REASON
            elif pypy:
                found[ref] = _JSON_LOOP_REASON
        return found

    def reaches_recursion(self, node: Any) -> bool:
        """Whether checking ``node`` can lead into a recursive definition."""
        known = self._reaches.get(id(node))
        if known is None:
            ref = node.get("ref") if type(node) is dict else None
            known = (isinstance(ref, str) and ref in self.recursive_refs) or any(
                self._ref_reaches.get(used, False) for used in _refs_used(node)
            )
            self._reaches[id(node)] = known
        return known

    def repeats_recursion(self, node: Any) -> bool:
        """
        Whether ``node`` can check a part of the data that reaches a recursive definition more than once.

        A union repeats work only when two of its members both lead into
        recursion and can both read the same kind of value (two models read
        the same object). A union of a recursive dict and a recursive list
        reads each value with one member, so its cost grows with the data,
        and it spends nothing. A wrap validator may call the schema below it
        any number of times.
        """
        known = self._repeats.get(id(node))
        if known is not None:
            return known
        kind = _kind(node)
        if kind == "chain":
            # Each step checks the output of the one before, so two steps
            # that both reach recursion check that part twice.
            known = sum(1 for step in node.get("steps", ()) if self.reaches_recursion(step)) >= 2
        elif kind == "union":
            members = [choice[0] if type(choice) is tuple else choice for choice in node.get("choices", ())]
            known = _overlap([self.input_kinds(member) for member in members if self.reaches_recursion(member)])
        elif kind == "lax-or-strict":
            branches = [node.get("strict_schema"), node.get("lax_schema")]
            known = _overlap([self.input_kinds(branch) for branch in branches if self.reaches_recursion(branch)])
        elif _is_authors_wrap(node):
            known = self.reaches_recursion(node)
        else:
            known = False
        self._repeats[id(node)] = known
        return known

    def repeats_anywhere(self) -> bool:
        """Whether any part of the schema may check the same recursive value more than once."""
        if self._repeats_anywhere is None:
            self._repeats_anywhere = any(
                self.repeats_recursion(node) for node in self.nodes(self.root, follow_refs=False)
            )
        return self._repeats_anywhere

    def text_steps(self, node: dict[str, Any]) -> int:
        """Return the steps per 64 characters one schema node's own check of a string costs (see ``TEXT_STEPS``)."""
        kind = _kind(node)
        if kind == "json":
            return TEXT_STEPS["json"]
        if kind == "str" and node.get("pattern") is not None:
            engine = node.get("regex_engine")
            if engine == "python-re" or (engine is None and self._python_re):
                return TEXT_STEPS["python-re"]
        if kind == "decimal" and (node.get("max_digits") is not None or node.get("decimal_places") is not None):
            # Counting the digits takes longer than reading the number.
            return TEXT_STEPS["decimal-digits"]
        if kind in _SCALAR_TEXT:
            return TEXT_STEPS[_SCALAR_TEXT[kind]]
        if (kind in _FUNCTION_TYPES or kind == "json-or-python") and not _is_pydantic_own(node, follow=False):
            # An after validator gets the checked value, which holds no text
            # when its schema checks a number, a date or another such value.
            if kind == "function-after" and _kind(node.get("schema")) in _TEXTLESS_TYPES:
                return TEXT_STEPS["plain"]
            # The author's own function may parse the string.
            return TEXT_STEPS["function"]
        return TEXT_STEPS["plain"]

    def input_kinds(self, node: Any, entered: frozenset[str] = frozenset()) -> frozenset[str]:
        """Return which kinds of JSON value a schema node can descend into: ``"object"``, ``"array"``, ``"leaf"``."""
        kind = _kind(node)
        if kind == "definition-ref":
            ref = str(node.get("schema_ref", ""))
            target = self.definitions.get(ref)
            # A reference back into a definition being read adds nothing new.
            return frozenset() if target is None or ref in entered else self.input_kinds(target, entered | {ref})
        if isinstance(node, dict) and isinstance(node.get("ref"), str):
            entered |= {node["ref"]}
        if kind in _OBJECT_TYPES or kind in _MAPPING_TYPES:
            return _OBJECT
        if kind in _ARRAY_TYPES:
            return _ARRAY
        if kind == "named-tuple":
            return _OBJECT | _ARRAY
        if kind in _SCALAR_TYPES or kind == "json":
            return _LEAF
        if kind in ("union", "tagged-union"):
            choices = node.get("choices", ())
            members = choices.values() if type(choices) is dict else choices
            found: frozenset[str] = frozenset()
            for member in members:
                found |= self.input_kinds(member[0] if type(member) is tuple else member, entered)
            return found
        if kind == "lax-or-strict":
            return self.input_kinds(node.get("strict_schema"), entered) | self.input_kinds(
                node.get("lax_schema"), entered
            )
        if kind == "json-or-python":
            return self.input_kinds(node.get("python_schema"), entered)
        if kind == "chain":
            steps = node.get("steps") or [None]
            return self.input_kinds(steps[0], entered)
        if kind == "nullable":
            return _LEAF | self.input_kinds(node.get("schema"), entered)
        if kind in ("default", "function-after", "custom-error", "definitions"):
            return self.input_kinds(node.get("schema"), entered)
        # A function that sees the raw value first, or a node this module
        # does not know, may read any kind.
        return _ANY

    def nodes(self, start: Any, *, follow_refs: bool) -> Iterator[Any]:
        """Yield every schema node below ``start``, following refs into definitions when asked, each once."""
        stack = [start]
        seen: set[int] = set()
        while stack:
            node = stack.pop()
            if id(node) in seen:
                continue
            seen.add(id(node))
            if type(node) is dict:
                yield node
                if follow_refs and _kind(node) == "definition-ref":
                    target = self.definitions.get(str(node.get("schema_ref", "")))
                    if target is not None:
                        stack.append(target)
            stack.extend(_children(node))

    def unbounded_reason(
        self, start: Any, context: _Context, *, discarded_only: bool = False, class_loops: bool = False
    ) -> str | None:
        """Return why a part of the copy that no wrapper can reach is refused, or ``None`` (see ``unbounded_part``)."""
        found = self.unbounded_part(start, context, discarded_only=discarded_only, class_loops=class_loops)
        return None if found is None else found[0]

    def unbounded_part(
        self, start: Any, context: _Context, *, discarded_only: bool = False, class_loops: bool = False
    ) -> tuple[str, _FieldAt | None, str | None] | None:
        """
        Return why a part of the copy that no wrapper can reach could make too many errors or work, or ``None``.

        The walk follows the same contexts as the copy (see ``_Rewriter``),
        from ``start`` reached in ``context``. Where no wrapper may go
        (inside ``Json[...]``, in the copy for JSON text, in the fallback),
        the copy keeps Pydantic's own nodes, so these parts are refused:

        - a part that may check the same recursive value more than once
          (``_Schema.repeats_recursion``: a union with two or more members
          that hold more of the tree, a chain, a lax-or-strict pair);
        - typed extra keys whose value can fail with more than one error, or
          with a long message;
        - a list or dict inside ``Json[...]`` below a wrap validator, which
          reads every item, whose items can fail with more than one error or
          a long message;
        - with ``class_loops``, a class (model, dataclass, TypedDict) that
          can hold itself without an author's wrap validator on the way,
          since only a wrapper counts how deeply the check nests
          (``MAX_CHECK_DEPTH``). This is the rule for a model State that
          Citry reads only as JSON, where the JSON read is the only check.
        - with ``class_loops`` under the PyPy rules, also any other type that
          can hold itself without such a wrap validator, such as a list alias
          (``uncounted_loop_reason``), both inside ``Json[...]`` text and in
          a State read only as JSON: Pydantic's JSON parser lets it nest 200
          uncounted levels, and for a type such as ``Sequence[...]`` writing
          the State out calls Python at each level.

        A wrap validator lets wrappers back in below it, so the walk treats
        everything below one as counted, as the copy does.

        With the reason comes the field that holds the outermost
        ``Json[...]`` above the part, so the message can name it: ``(None,
        None)`` when that is the field the walk started from, ``None`` when
        no ``Json[...]`` is above the part. Last comes the name of the
        recursive type for a refused loop, which the fix names, else
        ``None``.

        With ``discarded_only``, typed extra keys count only below a part
        whose errors the node above may throw away (a union member, a
        default used on error, a custom error, a strict attempt). This is
        the rule for the JSON read of a lax model State, which follows a
        Python check that accepted the writes.
        """
        # Each entry also says whether a key the payload chooses sits above
        # the node where no wrapper counts: pydantic-core copies that key into
        # the location of every error below it before anything can count them.
        # Each entry also carries the class field the walk last entered
        # and the one that holds the outermost Json[...] above it, which
        # only the message reads, so they stay out of the `seen` key.
        stack: list[tuple[Any, _Context, bool, bool, _FieldAt, _FieldAt | None]] = [
            (start, context, False, False, (None, None), None)
        ]
        seen: set[tuple[int, _Context, bool, bool]] = set()
        while stack:
            node, reached, discarded, keyed, at, json_at = stack.pop()
            if (id(node), reached, discarded, keyed) in seen:
                continue
            seen.add((id(node), reached, discarded, keyed))
            if type(node) in (list, tuple):
                stack.extend((item, reached, discarded, keyed, at, json_at) for item in node)
                continue
            if type(node) is not dict:
                continue
            kind = _kind(node)
            if kind == "definition-ref":
                ref = str(node.get("schema_ref", ""))
                loop_reason = self.uncounted_loop_reason(ref) if class_loops and not reached[0] else None
                if loop_reason is not None:
                    # Nothing would count the levels of this loop, so the
                    # data would choose how deep the check goes on the stack.
                    return loop_reason, json_at, _type_name(ref)
                target = self.definitions.get(ref)
                if target is not None:
                    # Below this the walk is inside the named type, not the
                    # field it came from (a class sets its own name below).
                    stack.append((target, reached, discarded, keyed, (_type_name(ref), None), json_at))
                continue
            wrappable, under_wrap = _node_context(node, reached)
            if not wrappable:
                if self.repeats_recursion(node):
                    return _REPEAT_REASONS.get(kind or "") or self._union_reason(node), json_at, None
                if (discarded or not discarded_only) and self._extras_unbounded(node):
                    return (_DISCARDED_EXTRAS_REASON if discarded_only else _EXTRAS_REASON), json_at, None
                if under_wrap and kind in _FAIL_FAST_TYPES and not self._items_fail_once(node, counted_only=keyed):
                    # Below a dict's values the rule is narrower, and its fix differs.
                    if keyed and self._items_fail_once(node):
                        return _KEYED_ITEMS_REASON, json_at, None
                    return _WRAPPED_ITEMS_REASON, json_at, None
            at = _field_at(node, kind, at)
            if kind == "json" and json_at is None:
                json_at = at
            below = _child_context(node, reached)
            # Below a dict's values the key is in every error's location.
            keyed_below = keyed or (not wrappable and under_wrap and kind in _MAPPING_TYPES)
            for name, value in node.items():
                if name in _NOT_SCHEMA_KEYS:
                    continue
                discards = discarded or _discards(kind, name, node)
                if kind in ("model-fields", "typed-dict") and name == "fields" and type(value) is dict:
                    # These classes key their fields by name, so the name is known only here.
                    stack.extend(
                        (field, below, discards, keyed_below, (at[0], str(field_name)), json_at)
                        for field_name, field in value.items()
                    )
                    continue
                stack.append((value, below, discards, keyed_below, at, json_at))
        return None

    def _union_reason(self, node: dict[str, Any]) -> str:
        """Return the reason for a repeating union: whether every member that holds more of the tree is a class."""
        for choice in node.get("choices", ()):
            member = choice[0] if type(choice) is tuple else choice
            if self.reaches_recursion(member) and not self._is_class(member):
                # Only a class can carry a Literal tag field.
                return _MIXED_UNION_REASON
        return _UNION_REASON

    def _is_class(self, node: Any, *, named_tuples: bool = False) -> bool:
        """
        Whether a schema node checks a model, a dataclass or a TypedDict, below references and validators.

        With ``named_tuples``, a NamedTuple counts too: its schema is
        ``named-tuple``, or ``call`` around its arguments in older Pydantic.
        Only the loop rule of the PyPy rules asks for it, so the union
        reasons and the CPython rules keep reading classes as before.
        """
        seen: set[str] = set()
        while True:
            kind = _kind(node)
            if kind == "definition-ref":
                ref = str(node.get("schema_ref", ""))
                if ref in seen:
                    return False
                seen.add(ref)
                node = self.definitions.get(ref)
            elif kind in _FUNCTION_TYPES - {"function-plain"} or kind in ("nullable", "default"):
                node = node.get("schema")
            else:
                classes = ("model", "dataclass", "typed-dict")
                return kind in classes or (named_tuples and kind in ("named-tuple", "call"))

    def _items_fail_once(self, node: dict[str, Any], *, counted_only: bool = False) -> bool:
        """
        Whether each item of a collection that Citry cannot count as a whole is still kept in check.

        Each item, and each key of a dict, must be one the copy counts as it
        fails (``reads_json_alike``), a list or dict whose own items this
        walk reads in turn, or a check that fails with at most one error with
        a short message, so the errors grow no faster than the JSON values
        the text holds. With ``counted_only`` (a key the payload chooses sits
        above, and lands in each error's location), only counted items and
        lists or dicts pass.
        """
        if _is_fixed_tuple(node):
            # A fixed tuple has as many positions as its schema.
            return True
        for key in _ITEM_KEYS:
            schemas = node.get(key)
            for schema in schemas if type(schemas) is list else [schemas]:
                if type(schema) is not dict or self.reads_json_alike(schema):
                    continue
                inner = self._unwrap_one_value(schema)
                if _kind(inner) in _FAIL_FAST_TYPES and not _is_fixed_tuple(inner):
                    continue
                if counted_only:
                    return False
                if not self._fails_with_few_short_errors(schema):
                    return False
        return True

    def _fails_with_few_short_errors(self, node: dict[str, Any]) -> bool:
        """Whether a value fails with at most one error, whose message is short."""
        message = self.one_error_message(node)
        return message is not None and message <= _LONG_EXTRA_MESSAGE

    def _unwrap_one_value(self, node: Any) -> Any:
        """Return the schema below nodes that add at most one error of their own for the same value."""
        while True:
            kind = _kind(node)
            if kind == "definition-ref":
                ref = str(node.get("schema_ref", ""))
                if ref in self.recursive_refs:
                    return node
                node = self.definitions.get(ref)
            elif kind in ("nullable", "default") or (kind == "function-wrap" and not _is_authors_wrap(node)):
                node = node.get("schema")
            else:
                return node

    def reads_json_alike(self, node: dict[str, Any]) -> bool:
        """
        Whether a schema node reads a JSON value and its decoded Python value alike, so a wrapper may sit above it.

        Inside ``Json[...]`` a Python wrapper hands the schema below it the
        decoded Python value, so the copy may count an item there only when
        the result is the same: the same value, or the same errors.
        """
        kind = _kind(node)
        if kind == "literal":
            return all(type(value) in _JSON_SCALARS for value in node.get("expected", ()))
        if kind == "str" and (self._coerce_numbers_to_str or node.get("coerce_numbers_to_str")):
            # JSON mode writes a number from its text ("1E2" gives "100"),
            # Python mode from the float it decodes to ("100.0").
            return False
        if kind in _JSON_ALIKE_TYPES:
            return True
        if kind in _LAX_JSON_ALIKE_TYPES:
            # A strict check of these accepts a JSON string but not a Python one.
            return not (self._strict or node.get("strict"))
        if kind == "nullable":
            inner = node.get("schema")
            return type(inner) is dict and self.reads_json_alike(inner)
        if kind == "union" and node.get("mode", "smart") == "smart":
            # A smart union ranks a JSON string and a Python string differently
            # against a time or a UUID, so only members JSON writes natively
            # pick the same member in both modes.
            members = [choice[0] if type(choice) is tuple else choice for choice in node.get("choices", ())]
            return bool(members) and all(
                type(member) is dict
                and _kind(member) in _JSON_ALIKE_TYPES | {"literal"}
                and self.reads_json_alike(member)
                for member in members
            )
        return False

    def _extras_unbounded(self, node: dict[str, Any]) -> bool:
        """Whether one of the node's extra keys, extra arguments or variadic parameters can fail with many errors."""
        schemas = [node.get(key) for key in _EXTRAS_KEYS]
        if _kind(node) == "arguments-v3":
            schemas += [
                entry.get("schema")
                for entry in node.get("arguments_schema") or ()
                if type(entry) is dict and entry.get("mode") in _VARIADIC_MODES
            ]
        for schema in schemas:
            if type(schema) is not dict:
                continue
            message = self.one_error_message(schema)
            if message is None or message > _LONG_EXTRA_MESSAGE:
                return True
        return False

    def one_error_message(self, node: Any, entered: frozenset[str] = frozenset()) -> int | None:
        """
        Return the longest message ``node`` can fail with, when it can fail with at most one error; else ``None``.

        A message the author's own function raises counts as short: its
        length is the author's choice.
        """
        kind = _kind(node)
        if kind == "definition-ref":
            ref = str(node.get("schema_ref", ""))
            target = self.definitions.get(ref)
            if target is None or ref in entered:
                return None
            return self.one_error_message(target, entered | {ref})
        if kind in _SCALAR_TYPES:
            return _own_message_length(node)
        if kind in ("function-plain", "any"):
            return 0
        if kind == "custom-error" or (kind in ("union", "tagged-union") and node.get("custom_error_type")):
            # One error with the schema's own message replaces those below.
            return len(str(node.get("custom_error_message") or ""))
        parts: list[Any]
        if kind in ("nullable", "default", "function-before", "function-after", "json") or (
            kind == "function-wrap" and not _is_authors_wrap(node)
        ):
            parts = [node.get("schema")]
        elif kind == "lax-or-strict":
            parts = [node.get("strict_schema"), node.get("lax_schema")]
        elif kind == "json-or-python":
            parts = [node.get("json_schema"), node.get("python_schema")]
        elif kind == "chain":
            # Each step checks the output of the one before, and the first
            # that fails ends the chain.
            parts = list(node.get("steps") or ())
        elif kind == "tagged-union" and type(node.get("choices")) is dict:
            # A tag that matches no member gives one error listing the tags.
            parts = list(node["choices"].values())
            longest = _own_message_length(node)
            for part in parts:
                found = self.one_error_message(part, entered)
                if found is None:
                    return None
                longest = max(longest, found)
            return longest
        elif kind == "union" and len(node.get("choices") or ()) == 1:
            choice = node["choices"][0]
            parts = [choice[0] if type(choice) is tuple else choice]
        else:
            # An object, a collection, a union of several members (one error
            # per member), or a node this module does not know.
            return None
        longest = 0
        for part in parts:
            if type(part) is not dict:
                continue
            found = self.one_error_message(part, entered)
            if found is None:
                return None
            longest = max(longest, found)
        return longest

    def message_length(self, start: Any) -> int:
        """Return the longest message any check below ``start`` can give, as far as the schema sets it."""
        if type(start) is not dict:
            return 0
        return max((_own_message_length(node) for node in self.nodes(start, follow_refs=True)), default=0)

    def json_mode_differs(self) -> str | None:
        """
        Return why pydantic-core could check JSON text differently from the same values decoded, or ``None``.

        A browser write to a model State is JSON, which Citry reads back the
        way the token is read. Checking the decoded values in Python mode
        gives the same answer only when nothing in the schema depends on the
        mode: no strict check of a type JSON has no native form for (a date,
        a tuple, a model), no strict model setting or ``val_json_bytes``
        setting, no schema with separate JSON
        and Python parts that is not Pydantic's own, and no model that forbids
        extra keys and has a field with an alias. When such a model is read
        by field name, pydantic before 2.14.2 silently drops an alias-only
        key in JSON mode, while Python mode refuses it as extra data. From
        2.14.2, JSON mode refuses it too. Citry does not check the pydantic
        version and reads such a State as JSON, which is right on both.
        """
        for node in self.nodes(self.root, follow_refs=False):
            kind = _kind(node)
            config = node.get("config")
            if type(config) is dict:
                if config.get("strict"):
                    return "a strict model setting"
                if config.get("val_json_bytes") not in (None, "utf8"):
                    return "the val_json_bytes setting"
            if node.get("strict") and kind not in _JSON_NATIVE_TYPES:
                return f"a strict {kind} field"
            if kind == "json-or-python" and not _is_pydantic_own(node):
                return "a custom type that checks JSON input differently from Python input"
            if kind == "model" and _forbids_with_alias(node):
                # Read by field name, pydantic before 2.14.2 silently drops
                # such an alias key in JSON mode, while Python mode refuses it
                # as extra data. From 2.14.2 JSON mode refuses it too, so
                # reading these States as JSON is right on both.
                return "a model that forbids extra keys and has a field with an alias"
        return None

    def error_bound(self) -> int | None:
        """
        Return the most errors one check can keep once every collection stops at its first bad item.

        ``None`` means the payload decides: a recursive schema, extra keys,
        a wrap validator (which may read every item), or a node this does
        not know.
        """
        return self._bound(self.root, {}, frozenset())

    def _bound(self, node: Any, known: dict[int, int | None], entered: frozenset[str]) -> int | None:
        if type(node) is not dict:
            return 0
        if id(node) in known:
            return known[id(node)]
        kind = _kind(node)
        result: int | None
        if kind == "definition-ref":
            ref = str(node.get("schema_ref", ""))
            target = self.definitions.get(ref)
            # Recursion lets the payload choose the depth.
            if target is None or ref in self.recursive_refs or ref in entered:
                return None
            result = self._bound(target, known, entered | {ref})
        elif kind is None:
            # A field entry of a model or dataclass, or a tuple of a union member and its label.
            result = self._sum(_children(node), known, entered, own=0)
        elif kind in _SCALAR_TYPES or kind == "custom-error":
            result = 1
        elif _is_authors_wrap(node) or not _has_fixed_count(node):
            # The author's wrap validator may read every error below it and
            # retry, and extra keys are as many as the payload sends.
            result = None
        elif kind == "function-wrap":
            # Pydantic's own wrap validators call their handler once.
            result = self._sum(_children(node), known, entered, own=1)
        elif kind == "tagged-union":
            parts = [self._bound(choice, known, entered) for choice in (node.get("choices") or {}).values()]
            result = None if None in parts else max((part or 0 for part in parts), default=0) + 1
        elif kind in _BOUND_FOLLOWS_CHILDREN or kind in _FAIL_FAST_TYPES:
            # A collection stops at its first bad item, so it keeps the errors
            # of one item; a fixed tuple keeps those of each position.
            result = self._sum(_children(node), known, entered, own=1)
        else:
            # A node this module does not know may report any number of errors.
            result = None
        known[id(node)] = result
        return result

    def _sum(self, children: list[Any], known: dict[int, int | None], entered: frozenset[str], own: int) -> int | None:
        """Add up the bounds of the schemas among ``children``, which may be field mappings and lists of them."""
        total = own
        stack = list(children)
        while stack:
            child = stack.pop()
            if type(child) in (list, tuple):
                stack.extend(child)
            elif type(child) is dict and _kind(child) is None and "schema" not in child:
                # A mapping of field names to field schemas.
                stack.extend(child.values())
            elif type(child) is dict:
                bound = self._bound(child, known, entered)
                if bound is None:
                    return None
                total += bound
        return total

    def keys_from_payload(self) -> bool:
        """Whether a key the payload chooses can land in an error's path: a dict, extra keys, or ``Json`` text."""
        for node in self.nodes(self.root, follow_refs=False):
            kind = _kind(node)
            if kind in _MAPPING_TYPES or kind == "json" or node.get("extras_schema") is not None:
                return True
        return False

    def longest_message(self) -> int:
        """Return the length of the longest message the schema sets: a list of allowed values, or a pattern."""
        return max((_own_message_length(node) for node in self.nodes(self.root, follow_refs=False)), default=0)

    def reads_json(self) -> bool:
        return any(_kind(node) == "json" for node in self.nodes(self.root, follow_refs=False))


def _forbids_with_alias(node: dict[str, Any]) -> bool:
    """Whether a model schema forbids extra keys and gives a field a validation alias."""
    names = _object_names(node)
    if names is None:
        return False
    fields = _top_fields(node)
    return any(type(entry) is dict and entry.get("validation_alias") is not None for entry in fields.values())


def _own_message_length(node: dict[str, Any]) -> int:
    """Return how long a message one schema node writes into each of its errors can get, from the schema alone."""
    kind = _kind(node)
    if kind == "literal":
        return sum(len(repr(value)) + 2 for value in node.get("expected", ()))
    if kind == "enum":
        return sum(len(repr(value)) + 2 for value in node.get("members", ()))
    if kind == "tagged-union" and type(node.get("choices")) is dict:
        # A tag that matches no member lists every expected tag.
        return sum(len(repr(tag)) + 2 for tag in node["choices"])
    pattern = node.get("pattern")
    # A string pattern is repeated in its error message.
    return len(pattern) if isinstance(pattern, str) else 0


def _top_fields(root: dict[str, Any]) -> dict[str, Any]:
    """Return the field schemas of a model or dataclass core schema, by field name."""
    definitions = _definitions(root)
    node: Any = root
    # A class that refers to itself is a reference to its own definition.
    while _kind(node) in (
        "definitions",
        "definition-ref",
        "model",
        "dataclass",
        "function-before",
        "function-after",
        "function-wrap",
    ):
        node = definitions.get(str(node.get("schema_ref"))) if _kind(node) == "definition-ref" else node.get("schema")
    if _kind(node) == "model-fields" and type(node.get("fields")) is dict:
        return dict(node["fields"])
    if _kind(node) == "dataclass-args":
        return {str(entry.get("name")): entry for entry in node.get("fields", ()) if type(entry) is dict}
    return {}


# The packages whose functions and classes a json-or-python schema may use
# and still count as Pydantic's own: Pydantic and the standard library types
# it writes such schemas for.
_OWN_PACKAGES = frozenset({
    "pydantic", "pydantic_core", "ipaddress", "pathlib", "collections", "decimal", "uuid", "datetime", "re",
    "typing", "builtins", "fractions", "enum", "functools",
})  # fmt: skip


def _is_pydantic_own(node: dict[str, Any], *, follow: bool = True) -> bool:
    """
    Whether a json-or-python schema was written by Pydantic for a standard type, whose two parts read JSON alike.

    Pydantic writes such schemas for paths, IP addresses and similar types,
    with a lax part that reads the JSON text as well. An app's own type can
    give its Python part a check that refuses what its JSON part accepts, so
    any function or class from another package makes the schema the app's.
    Without ``follow``, only the node's own function is read.
    """
    inners = [node, *_Schema(node).nodes(node, follow_refs=False)] if follow else [node]
    for inner in inners:
        function = inner.get("function")
        targets = [function.get("function") if type(function) is dict else None, inner.get("cls")]
        for target in targets:
            if target is None:
                continue
            module = getattr(getattr(target, "func", target), "__module__", "") or ""
            if module.split(".")[0] not in _OWN_PACKAGES:
                return False
    return True


################################################
# BUILDING THE COPY
################################################


# Where a schema node sits in the copy: whether a Python wrapper may go there,
# and whether it is below a wrap validator, which may read every error below
# it and retry, so its collections keep reading every item.
_Context = tuple[bool, bool]
# A class field a schema node sits in, for messages: the name of the class
# or type (None when the walk started inside it) and the field's name (None
# when the node is not inside a named field of that class or type).
_FieldAt = tuple[str | None, str | None]
# The schema types of a class whose node names the class in `cls`.
_NAMED_CLASS_KINDS = frozenset({"model", "dataclass", "typed-dict", "named-tuple"})
# The schema types of one field or argument that carry the field's name.
_NAMED_FIELD_KINDS = frozenset({"dataclass-field", "named-tuple-field", "arguments-parameter"})


def _type_name(ref: str) -> str:
    """Return the name a reader knows a definition by, from Pydantic's ``module.Name:id`` reference."""
    return ref.rsplit(":", 1)[0].rsplit(".", 1)[-1]


def _field_at(node: dict[str, Any], kind: str | None, at: _FieldAt) -> _FieldAt:
    """Return the class field that a node's children sit in, given the one the node sits in."""
    if kind in _NAMED_CLASS_KINDS and node.get("cls") is not None:
        cls = node["cls"]
        return (str(getattr(cls, "__qualname__", cls)), None)
    if kind in _NAMED_FIELD_KINDS and isinstance(node.get("name"), str):
        return (at[0], node["name"])
    return at


# The keys of an object schema that hold the schema of each extra key or
# value, one check per key the payload sends.
_EXTRAS_KEYS = ("extras_schema", "extras_keys_schema", "var_args_schema", "var_kwargs_schema")
# The schema types of one field of an object, which may carry a validation alias.
_FIELD_KINDS = frozenset({"model-field", "dataclass-field", "typed-dict-field"})
# The modes of an ``arguments-v3`` parameter that checks any number of values.
_VARIADIC_MODES = frozenset({"var_args", "var_kwargs_uniform"})


def _node_context(node: Any, context: _Context) -> _Context:
    """Return the context a node itself sits in, given the context it was reached in."""
    wrappable, under_wrap = context
    # pydantic-core hands a wrap validator a Python object even in JSON mode,
    # so a wrapper above it changes nothing the wrap validator sees.
    return (True, under_wrap) if _is_authors_wrap(node) else (wrappable, under_wrap)


def _child_context(node: Any, context: _Context) -> _Context:
    """Return the context of a node's children."""
    _, under_wrap = context
    kind = _kind(node)
    if kind == "json":
        # Below `Json[...]` the schema reads JSON values again, which a Python
        # wrapper would turn into Python objects; a strict model would then
        # refuse valid data.
        return (False, under_wrap)
    if _is_authors_wrap(node):
        # Below a wrap validator pydantic-core checks the Python object the
        # validator passes on, in JSON mode too, so wrappers are safe there.
        # Pydantic's own wrap validators are left as they are: wrapping one
        # would change the label Pydantic gives it inside a union.
        return (True, True)
    return context


def _discards(kind: str | None, key: str, node: dict[str, Any]) -> bool:
    """Whether the node above may throw away the errors of the schema it holds under ``key``."""
    if kind == "union":
        return key == "choices"
    if kind == "lax-or-strict":
        return key == "strict_schema"
    if kind == "default":
        return key == "schema" and node.get("on_error") in ("default", "omit")
    return kind == "custom-error" and key == "schema"


class _Rewriter:
    """
    Copy a core schema with the changes this module describes.

    ``wrapped=False`` starts the copy where wrappers may not go (the copy for
    JSON text, and the fallback), so it gets ``fail_fast`` and nothing else,
    except at and below a wrap validator.

    A definition (a schema that ``definition-ref`` nodes point to) can be
    reached from places with different contexts, such as from inside and
    outside ``Json[...]``. Each context it is reached in gets its own copy
    under its own name, so a definition used inside ``Json[...]`` gets no
    wrappers and one used below a wrap validator keeps reading every item.

    ``text_wrappers=True`` puts a wrapper that spends for text on every check
    that parses it, even when the schema itself never checks a value twice,
    for a class that Citry's own union check may check again.

    Under the PyPy rules, each node with an app's serializer function that
    leads into recursion counts a level (``_counts_serializer``): writing a
    State out calls that function at every level, and a handler may store
    checked event data in State as it is.

    ``by_name=True`` builds the copy that checks browser writes to a model
    State, whose keys are field names. pydantic-core 2.46 (Pydantic 2.13.0)
    forgets the call's ``by_name`` setting below a wrap validator's handler,
    and every Citry wrapper is one, so this copy drops each field's
    validation alias instead: the field is then found by its name whatever
    the setting. On that version the class also forgets the setting below
    the author's own wrap validator, so there the aliases stay, and the copy
    reads keys as the class does.
    """

    def __init__(self, schema: _Schema, *, wrapped: bool, by_name: bool = False, text_wrappers: bool = False) -> None:
        self.schema = schema
        self.wrapped = wrapped
        self.by_name = by_name
        self.text_wrappers = text_wrappers
        self._names: dict[tuple[str, _Context], str] = {}

    def label(self, choice: Any) -> str | None:
        """Return the label Pydantic gives a union member in the class's own validator."""
        standalone: Any = choice
        if self.schema.definitions_list:
            standalone = {"type": "definitions", "schema": choice, "definitions": self.schema.definitions_list}
        try:
            return str(pydantic_core.SchemaValidator(standalone).title)
        except Exception:  # noqa: BLE001 - a member that cannot stand alone keeps Pydantic's default label
            return None

    def is_scalar_union(self, node: dict[str, Any]) -> bool:
        for choice in node.get("choices", ()):
            member = choice[0] if type(choice) is tuple else choice
            if _kind(member) == "definition-ref":
                member = self.schema.definitions.get(str(member.get("schema_ref", "")))
            if _kind(member) not in _SCALAR_TYPES:
                return False
        return True

    def rewrite(self, root: Any) -> Any:
        """
        Return a copy of ``root`` with this module's changes; functions and classes stay the same objects.

        The walk uses its own stack, because a schema of nested models can be
        deeper than Python's recursion limit, and a failure here would refuse
        every call to the class. Each task fills one slot (``target[key]``).
        A dict schedules its own "finish" task before its children, so the
        finish runs once every child is copied. Definitions are copied when a
        reference reaches them, once per context, into one list at the top.
        """
        result: list[Any] = [None]
        definitions: list[Any] = []
        start: _Context = (self.wrapped, False)
        stack: list[tuple[str, Any, _Context, Any, Any]] = [("enter", root, start, result, 0)]

        def reference(ref: str, context: _Context) -> str:
            # The first reference in a context schedules that context's copy.
            known = self._names.get((ref, context))
            if known is not None:
                return known
            name = f"{ref}:citry-{int(context[0])}{int(context[1])}"
            self._names[(ref, context)] = name
            target = self.schema.definitions.get(ref)
            if target is not None:
                definitions.append(None)
                index = len(definitions) - 1
                # The name goes on the finished copy, which may be a wrapper.
                stack.append(("name", name, context, definitions, index))
                stack.append(("enter", target, context, definitions, index))
            return name

        while stack:
            step, node, context, target, key = stack.pop()
            if step == "finish":
                original, copied = node
                target[key] = self.finish(original, copied, context)
                continue
            if step == "name":
                target[key]["ref"] = node
                continue
            if step == "tuple":
                target[key] = tuple(node)
                continue
            if type(node) in (list, tuple):
                items: list[Any] = [None] * len(node)
                if type(node) is tuple:
                    stack.append(("tuple", items, context, target, key))
                else:
                    target[key] = items
                stack.extend(("enter", item, context, items, index) for index, item in enumerate(node))
                continue
            if type(node) is not dict:
                target[key] = node
                continue
            kind = _kind(node)
            if kind == "definitions":
                # Its definitions are copied when a reference reaches them.
                stack.append(("enter", node.get("schema"), context, target, key))
                continue
            copied = dict(node)
            # Each copy of a definition gets its name when it is finished.
            copied.pop("ref", None)
            if kind == "definition-ref":
                copied["schema_ref"] = reference(str(node.get("schema_ref", "")), context)
                # A serializer on a reference, as in Annotated[Tree, WrapSerializer(f)]
                # inside Tree, runs at every level like one on the definition.
                counted = self._counts_serializer(node, _node_context(node, context))
                target[key] = _wrap(copied, _counted) if counted else copied
                continue
            stack.append(("finish", (node, copied), _node_context(node, context), target, key))
            below = _child_context(node, context)
            # The keys keep their order; the children fill their values in.
            stack.extend(
                ("enter", value, below, copied, name) for name, value in node.items() if name not in _NOT_SCHEMA_KEYS
            )
        if not definitions:
            return result[0]
        return {"type": "definitions", "schema": result[0], "definitions": definitions}

    def finish(self, node: dict[str, Any], copied: dict[str, Any], context: _Context) -> Any:
        """Apply this module's change to one schema node whose children are already copied."""
        result = self._change(node, copied, context)
        if self._counts_serializer(node, context):
            result = _wrap(result, _counted)
        if context[0] and (self.text_wrappers or self.schema.repeats_anywhere()):
            text_steps = self.schema.text_steps(node)
            if text_steps > TEXT_STEPS["plain"]:
                # Inside a recursive value that may be checked again, a check
                # that parses text spends each time it runs.
                long_steps = _LONG_JSON_TEXT_STEPS if _kind(node) == "json" else 0
                return _wrap(result, _text_spending(text_steps, long_steps))
        return result

    def _counts_serializer(self, node: dict[str, Any], context: _Context) -> bool:
        """
        Whether the copy counts a level at a node for its serializer function, under the PyPy rules.

        Writing a State out calls an app's serializer function at every
        level of a recursive value, and on PyPy each call stays on the
        stack, so the check counts the level that writing out will take.
        Event data counts too: a handler may store it in State as it is.
        """
        return (
            context[0]
            and STACK_SET_BY_RECURSION_LIMIT
            and _has_authors_serializer(node)
            and self.schema.reaches_recursion(node)
        )

    def _change(self, node: dict[str, Any], copied: dict[str, Any], context: _Context) -> Any:
        wrappable, under_wrap = context
        kind = _kind(node)
        if self.by_name and not under_wrap and kind in _FIELD_KINDS:
            copied.pop("validation_alias", None)
        if kind in _LAZY_ITEMS_TYPES:
            # In every context, also inside `Json[...]`: the function runs
            # after the node, so the node still reads the value it reads in
            # the class, and its items are checked before the copy returns.
            return _items_read_now(copied)
        if kind in _FAIL_FAST_TYPES:
            return self.collection(copied, wrappable=wrappable, under_wrap=under_wrap)
        if kind == "union":
            # A wrapper anywhere inside a member changes the label Pydantic
            # gives it, also where no wrapper may sit above the union itself.
            self.keep_labels(node, copied)
        if not wrappable:
            # Here a Python wrapper would turn JSON values into Python objects.
            return copied
        if kind == "json" and under_wrap:
            # Below a wrap validator the text's items may each keep an error
            # that no wrapper inside can count, so the errors are counted as
            # the text fails, before the author's function sees them.
            return _wrap(copied, _counted)
        for key in _EXTRAS_KEYS:
            # Pydantic checks every extra key before the object returns, so
            # each one is counted as it fails, as an item of a collection is.
            if type(copied.get(key)) is dict:
                copied[key] = _wrap(copied[key], _counted)
        if kind == "arguments-v3" and type(copied.get("arguments_schema")) is list:
            # A parameter that takes any number of arguments checks each one.
            copied["arguments_schema"] = [
                {**entry, "schema": _wrap(entry["schema"], _counted)}
                if type(entry) is dict and entry.get("mode") in _VARIADIC_MODES and type(entry.get("schema")) is dict
                else entry
                for entry in copied["arguments_schema"]
            ]
        repeats = self.schema.repeats_recursion(node)
        if kind == "union":
            return self.union(node, copied, repeats=repeats)
        if kind in ("model", "dataclass") and type(copied.get("schema")) is dict:
            # The inner schema is wrapped, not the object, so the object keeps its name.
            names = _object_names(node)
            copied["schema"] = _wrap(
                copied["schema"], _extras_guard(names, _counted) if names is not None else _counted
            )
            return copied
        if kind == "typed-dict":
            names = _object_names(node)
            return _wrap(copied, _extras_guard(names, _counted) if names is not None else _counted)
        if _is_authors_wrap(node):
            if repeats and type(copied.get("schema")) is dict:
                # The author's function may call its handler any number of
                # times, so each call spends for the value it checks.
                copied["schema"] = _wrap(copied["schema"], _spending(_passed_through))
            # The author's wrap validator may catch the errors below it and succeed.
            return _wrap(copied, _counted)
        if kind == "function-wrap" and STACK_SET_BY_RECURSION_LIMIT:
            # Pydantic's own wrap function (behind `Sequence[...]`, for one)
            # stays on the stack while the value below it is checked, so on a
            # recursive value it adds a Python call at every level, which the
            # nesting limit counts where STACK_SET_BY_RECURSION_LIMIT says so.
            return _wrap(copied, _counted)
        if kind == "lax-or-strict" and type(copied.get("strict_schema")) is dict:
            # Inside a union, the strict attempt's errors are thrown away
            # when the lax attempt follows.
            copied["strict_schema"] = _wrap(copied["strict_schema"], _discarded_spending if repeats else _discarded)
            if repeats and type(copied.get("lax_schema")) is dict:
                copied["lax_schema"] = _wrap(copied["lax_schema"], _spending(_passed_through))
            return copied
        if kind == "chain" and repeats:
            # Each step checks the output of the one before, so each step
            # that leads into recursion spends for the value it checks.
            copied["steps"] = [
                _wrap(step, _spending(_passed_through)) if self.schema.reaches_recursion(original) else step
                for original, step in zip(node.get("steps", ()), copied.get("steps", ()), strict=True)
            ]
            return copied
        # These nodes always throw away the errors of the schema they hold:
        # a default used on error and a custom error that replaces them.
        if (
            kind == "default" and node.get("on_error") in ("default", "omit") and type(copied.get("schema")) is dict
        ) or (kind == "custom-error" and type(copied.get("schema")) is dict):
            copied["schema"] = _wrap(copied["schema"], _discarded)
        return copied

    def collection(self, copied: dict[str, Any], *, wrappable: bool, under_wrap: bool) -> dict[str, Any]:
        if _is_fixed_tuple(copied):
            # A fixed tuple has as many positions as its schema and checks its
            # length before its items, so stopping early would change its message.
            return copied
        if under_wrap and wrappable:
            # A wrap validator may read every error and retry, so its
            # collections keep reading every item, and each item is counted
            # instead. A tuple holds a list of item schemas, one per position.
            for key in _ITEM_KEYS:
                item = copied.get(key)
                if type(item) is dict:
                    copied[key] = _wrap(item, _counted)
                elif type(item) is list:
                    copied[key] = [_wrap(entry, _counted) if type(entry) is dict else entry for entry in item]
            return copied
        if under_wrap:
            # Inside `Json[...]` below a wrap validator the author's function
            # may read every error, so the collection reads every item, as the
            # class does. Registration accepts this only when each item fails
            # with at most one short error (see `_Schema.unbounded_reason`).
            # An item that JSON and Python read alike (a number, a string, a
            # boolean, a null, a time or UUID in lax mode) can still be
            # counted as it fails; see `_Schema.reads_json_alike`.
            for key in _ITEM_KEYS:
                item = copied.get(key)
                if type(item) is dict and self.schema.reads_json_alike(item):
                    copied[key] = _wrap(item, _counted)
                elif type(item) is list:
                    alike = self.schema.reads_json_alike
                    copied[key] = [
                        _wrap(entry, _counted) if type(entry) is dict and alike(entry) else entry for entry in item
                    ]
            return copied
        copied["fail_fast"] = True
        return copied

    def keep_labels(self, node: dict[str, Any], copied: dict[str, Any]) -> None:
        """
        Give each member that holds a wrapper of the copy the label the class gives it.

        Pydantic builds a member's label from its schema, nested parts too
        (``json[union[int,function-wrap[wrap_val()]]]``), and puts it in each
        error's location, so a wrapper anywhere inside would show its own
        name there.
        """
        copied["choices"] = [
            (rewritten, label)
            if type(original) is not tuple
            # A reference's copy is built later and may be a wrapper too,
            # and the label names what the reference points to.
            and _holds_citry_wrapper(rewritten, references=True)
            and (label := self.label(original))
            else rewritten
            for original, rewritten in zip(node.get("choices", ()), copied.get("choices", ()), strict=True)
        ]

    def union(self, node: dict[str, Any], copied: dict[str, Any], *, repeats: bool) -> dict[str, Any]:
        # `keep_labels` already labelled each member that holds a wrapper.
        if self.is_scalar_union(node) and not repeats:
            # Each member reports at most one error, so a union of scalars
            # adds no more than its member count.
            return copied
        members = [choice[0] if type(choice) is tuple else choice for choice in node.get("choices", ())]
        if not repeats and not _overlap([self.schema.input_kinds(member) for member in members]):
            # At most one member can descend into any value (a dict and a
            # list, say); the others fail on its type with one error each and
            # run no wrapper. So the members need no wrapper of their own,
            # and the union's wrapper still checks the total at each level.
            return _wrap(copied, _counted)
        # Wrapping a member would change the label Pydantic puts in each error's
        # location, so every member keeps the label the class's validator gives it.
        labelled: list[Any] = []
        discard = _discarded_spending if repeats else _discarded
        for original, rewritten in zip(node.get("choices", ()), copied.get("choices", ()), strict=True):
            if type(rewritten) is tuple:
                labelled.append((_wrap(rewritten[0], discard), rewritten[1]))
                continue
            label = self.label(original)
            member = _wrap(rewritten, discard)
            labelled.append((member, label) if label is not None else member)
        copied["choices"] = labelled
        # Each member spends for its own attempt, so the union itself only counts.
        return _wrap(copied, _counted)


# Schema types that read a value the same way from JSON and from the Python
# value JSON decodes to, strict or not, and so may sit below a Python wrapper
# inside `Json[...]` (a wrapper hands the schema below it the Python value).
# See `_Schema.reads_json_alike` for the settings that change this.
_JSON_ALIKE_TYPES = frozenset({"int", "float", "str", "bool", "none"})
# Schema types that read them alike only when not strict.
_LAX_JSON_ALIKE_TYPES = frozenset({"time", "uuid"})
_JSON_SCALARS = (str, int, float, bool, type(None))


def _is_authors_wrap(node: Any) -> bool:
    """
    Whether a schema node is a wrap validator that may read every error below it and retry.

    Pydantic writes wrap validators of its own (for URLs, secrets and
    sequences), which call their handler once and keep no errors, so only
    another function counts.
    """
    return _kind(node) == "function-wrap" and not _is_pydantic_own(node, follow=False)


def _has_authors_serializer(node: Any) -> bool:
    """
    Whether a schema node writes its value out through an app's Python function, such as a ``WrapSerializer``.

    Pydantic's own serializer functions (for ``Sequence[...]`` and
    ``defaultdict``) sit on types whose check already runs Pydantic's own
    wrap function, which the copy counts at the same level.
    """
    serialization = node.get("serialization") if type(node) is dict else None
    if type(serialization) is not dict or serialization.get("type") not in ("function-wrap", "function-plain"):
        return False
    function = serialization.get("function")
    module = getattr(getattr(function, "func", function), "__module__", "") or ""
    return module.split(".")[0] not in _OWN_PACKAGES


def _function_serializer(node: Any) -> dict[str, Any] | None:
    """Return a schema node's serializer when it is a Python function (anyone's), else ``None``."""
    serialization = node.get("serialization") if type(node) is dict else None
    if type(serialization) is dict and serialization.get("type") in ("function-wrap", "function-plain"):
        return serialization
    return None


def _written_children(node: Any) -> list[Any]:
    """
    Return the nodes Pydantic may write a node's value out through: its children and its serializer's schemas.

    A serializer's ``return_schema`` (its return type) and ``schema`` say
    how Pydantic writes the value the function returns, so writing out
    walks them although the check never does.
    """
    found = _children(node)
    serializer = _function_serializer(node)
    if serializer is not None:
        found.extend(serializer[key] for key in ("return_schema", "schema") if type(serializer.get(key)) is dict)
    return found


def _written_nodes(start: Any, definitions: dict[str, Any] | None = None) -> Iterator[Any]:
    """Yield every schema node writing out may reach from ``start``, each once, following refs into ``definitions``."""
    stack = [start]
    seen: set[int] = set()
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if type(node) is not dict:
            stack.extend(_written_children(node))
            continue
        yield node
        if definitions is not None and _kind(node) == "definition-ref":
            target = definitions.get(str(node.get("schema_ref", "")))
            if target is not None:
                stack.append(target)
        stack.extend(_written_children(node))


def _written_refs(node: Any) -> set[str]:
    """Return the refs writing out may use below a node, without following them."""
    return {str(item.get("schema_ref", "")) for item in _written_nodes(node) if _kind(item) == "definition-ref"}


def serializer_return_loop(root: Any, start: Any) -> tuple[str, bool] | None:
    """
    Return the recursive type a serializer's return type below ``start`` leads into, when it has a serializer.

    A serializer's return type (``return_type=`` on a ``PlainSerializer``,
    ``WrapSerializer``, ``field_serializer`` or ``model_serializer``, and
    the one Pydantic gives a ``PlainValidator``) is the schema Pydantic
    writes the returned value with. Citry's copy counts levels only in the
    schema that checks the value, which may read it as something shallow,
    such as ``Any``. When the return type is a recursive type that calls a
    serializer function (an app's or Pydantic's) at its levels, writing
    the State out puts Python frames on the stack at every level of the
    data, which nothing counted, and on PyPy that ends the process.

    The result is the recursive type's name, and whether the serializer
    that carries the return type is the one Pydantic adds for a
    ``PlainValidator``, so the message can name what the app wrote.
    ``None`` means no serializer below ``start`` has such a return type.
    """
    # Writing out also reaches definitions that only a return type uses,
    # so they are collected along the serializers' schemas too.
    definitions: dict[str, Any] = {}
    for node in _written_nodes(root):
        ref = node.get("ref")
        if isinstance(ref, str) and _kind(node) != "definition-ref":
            definitions[ref] = node
    # The refs each definition's own nodes use, through its serializers' schemas.
    direct = {ref: _written_refs(node) for ref, node in definitions.items()}
    for node in _written_nodes(start, definitions):
        serializer = _function_serializer(node)
        returned = None if serializer is None else serializer.get("return_schema")
        if serializer is None or type(returned) is not dict:
            continue
        for ref in sorted(_reachable(_written_refs(returned), direct)):
            # Only a type on a loop nests as deep as the data does, and only
            # a serializer function on it keeps a Python frame per level.
            target = definitions.get(ref)
            looping = target is not None and ref in _reachable(direct.get(ref, set()), direct)
            if looping and any(_function_serializer(item) is not None for item in _written_nodes(target)):
                module = getattr(serializer.get("function"), "__module__", "") or ""
                return _type_name(ref), module == "pydantic.functional_validators"
    return None


def _wrap(schema: Any, function: Callable[[Any, Any], Any]) -> dict[str, Any]:
    wrapper: dict[str, Any] = {
        "type": "function-wrap",
        "function": {"type": "no-info", "function": function},
        "schema": schema,
        # Marks the wrapper as Citry's, for `_is_citry_wrapper`.
        "metadata": {_WRAPPER_MARK: True},
    }
    # References to the wrapped schema must reach the wrapper.
    if type(schema) is dict and "ref" in schema:
        wrapper["ref"] = schema.pop("ref")
    return wrapper


_WRAPPER_MARK = "citry_wrapper"


def _is_citry_wrapper(node: Any) -> bool:
    """Whether a schema node is a wrapper the copy added (see ``_wrap``)."""
    metadata = node.get("metadata") if type(node) is dict else None
    return type(metadata) is dict and metadata.get(_WRAPPER_MARK) is True


def _holds_citry_wrapper(start: Any, *, references: bool = False) -> bool:
    """
    Whether a copied schema node, or a node below it, is a wrapper the copy added; references are not followed.

    With ``references``, a reference counts too, since the copy it points to
    may be a wrapper.
    """
    stack = [start]
    while stack:
        node = stack.pop()
        if _is_citry_wrapper(node) or (references and _kind(node) == "definition-ref"):
            return True
        stack.extend(_children(node))
    return False


def _rebuild_supported() -> bool:
    """Return whether pydantic-core accepts `_use_prebuilt`, which rebuilds nested models inside Citry's copy."""
    if pydantic_core is None:
        return False
    # Build a tiny validator with the keyword rather than read the class's
    # signature: PyPy cannot read the signature of a compiled class
    # (`inspect.signature` raises there), although the keyword works (#585).
    try:
        pydantic_core.SchemaValidator(_core_schema.any_schema(), None, _use_prebuilt=False)
    except TypeError:
        return False
    return True


# Without `_use_prebuilt` a nested model keeps its own validator, which reads
# every item, so the copy would stop early only at the top level.
SUPPORTED = _rebuild_supported()


@dataclass(eq=False)
class Checker:
    """
    The copy of one class's validator, and what Citry must do around it.

    Attributes:
        validator: The copy, or ``None`` when calls must be refused.
        wrapped: Whether the copy holds counting wrappers. Without them, it
            stops collections early and nothing else.
        needs_path_limit: Whether the caller must also apply the path limit
            (``pydantic_can_report``), because the copy has no wrappers and
            its schema can make errors in step with the payload.
        refusal: Why calls are refused (``validator`` is ``None``), for the log.
        reads_json: Whether the schema reads JSON out of strings.
        longest_message: The longest ``Literal`` or ``Enum`` message.

    """

    validator: Any
    wrapped: bool
    needs_path_limit: bool = False
    refusal: str | None = None
    reads_json: bool = False
    longest_message: int = 0
    logged: bool = field(default=False, repr=False)


# One store per kind of copy: (State, by field name, checked again), see `checker_for`.
_CHECKERS: dict[tuple[bool, bool, bool], WeakKeyDictionary[type, Checker]] = {
    (False, False, False): WeakKeyDictionary(),
    (False, False, True): WeakKeyDictionary(),
    (True, False, False): WeakKeyDictionary(),
    (True, True, False): WeakKeyDictionary(),
}
_JSON_CHECKERS: WeakKeyDictionary[type, Checker] = WeakKeyDictionary()
_LOCK = threading.Lock()


def core_schema_of(cls: type) -> dict[str, Any] | None:
    """Return a Pydantic v2 class's core schema, rebuilt first when its forward references were unresolved."""
    if not getattr(cls, "__pydantic_complete__", True):
        # A model rebuilds itself; a Pydantic dataclass through a function of
        # its module. Either may still fail, and Pydantic then refuses the
        # call itself, as it would without Citry.
        rebuild = getattr(cls, "model_rebuild", None)
        if rebuild is None:
            rebuild = getattr(sys.modules.get("pydantic.dataclasses"), "rebuild_dataclass", None)
            rebuild = (
                None if rebuild is None else (lambda raise_errors, _f=rebuild: _f(cls, raise_errors=raise_errors))
            )
        if rebuild is not None:
            try:
                rebuild(raise_errors=False)
            except Exception:  # noqa: BLE001 - an unresolved class is refused by Pydantic itself at the call
                return None
    root = getattr(cls, "__pydantic_core_schema__", None)
    # The stand-in schema of an unfinished class is a Mapping but not a dict.
    return root if type(root) is dict else None


################################################
# THE CHECK THREADS
################################################

# The stack of each check thread, in bytes: 16 times the 1 MB of a Windows
# thread. Every check of event data or State, and every build of a copy,
# runs on such a thread (see `run_on_check_thread`), so how deeply nested
# data and classes Citry can check does not depend on the stack the server
# gives its own threads. Linux and macOS reserve the address range and use
# memory only for the pages a check touches; Windows counts all of it
# against the system's memory limit (its commit limit) while the thread
# lives.
CHECK_STACK_BYTES = 16 * 1024 * 1024
# How many check threads may exist at once. A thread that asks for a check
# waits for it, so this is how many requests can check data at the same
# time; the next ones wait for a free check thread, in order.
MAX_CHECK_THREADS = 32
# How many idle check threads stay running, so a request after a quiet
# spell does not pay to start one.
_KEPT_CHECK_THREADS = 2
# How long, in seconds, an idle check thread past those waits for work
# before it ends.
_CHECK_THREAD_IDLE_SECONDS = 60.0
# How often, in seconds, an idle check thread wakes during that time when
# Python runs without the GIL. There, an object one thread made and another
# thread drops is freed only when the thread that made it next runs Python
# code. A check thread makes a failed check's error and traceback (which
# reach the request data) and a check's result, and the caller drops them
# after the check thread has gone idle, so each wake frees what the caller
# dropped since the last one.
_CHECK_THREAD_WAKE_SECONDS = 1.0
# `sys._is_gil_enabled` exists from Python 3.13 on; before that the GIL is
# always on.
_IS_GIL_ENABLED: Callable[[], bool] | None = getattr(sys, "_is_gil_enabled", None)
# Keeps Citry's own thread starts from setting the process-wide stack size
# at the same time.
_STACK_SIZE_LOCK = threading.Lock()


# The `_thread` functions as they were when this module was imported. A
# server that loads the app before gevent or eventlet patches the
# standard library (such as gunicorn with `--preload`) imports Citry first,
# so these are the originals there, while a later lookup would find the
# replacements.
_IMPORTED_THREAD_FUNCTIONS = (_thread.start_new_thread, _thread.allocate_lock, _thread.get_ident, _thread.stack_size)


def _os_thread_functions() -> tuple[Callable[..., Any], Callable[[], Any], Callable[[], int], Callable[[int], int]]:
    """
    Return the functions that start an OS thread, make a lock, read the running thread's id, and set the stack size.

    gevent and eventlet can replace the ``threading`` and ``_thread``
    functions with ones that start a greenlet on the calling thread's
    stack, which would give a check no stack of its own. So Citry uses the
    original functions, whether the replacement happened before or after
    Citry was imported: a check runs on an OS thread with its own large
    stack, and the greenlet that asked for it waits without letting other
    greenlets run, even while a validator waits for I/O.
    """
    gevent_monkey = sys.modules.get("gevent.monkey")
    if gevent_monkey is not None and gevent_monkey.is_module_patched("threading"):
        names = ["start_new_thread", "allocate_lock", "get_ident", "stack_size"]
        start, allocate, ident, stack_size = gevent_monkey.get_original("_thread", names)
        return start, allocate, ident, stack_size
    patcher = sys.modules.get("eventlet.patcher")
    if patcher is not None and patcher.is_monkey_patched("thread"):
        original = patcher.original("_thread")
        return original.start_new_thread, original.allocate_lock, original.get_ident, original.stack_size
    return _IMPORTED_THREAD_FUNCTIONS


class _Job:
    """One call to run on a check thread, and what it returned or raised."""

    __slots__ = ("call", "context", "done", "outcome", "ran")

    def __init__(self, call: Callable[[], Any], allocate_lock: Callable[[], Any]) -> None:
        self.call: Callable[[], Any] | None = call
        # The caller's context variables (the request's work budget, the
        # running validation's tally, and the app's own), copied so the call
        # sees what it would see on the caller's thread.
        self.context: contextvars.Context | None = contextvars.copy_context()
        # Held until the call ends; the caller waits by acquiring it.
        self.done = allocate_lock()
        self.done.acquire()
        self.outcome: tuple[bool, Any] | None = (False, None)
        # Whether the call ran, so a failure in the thread's own loop
        # afterwards does not replace the call's outcome.
        self.ran = False

    def run(self) -> None:
        """Run the call and keep its outcome; the check thread then wakes the caller (see `_CheckThreads._serve`)."""
        call, context = self.call, self.context
        if call is None or context is None:
            # Already run: keep the outcome the caller may not have read.
            return
        # A check thread keeps its last job until the next one arrives, and
        # an idle thread can wait a long time, so the job lets go of the
        # request's data and context here rather than keep them alive.
        self.call = self.context = None
        try:
            self.outcome = (True, context.run(call))
        except BaseException as error:  # noqa: BLE001 - handed to the waiting caller, which raises it
            self.outcome = (False, error)
        self.ran = True


class _Idle:
    """An idle check thread: the lock it waits on, and the job a caller hands it."""

    __slots__ = ("job", "wake")

    def __init__(self, allocate_lock: Callable[[], Any]) -> None:
        self.wake = allocate_lock()
        self.wake.acquire()
        self.job: _Job | None = None


class _CheckThreads:
    """
    The threads with a large stack that run Citry's checks, started as they are needed.

    A job goes to an idle thread, or to a new thread while fewer than
    ``MAX_CHECK_THREADS`` exist, or else waits in a queue, which a busy
    thread empties before it goes idle. So a job waits behind other jobs
    only while that many checks already run at once.
    """

    def __init__(self) -> None:
        self.start_thread, self.allocate_lock, self.get_ident, self.stack_size = _os_thread_functions()
        self.lock = self.allocate_lock()
        self.idle: list[_Idle] = []
        self.queue: deque[_Job] = deque()
        self.count = 0
        # The ids of the running check threads (see `on_check_thread`).
        self.idents: set[int] = set()

    def run(self, call: Callable[[], Any]) -> tuple[bool, Any] | None:
        """Run ``call`` on a check thread and return what it returned or raised, or ``None`` when none can run it."""
        job = _Job(call, self.allocate_lock)
        start = False
        with self.lock:
            handed = self._hand(job)
            if not handed and self.count < MAX_CHECK_THREADS:
                self.count += 1
                start = True
            elif not handed:
                self.queue.append(job)
        if start and not self._start(job):
            with self.lock:
                self.count -= 1
                # A live check thread takes the queued job once it is done,
                # since a thread goes idle only when the queue is empty.
                if not self._hand(job):
                    if self.count == 0:
                        return None
                    self.queue.append(job)
        job.done.acquire()
        # The check thread holds on to the job until its next one, so the
        # job lets go of the result once the caller has it.
        outcome, job.outcome = job.outcome, None
        return outcome

    def _hand(self, job: _Job) -> bool:
        """Hand ``job`` to an idle thread, with ``self.lock`` held, and say whether there was one."""
        if not self.idle:
            return False
        idle = self.idle.pop()
        idle.job = job
        # Releasing a lock does not block, so it is safe under `self.lock`.
        idle.wake.release()
        return True

    def _start(self, job: _Job) -> bool:
        """Start a check thread that runs ``job`` first, and say whether it started."""
        # The stack size applies to every thread the process starts while it
        # is set, so it is put back right after this start. Another thread
        # started in this short window also gets the large stack.
        with _STACK_SIZE_LOCK:
            try:
                previous = self.stack_size(CHECK_STACK_BYTES)
            except Exception:  # noqa: BLE001 - the job is left to the caller
                # A platform without a settable stack size.
                return False
            try:
                self.start_thread(self._serve, (job,))
            except Exception:  # noqa: BLE001 - the job is left to the caller
                # A platform without threads (Pyodide sets the stack size but
                # starts no thread), or a process at its thread limit.
                return False
            finally:
                # The thread may have started, so a failure to put the size
                # back must not hand the job to the caller as well.
                try:
                    self.stack_size(previous)
                except Exception:  # noqa: BLE001 - logged, since the started thread already has the job
                    logger.exception(
                        "Citry could not set the thread stack size back after starting a check thread, so "
                        "threads the process starts from now on get a stack of %d bytes.",
                        CHECK_STACK_BYTES,
                    )
        return True

    def _serve(self, job: _Job) -> None:
        """Run jobs on this check thread, starting with ``job``, until it has waited idle too long."""
        ident = self.get_ident()
        idle: _Idle | None = None
        # The job whose caller still waits for it, if any.
        waiting: _Job | None = job
        ended = False
        try:
            self.idents.add(ident)
            # A thread dump and the app's log lines then say what this thread is.
            with suppress(Exception):
                threading.current_thread().name = "citry-check"
            idle = _Idle(self.allocate_lock)
            while True:
                job.run()
                with self.lock:
                    next_job = self.queue.popleft() if self.queue else None
                    # Set with the pop, so a failure from here on still
                    # answers the job taken off the queue.
                    waiting = next_job
                    if next_job is None:
                        self.idle.append(idle)
                # Wake the caller only once this thread is settled, so the
                # caller does not wait for the interpreter lock while this
                # thread does its bookkeeping.
                job.done.release()
                # The idle time is counted in waits, not read from a clock,
                # so code that replaces `time.monotonic` (such as freezegun
                # in an app's tests) cannot stretch or end it.
                short_waits = _short_waits()
                while next_job is None:
                    # Without the GIL, the idle time is split into short
                    # waits; with it, one wait covers it. Once its idle time
                    # is used up, a kept thread waits the whole idle time at
                    # once on any build, rather than wake every second for
                    # as long as the process runs; most callers drop a
                    # check's data within a minute.
                    short = short_waits > 0 and _gil_is_off()
                    wait = (
                        min(_CHECK_THREAD_WAKE_SECONDS, _CHECK_THREAD_IDLE_SECONDS)
                        if short
                        else _CHECK_THREAD_IDLE_SECONDS
                    )
                    if idle.wake.acquire(timeout=wait):
                        next_job, idle.job = idle.job, None
                        waiting = next_job
                        continue
                    if short:
                        short_waits -= 1
                        if short_waits:
                            # Running this loop frees what callers dropped
                            # since the last wake; then the thread waits again.
                            continue
                    with self.lock:
                        # Still idle and not needed: end. A thread that a
                        # caller picked meanwhile has its wake-up coming.
                        if idle in self.idle and self.count > _KEPT_CHECK_THREADS:
                            self.idle.remove(idle)
                            self.count -= 1
                            ended = True
                            return
                job = next_job
        except Exception:  # noqa: BLE001 - logged; a caller whose check did not run gets an error below
            # A job's own errors go to its caller, so this is a fault in
            # the loop; log it here rather than leave it to the thread's
            # default error printer.
            logger.exception("Citry's check thread stopped unexpectedly.")
        finally:
            self.idents.discard(ident)
            if not ended:
                # Only an error in this loop itself gets here (a job's own
                # errors go to its caller). Give the thread's place back, so
                # later checks can start a new thread, and answer every
                # caller still waiting on this thread, so none waits forever.
                with self.lock:
                    if idle is not None and idle in self.idle:
                        self.idle.remove(idle)
                    self.count -= 1
                    handed = idle.job if idle is not None else None
                # The current job too: its caller may not have been woken
                # yet. A job that ran keeps its outcome, and releasing the
                # lock of a caller that is already awake does no harm.
                for left in {id(each): each for each in (job, waiting, handed) if each is not None}.values():
                    if not left.ran:
                        left.outcome = (False, RuntimeError("Citry's check thread stopped unexpectedly."))
                    with suppress(RuntimeError):
                        left.done.release()


def _short_waits() -> int:
    """Return how many short waits make up a check thread's idle time when the GIL is off."""
    return max(1, math.ceil(_CHECK_THREAD_IDLE_SECONDS / _CHECK_THREAD_WAKE_SECONDS))


def _gil_is_off() -> bool:
    """Return whether Python runs without the GIL right now."""
    # Read on each wait, since an extension module imported later (such as
    # `citry_core`) can turn the GIL back on.
    return _IS_GIL_ENABLED is not None and not _IS_GIL_ENABLED()


_CHECK_THREADS = _CheckThreads()


def _new_check_threads() -> None:
    """Give a forked child its own check threads, since the parent's threads do not exist in it."""
    global _CHECK_THREADS, _STACK_SIZE_LOCK  # noqa: PLW0603 - the module's one pool and lock are replaced, not shared
    _CHECK_THREADS = _CheckThreads()
    # A thread of the parent may have held the lock at the fork.
    _STACK_SIZE_LOCK = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_new_check_threads)


def on_check_thread() -> bool:
    """Return whether the running code is on one of Citry's check threads, which have a large stack."""
    return _CHECK_THREADS.get_ident() in _CHECK_THREADS.idents


def run_on_check_thread(function: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """
    Call ``function`` on a check thread, a thread with a stack of ``CHECK_STACK_BYTES``, and return its result.

    pydantic-core checks a value and builds a validator through nested
    calls on the C stack, and so do Citry's own checks and the app's
    validators. Each nested call takes room on the thread's stack, and the
    server's own threads can have little of it: Windows gives a thread
    1 MB, and a thread Python did not start keeps the size its creator
    chose. Running every check on a thread with a fixed large stack lets
    the nesting limit be the same everywhere.

    The call sees the caller's context variables, and what it raises
    reaches the caller with its traceback. The call does not see values
    the caller keeps with ``threading.local``, and context variables it
    sets stay on the check thread. The caller waits until the call
    returns. Called on a check thread, the function runs at once on that
    thread. Code on a check thread must not hand a check to another thread
    and wait for it: when every check thread waits that way, the queued
    check never runs. Inside a running validation, the check thread's own CPU time
    counts toward the request's time limit.

    When no check thread can start (a platform without threads, such as
    Pyodide, or without a settable stack size, or a process at its thread
    limit with no check thread running), the function runs on the calling
    thread, and a validation that starts there applies the lower nesting
    limit ``SMALL_STACK_CHECK_DEPTH``.
    """
    call = functools.partial(function, *args, **kwargs) if args or kwargs else function
    if on_check_thread():
        return call()
    tally = _current_tally()
    if tally is not None and tally.budget is not None:
        # The validation's clock runs on the caller's thread, which only
        # waits, so the check thread counts the CPU time it spends itself.
        # Where `cpu_clock` is the process or wall clock (see
        # `_choose_cpu_clock`), the caller's clock counts that time as
        # well, which can only stop the request sooner.
        call = functools.partial(_clocked, tally.budget, call)
    outcome = _CHECK_THREADS.run(call)
    if outcome is None:
        return call()
    succeeded, value = outcome
    if not succeeded:
        try:
            raise value
        finally:
            # The traceback holds this frame, so without this the error and
            # the request data it reaches stay alive until the cycle
            # collector runs.
            del value, outcome
    return value


def _clocked(budget: WorkBudget, call: Callable[[], Any]) -> Any:
    """Run ``call`` with this thread's CPU time counting toward ``budget``."""
    budget.clock_on()
    try:
        return call()
    finally:
        budget.clock_off()


def _on_a_check_thread(function: Callable[..., Any]) -> Callable[..., Any]:
    """Make each call of ``function`` run on a check thread (see ``run_on_check_thread``)."""

    # The entry points in `schemas.py`, `tokens.py` and `state.py` move the
    # whole validation to a check thread already, where this calls the
    # function at once. A caller that checks without them still gets the
    # large stack for the part pydantic-core runs.
    @functools.wraps(function)
    def moved(*args: Any, **kwargs: Any) -> Any:
        return run_on_check_thread(function, *args, **kwargs)

    return moved


def _build(schema: _Schema, *, wrapped: bool, by_name: bool = False, text_wrappers: bool = False) -> Any:
    def build() -> Any:
        rewriter = _Rewriter(schema, wrapped=wrapped, by_name=by_name, text_wrappers=text_wrappers)
        copied = rewriter.rewrite(schema.root)
        return pydantic_core.SchemaValidator(copied, _top_config(schema.root), _use_prebuilt=False)

    # pydantic-core builds a validator by walking the schema through nested
    # calls on the C stack, and the copy nests deeper than the class's own
    # schema because of its wrappers, so a chain of a few hundred nested
    # models needs a large stack. The rewrite builds validators too, for the
    # labels of union members.
    return run_on_check_thread(build)


def checker_for(cls: type, *, state: bool = False, by_name: bool = False, repeated: bool = False) -> Checker | None:
    """
    Return the checker for a Pydantic v2 class's data, built on first use, or ``None`` when it has no core schema.

    ``None`` means an unfinished class: the caller keeps its own validator
    with the path limit (``pydantic_can_report``).

    Args:
        cls: The class.
        state: The class is a State. Only the fields the browser may write
            are checked at registration, so a part outside them that Citry
            could not check does not refuse calls.
        by_name: Build the copy that reads keys by field name only, for
            browser writes to a model State (see ``_Rewriter``).
        repeated: Build the copy for a check that may run again for the
            same value (see ``repeated_checks``). It always has the
            wrappers, and each check that parses text spends for it.

    """
    store = _CHECKERS[(state, by_name, repeated)]
    cached = store.get(cls)
    if cached is not None:
        return cached
    if not SUPPORTED:
        checker = Checker(None, wrapped=False, refusal=_OLD_PYDANTIC_REFUSAL)
        return _remember(store, cls, checker, complete=True)
    root = core_schema_of(cls)
    if root is None:
        return None
    schema = _Schema(root)
    common: dict[str, Any] = {"reads_json": schema.reads_json(), "longest_message": schema.longest_message()}
    complete = getattr(cls, "__pydantic_complete__", True)
    v1_class = None if state else pydantic_v1_model_in(root)
    if v1_class is not None:
        # Registration refuses this in a `data` class it can read; this
        # catches one completed later, or met inside a plain `data` class
        # behind a forward reference. The v1 check never runs on the data.
        refusal = (
            f"It holds the pydantic.v1 class {v1_class.__qualname__}, and Events checks event data with"
            f" dataclasses, annotated classes and Pydantic v2 models only. Make {v1_class.__qualname__} a Pydantic"
            " v2 model."
        )
        checker = Checker(None, wrapped=False, refusal=refusal, **common)
        return _remember(store, cls, checker, complete=complete)
    # On PyPy a recursive class inside `Json[...]` is refused too: nothing
    # counts its levels there, and each JSON string starts a fresh parse.
    found = None if state else _unbounded_field(schema, root, _WRAPPED, class_loops=STACK_SET_BY_RECURSION_LIMIT)
    if found is not None:
        # Registration refuses such a class when its schema is complete then;
        # this catches one that was completed later, or one that registration
        # does not see, such as a Pydantic class inside a plain `data` class.
        name, reason, json_at, loop_type = found
        where = f"Its field {name!r}" if name else "It"
        fixes = f"{_fix_for(reason, loop_type)}{_plain_type_fix(name, json_at)}"
        refusal = f"{where} holds a Json[...] value with {reason}. {fixes}"
        checker = Checker(None, wrapped=False, refusal=refusal, **common)
        return _remember(store, cls, checker, complete=complete)
    try:
        # Without wrappers nothing forgets the by-name setting, so that copy keeps its aliases.
        if repeated:
            validator = _build(schema, wrapped=True, by_name=by_name, text_wrappers=True)
            checker = Checker(validator, wrapped=True, **common)
        elif _needs_no_wrappers(schema, common["longest_message"]):
            checker = Checker(_build(schema, wrapped=False), wrapped=False, **common)
        else:
            checker = Checker(_build(schema, wrapped=True, by_name=by_name), wrapped=True, **common)
    except Exception:  # noqa: BLE001 - a call must never fail because the copy could not be built
        logger.exception(
            f"Citry could not build its copy of the validator for {cls.__qualname__}. It falls back to a simpler"
            " copy that stops each list and dict at its first bad item and limits the total length of field"
            " paths, or refuses the calls when that copy cannot check the class. Check that"
            f" {cls.__qualname__} builds with the installed Pydantic, and report the traceback below as a bug."
        )
        checker = _fallback(cls, schema, common)
    return _remember(store, cls, checker, complete=complete)


class FieldsCheck(NamedTuple):
    """The copy of a Pydantic dataclass's field checks, and two facts that decide how a write is checked."""

    # The copied validator of the class's fields, with the counting wrappers.
    validator: Any
    # Whether some validator of the class takes `info`, and so may read the
    # fields declared before its own as `info.data`, or some
    # `default_factory` takes the fields checked so far.
    reads_other_fields: bool
    # Whether building the class does more than check each field on its
    # own: a model validator, `__post_init__`, or a check that reads other
    # fields. Only then can the whole State refuse values that each
    # passed its field check.
    checks_across_fields: bool


# The copy of each Pydantic dataclass's field checks, or ``None`` when Citry
# could not build one (see `fields_checker_for`).
_FIELDS_CHECKERS: WeakKeyDictionary[type, FieldsCheck | None] = WeakKeyDictionary()


def fields_checker_for(cls: type) -> FieldsCheck | None:
    """
    Return a copy of a Pydantic dataclass's field checks, or ``None`` when Citry cannot build one.

    It is the class's validator without its model validators and
    ``__post_init__``: the part that checks each field, with the counting
    wrappers. ``validate_field`` assigns one browser write through it, so a
    write is checked within the request's limits on its own, while a field
    validator still sees the fields declared before its own
    (``info.data``) and its own name (``info.field_name``), as it does
    when the class is built.

    The copy does not refuse a write to a field marked
    ``Field(frozen=True)``: the class takes that assignment too, since it
    applies ``frozen=True`` only with ``validate_assignment``.
    """
    if cls in _FIELDS_CHECKERS:
        return _FIELDS_CHECKERS[cls]
    root = core_schema_of(cls)
    found = None if root is None else _dataclass_fields_schema(root)
    check = None
    if found is not None:
        node, config, wrapped = found
        # Every field is copied without `frozen=True` (see above).
        unfrozen = {
            **node,
            "fields": [
                {key: item for key, item in entry.items() if key != "frozen"} if type(entry) is dict else entry
                for entry in node.get("fields", ())
            ],
        }

        def build() -> Any:
            copied = _Rewriter(_Schema(root), wrapped=True).rewrite(unfrozen)  # type: ignore[arg-type]
            return pydantic_core.SchemaValidator(copied, config, _use_prebuilt=False)

        try:
            # A large stack, as for the copy of a whole class (see `_build`).
            validator = run_on_check_thread(build)
        except Exception:  # noqa: BLE001 - the caller then refuses the write, as for a class it cannot copy
            logger.exception(f"Citry could not build its copy of the field checks of {cls.__qualname__}.")
        else:
            reads = _reads_other_fields(root)  # type: ignore[arg-type]
            check = FieldsCheck(validator, reads, checks_across_fields=reads or wrapped)
    with _LOCK:
        _FIELDS_CHECKERS.setdefault(cls, check)
    return _FIELDS_CHECKERS[cls]


def _dataclass_fields_schema(root: dict[str, Any]) -> tuple[dict[str, Any], Any, bool] | None:
    """
    Return the schema that checks a Pydantic dataclass's fields, its config, and one more fact, or ``None``.

    The third item is true when a model validator (before, after or wrap)
    or ``__post_init__`` runs when the class is built.
    """
    definitions = _definitions(root)
    node: Any = root
    config = _top_config(root)
    wrapped = False
    # Model validators wrap the dataclass schema, and a class that refers to
    # itself is a reference to its own definition.
    while _kind(node) in (
        "definitions",
        "definition-ref",
        "dataclass",
        "function-before",
        "function-after",
        "function-wrap",
    ):
        if _kind(node) == "dataclass":
            wrapped = wrapped or bool(node.get("post_init"))
            if type(node.get("config")) is dict:
                config = node["config"]
        elif _kind(node) in ("function-before", "function-after", "function-wrap"):
            wrapped = True
        node = definitions.get(str(node.get("schema_ref"))) if _kind(node) == "definition-ref" else node.get("schema")
    if _kind(node) != "dataclass-args":
        return None
    return node, config, wrapped


def _reads_other_fields(root: dict[str, Any]) -> bool:
    """
    Return whether any check in ``root`` may read fields other than its own.

    That is a validator that takes Pydantic's ``info`` argument, which reads
    the earlier fields as ``info.data``, or a ``default_factory`` that takes
    the fields checked so far as its argument.
    """
    # A check inside a nested class reads that class's fields, not the
    # State's, but telling them apart is not worth the risk: a State with
    # one is treated as reading other fields.
    stack: list[Any] = [root]
    while stack:
        node = stack.pop()
        if type(node) is dict:
            function = node.get("function")
            if type(function) is dict and function.get("type") == "with-info":
                return True
            if node.get("default_factory_takes_data") is True:
                return True
            stack.extend(node.values())
        elif type(node) in (list, tuple):
            stack.extend(node)
    return False


@_on_a_check_thread
def validate_field(validator: Any, earlier: dict[str, Any], name: str, value: Any) -> Any:
    """
    Check one write to a Pydantic dataclass field with a copy from ``fields_checker_for``, and return its value.

    ``earlier`` holds the fields declared before ``name``, which a field
    validator reads as ``info.data``, as when the class is built. The check
    runs inside the running validation's limits and returns the checked
    value, which a later write of the batch then sees in ``info.data``.
    """
    with _counting(Checker(validator, wrapped=True), value):
        result = validator.validate_assignment(dict(earlier), name, value)
    # pydantic-core hands back the fields given with the checked value in
    # them, and the extra values.
    return result[0][name]


def json_checker_for(cls: type) -> Checker | None:
    """
    Return the checker for JSON text against a Pydantic v2 class: the copy for JSON text.

    It stops collections early, and holds wrappers only at and below a wrap
    validator. The caller applies the path limit too (``needs_path_limit``)
    when no Python check ran first, and Citry refuses at registration a
    class whose writable fields reach a part this copy cannot check within
    its limits (see ``_Schema.unbounded_reason``).
    """
    cached = _JSON_CHECKERS.get(cls)
    if cached is not None:
        return cached
    if not SUPPORTED:
        checker = Checker(None, wrapped=False, refusal=_OLD_PYDANTIC_REFUSAL)
        return _remember(_JSON_CHECKERS, cls, checker, complete=True)
    root = core_schema_of(cls)
    if root is None:
        return None
    schema = _Schema(root)
    common: dict[str, Any] = {"reads_json": schema.reads_json(), "longest_message": schema.longest_message()}
    try:
        checker = Checker(_build(schema, wrapped=False), wrapped=False, needs_path_limit=True, **common)
    except Exception:  # noqa: BLE001 - a call must never fail because the copy could not be built
        logger.exception(
            f"Citry could not build its copy of the validator for {cls.__qualname__}, so it refuses browser"
            f" writes to it. Check that {cls.__qualname__} builds with the installed Pydantic, and report the"
            " traceback below as a bug."
        )
        checker = Checker(None, wrapped=False, refusal=_NOT_COPIED_REFUSAL, **common)
    return _remember(_JSON_CHECKERS, cls, checker, complete=getattr(cls, "__pydantic_complete__", True))


# The context the whole copy starts in, for a Python-mode check and for JSON text.
_WRAPPED: _Context = (True, False)
_UNWRAPPED: _Context = (False, False)
# Where no wrapper can count them, typed extra keys are accepted only when
# their value fails with at most one error, whose message is at most this long.
_LONG_EXTRA_MESSAGE = 256
# Why a part cannot be checked where no wrapper can count it, for the
# messages at registration. Each reason has its fix in `_fix_for`.
_UNION_REASON = (
    "a union without a discriminator inside a recursive type, where two or more members hold more of the tree"
    " (as in And | Or | Cond, where And and Or hold more nodes)"
)
# The same union, when some members are not classes (a list or a tuple), so
# a Literal tag field cannot be added to every member.
_MIXED_UNION_REASON = (
    "a union without a discriminator inside a recursive type, where two or more members hold more of the tree"
    " (as in Node = list[Node] | tuple[Node, ...] | int)"
)
_CHAIN_REASON = "a chain of validators inside a recursive type, where two or more of them check the tree"
_LAX_OR_STRICT_REASON = "a recursive type with separate strict and lax checks, both of which check the tree"
_REPEAT_REASONS = {"chain": _CHAIN_REASON, "lax-or-strict": _LAX_OR_STRICT_REASON}
_RECURSIVE_CLASS_REASON = (
    "a recursive class (such as a model or dataclass that can hold itself), whose nesting Citry cannot limit"
    " while it reads JSON"
)
# On PyPy only: a recursive type of any kind, such as a list or tuple alias.
_JSON_LOOP_REASON = (
    "a recursive type (one that can hold itself), whose nesting Citry cannot limit while it reads JSON on"
    " Python implementations other than CPython, such as PyPy"
)
_EXTRAS_REASON = (
    "extra keys that the class allows and gives a type, whose values can fail with more than one error or with"
    " a message that lists many values (a model, a list or dict, a union of several types, or a Literal or"
    " Enum with many or long values)"
)
_DISCARDED_EXTRAS_REASON = (
    "extra keys that the class allows and gives a type, whose values can fail with more than one error or with"
    " a message that lists many values (a model, a list or dict, a union of several types, or a Literal or"
    " Enum with many or long values), inside a union member, an OnErrorOmit item or another default used"
    " when the value fails, or a custom error"
)
_KEYED_ITEMS_REASON = (
    "a wrap validator around it, and a list or dict inside a dict in that text whose items are not plain JSON values"
)
_WRAPPED_ITEMS_REASON = (
    "a wrap validator around it, and inside it a list or dict whose items can each fail with several errors"
    " or with a message that lists many values (such as a model, a union of several types, or a Literal or"
    " Enum with many or long values)"
)


def _needs_no_wrappers(schema: _Schema, longest_message: int) -> bool:
    """Whether the schema's worst case is small and fixed, so the copy needs ``fail_fast`` and nothing else."""
    try:
        bound = schema.error_bound()
    except RecursionError:
        # A schema deeper than Python's recursion limit gets the wrappers,
        # which work without a fixed error count.
        return False
    if bound is None:
        return False
    # A key the payload chooses lands in each error's path, and can be as
    # long as the request, so the bound must stay at the limit's floor.
    if schema.keys_from_payload():
        return bound <= MIN_ERRORS
    return (
        bound <= _FIXED_ERRORS_WITHOUT_WRAPPERS
        and bound * (longest_message + _ERROR_OVERHEAD) <= ERROR_TEXT_BUDGET // 4
    )


def _fallback(cls: type, schema: _Schema, common: dict[str, Any]) -> Checker:
    """Return the checker used when the wrapped copy cannot be built: ``fail_fast`` and the path limit."""
    # This rare path does not know which fields of a State the browser may
    # write, so any part of the class that it cannot check refuses calls.
    if schema.unbounded_reason(schema.root, _UNWRAPPED) is not None:
        # This copy has wrappers only below wrap validators, so nothing else
        # would count errors or work for such a part.
        return Checker(None, wrapped=False, refusal=_NOT_COPIED_REFUSAL, **common)
    try:
        return Checker(_build(schema, wrapped=False), wrapped=False, needs_path_limit=True, **common)
    except Exception:  # noqa: BLE001 - the last resort refuses rather than runs unchecked
        logger.exception(
            f"Citry could not build the simpler copy of the validator for {cls.__qualname__} either, so it"
            " refuses calls to it. Report the traceback below as a bug."
        )
        return Checker(None, wrapped=False, refusal=_NOT_COPIED_REFUSAL, **common)


def _remember(store: WeakKeyDictionary[type, Checker], cls: type, checker: Checker, *, complete: bool) -> Checker:
    # An unfinished class may still change, so its checker is not kept.
    if not complete:
        return checker
    with _LOCK:
        return store.setdefault(cls, checker)


def log_refusal(cls: type, checker: Checker) -> None:
    """Log once per class why its calls are refused, so the app author can tell this from bad data."""
    if checker.logged:
        return
    checker.logged = True
    logger.error(f"Citry refuses data for {cls.__qualname__}. {checker.refusal}")


# The reasons already logged for each class, so each is logged once.
_WARNED_WORK: WeakKeyDictionary[type, frozenset[str]] = WeakKeyDictionary()


def warn_if_stopped(cls: type, stop: ValidationTooCostly) -> None:
    """
    Warn once per class when a check stopped for work, CPU time, nesting, call depth or writing.

    Stay quiet when it stopped for too many errors, because the client sent
    bad data. Every place that catches a stop calls this one function, so
    each applies the same rule.
    """
    if stop.reason != "errors":
        warn_work_spent(cls, stop.reason, limit=stop.limit)


def warn_work_spent(cls: type, reason: str = "work", *, refused: bool = True, limit: int | None = None) -> None:
    """
    Warn once per class and kind that a check stopped, naming the fix; ``reason`` is a ``ValidationTooCostly`` reason.

    Pass ``refused=False`` for a browser write to a Pydantic v1 State whose
    check finished before Citry could stop it. Citry reads the clock once
    for every few hundred values a v1 model checks (see
    ``guarding_pydantic_v1``), so a check that spends its time inside one
    validator function ends with the time gone. The warning then says the
    request's later checks may be refused.

    With ``refused=True``, a v1 model gets its own advice, because Citry
    checks it with Pydantic's own validator. ``limit`` is the nesting limit
    the data went past, for ``"nesting"``.
    """
    # A refused check and one that finished past the time give different
    # advice, so each gets its own once-per-class key.
    key = reason if refused else f"{reason}-finished"
    with _LOCK:
        warned = _WARNED_WORK.get(cls, frozenset())
        if key in warned:
            return
        _WARNED_WORK[cls] = warned | {key}
    if reason == "nesting" and limit is None:
        # Pydantic's JSON reader refused the text before any class saw it.
        logger.warning(
            f"Data for {cls.__qualname__} was refused because its JSON text nests lists and objects deeper than"
            " Pydantic's JSON reader accepts. If valid data nests this deeply, send it with fewer levels of nesting."
        )
        return
    if reason == "nesting":
        logger.warning(
            f"Data for {cls.__qualname__} was refused because it nests more than {limit} objects,"
            " unions, wrap validators and Iterable values inside each other, which is as deep as Citry checks"
            " event data and State. If valid data nests this deeply, give the recursive union a discriminator,"
            " or use fewer nested classes, wrap validators and Iterable fields."
        )
        return
    if reason == "writing":
        # Pydantic's limit on writing nested values is lower on some
        # platforms than the nesting Citry checks, so the message says the
        # limit depends on the platform.
        logger.warning(
            f"A browser write to the State {cls.__qualname__} was refused because the State would nest deeper"
            " than Pydantic can write as JSON on this platform. If valid data nests this deeply, use fewer"
            " levels of nesting."
        )
        return
    if reason == "depth":
        # No traceback: it would list every frame, and any client can send
        # such data again.
        logger.warning(
            f"Data for {cls.__qualname__} was refused because checking it needs more levels of Python calls than"
            " Python allows. This usually means the browser sent deeply nested data. If the data is not deeply"
            " nested, a validator or __post_init__ of the class may be calling itself without end."
        )
        return
    if not refused:
        logger.warning(
            f"A browser write to the State {cls.__qualname__} used up the CPU time Citry allows one request"
            f" (about {WORK_SECONDS:g} second), and the check ended before Citry could stop it, so the request's"
            " later checks may be refused. Citry reads the clock once for every"
            f" {_V1_VALUES_PER_CLOCK_READ} values a Pydantic v1 model checks, so a slow validator function of the"
            " model is the likely cause. Make that validator cheaper, or use a Pydantic v2 model when the browser"
            " sends large or nested data."
        )
        return
    if is_pydantic_v1_class(cls):
        # Citry checks a v1 model with Pydantic's own validator, so the advice
        # is a discriminator on a union that holds a tree, or a Pydantic v2
        # model, which Citry checks faster.
        logger.warning(
            f"Data for {cls.__qualname__} was refused because checking it, with the checks before it in the"
            " request, used up the work or CPU time Citry allows one request (about"
            f" {WORK_SECONDS:g} second of CPU time). If valid data nests deeply, give the union that holds the tree"
            ' a discriminator, as in Field(..., discriminator="type") with a Literal "type" field on each member.'
            " Otherwise use a Pydantic v2 model when the browser sends large or nested data, or send less data per"
            " call."
        )
        return
    # Citry's own check of a plain class or dataclass does not read
    # discriminators, so the advice depends on what the class is.
    if is_pydantic_v2_class(cls):
        advice = (
            "put the discriminator on the recursive type, such as Node = Annotated[And | Or | Cond,"
            ' Field(discriminator="type")] with a Literal "type" field on each member, or use a callable'
            " Discriminator with a Tag on each member"
        )
    else:
        advice = (
            "make the recursive classes Pydantic models and put the discriminator on the recursive type, such as"
            ' Node = Annotated[And | Or | Cond, Field(discriminator="type")] with a Literal "type" field on each'
            " member, because Citry checks a plain class or dataclass itself, without reading discriminators"
        )
    if reason == "time":
        # Time runs out on a slow or busy server too, so the log names the
        # cause, and the advice applies only when the data is deep.
        logger.warning(
            f"Data for {cls.__qualname__} was refused because checking it used more CPU time than Citry allows"
            f" one request (about {WORK_SECONDS:g} s). If valid data nests deeply, {advice}. Otherwise send less"
            " data per call."
        )
        return
    logger.warning(
        f"Data for {cls.__qualname__} was refused because checking it took more work than Citry allows one"
        f" request: the data is large, or nests deeply. If valid data nests this deeply, {advice}. Otherwise"
        " send less data per call."
    )


################################################
# RUNNING THE COPY
################################################


@contextmanager
def _counting(checker: Checker, payload: Any) -> Iterator[_Tally]:
    """Run inside the validation's tally, and add each failed call's errors to it."""
    with validation_scope(payload):
        tally = _current_tally()
        assert tally is not None  # noqa: S101 - validation_scope just set it
        tally.strings_hold_keys = tally.strings_hold_keys or checker.reads_json
        tally.longest_message = max(tally.longest_message, checker.longest_message)
        before = tally.errors
        try:
            yield tally
            # The validation returned, but a part of the schema may have
            # swallowed a stop on the way (see `_Tally.stop`).
            if tally.stop is not None:
                raise tally.stop
        except pydantic_core.ValidationError as err:
            # A part of the schema that swallowed a stop for work, time or
            # nesting must not leave only the other errors to report: the data
            # gets the stop's answer, as it would without that part.
            if tally.stop is not None:
                raise tally.stop from None
            # A copy without wrappers counts here, after the call. A wrapped
            # copy's outer object already set the same total.
            tally.errors = before + err.error_count()
            tally.check()
            raise
        except RecursionError:
            # Very deep data can run out of Python frames inside the copy. It
            # gets the same answer as data nested too deeply to check.
            raise ValidationTooCostly("depth") from None


@_on_a_check_thread
def validate_python(checker: Checker, payload: Any, **options: Any) -> Any:
    """Check ``payload`` (JSON-decoded values) with the copy, in Python mode."""
    with _counting(checker, payload):
        return checker.validator.validate_python(payload, **options)


@_on_a_check_thread
def validate_init(checker: Checker, cls: type, values: dict[str, Any]) -> Any:
    """Build a Pydantic dataclass from keyword values with the copy, as its ``__init__`` would."""
    # The class's own `__init__` fills an instance Python already made. A
    # strict dataclass accepts only that form: given the keyword values
    # alone, it asks for an instance of the class.
    # `cls.__new__`, as Python itself calls it, so a class's own `__new__` runs too.
    instance = cast("Any", cls).__new__(cls)
    with _counting(checker, values):
        checker.validator.validate_python(pydantic_core.ArgsKwargs((), values), self_instance=instance)
    return instance


@_on_a_check_thread
def validate_assignment(checker: Checker, instance: Any, name: str, value: Any) -> None:
    """Check and set one field of a Pydantic dataclass with the copy, as its ``validate_assignment`` would."""
    with _counting(checker, value):
        checker.validator.validate_assignment(instance, name, value)


@_on_a_check_thread
def validate_json(checker: Checker, text: str, payload: Any, **options: Any) -> Any:
    """
    Check JSON text with the copy for JSON text, in JSON mode.

    ``payload`` is the same data decoded, which sets the error limit when a
    wrapper below a wrap validator counts a failure.
    """
    with _counting(checker, payload):
        try:
            return checker.validator.validate_json(text, **options)
        except pydantic_core.ValidationError as err:
            # Pydantic's JSON reader refuses text nested past its own depth
            # and calls it invalid. Citry answers that the data is nested
            # too deeply.
            if _json_too_deep(err):
                raise _stopped("nesting") from None
            raise


def _json_too_deep(err: Any) -> bool:
    """Return whether ``err`` is only Pydantic's JSON reader refusing text that nests deeper than it accepts."""
    if err.error_count() != 1:
        return False
    error = err.errors(include_url=False)[0]
    message = str(error.get("ctx", {}).get("error", ""))
    # Only the whole text: a `Json[...]` field's own text that nests too
    # deeply is that field's error, with the field in its location.
    return (
        error.get("type") == "json_invalid" and not error.get("loc") and message.startswith("recursion limit exceeded")
    )


################################################
# REGISTRATION CHECKS
################################################


def is_pydantic_v2_class(cls: Any) -> bool:
    """Whether ``cls`` is a Pydantic v2 model or Pydantic dataclass, which has a core schema."""
    return isinstance(cls, type) and hasattr(cls, "__pydantic_validator__") and hasattr(cls, "__pydantic_fields__")


def is_pydantic_v1_class(cls: Any) -> bool:
    """Whether ``cls`` is a Pydantic v1 model, such as a subclass of ``pydantic.v1.BaseModel``."""
    # A v2 model also has a `__fields__` attribute (deprecated, and reading it
    # warns), so the v2 test comes first.
    return (
        isinstance(cls, type)
        and not is_pydantic_v2_class(cls)
        and isinstance(getattr(cls, "__fields__", None), dict)
        and hasattr(cls, "__config__")
    )


def is_pydantic_v1_dataclass(cls: Any) -> bool:
    """Whether ``cls`` is a ``pydantic.v1`` dataclass, which keeps a v1 model in ``__pydantic_model__``."""
    return isinstance(cls, type) and is_pydantic_v1_class(cls.__dict__.get("__pydantic_model__"))


# How many values a Pydantic v1 check reads between two reads of the clock.
# A read for every value would slow each check, and this many values take
# well under a millisecond.
_V1_VALUES_PER_CLOCK_READ = 256

# How many Citry checks have the `pydantic.v1` hooks in place right now, and
# the functions the hooks replaced. The hooks stay in place only while at
# least one check needs them (see `guarding_pydantic_v1`).
_v1_hook_users = 0
_v1_originals: tuple[Any, Any, Any, Any] | None = None
_V1_HOOK_LOCK = threading.Lock()


@contextmanager
def guarding_pydantic_v1() -> Iterator[None]:
    """
    Make the Pydantic v1 checks inside this block count their errors, and stop when the request's CPU time is gone.

    Citry cannot give a Pydantic v1 model a copy of its validator the way it
    does for a v2 class, so while one of its validations runs (see
    ``validation_scope``), it hooks two places in ``pydantic.v1`` that
    every v1 check passes through. This covers a browser write to a v1
    State, and a v1 check that a validator of the author calls, which
    Citry cannot see:

    - The error wrapper's constructor, which every error goes through. A v1
      model can build many errors from a small payload, so Citry counts
      them as they are built. Each error adds to the validation's error
      total, and the check ends once the total passes the error limit. A wrapper around a nested
      model's whole ``ValidationError`` is not counted, since the errors
      inside it were counted when they were built.
    - The check of one value. Once a value passes, any errors counted while
      checking it were thrown away: a union tries its members in turn and
      drops the errors of the ones that fail when a later one accepts the
      value, and a validator of the author that runs for each item may
      build an error and catch it. So those errors leave the total again.
      The check also reads the clock once for every
      ``_V1_VALUES_PER_CLOCK_READ`` values, so a check that runs long, such
      as a union that checks the same large list again at each level of a
      tree, ends with the request's other checks when the CPU time is gone.

    Both stop the check with an error that is not a ``ValueError``, so v1
    does not catch it.

    The hooks go in when the first such block starts and come out when the
    last one ends, so outside these blocks ``pydantic.v1`` runs its own
    functions, at its own speed and with its own call depth. While a block
    runs, v1 code in another thread passes through the hooks too. Code
    outside any Citry validation finds no error total there (one context
    variable read) and calls the original function, which costs one more
    Python call per value and per error, for that time only. A Citry
    validation in that thread has its own block, so it is counted the same
    way whether or not another thread holds the hooks.

    The hooks read the error total and the clock of the ``validation_scope``
    that the current thread runs in.
    """
    installed = _add_pydantic_v1_hooks()
    try:
        yield
    finally:
        if installed:
            _remove_pydantic_v1_hooks()


def _add_pydantic_v1_hooks() -> bool:
    """Put the hooks in, or count one more user of hooks already in place; return whether they are in place."""
    global _v1_hook_users, _v1_originals  # noqa: PLW0603 - the one place that puts the hooks in
    errors_module = sys.modules.get("pydantic.v1.error_wrappers")
    fields_module = sys.modules.get("pydantic.v1.fields")
    # Only a loaded v1 model can be checked, and it loaded both modules.
    if errors_module is None or fields_module is None or not hasattr(fields_module, "ModelField"):
        return False
    with _V1_HOOK_LOCK:
        if _v1_hook_users == 0:
            wrapper, container = errors_module.ErrorWrapper, errors_module.ValidationError
            field = fields_module.ModelField
            original_init = wrapper.__dict__["__init__"]
            original_singleton = field.__dict__["_validate_singleton"]

            def counted_init(self: Any, exc: Exception, loc: Any) -> None:
                original_init(self, exc, loc)
                tally = _TALLY.get()
                if tally is not None and not isinstance(exc, container):
                    tally.errors += 1
                    tally.check()

            def guarded_singleton(self: Any, v: Any, values: Any, loc: Any, cls: Any) -> Any:
                tally = _TALLY.get()
                if tally is None:
                    # Another thread's check, or one that Citry did not start: run it as v1 would.
                    return original_singleton(self, v, values, loc, cls)
                tally.values_read += 1
                if tally.values_read % _V1_VALUES_PER_CLOCK_READ == 0 and tally.budget is not None:
                    tally.budget.spend_time(0)
                before = tally.errors
                result = original_singleton(self, v, values, loc, cls)
                if result[1] is None:
                    # The value passed, so every error counted while checking it
                    # was thrown away, and the errors leave the total.
                    tally.errors = before
                return result

            wrapper.__init__ = counted_init
            field._validate_singleton = guarded_singleton
            _v1_originals = (wrapper, original_init, field, original_singleton)
        _v1_hook_users += 1
    return True


def _remove_pydantic_v1_hooks() -> None:
    """Count one user less, and put ``pydantic.v1``'s own functions back once no check needs the hooks."""
    global _v1_hook_users, _v1_originals  # noqa: PLW0603 - the one place that takes the hooks out
    with _V1_HOOK_LOCK:
        _v1_hook_users -= 1
        if _v1_hook_users or _v1_originals is None:
            return
        wrapper, original_init, field, original_singleton = _v1_originals
        wrapper.__init__ = original_init
        field._validate_singleton = original_singleton
        _v1_originals = None


def pydantic_v1_model_in(root: dict[str, Any]) -> type | None:
    """
    Return the first ``pydantic.v1`` class that a Pydantic v2 core schema runs on its data, or ``None``.

    Pydantic v2 checks a field typed as a v1 model or v1 dataclass by
    calling that class's v1 ``validate`` method with an argument it does
    not take, so the field always fails with a ``TypeError``. A field may
    also name a method of a v1 class as its own validator, as in
    ``PlainValidator(Model.parse_obj)``, which runs a v1 check on the data.
    Both are found here. A validator that calls a v1 class from inside its
    own code, such as a lambda, cannot be seen here. A field written
    ``InstanceOf[Model]`` calls ``validate`` only in the branch that reads
    JSON. Citry checks event data as Python values, so that branch never
    runs, except inside a ``Json[...]`` field, which reads what it parsed as
    JSON.
    """
    definitions = _definitions(root)
    # Each node comes with whether a ``Json`` field reads it, because that
    # field validates what it parsed in JSON mode.
    stack: list[tuple[Any, bool]] = [(root, False)]
    seen: set[tuple[int, bool]] = set()
    while stack:
        node, reads_json = stack.pop()
        if (id(node), reads_json) in seen:
            continue
        seen.add((id(node), reads_json))
        if type(node) is dict:
            kind = _kind(node)
            if kind is not None and kind.startswith("function-"):
                owner = _v1_function_owner(node.get("function"))
                if owner is not None:
                    return owner
            elif kind == "definition-ref":
                target = definitions.get(str(node.get("schema_ref", "")))
                if target is not None:
                    stack.append((target, reads_json))
            elif kind == "json-or-python":
                stack.append((node.get("json_schema" if reads_json else "python_schema"), reads_json))
                continue
            elif kind == "json":
                stack.extend((child, True) for child in _children(node))
                continue
        stack.extend((child, reads_json) for child in _children(node))
    return None


def _v1_function_owner(function: Any) -> type | None:
    """Return the ``pydantic.v1`` class that a core schema's validator function is, or is a method of, or ``None``."""
    if type(function) is not dict:
        return None
    method = function.get("function")
    # `functools.partial(Model.parse_obj)` calls the same method.
    while isinstance(method, functools.partial):
        method = method.func
    for candidate in (method, getattr(method, "__self__", None)):
        if is_pydantic_v1_class(candidate) or is_pydantic_v1_dataclass(candidate):
            return cast("type", candidate)
    return None


def check_supported(comp_name: str, cls: Any, role: str, nested: tuple[type, ...] = ()) -> None:
    """
    Refuse a ``data`` or State class that reaches a Pydantic v2 class the installed Pydantic cannot copy.

    ``nested`` holds the Pydantic classes a plain dataclass reaches through
    its fields, which Citry checks with the copy as well, so an older
    Pydantic would refuse every call to them.

    Raises:
        RuntimeError: Pydantic is older than 2.13.0.

    """
    if SUPPORTED:
        return
    found = cls if is_pydantic_v2_class(cls) else next((item for item in nested if is_pydantic_v2_class(item)), None)
    if found is None:
        return
    version = getattr(sys.modules.get("pydantic"), "VERSION", "unknown")
    where = (
        f"the {role} {cls.__qualname__}"
        if found is cls
        else f"the {role} {cls.__qualname__} holds {found.__qualname__}, which"
    )
    msg = (
        f"Component {comp_name}: {where} is a Pydantic class, and Events needs Pydantic"
        f" {REQUIRED_PYDANTIC} or newer for Pydantic classes (installed: {version}). Upgrade Pydantic."
    )
    raise RuntimeError(msg)


def _unbounded_field(
    schema: _Schema,
    root: dict[str, Any],
    context: _Context,
    names: frozenset[str] | None = None,
    *,
    discarded_only: bool = False,
    class_loops: bool = False,
) -> tuple[str | None, str, _FieldAt | None, str | None] | None:
    """
    Return the first field (in name order) that holds a part Citry cannot check, why, and where its Json[...] is.

    ``names`` limits the walk to those top-level fields; without it every
    field is read, and then the rest of the class, which gives a ``None``
    name when the part sits outside any field. The last item is the field
    that holds the outermost ``Json[...]`` above the part, as
    ``_Schema.unbounded_part`` returns it.
    """
    fields = _top_fields(root)
    for name in sorted(fields if names is None else names):
        entry = fields.get(name)
        if entry is None:
            continue
        found = schema.unbounded_part(entry, context, discarded_only=discarded_only, class_loops=class_loops)
        if found is not None:
            return name, *found
    if names is None:
        found = schema.unbounded_part(root, context, discarded_only=discarded_only, class_loops=class_loops)
        if found is not None:
            return None, *found
    return None


def check_data_class(comp_name: str, cls: Any) -> None:
    """
    Refuse a Pydantic ``data`` class with a part Citry cannot check, when its schema is complete then.

    Raises:
        ValueError: A ``Json[...]`` field holds a part that no wrapper can
            reach and that Citry cannot count (see
            ``_Schema.unbounded_reason``), or, under the PyPy rules, a
            serializer's return type leads into a recursive type with a
            serializer (see ``serializer_return_loop``); the message names
            the field and the fix.

    """
    if not is_pydantic_v2_class(cls):
        return
    root = core_schema_of(cls)
    if root is not None:
        # A handler may store the data in State as it is, and a model or
        # dataclass instance keeps its own serializers there.
        _refuse_serializer_return_loop(comp_name, root, f"the event data class {cls.__qualname__}")
    found = (
        None
        if root is None
        else _unbounded_field(_Schema(root), root, _WRAPPED, class_loops=STACK_SET_BY_RECURSION_LIMIT)
    )
    if found is None:
        return
    name, reason, json_at, loop_type = found
    where = f"the field {name!r} of the event data class" if name else "the event data class"
    # Outside `Json[...]` the copy counts the same part, so the plain type is a fix too.
    msg = (
        f"Component {comp_name}: {where} {cls.__qualname__} holds a Json[...] value with {reason}."
        f" {_fix_for(reason, loop_type)}{_plain_type_fix(name, json_at)}"
    )
    raise ValueError(msg)


def _refuse_serializer_return_loop(comp_name: str, root: Any, owner: str) -> None:
    """
    Refuse, under the PyPy rules, a class with a serializer that writes a value out through an uncounted recursion.

    The first field (in name order) whose serializer's return type leads
    into a recursive type with a serializer of its own is named (see
    ``serializer_return_loop``). When no field has one, the class as a
    whole is checked and named. ``owner`` names the class, such as "the
    State Board".

    Raises:
        ValueError: Such a serializer was found, naming the field and the fix.

    """
    if not STACK_SET_BY_RECURSION_LIMIT:
        # CPython raises RecursionError on a write-out that nests too
        # deeply, where PyPy ends the process.
        return
    fields = _top_fields(root)
    found: tuple[str | None, str, bool] | None = None
    for field_name in sorted(fields):
        hit = serializer_return_loop(root, fields[field_name])
        if hit is not None:
            found = (field_name, *hit)
            break
    else:
        hit = serializer_return_loop(root, root)
        found = None if hit is None else (None, *hit)
    if found is None:
        return
    name, loop_type, by_validator = found
    where = f"the field {name!r} of {owner}" if name is not None else owner
    limit = (
        "at every level of the data, which Citry cannot limit on Python implementations other than CPython,"
        " such as PyPy."
    )
    if by_validator:
        msg = (
            f"Component {comp_name}: {where} has a PlainValidator whose value Pydantic writes out through"
            f" the recursive type {loop_type}, which calls a Python function {limit} Use an AfterValidator or"
            " a WrapValidator in its place."
        )
    else:
        msg = (
            f"Component {comp_name}: {where} has a serializer whose return type leads into the recursive type"
            f" {loop_type}, which has a serializer of its own. Writing the value out calls Python {limit}"
            " Remove return_type from that serializer, or annotate a field_serializer or model_serializer as"
            f" returning Any, or remove the serializer from {loop_type}."
        )
    raise ValueError(msg)


def _fix_for(reason: str, loop_type: str | None = None) -> str:
    """
    Return the usual change that removes a part Citry cannot check, as whole sentences.

    ``loop_type`` names the recursive type of a refused loop, which is
    where the wrap validator must go: one elsewhere does not count the
    loop's own levels.
    """
    if reason == _UNION_REASON:
        return (
            "Put the discriminator on the recursive type, such as"
            ' Node = Annotated[And | Or | Cond, Field(discriminator="type")], and give each member a Literal'
            ' "type" field; each node then carries that field, so update browser code that builds nodes. A'
            " callable Discriminator with a Tag on each member works too and needs no new field, when each"
            " member has a field the others lack."
        )
    if reason == _MIXED_UNION_REASON:
        return (
            "Give the recursive type a callable Discriminator with a Tag on each member, which picks the member"
            " from the value, such as Discriminator(lambda v: 'list' if isinstance(v, list) else ...)."
        )
    if reason == _CHAIN_REASON:
        return "Apply only one validator that checks the recursive type."
    if reason in (_RECURSIVE_CLASS_REASON, _JSON_LOOP_REASON):
        target = loop_type or "the recursive type"
        free_form = " For free-form JSON, Json[Any] works too." if reason == _JSON_LOOP_REASON else ""
        return (
            f"Give {target} a wrap validator of its own, so that Citry counts each of its levels; a wrap"
            " validator elsewhere does not count them. Below that validator the type reads Python values, not"
            " JSON, so a strict type refuses a date, UUID or similar value that JSON writes as a string."
            f"{free_form}"
        )
    if reason == _LAX_OR_STRICT_REASON:
        return "Give the recursive type one check for both strict and lax mode."
    if reason == _DISCARDED_EXTRAS_REASON:
        return (
            "Give the extra keys a type that fails with one short message, such as int or str, or move them out"
            " of that union member, OnErrorOmit item or custom error."
        )
    if reason == _WRAPPED_ITEMS_REASON:
        return (
            "Use one type for the items (and a dict's keys and values) that fails with one short message, such"
            " as int, str, date or a short Literal, not a union of several types. A union with None is fine, and"
            " so is a union of int, float, str and bool. Or put the wrap validator inside the Json[...], as in"
            " Json[Annotated[list[Item], WrapValidator(...)]]; your validator then does not run when the text"
            " is not valid JSON."
        )
    if reason == _KEYED_ITEMS_REASON:
        return (
            "Give those items a plain JSON type, such as int, float, str, bool or a Literal of those, or put the"
            " wrap validator inside the Json[...]; your validator then does not run when the text is not valid"
            " JSON."
        )
    return "Give the extra keys a type that fails with one short message, such as int or str."


def _plain_type_fix(name: str | None, json_at: _FieldAt | None) -> str:
    """
    Return the sentence that offers the type inside the brackets in place of ``Json[...]``, naming the field.

    ``json_at`` is the field that holds the outermost ``Json[...]`` above
    the refused part (see ``_Schema.unbounded_part``). It may be a field of
    a class deeper inside the named field, and that is the field to change.
    """
    if json_at is None:
        return ""
    owner, field = json_at
    if owner is not None and field is not None:
        where = f"the field {field!r} of {owner}"
    elif field is not None:
        where = f"the field {field!r}"
    elif owner is not None:
        where = owner
    elif name is not None:
        where = "that field"
    else:
        where = "the class"
    return (
        f" You can also replace Json[...] in {where} with the type inside its brackets (for example, Json[Tree]"
        " becomes Tree);"
        " the field then takes the value itself, not JSON text."
    )


# The other fixes the messages offer, after the one for the reason.
_LEAVE_OUT_FIX = "set _model to the fields the browser may change, without {name!r}"


_WRITE_MODES: WeakKeyDictionary[type, str] = WeakKeyDictionary()


def state_write_mode(cls: type) -> str:
    """Return ``"python"`` when browser writes to a model State can be checked in Python mode, else ``"json"``."""
    cached = _WRITE_MODES.get(cls)
    if cached is not None:
        return cached
    root = core_schema_of(cls)
    if root is None:
        return "json"
    mode = "json" if _Schema(root).json_mode_differs() is not None else "python"
    with _LOCK:
        return _WRITE_MODES.setdefault(cls, mode)


def check_state_class(comp_name: str, cls: Any, writable: frozenset[str]) -> None:
    """
    Refuse a Pydantic v2 State class that runs a ``pydantic.v1`` check, or has a writable part Citry cannot check.

    A field anywhere in the State that is typed as a ``pydantic.v1`` class,
    or checked with a method of one (see ``pydantic_v1_model_in``), is
    refused, as in a ``data`` class: Citry restores every field from the
    token without the ``pydantic.v1`` hooks, and the token can hold values
    the browser wrote. A State that is itself a ``pydantic.v1`` model is
    not a v2 class, so it passes here.

    For the rest, only the fields the browser may write (``_model``) are
    read: the server writes the others. The walk reads three kinds of part,
    each with the rules of ``_Schema.unbounded_reason``:

    - A ``Json[...]`` field, in any Pydantic State.
    - Every field of a model State that pydantic-core reads differently from
      JSON and from Python (see ``_Schema.json_mode_differs``), which Citry
      checks only by reading the writes as JSON. Here a recursive class with
      no wrap validator on its loop is refused too, since only a wrap
      validator or an ``Iterable`` field counts levels in that read.
    - The JSON read of any other model State, which runs after Citry's
      Python check has accepted the writes. Here extra keys with a type
      count only below a union member or another part whose errors are
      thrown away.

    Under the PyPy rules, every field of the State, writable or not, is
    also refused when a serializer's return type in it leads into a
    recursive type with a serializer (see ``serializer_return_loop``).

    Raises:
        ValueError: The State holds a ``pydantic.v1`` class, has a writable
            field Citry cannot check, or, under the PyPy rules, has such a
            serializer; the message names it and the fix.

    """
    if not is_pydantic_v2_class(cls):
        return
    root = core_schema_of(cls)
    if root is None:
        # The class is not finished yet; the first browser write checks it
        # once it is (see `state_refusal`). With no writable field, every
        # token holds only values the server wrote.
        if writable:
            with _LOCK:
                _PENDING_STATES[cls] = (comp_name, writable)
        return
    v1_class = pydantic_v1_model_in(root)
    if v1_class is not None:
        msg = (
            f"Component {comp_name}: the State class {cls.__qualname__} holds {v1_class.__qualname__}, which is a"
            " pydantic.v1 model or dataclass. Events checks the fields of a Pydantic v2 State with dataclasses,"
            f" annotated classes and Pydantic v2 models only. Make {v1_class.__qualname__} a Pydantic v2 model."
        )
        raise ValueError(msg)
    # Writing the State out reaches every field, also those only the
    # server writes, which may hold event data a handler stored.
    _refuse_serializer_return_loop(comp_name, root, f"the State {cls.__qualname__}")
    if not writable:
        return
    schema = _Schema(root)
    found = _unbounded_field(schema, root, _WRAPPED, writable, class_loops=STACK_SET_BY_RECURSION_LIMIT)
    if found is not None:
        name, reason, _, loop_type = found
        # The plain type is not offered: a model State refuses some of these
        # parts outside `Json[...]` too, and the browser cannot write a class
        # to a dataclass State field. The `_model` fix also works for a State
        # that never set it: then every public field is writable.
        msg = (
            f"Component {comp_name}: the writable field {name!r} of the State {cls.__qualname__} holds a"
            f" Json[...] value with {reason}. {_fix_for(reason, loop_type)} You can also"
            f" {_LEAVE_OUT_FIX.format(name=name)}."
        )
        raise ValueError(msg)
    if not hasattr(cls, "model_fields"):
        # A Pydantic dataclass State is checked in Python mode only.
        return
    why = schema.json_mode_differs()
    # Read only as JSON, the State gets no counting wrappers, so a recursive
    # class there is refused (on PyPy any recursive type); a State read as
    # Python values is limited by its Python check before the JSON read.
    found = _unbounded_field(
        schema, root, _UNWRAPPED, writable, discarded_only=why is None, class_loops=why is not None
    )
    if found is None:
        return
    name, reason, _, loop_type = found
    if why is None:
        msg = (
            f"Component {comp_name}: the writable field {name!r} of the Pydantic model State {cls.__qualname__}"
            f" holds {reason}. {_fix_for(reason, loop_type)} You can also {_LEAVE_OUT_FIX.format(name=name)}."
        )
    else:
        # Reading the State as Python values fixes the extra keys and a
        # recursive type, which the Python check counts; a lax State still
        # refuses such a union.
        mode = f"remove {why}, or " if reason in (_EXTRAS_REASON, _RECURSIVE_CLASS_REASON, _JSON_LOOP_REASON) else ""
        msg = (
            f"Component {comp_name}: Citry reads browser writes to the State {cls.__qualname__} only as JSON,"
            f" because it has {why}, and its writable field {name!r} holds {reason}. {_fix_for(reason, loop_type)} You"
            f" can also {mode}{_LEAVE_OUT_FIX.format(name=name)}."
        )
    raise ValueError(msg)


# State classes whose schema was unfinished at registration, with the
# component name and writable fields to check them against later, and the
# refusals found once they were finished.
_PENDING_STATES: WeakKeyDictionary[type, tuple[str, frozenset[str]]] = WeakKeyDictionary()
_STATE_REFUSALS: WeakKeyDictionary[type, str] = WeakKeyDictionary()


def state_refusal(cls: type) -> str | None:
    """
    Return why browser writes to a State are refused, for a State whose schema was unfinished at registration.

    Registration could not read such a class, so the first write after the
    class is finished runs the registration check, logs a refusal once, and
    keeps it for later writes. ``None`` means the writes may go on.
    """
    pending = _PENDING_STATES.get(cls)
    if pending is None:
        return _STATE_REFUSALS.get(cls)
    if core_schema_of(cls) is None:
        # Still unfinished: Pydantic itself refuses to check the write.
        return None
    comp_name, writable = pending
    try:
        check_state_class(comp_name, cls, writable)
    except ValueError as err:
        reason: str | None = str(err)
    else:
        reason = None
    with _LOCK:
        _PENDING_STATES.pop(cls, None)
        if reason is not None and cls not in _STATE_REFUSALS:
            _STATE_REFUSALS[cls] = reason
            logger.error(f"Citry refuses browser writes to {cls.__qualname__}. {reason}")
    return _STATE_REFUSALS.get(cls)
