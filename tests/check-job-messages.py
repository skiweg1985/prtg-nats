#!/usr/bin/env python3

"""Checks every job log message the backend can emit against the locales.

The interface renders a job log by looking the event code up as a translation
key: "jobs.iperf.enrolled" becomes "jobs.events.iperf.enrolled". A code with no
entry falls back to the raw key, so the operator watching a rollout reads
"jobs.iperf.enrolled" instead of a sentence - and nothing fails, which is how a
whole group of messages stayed untranslated for months.

The frontend's own check compares the two languages against each other and is
satisfied when a key is missing from both. This is the other direction: what
the backend logs, against what the locales carry.

Read out of the syntax tree rather than grepped. Most of these calls span
several lines, and a pattern that silently stops matching is a check that
passes while checking nothing.

Failures reported:

  1. an event code with no message in one of the languages;
  2. a message whose placeholder is not among the params of the call, so the
     interface renders "{{endpoint}}" literally;
  3. a worker saving an AppError code in a target result without its params.

Check literal params and local dicts like the probe helper's refusal params.
Calls with computed keys or "**" are still checked for their message, but
not its placeholders, because the full parameter set is unknown.

Both shapes of the call are read: context.log(code) in the handlers and
jobs.log(job, code) in the runner. A code the call picks out of a module-level
table counts as every code in that table, because any of them can be the one
that ends up in the log.

Runs on its own, without Docker or network; the exit code is 1 as soon as
one check fails.
"""

import ast
import json
import os
import re
import sys

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND_DIR = os.path.join(PROJECT_DIR, "web", "backend", "app")
LOCALES_DIR = os.path.join(PROJECT_DIR, "web", "frontend", "src", "i18n", "locales")

# What JobProgress.tsx does with the code before it looks it up.
CODE_PREFIX = "jobs."
KEY_PREFIX = "jobs.events."

PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


class Message:
    """A job event or an error the runner can store for the job page."""

    def __init__(self, path, lineno, code, params):
        self.path = path
        self.lineno = lineno
        self.code = code
        # None means "not readable from the source", which is not the same as
        # an empty set - a call without params really does hand over nothing.
        self.params = params

    @property
    def where(self):
        return "%s:%d" % (os.path.relpath(self.path, PROJECT_DIR), self.lineno)

    @property
    def key(self):
        if self.code.startswith("errors."):
            return self.code
        return KEY_PREFIX + self.code[len(CODE_PREFIX) :]


def dict_keys(node):
    """The keys of a dict literal, or None if they cannot all be read.

    A "**rest" entry arrives as a key of None, and a computed key is not a
    constant string. Either way the call may pass more than what is written
    here, so the placeholders cannot be judged.
    """
    if not isinstance(node, ast.Dict):
        return None
    names = set()
    for key in node.keys:
        if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
            return None
        names.add(key.value)
    return names


def code_tables(tree):
    """Module dicts whose values are job codes, by the name they are bound to.

    The runner picks the message for a finished job out of one of these rather
    than writing it at the call. Without them that call carries no readable
    code at all and would be skipped - which is how "Job failed: {{reason}}"
    reached an operator's screen with nothing to put in the placeholder.
    """
    tables = {}
    for node in tree.body:
        if isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        elif isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        else:
            continue
        if not isinstance(value, ast.Dict):
            continue
        codes = {
            entry.value
            for entry in value.values
            if isinstance(entry, ast.Constant)
            and isinstance(entry.value, str)
            and entry.value.startswith(CODE_PREFIX)
        }
        if not codes or len(codes) != len(value.values):
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                tables[target.id] = codes
    return tables


def codes_of(node, tables):
    """Every code one first argument to log() can turn out to be."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value} if node.value.startswith(CODE_PREFIX) else set()
    # TABLE.get(key, "jobs.fallback") - the fallback is a code like any other.
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in tables
    ):
        found = set(tables[node.func.value.id])
        for argument in node.args[1:]:
            found |= codes_of(argument, tables)
        return found
    # An IfExp picks between two codes: both can be logged.
    if isinstance(node, ast.IfExp):
        return codes_of(node.body, tables) | codes_of(node.orelse, tables)
    return set()


def error_codes():
    """AppError subclasses map constructor names to the codes sent on the wire."""
    path = os.path.join(BACKEND_DIR, "core", "errors.py")
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), filename=path)
    return {
        cls.name: "errors." + stmt.value.value
        for cls in tree.body
        if isinstance(cls, ast.ClassDef)
        for stmt in cls.body
        if isinstance(stmt, ast.Assign)
        if any(isinstance(t, ast.Name) and t.id == "code" for t in stmt.targets)
        and isinstance(stmt.value, ast.Constant)
    }


def local_params(tree, name):
    """Follow a local dict literal and explicit additions up to the call site."""
    for scope in ast.walk(tree):
        if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not (scope.lineno <= name.lineno <= scope.end_lineno):
            continue
        keys = None
        for stmt in ast.walk(scope):
            if not isinstance(stmt, ast.Assign) or stmt.lineno >= name.lineno:
                continue
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == name.id:
                    keys = dict_keys(stmt.value)
                elif (
                    keys is not None
                    and isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == name.id
                ):
                    if not isinstance(target.slice, ast.Constant):
                        return None
                    keys.add(target.slice.value)
        return keys
    return None


def check_target_params(path, node, problems):
    """A target can receive any AppError. Keep its interpolation params intact."""
    fields = {
        k.value: v for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant)
    }
    code = fields.get("code")
    if not isinstance(code, ast.Attribute) or code.attr != "code":
        return
    params = fields.get("params")
    if not (
        isinstance(params, ast.Attribute)
        and params.attr == "params"
        and ast.dump(params.value) == ast.dump(code.value)
    ):
        problems.append(
            "%s:%d: target result stores an error code without its params"
            % (os.path.relpath(path, PROJECT_DIR), node.lineno)
        )


def message_calls(path, errors, problems):
    with open(path, "r", encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), filename=path)

    tables = code_tables(tree)
    handler = os.path.basename(os.path.dirname(path)) == "handlers"
    for node in ast.walk(tree):
        if handler and isinstance(node, ast.Dict):
            check_target_params(path, node, problems)
        if not isinstance(node, ast.Call):
            continue
        # Two shapes reach the same log: a handler calls context.log(code) and
        # the runner calls jobs.log(job, code). Looking only at the first
        # argument checked the handlers and left the runner - the one place
        # that logs how a job ended - unchecked.
        codes = set()
        if isinstance(node.func, ast.Attribute) and node.func.attr == "log":
            for argument in node.args:
                codes = codes_of(argument, tables)
                if codes:
                    break
        elif isinstance(node.func, ast.Name) and node.func.id in errors:
            codes = {errors[node.func.id]}
        if not codes:
            continue

        params = set()
        for keyword in node.keywords:
            if keyword.arg == "params":
                if isinstance(keyword.value, ast.Name):
                    params = local_params(tree, keyword.value)
                else:
                    params = dict_keys(keyword.value)
        for code in sorted(codes):
            yield Message(path, node.lineno, code, params)


def collect_calls(problems):
    found = []
    errors = error_codes()
    for root, _, files in os.walk(BACKEND_DIR):
        for name in sorted(files):
            if name.endswith(".py"):
                found.extend(message_calls(os.path.join(root, name), errors, problems))
    return sorted(found, key=lambda call: (call.path, call.lineno))


def flatten(value, prefix=""):
    flat = {}
    for key, entry in value.items():
        path = "%s.%s" % (prefix, key) if prefix else key
        if isinstance(entry, dict):
            flat.update(flatten(entry, path))
        else:
            flat[path] = str(entry)
    return flat


def load_locales():
    tables = {}
    for name in sorted(os.listdir(LOCALES_DIR)):
        if not name.endswith(".json"):
            continue
        with open(os.path.join(LOCALES_DIR, name), "r", encoding="utf-8") as handle:
            tables[name[: -len(".json")]] = flatten(json.load(handle))
    return tables


def main():
    tables = load_locales()
    if not tables:
        print("no locale files found under %s" % LOCALES_DIR, file=sys.stderr)
        return 1

    problems = []
    calls = collect_calls(problems)
    if not any(call.code.startswith(CODE_PREFIX) for call in calls):
        print("no context.log() calls found under %s" % BACKEND_DIR, file=sys.stderr)
        return 1

    for call in calls:
        for language in sorted(tables):
            table = tables[language]
            keys = [call.key]
            if call.key + "_one" in table or call.key + "_other" in table:
                keys = [call.key + suffix for suffix in ("_one", "_other")]
            keys.extend(
                call.key + suffix for suffix in (".cause", ".action")
                if call.key + suffix in table
            )
            for key in keys:
                if key not in table:
                    problems.append(
                        "%s: no %s message for %s" % (call.where, language, key)
                    )
                    continue
                if call.params is None:
                    continue
                for name in sorted(set(PLACEHOLDER.findall(table[key])) - call.params):
                    problems.append(
                        "%s: %s message for %s uses {{%s}}, which the call does "
                        "not pass" % (call.where, language, key, name)
                    )

    if problems:
        print(
            "job message check failed with %d problem(s):" % len(problems),
            file=sys.stderr,
        )
        for problem in problems:
            print("  - %s" % problem, file=sys.stderr)
        return 1

    codes = sorted({call.code for call in calls})
    print(
        "job messages are complete: %d codes in %d call(s), across %s"
        % (len(codes), len(calls), ", ".join(sorted(tables)))
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
