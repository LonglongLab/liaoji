"""进程里共用的一份 TLS 客户端上下文（PSU-2.148）。

`ssl.create_default_context()` 每次都把 Windows 证书库整个读一遍：本机单独量 18 ms，在上传进程里
（40 来条线程抢 GIL）远不止。原来 COS/API 连接池、表情 CDN、头像下载都是每条连接新建一份——
而表情是一个一条新连接。上下文包装套接字是线程安全的，校验设置与默认的完全相同：
主机名校验开、证书必须有效。谁也不许改这一份的设置；要不同设置的另建自己的。
"""

from __future__ import annotations

import functools
import ssl


@functools.cache
def client_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    # 默认本就如此；写出来是为了让「共用的这一份是什么」一眼可见。
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context
