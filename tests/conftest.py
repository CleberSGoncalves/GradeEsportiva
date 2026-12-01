# tests/conftest.py
import os
import sys
import tempfile
from pathlib import Path

# Isola banco SQLite e logs de teste antes de importar app.*
_TEST_TMP = Path(tempfile.mkdtemp(prefix="grade_esportiva_test_"))
os.environ["GRADE_DATA_DIR"] = str(_TEST_TMP / "data")
os.environ["GRADE_LOGS_DIR"] = str(_TEST_TMP / "logs")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
