# htmx.min.js is htmx 2.0.4's release build, unmodified (Zero-Clause BSD: free to redistribute, no notice needed).
# The browser tests serve it so they need no network.
import sys
from pathlib import Path

# The browser tests import each other (test_return_position uses test_foundation's fixtures).
sys.path.insert(0, str(Path(__file__).parent))
