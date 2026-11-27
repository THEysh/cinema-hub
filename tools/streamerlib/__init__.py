# -*- coding: utf-8 -*-
"""边下边播的实现，按依赖方向拆成 7 个模块（P3）。

    core → sources → probes → subs → hls → page → http

入口仍是 tools/streamer.py（薄壳 re-export 全部公开名字），
所以 `import streamer` / `python3 streamer.py` 的行为和拆之前完全一样。
"""
