"""BCI bridge: the durable Intelligence migration suite lives in tests/."""
import importlib.util
from pathlib import Path
import sys
import unittest

TARGET = (Path(__file__).resolve().parents[1]
          / "tests" / "test_intelligence_migration.py")


def load_tests(loader, standard_tests, pattern):
    spec = importlib.util.spec_from_file_location(
        "intelligence_migration_suite", TARGET)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return loader.loadTestsFromModule(module)
