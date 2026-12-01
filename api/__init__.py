"""路由模块：从 server.py 拆出来的 APIRouter 组（机械迁移，逻辑不变）。

约定只有一条：每组导出 `build(srv)`，`srv` 是 server 模块本身。
用「传模块对象」而不是 `import server`，是因为 `python server.py` 启动时模块名是
`__main__`，`import server` 会再加载一份、状态就分裂了。传对象则两种启动方式
读到的是同一份状态，测试里 patch `server.X` 也照常生效。
"""
