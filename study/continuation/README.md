# 四个方向的补充研究

本模块接续2026-11-29用户提出的四项问题，独立保存源码、结果与报告。原study/src、冻结方案、数值结果及三份报告保持原字节。

研究方案：[CONTINUATION_PROTOCOL.md](../CONTINUATION_PROTOCOL.md)。课程要求与行为金融依据：[COURSE_REQUIREMENTS.md](../../docs/COURSE_REQUIREMENTS.md)。本轮所有历史年份都属于已查看样本，不能称新独立留出。

## 运行

从仓库根目录激活已安装原锁依赖的环境，再进入study：

```bash
source .venv/bin/activate
cd study
python -m unittest discover -s tests -v
python -m unittest discover -s continuation -p 'tests_*.py' -v
python -m continuation.grid
python -m continuation.mechanisms
python -m continuation.mechanism_diagnostics
python -m continuation.verify
python -m continuation.report
```

数据要求：data/extracted/fire_data/下的原10个Feather，归档和每个字段必须与历史摘要一致。取得同一数据的方法见[原运行指南](../../docs/RUN.md)。运行不依赖此前被忽略的逐股形成分数和旧账户文件。

## 实验与结果

1. grid.py：PATH/REV的3×3信号窗口/调仓网格，以及仅5日窗口的PATH_TIME三种调仓周期；全部五组和0/10/30bp成本。
2. mechanisms.py：C、RECENT、CW的相近跌幅条件排序，以及日期等权的广度×反转交互回归。
3. mechanism_diagnostics.py：按明确的事后诊断方案补做共同日期对照及REV×市场收益/波动控制，保留原机制输出。
4. verify.py：独立重算关键统计、核查配置完整性、费用恒等式、旧版本对账、时间边界和来源摘要。完整核验需要上述运行生成的本地账户和充分统计量；仅有聚合CSV不能恢复全部成交。
5. report.py：从结果表生成中文报告、图表与汇报提纲。报告绑定config/continuation_report_snapshot.json的27项输入，证据变动会拒绝构建；不能自动刷新摘要来绕过正文审阅。

聚合结果在[results/continuation/](../results/continuation/)，报告在[reports/continuation/](../reports/continuation/)。工作目录data/processed/continuation/沿用Git忽略规则；2026-11-30按用户要求，将342个聚合账户与两个回归充分统计量补存为[证据包](../artifacts/README.md)，可按原路径恢复。原始个股行情不包含在内。

- [中文案例报告PDF](../reports/continuation/continuation_case_report.pdf)
- [可编辑报告正文](../reports/continuation/continuation_case_report.md)
- [按Problem、Method、Result、Conclusion组织的汇报稿](../reports/continuation/continuation_briefing.md)
- [独立核验收据](../results/continuation/verification.json)

## 读结果时的口径

现金账户的日收益、合成Q5-Q1、五日事件标签和回归系数是四种不同对象。报告分别说明，不能互换。Alpha使用本地FF式代理。参数格全部发布，低费用或高收益的单格不构成选出最优交易策略的证据。机制分析为相关性，不直接测量投资者注意力、恐慌或持有人的未实现盈亏。
