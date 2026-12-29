"""RescueMind: a safety-governed autonomous rescue-robot agent runtime.

The package is intentionally dependency-free at runtime.  The C simulator in
``rescue_agent/`` is retained as a legacy reference implementation; the Python
runtime in this package is the supported agent stack.
"""

from __future__ import annotations

__version__ = "1.2.0"

__all__ = ["__version__"]
