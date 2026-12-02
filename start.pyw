"""Launch without a console; show dependency/startup errors in a window."""
import ctypes
from pathlib import Path
import traceback

try:
    from controller import main
    main()
except Exception:
    detail = traceback.format_exc()
    try:
        Path(__file__).with_name("startup-error.log").write_text(detail, encoding="utf-8")
    except OSError:
        pass
    ctypes.windll.user32.MessageBoxW(
        None,
        "アプリを起動できませんでした。\n"
        "初回設定がまだの場合は setup.bat を実行してください。\n\n" + detail[-1800:],
        "Switch 音量コントローラー", 0x10,
    )
