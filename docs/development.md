# 研析目录与开发指南

[返回首页](../README.md) · [安装和启动](../README.md#快速启动) · [按专业定制](../README.md#按专业定制)

## 从哪里改起

| 任务 | 入口 | 验证位置 |
| --- | --- | --- |
| 修改默认研究方向、标签和术语 | [默认配置](../config/default.json)、[配置读写](../backend/shared/profile.py) | [研究设置测试](../tests/shared/test_profile.py) |
| 更换批量导入的书目格式 | [CSV 示例](../config/papers.example.csv)、[论文目录](../backend/library/init_catalog.py) | [书目导入测试](../tests/library/test_paper_catalog.py) |
| 接入检索来源、处理跨库重复记录 | [检索路由](../backend/library/references.py)、[标识匹配](../backend/library/discovery.py)、[多库检索](../frontend/library/js/multi-search.js) | [跨库保存](../tests/library/test_references.py)、[来源返回顺序](../tests/library/multi_search.mjs) |
| 修改文献导入和导出 | [Zotero](../backend/library/zotero_local.py)、[CSL 和 Obsidian](../backend/library/reference_export.py)、[文献管理](../frontend/library/js/reference-manager.js) | [本机附件边界](../tests/library/test_zotero_local.py)、[导出与卡片](../tests/library/test_references.py) |
| 维护全文、回收站和阅读状态 | [全文存储](../backend/library/paper_store.py)、[阅读桥接](../backend/reading/team.py)、[从库导入](../frontend/library/js/paper-membership.js)、[处理入口](../frontend/library/js/paper-access.js) | [批量导入](../tests/library/test_batch_import.py)、[独立状态](../tests/reading/test_status_separation.py) |
| 调整全文定位和双语阅读 | [原文预览](../frontend/reading/minimap.js)、[段落位置](../frontend/reading/position.js)、[全文阅读器](../frontend/library/js/full-reader.js)、[翻译范围](../frontend/reading/translation-view.js) | [阅读位置](../tests/reading/position.mjs)、[章节与跨页提示](../tests/reading/translation_view.mjs) |
| 维护精读后的方法组件提取 | [组件任务](../backend/reading/component_jobs.py)、[页面进度](../frontend/reading/component-progress.js)、[研究证据](../frontend/reading/research-data.js) | [进度与重试](../tests/reading/component_progress.mjs)、[研究设置和组件更新](../tests/reading/research_profile.mjs) |
| 调整前沿检索和选文 | [前沿服务](../backend/library/frontier.py)、[前沿页面](../frontend/library/js/frontier.js) | [前沿测试](../tests/library/test_frontier.py) |
| 调整精读、问答或审稿 | [阅读后端](../backend/reading/)、[提示词](../backend/reading/prompts/)、[阅读页面](../frontend/reading/) | [阅读测试和样例](../tests/reading/) |
| 调整实验结果导入和对比 | [实验记录](../backend/library/experiments.py)、[统计规则](../backend/library/experiment_comparison.py)、[对比页面](../frontend/library/js/experiment-comparison.js) | [结果对比](../tests/library/test_experiment_comparison.py)、[写作引用](../tests/library/test_experiment_writing.py) |
| 更新「模型设置 → 项目 Skill 库」 | [公开功能索引](../frontend/library/project-skills.json)、[展示和跳转](../frontend/library/js/project-skills.js) | [检查页面入口和来源路径](../tests/frontend/test_project_skills.py) |
| 修改草稿、素材或导出 | [写作和文献服务](../backend/library/)、[写作台](../frontend/library/js/writer.js) | [文献与写作测试](../tests/library/)、[浏览器测试](../tests/browser/) |

个人偏好可以直接在「研究设置」中修改。给课题组分发预设时，只提交需要共享的默认值。个人数据、书目和本机设置的路径见[数据与备份](../README.md#数据与备份)。

## 运行结构

- [backend/workbench.py](../backend/workbench.py) 是统一启动入口。启动时它会加载配置、打开本地工作区，接入阅读、论文库和写作服务。[backend/shared/](../backend/shared/) 放数据库结构、任务、配置和模型设置。
- [frontend/library/index.html](../frontend/library/index.html) 是工作台首页。页面使用原生 ES 模块，[js/](../frontend/library/js/) 和 [css/](../frontend/library/css/) 分别存放脚本和样式。新增文件时，在[静态资源映射](../backend/library/static_assets.py)中登记文件名，省略扩展名。浏览器仍通过 `/writer.js`、`/writer.css` 这类路径加载它们。
- [frontend/reading/](../frontend/reading/) 通过 `/reading/` 提供独立的阅读页面。[frontend/shared/](../frontend/shared/) 放跨页面的外观设置。[KaTeX](../frontend/vendor/katex/) 随仓库提供，包括字体和[原始许可证](../frontend/vendor/katex/LICENSE)，渲染公式时无需联网。
- [scripts/](../scripts/) 包含 Windows 和 macOS 启动文件、[数据收集脚本](../scripts/collect_experiments.py)和[前沿刷新脚本](../scripts/refresh_frontier.py)。命令行参数可用 `python -m scripts.collect_experiments --help` 和 `python -m scripts.refresh_frontier --help` 查看。

## 数据与接口约定

- 新工作区使用 [通用配置](../config/default.json) 和空论文库。测试可在临时目录生成题录和 PDF，保持 `data/`、个人配置和实验输出独立。项目 Skill 库只读取随项目发布的功能清单。
- 统一入口默认在 `127.0.0.1:8780` 提供服务。浏览器请求经 [local-api.js](../frontend/library/js/local-api.js) 调用本机接口，写请求受 [来源检查](../backend/shared/local_requests.py) 保护。Obsidian 回链使用工作台对外显示的端口，自定义端口时也应指向同一实例。
- `/api/library/references/` 下的检索、保存和导出均用 POST。arXiv 与 PubMed 通过各自的检索缓存保存。其他来源保存时提交服务端签发的短期令牌。Obsidian 先预览、后凭预览版本新建，保留已有文件。检索和附件目录的环境变量见[可选的检索配置](../README.md#可选的检索配置)。
- 总览搜索本地论文。外部检索、PDF 导入和文献管理集中在论文库。所有来源先保存题录，再按用户的选择将未读论文加入工作台。论文库是个人阅读状态的唯一来源。未读为 `unread`，`GET /api/reading/papers?scope=reading` 返回回收站以外的待读 `to_read`、略读 `skimmed` 和精读 `deep_read`。移回论文库将标记改为未读，直接删除将整篇移入回收站。
- 用 `paper_store.available_documents` 核对当前全文。有无本机 PDF 决定能否处理正文。待补全文的论文仍可查看题录和已有的公开审稿。补齐或替换全文时保留个人标记，摘要、翻译、AI 精读和组件任务按全文版本核对。组件任务有独立的进度和重试入口。
- 论文详情的原文预览与全文阅读器共用论文和全文版本标识。浏览器按 `reading_scope` 记录段落，按 `pdf_scope` 记录全文页码。调整定位逻辑时要覆盖更换 PDF、切换论文和切换工作区，避免把旧标记应用到其他内容。
- 实验台接受已有结果，导入前可预览。`POST /api/library/experiments/compare` 读取选中的记录和版本，按实测指标、单位和固定参数分组。公开版不执行训练任务。
- 统一工作台的 AI 导读使用模型设置。只有独立调用前沿模块、启用导读且未传入模型服务时，才会读取 `YANXI_BRIEF_URL`、`YANXI_BRIEF_MODEL` 和 `YANXI_BRIEF_KEY`。三项需同时配置，请使用可信服务。定时刷新脚本关闭模型导读。

## 本地测试

使用 Python 3.12，先按首页说明创建虚拟环境。在根目录激活它，macOS 和 Linux 使用 `source .venv/bin/activate`，Windows PowerShell 使用 `.\.venv\Scripts\Activate.ps1`。日常使用只需安装 [运行依赖](../requirements.txt)。开发测试使用 [开发依赖](../requirements-dev.txt)，其中已包含运行依赖。

先安装测试依赖。以下命令用模拟检索结果、临时数据和本地页面逻辑验证主要功能，无需启动日常工作台、Chrome 或外部模型。

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q tests/library/test_references.py tests/library/test_metadata_sources.py tests/library/test_zotero_local.py tests/library/test_pubmed_search.py tests/library/test_arxiv_search.py
python -m pytest -q tests/library/test_batch_import.py tests/library/test_experiment_comparison.py tests/reading/test_status_separation.py tests/reading/test_prepare_modes.py tests/frontend/test_project_skills.py
node --test tests/frontend/local_api.mjs tests/library/multi_search.mjs tests/reading/position.mjs tests/reading/review_controls.mjs
node --test tests/reading/component_progress.mjs tests/reading/translation_view.mjs tests/reading/research_profile.mjs
```

运行 `python -m pytest -q -rs --ignore=tests/browser` 可检查浏览器目录以外的 Python 测试，部分集成测试会短暂监听本机端口。运行 `python -m pytest -q -rs` 可包含浏览器导出测试，浏览器准备见下节。

[集成测试](../tests/integration/)覆盖启动、服务间的数据传递和本机请求校验。[前端测试](../tests/frontend/)检查静态资源和断连提示。Node.js 仅用于测试，推荐使用 22.12 或更高版本。`draft_conversion.mjs` 由 Python 测试注入样例后执行。

### 浏览器验证

建议在没有个人资料的干净副本中执行。安装 Chrome 或 Chromium，将 `CHROME` 环境变量设为浏览器可执行文件的完整路径。例如在 macOS 上运行 `export CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"`。设置好后运行 `python -m pytest -q -rs tests/browser/test_draft_export.py`，查看跳过原因，确认实际执行了下载测试。

[测试启动器](../tests/browser/writer_cdp.py) 为无头浏览器创建临时用户目录，在 macOS 上仅为测试进程添加 `--use-mock-keychain`。日常 Chrome 保持原设置。若出现钥匙串提示，请停止该项测试，核对启动参数和临时用户目录。

以下脚本需单独运行。它们使用本地浏览器，覆盖总览导航、知识图谱、研究设置、多库检索与入库、文献管理、待补全文、阅读问答、原文定位、章节补译、组件提取、草稿恢复和指标排名。

```bash
python -X utf8 tests/browser/overview_browser.py
python -X utf8 tests/browser/intake_browser.py
python -X utf8 tests/browser/multi_search_browser.py
python -X utf8 tests/browser/pubmed_browser.py
python -X utf8 tests/browser/reference_manager_browser.py
python -X utf8 tests/browser/profile_browser.py
python -X utf8 tests/browser/reading_browser.py
python -X utf8 tests/browser/reading_position_browser.py
python -X utf8 tests/browser/reading_fulltext_browser.py
python -X utf8 tests/browser/reading_layout_browser.py
python -X utf8 tests/browser/reading_sections_browser.py
python -X utf8 tests/browser/reading_modes_browser.py
python -X utf8 tests/browser/reading_scope_browser.py
python -X utf8 tests/browser/reading_component_controls.py
python -X utf8 tests/browser/writer_recovery.py
```
