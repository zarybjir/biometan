"""Readers of incoming PoS documents, one module per document format.

Each module defines a class with ``name``, ``can_read(path)`` and ``read(path) -> list[ImportedPoS]``
(see ``pos_tool.domain.importer.Reader``) and registers an instance with
``importer.register_reader(...)`` at import time. Add the module to the import list below.
Guide (in Czech): docs/IMPORT.md.

Existing parsing code is better kept outside the repository, in the folder of Settings > Import readers
(``import_code_folder``), and connected with ``importer.register_function``
(template: docs/examples/import_adapter.py). The table reader for .csv/.xlsx with the PoS sheet column
names is in ``domain/importer.py``.
"""
# from . import example_supplier   # noqa: F401  (registers its reader)
