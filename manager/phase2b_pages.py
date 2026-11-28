"""Compatibility import for existing installations."""
from importlib import import_module as _import_module
from sys import modules as _modules

_modules[__name__] = _import_module(".import_inspection_pages", __package__)
