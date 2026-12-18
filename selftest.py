# -*- coding: utf-8 -*-
"""离线验证控制台事件输出：直接跑一次 DSH，不经过 QQ。"""
import sys

import core

prompt = " ".join(sys.argv[1:]) or "use web_search to check today shanghai weather and answer in one line"
answer, sid = core.ask_dsh("selftest", prompt)
print("ANSWER= %s" % answer)
print("SESSION= %s" % sid)
