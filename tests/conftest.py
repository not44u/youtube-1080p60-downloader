"""测试前的环境清理：让 yt-dlp 别往 stderr 打"Python 版本已弃用"的提示。

必须在 import yt_dlp 之前调用。
"""

import warnings


def quiet_ytdlp() -> None:
    try:
        import yt_dlp
        from yt_dlp.utils import IN_CLI
    except ImportError:  # pragma: no cover
        return
    try:
        IN_CLI.value = False
    except AttributeError:  # pragma: no cover - 旧版 yt-dlp
        pass
    # 这行提示是 yt-dlp 直接往 stderr 打的，只能把方法替换成空实现
    try:
        yt_dlp.YoutubeDL.deprecated_feature = lambda self, message: None
    except AttributeError:  # pragma: no cover
        pass
    warnings.filterwarnings("ignore", message=r"(?i).*deprecat.*")
