# Paper Intelligence Agent · 论文智库

输入研究问题或选定馆藏论文，生成带原文片段、章节和 PDF 页码的论文对比报告。默认使用原文摘录模式，无需模型密钥。

## 在本地运行

需要 Python 3.11+、uv，以及 Node.js 20.19+ 或 22.12+。在项目根目录执行：

```powershell
uv sync --locked
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
uv run --locked uvicorn pia.app:app --host 127.0.0.1 --port 8765
```

打开 [科研工作台](http://127.0.0.1:8765/)，点击「加载轨迹隐私示例」，然后点击「开始调研」。示例会下载两篇真实论文的 arXiv v1 全文，需要网络。运行后可点击矩阵中的页码查看原文上下文，并导出 Markdown。

| 示例论文 | 全文版本 |
| --- | --- |
| LDPTrace: Locally Differentially Private Trajectory Synthesis | [arXiv:2302.06180v1](https://arxiv.org/abs/2302.06180v1) |
| Real-Time Trajectory Synthesis with Local Differential Privacy | [arXiv:2404.11450v1](https://arxiv.org/abs/2404.11450v1) |

也可在「论文馆藏」上传 PDF，然后选「使用馆藏」运行任务。馆藏模式使用已选 PDF，在线检索模式按年份和关键词筛选候选，尝试自动导入 arXiv 全文。常见科研问题支持中文关键词扩展。用论文里的英文术语检索英文全文，通常更容易定位特定公式、指标或算法。

## Google 学术与候选排序

在项目根目录的 `.env` 中设置 `SERPAPI_API_KEY` 并重启服务，即可在「文献发现」或「科研工作台」的检索平台选择「Google 学术」。这个选项通过第三方 [SerpApi Google Scholar API](https://serpapi.com/google-scholar-api) 发送检索词，并遵循该账户的用量额度。文献发现页也提供可直接打开 Google 学术的搜索链接。

候选可以按相关度、发表年份、来源所报被引量或全文可用性排序。「文献发现」按每条检索式每页 20 条向平台取数，可以加载更多，排序作用于已加载并去重的候选。页面按检索式列出平台报告的命中数，命中数包含后来去重或筛除的记录。调研任务从每条检索式的第一页生成候选列表，按选定顺序尝试导入 arXiv 全文。

「文献发现」通过 SSE 分批接收结果。各检索式并发执行，先展示平台已返回的题名和作者，然后每批五条核对出版信息并更新卡片；分区继续在后台补齐。加载下一页同样逐批推送，重新搜索会取消页面对上一次结果的接收。

「轨迹发布」和「轨迹数据发布」会用轨迹数据隐私发布、差分隐私轨迹合成两条检索式获取候选，并检查标题是否提及轨迹或位置数据。参考 [AMiner Deep Search](https://github.com/AMinerOrg/aminer-research-skills/tree/main/skills/aminer-deep-search) 的做法，系统合并候选时重新检查指定的年份范围，按标题、DOI 或 arXiv 编号去重，并在调研报告里记录每篇候选命中的检索式。指定年份区间时，仅保留可确认年份在区间内的结果。

## 发表渠道分级

检索结果的刊会、发表年份和正式 DOI 以可追溯的出版记录为准。对于索引提供的 DOI，系统批量查询 Crossref，核对题名及可比对的作者信息，再采用登记的出版元数据。Google 学术未提供 DOI 时，每页对最多六个具有完整题名、作者和年份的候选尝试精确补查。已核实的出版页也可作为依据。预印本、仓库副本、找不到出版记录和出现书目冲突的候选均有单独状态；这些候选不参与刊会分级。分页去重使用来源标识或题名加作者，不把正式 DOI 不同的出版记录合并。导入检索结果中的 arXiv 全文时，还会核对 arXiv 元数据和候选的题名、作者。

候选卡片和导出的报告显示可匹配的发表渠道分级、数据年份与来源。CCF 数据依据[第七版正式目录](https://www.ccf.org.cn/Academic_Evaluation/By_category/2026-03-31/870181.shtml)，使用固定版本的[结构化转录](https://github.com/haozhou-wong/ccf-recommended-list-2026-markdown/blob/dcf1a02335fb44dcaf785997d5c535ab41628a16/data/ccf-2026.json)。PVLDB 单独显示为 VLDB 会议目录关联。JCR 内置 [IEEE 公开刊目](https://open.ieee.org/wp-content/uploads/IEEE-Title-List-September-2026-CAPES.pdf)所列的 2025 JIF 分区。

在 `.env` 设置 `EASYSCHOLAR_API_KEY` 后重启，可用 [easyScholar](https://www.easyscholar.cc/) 自动补查 IF、JCR、中科院升级版、CCF。后端只发送刊名或会议名，后台限速查询。同一渠道共享 7 天的成功缓存，已有本地数据优先显示。数据年份缺失时显示来源。导出 Markdown 时使用当时已返回的分级。

有授权的 JCR 和中科院分区资料时，可转换成 UTF-8 CSV 后放到 `.data/venue-rankings.csv`。列名如下：

```text
system,venue,issn,rank,year,category,url
```

`system` 填 `JCR` 或 `CAS`，`rank` 分别填 `Q1`–`Q4` 或 `1区`–`4区`。`issn` 可用分号分隔印刷与电子刊号，`category` 标注具体学科或中科院升级版大类/小类，`url` 填可追溯的来源链接。系统通过 ISSN 与精确刊名匹配，并保留同一年度的多个学科分区。缺少分区记录的渠道显示「暂无记录」。标签年份是目录或指标年份，和论文发表年份分开展示。

## 模型接入

按 [.env.example](.env.example) 创建根目录下的 `.env`，填写模型地址、API 密钥和模型名，重启服务。模型接口需兼容 Chat Completions 和 JSON 对象输出。

任务或问答勾选模型后，选定的研究问题和证据片段会发送到配置的模型服务。模型可以扩展检索式、回答基于原文的问题，并在报告中提出「综合推论」和「候选假设」。综合推论要求至少两篇论文的原文支持，引用必须匹配索引中的段落。核验覆盖段落定位和原文匹配，推论是否成立仍需结合论文语境判断。

`OPENALEX_API_KEY` 与 `CROSSREF_EMAIL` 选填。外部服务可能限流。已有馆藏的原文摘录、PDF 查看和 Markdown 导出可离线运行。

## 实现

- **应用** · React/Vite 和 FastAPI。构建后由 FastAPI 提供页面和 API。默认数据目录为 `.data/`，可用 `PIA_DATA_DIR` 指定。当前面向本地、单服务进程使用。
- **论文层** · OpenAlex 检索，受限或无结果时回退 Crossref。DOI 经 Crossref 或 DataCite 查验，手动绑定时核对 PDF 首页标题。PDF 按文件哈希去重，全文版本和 DOI 分别记录。
- **证据层** · PyMuPDF 抽取页内文字和常见章节，SQLite FTS5 按篇检索，再依据章节和维度词筛选片段。引用使用 PDF 文件中的物理页码，可能与期刊印刷页码不同。
- **任务层** · LangGraph 顺序执行规划、检索、导入、分析、核验和报告生成。SQLite 保存节点检查点和运行记录。失败后可以在同一任务续跑，运行中退出服务的任务会标记为中断。

当前解析适用于有文本层的 PDF，限 20 MiB 和 120 页。对比矩阵提供八个维度的候选原文，全文缺失或定位失败会在结果中显示。公式和表格目前保留可提取文本，版面级还原与 OCR 留待后续迭代。检索建议及报告适用范围以任务的资料覆盖记录为准。

## 自检

```powershell
uv run --locked pytest -q
npm.cmd --prefix frontend run build
```

本地 API 文档位于 [Swagger UI](http://127.0.0.1:8765/docs)。

## 阅读与写作

从馆藏打开论文即可进入独立阅读页。选择文字可以划线、高亮、写批注。右侧的全文笔记自动保存，阅读页码按 PDF 版本恢复。在「模型设置」填写兼容 Chat Completions 的服务地址、模型名称和密钥，可启用选区翻译、解释和带页码引用的连续问答。连接测试会向所选服务发送简短请求。模型密钥加密保存在本地数据库，解密文件位于同一本地数据目录，请妥善保管备份。

从「论文写作」新建项目，选择通用、实验研究或空白大纲，并勾选参考论文。可以并排比较范文章节，把大纲、带来源的原文或笔记插入草稿，保存版本或导出 Markdown。首次打开 LaTeX 源稿会使用当前草稿生成 main.tex，之后可以独立编辑和保存。站内 PDF 预览需要可从 PATH 调用的 Tectonic，首次运行会联网获取 TeX 宏包。可以在源稿光标处插入馆藏引用，或将带页码的阅读笔记插入草稿。导出写作工程会同时打包 main.tex 和 references.bib，可上传至 Overleaf 并选择 XeLaTeX 编译。
