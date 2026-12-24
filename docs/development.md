# 研析目录与开发指南

[返回首页](../README.md) · [安装和启动](../README.md#快速启动) · [按专业定制](../README.md#按专业定制)

## 从哪里改起

| 任务 | 入口 | 验证位置 |
| --- | --- | --- |
| 修改默认研究方向、标签和术语 | [默认配置](../config/default.json)、[配置读写](../backend/shared/profile.py) | [研究设置测试](../tests/shared/test_profile.py) |
| 更换批量导入的书目格式 | [CSV 示例](../config/papers.example.csv)、[论文目录](../backend/library/init_catalog.py) | [书目导入测试](../tests/library/test_paper_catalog.py) |
| 调整前沿检索和选文 | [前沿服务](../backend/library/frontier.py)、[前沿页面](../frontend/library/js/frontier.js) | [前沿测试](../tests/library/test_frontier.py) |
| 调整精读、问答或审稿 | [阅读后端](../backend/reading/)、[提示词](../backend/reading/prompts/)、[阅读页面](../frontend/reading/) | [阅读测试和样例](../tests/reading/) |
| 修改草稿、素材或导出 | [写作和文献服务](../backend/library/)、[写作台](../frontend/library/js/writer.js) | [文献与写作测试](../tests/library/)、[浏览器测试](../tests/browser/) |

个人偏好可以直接在「研究设置」中修改。给课题组分发预设时，只提交需要共享的默认值。个人数据、书目和本机设置的路径见[数据与备份](../README.md#数据与备份)。

## 运行结构

- [backend/workbench.py](../backend/workbench.py) 是统一启动入口。启动时它会加载配置、打开本地工作区，接入阅读、论文库和写作服务。[backend/shared/](../backend/shared/) 放数据库结构、任务、配置和模型设置。
- [frontend/library/index.html](../frontend/library/index.html) 是工作台首页。页面使用原生 ES 模块，[js/](../frontend/library/js/) 和 [css/](../frontend/library/css/) 分别存放脚本和样式。新增文件时，在[静态资源映射](../backend/library/static_assets.py)中登记文件名，省略扩展名。浏览器仍通过 `/writer.js`、`/writer.css` 这类路径加载它们。
- [frontend/reading/](../frontend/reading/) 通过 `/reading/` 提供独立的阅读页面。[frontend/shared/](../frontend/shared/) 放跨页面的外观设置。[KaTeX](../frontend/vendor/katex/) 随仓库提供，包括字体和[原始许可证](../frontend/vendor/katex/LICENSE)，渲染公式时无需联网。
- [scripts/](../scripts/) 包含 Windows 和 macOS 启动文件、[数据收集脚本](../scripts/collect_experiments.py)和[前沿刷新脚本](../scripts/refresh_frontier.py)。命令行参数可用 `python -m scripts.collect_experiments --help` 和 `python -m scripts.refresh_frontier --help` 查看。

## 本地测试

使用 Python 3.12，先按首页说明创建虚拟环境。在根目录激活它，macOS 和 Linux 使用 `source .venv/bin/activate`，Windows PowerShell 使用 `.\.venv\Scripts\Activate.ps1`。日常使用只需安装 [运行依赖](../requirements.txt)。开发测试使用 [开发依赖](../requirements-dev.txt)，其中已包含运行依赖。

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q -rs
node --test tests/frontend/local_api.mjs
```

[集成测试](../tests/integration/)覆盖启动、服务间的数据传递和本机请求校验。[前端测试](../tests/frontend/)检查静态资源和断连提示。Node.js 仅用于测试，推荐使用 22.12 或更高版本。`draft_conversion.mjs` 由 Python 测试注入样例后执行。

### 浏览器验证

建议在没有个人资料的干净副本中执行。安装 Chrome 或 Chromium，将 `CHROME` 环境变量设为浏览器可执行文件的完整路径。例如在 macOS 上运行 `export CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"`。设置好后再运行上面的 pytest，检查末尾的跳过原因，确保包含导出下载测试。

以下五个脚本需要单独运行。它们使用临时工作区和本地浏览器，覆盖总览导航、知识图谱、主题显示、论文筛选、批量导入、arXiv 检索、研究设置、阅读问答、草稿恢复和指标排名。

```bash
python -X utf8 tests/browser/overview_browser.py
python -X utf8 tests/browser/intake_browser.py
python -X utf8 tests/browser/profile_browser.py
python -X utf8 tests/browser/reading_browser.py
python -X utf8 tests/browser/writer_recovery.py
```
