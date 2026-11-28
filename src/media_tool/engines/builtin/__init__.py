"""Built-in engines and their manifests.

Each child package exposes ``create_engine(record)`` and a ``manifest.json``.
Keep this package free of imports: the registry discovers manifests before any
engine code is loaded.
"""
