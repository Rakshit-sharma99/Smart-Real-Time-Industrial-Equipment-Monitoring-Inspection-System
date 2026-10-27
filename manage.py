#!/usr/bin/env python
"""
Command-line entry point for Django administrative tasks.

Supports server startup (runserver), schema migrations (migrate),
automated tests (test), demo seeding (seed_demo), and camera workers
(run_cameras).
"""
import os
import sys

DEFAULT_SETTINGS_MODULE = "config.settings"


def _load_command_runner():
    """Import Django's CLI dispatcher or raise a clear setup error."""
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Couldn't import Django. Is the virtual environment (.venv) activated "
            "and have you run 'pip install -r requirements.txt'?"
        ) from exc
    return execute_from_command_line


def main(argv=None):
    """Configure the settings module and dispatch management commands."""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", DEFAULT_SETTINGS_MODULE)
    run_command = _load_command_runner()
    run_command(sys.argv if argv is None else argv)


if __name__ == "__main__":
    main()
