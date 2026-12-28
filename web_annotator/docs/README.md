# ZhaoLora 网页标注工具

面向 LoRA / Pony 训练数据整理的本地 Web 流水线。

## 启动

配置统一经 `web_annotator/.env` 提供，进程环境变量仅用于补充 `.env` 未定义的键；同名键以 `.env` 为准（无 CLI 参数），从仓库根目录启动：

```bash
.venv/bin/uvicorn server:app --app-dir web_annotator --host 0.0.0.0 --port 8765
```

默认监听 `http://0.0.0.0:8765`。`ANNOTATOR_DATA_DIR` 指向**任务根**（例如
`datasets/`，相对启动时工作目录解析），不是某一个角色子目录。首次使用请复制
`web_annotator/.env.example` 为 `web_annotator/.env` 并填写 `ANNOTATOR_DATA_DIR`
等配置。

## 首页

左侧上方为 **任务**；下方 **文档** 从概览起列出各模块说明。顶部标签栏最左的开关可将其收起，
收起后正文占满宽度。

1. 在输入框填写或补全任务目录名，点击 **添加任务** 写入清单。
2. 卡片可 **进入**、**复制链接**、**完成**；已完成任务可 **重新打开**。
3. 磁盘上已有子目录但未登记时，不会自动出现；补全列表只提示尚未登记的合法目录名。

## 推荐流程

进入某个任务后，按顶栏切换模块：

1. [美学](?doc=aesthetic) — 美学评分、WD14 评分项与缓存  
2. [筛选](?doc=filter) — 浏览、排序、删除不合格样本；可从 Gelbooru / Danbooru / e621 写入  
3. [去重](?doc=dedupe) — 相似图分组清理  
4. [裁剪](?doc=crop) — 部位选区输出  
5. [蒙版](?doc=paint) — 绘制 Alpha（可选）  
6. [标签](?doc=tags) — WD14 自动生成 + 频率统计  
7. [标签检查](?doc=tag-check) — 瀑布流检查标签存在性与位置，点击卡片补齐  
8. [描述](?doc=caption) — 调用 OpenAI 兼容视觉模型生成自然语言描述，写入 `captions.json`  
9. [就绪](?doc=ready) — 生成训练用 TOML 片段  

目录与元数据约定见 [目录约定](?doc=layout)。
