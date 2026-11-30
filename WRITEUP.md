# LaTeX论文初稿

- [可编辑正文](writeup.tex)
- [PDF预览](writeup.pdf)

结构为摘要、研究问题、策略定义、原实验、后续实验、结论及复核附录。
第1节包含居中的主要研究问题。正文区分原固定检验和已查看样本上的后续探索，Alpha均标明本地代理口径。

## 编译

需要含CTeX、Fandol字体与latexmk的TeX发行版（例如完整TeX Live或MacTeX）。从仓库根目录运行：

源文件优先使用本机的Arial Unicode MS中文字体，缺少时回退到TeX发行版附带的Fandol字体。不同字体可能改变分页；本次PDF已检查中文显示、复制及检索。

```bash
bash scripts/build_writeup.sh
```

该命令使用XeLaTeX自动完成交叉引用和文献编号，更新根目录的`writeup.pdf`。中间文件留在被忽略的`outputs/writeup/`。
正文表格直接保存在`writeup.tex`中，图片引用已提交的`study/reports/`文件，无需Python环境即可编译论文。

## 证据

原结果在`study/results/`，后续结果在`study/results/continuation/`。本次同时保存后续实验的代码、方案、聚合结果与报告；新增账户序列和回归充分统计量已补存[恢复证据包](study/artifacts/README.md)，原始行情保持本地。
后续研究的完整复现见[研究入口](study/continuation/README.md)。

本窗口的[聊天记录](docs/conversations/2026-11-29_30.md)、[最新交接](docs/HANDOFF_2026-11-30.md)和[论文核验收据](docs/qa/writeup_2026-11-30.json)均已入库。

2026-11-30初稿尚未填写组员姓名或学号，可在`\author{}`中替换。不将事后网格中的最高收益配置视为独立验证的最优策略。
