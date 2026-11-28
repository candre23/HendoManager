"""Compatibility import for existing installations."""
from importlib import import_module as _import_module
from sys import modules as _modules

_modules[__name__] = _import_module(".legacy_lineup_retirement", __package__)
