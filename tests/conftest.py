import sys
from pathlib import Path

# 配布スキル配下の scripts/ を import path に追加して check_* を直接 import できるようにする
SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "skills" / "seihon" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
