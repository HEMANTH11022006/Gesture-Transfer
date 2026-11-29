import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

tcl_dir = os.path.join(sys.prefix, "tcl", "tcl8.6")
tk_dir = os.path.join(sys.prefix, "tcl", "tk8.6")
if os.path.isdir(tcl_dir):
    os.environ["TCL_LIBRARY"] = tcl_dir
if os.path.isdir(tk_dir):
    os.environ["TK_LIBRARY"] = tk_dir
