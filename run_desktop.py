"""PyInstaller 入口：桌面客户端。

打包产物是窗口程序（console=False）：启动期异常不会打到终端，Windows 上还会弹一个没人点的
错误对话框，CI 冒烟因此表现为「卡住且无结果」。这里兜一层：--self-test 模式下把启动异常
（含 import 失败）写进自检结果文件再退出，便于流水线定位。
"""

import json
import os
import sys
import tempfile
import traceback

SELF_TEST = "--self-test" in sys.argv[1:]


def _write_selftest_failure(exc: BaseException) -> int:
    result = {"ok": False, "error": f"{type(exc).__name__}: {exc}",
              "traceback": traceback.format_exc()}
    path = os.path.join(tempfile.gettempdir(), "fxybridge-selftest.json")
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False)
    except OSError:
        pass
    print(json.dumps(result, ensure_ascii=False), file=sys.stderr)
    return 1


if __name__ == "__main__":
    try:
        from fxy_bridge.desktop import main
    except BaseException as exc:  # noqa: BLE001 - 启动期任何异常都要落盘
        if SELF_TEST:
            raise SystemExit(_write_selftest_failure(exc))
        raise
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001
        if SELF_TEST:
            raise SystemExit(_write_selftest_failure(exc))
        raise
