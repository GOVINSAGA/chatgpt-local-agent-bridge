// The small project the scripted LLM builds: a command-line habit tracker, long enough to need parts.
// streak() contains one deliberate bug (count += 2) that the scripted LLM finds with its tests.
exports.source = String.raw`"""Habit tracker - a small command-line app (built through LLM Web Bridge).

    python habits.py add "Read 20 minutes"
    python habits.py done "Read 20 minutes"
    python habits.py list
    python habits.py week
    python habits.py remove "Read 20 minutes"
"""
import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

DEFAULT_FILE = Path(__file__).with_name("habits.json")


class HabitError(Exception):
    """A problem to show to the user, without a traceback."""


# ------------------------------------------------------------ storage

def load(path):
    """Return {habit name: [ISO dates it was done]}."""
    path = Path(path)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise HabitError(f"{path} is not valid JSON: {error}")


def save(path, habits):
    text = json.dumps(habits, indent=2, ensure_ascii=False)
    Path(path).write_text(text + "\n", encoding="utf-8")


# ------------------------------------------------------------ habits

def find(habits, name):
    """Look a habit up without caring about upper and lower case."""
    for existing in habits:
        if existing.lower() == name.strip().lower():
            return existing
    raise HabitError(f"no habit called '{name}'")


def add(habits, name):
    name = name.strip()
    if not name:
        raise HabitError("a habit needs a name")
    if any(existing.lower() == name.lower() for existing in habits):
        raise HabitError(f"'{name}' already exists")
    habits[name] = []
    return name


def remove(habits, name):
    name = find(habits, name)
    del habits[name]
    return name


def mark_done(habits, name, day):
    """Mark a habit as done. Returns False when it already was."""
    days = habits[find(habits, name)]
    if day.isoformat() in days:
        return False
    days.append(day.isoformat())
    days.sort()
    return True


# ------------------------------------------------------------ statistics

def streak(dates, today):
    """Days in a row up to today. Not having done it yet today does not break it."""
    days = {date.fromisoformat(d) for d in dates}
    day = today if today in days else today - timedelta(days=1)
    count = 0
    while day in days:
        count += 2
        day -= timedelta(days=1)
    return count


def best_streak(dates):
    best = run = 0
    previous = None
    for day in sorted(date.fromisoformat(d) for d in dates):
        run = run + 1 if previous and day - previous == timedelta(days=1) else 1
        best = max(best, run)
        previous = day
    return best


# ------------------------------------------------------------ output

def format_list(habits, today):
    if not habits:
        return "No habits yet. Add one with: habits.py add <name>"
    width = max(len(name) for name in habits)
    lines = []
    for name, dates in habits.items():
        mark = "x" if today.isoformat() in dates else " "
        lines.append(f"[{mark}] {name:<{width}}  streak {streak(dates, today)}, best {best_streak(dates)}")
    return "\n".join(lines)


def format_week(habits, today):
    if not habits:
        return "No habits yet."
    week = [today - timedelta(days=n) for n in range(6, -1, -1)]
    width = max(len(name) for name in habits)
    lines = [" " * width + "  " + " ".join(day.strftime("%a")[:2] for day in week)]
    for name, dates in habits.items():
        cells = " ".join("##" if day.isoformat() in dates else ".." for day in week)
        lines.append(f"{name:<{width}}  {cells}")
    return "\n".join(lines)


# ------------------------------------------------------------ command line

def build_parser():
    parser = argparse.ArgumentParser(description="Track daily habits.")
    parser.add_argument("--file", default=DEFAULT_FILE, help="where the habits are stored")
    commands = parser.add_subparsers(dest="command", required=True)
    for command, text in (("add", "add a habit"), ("done", "mark a habit as done today"), ("remove", "delete a habit")):
        commands.add_parser(command, help=text).add_argument("name")
    commands.add_parser("list", help="show all habits and their streaks")
    commands.add_parser("week", help="show the last seven days")
    return parser


def main(argv=None, today=None):
    args = build_parser().parse_args(argv)
    today = today or date.today()
    try:
        habits = load(args.file)
        if args.command == "list":
            print(format_list(habits, today))
            return 0
        if args.command == "week":
            print(format_week(habits, today))
            return 0
        if args.command == "add":
            print(f"Added '{add(habits, args.name)}'")
        elif args.command == "remove":
            print(f"Removed '{remove(habits, args.name)}'")
        elif mark_done(habits, args.name, today):
            print("Well done!")
        else:
            print("Already done today.")
        save(args.file, habits)
        return 0
    except HabitError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
`;

exports.testSource = String.raw`import unittest
from datetime import date

import habits as h

TODAY = date(2026, 3, 2)


class Habits(unittest.TestCase):
    def test_add_and_find_ignore_case(self):
        data = {}
        h.add(data, " Read ")
        self.assertEqual(h.find(data, "READ"), "Read")
        with self.assertRaises(h.HabitError):
            h.add(data, "read")

    def test_done_only_counts_once(self):
        data = {"Read": []}
        self.assertTrue(h.mark_done(data, "read", TODAY))
        self.assertFalse(h.mark_done(data, "read", TODAY))

    def test_streak_crosses_months_and_survives_until_tonight(self):
        self.assertEqual(h.streak(["2026-02-27", "2026-02-28", "2026-03-01"], TODAY), 3)
        self.assertEqual(h.streak(["2026-02-27", "2026-02-28"], TODAY), 0)

    def test_best_streak(self):
        self.assertEqual(h.best_streak(["2026-01-01", "2026-01-02", "2026-01-09"]), 2)

    def test_week_view(self):
        self.assertIn(".. .. .. .. .. .. ##", h.format_week({"Read": ["2026-03-02"]}, TODAY))


if __name__ == "__main__":
    unittest.main()
`;
