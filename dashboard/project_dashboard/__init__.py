"""The project dashboard: where The Cookie Jar's repository stands, from its own sources.

A developer tool. It is not part of the app, the bridge or the integration, and
nothing in them imports it. See ``docs/project-dashboard.md``.

The layers, each of which knows only the one below it:

    collect/    reads a source and returns what it said
    normalise   turns that into the records of ``model``
    rules/      works out states, findings and tasks from the records
    build       runs the three and returns one snapshot
    server, export   hand the snapshot to the interface in ``static/``
"""
