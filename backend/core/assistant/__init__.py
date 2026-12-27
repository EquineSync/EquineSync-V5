"""Stead, the in-app AI assistant (FD-2026-12-18-01).

Step 1a holds only the tool runner: the fixed tool list (``tools``), the runner that sends each tool call as an
in-process GET through the app itself (``runner``), and the filter that withholds young riders' rows (``minors``).
There is no provider, no route and no screen yet. Everything here is off unless ``AI_FEATURES`` names
``assistant_chat``; with it off, ``server.py`` does not import this package.
"""
