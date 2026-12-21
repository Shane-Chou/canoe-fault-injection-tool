"""CANoe 仿真故障注入控制工具。"""

from pathlib import Path

__version__ = "2.7"


def _example_root(base):
    # ZIP extractors may wrap either archive in a folder named after the ZIP.
    wrappers = (f"示例工程_v{__version__}", f"CANoe-Examples-v{__version__}",
                "示例工程_v2.6.3", "CANoe-Examples-v2.6.3")
    roots = [base]
    if base.name.startswith(("CANoe工具_v", "CANoe-Fault-Injection-Tool-v", "CANoe-Source-v")):
        roots.append(base.parent)
    for root in roots:
        for wrapper in ("", *wrappers):
            folder = root / wrapper / "示例工程"
            if (folder / "examples/TxBench/Configuration2.cfg").is_file():
                return folder
    return base / "示例工程"


EXAMPLES = _example_root(Path(__file__).resolve().parents[2])
