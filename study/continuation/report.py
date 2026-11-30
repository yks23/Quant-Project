"""Build the continuation case report from audited aggregate evidence only."""
from pathlib import Path
from html import escape
import json
import sys

import numpy as np
import pandas as pd
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.platypus import Image, Paragraph, Spacer, PageBreak

from build_report import Report, ReportDoc, pct, prob, num, plt
from src.data import sha256

ROOT = Path(__file__).resolve().parents[1]
R = ROOT / 'results/continuation'
P = ROOT / 'reports/continuation'
G = P / 'figures'
PERIOD = 'reused_2022_2024'
PERIOD_NAMES = {'development':'2015-2020', 'validation_reused':'2021',
                PERIOD:'2022-2024', 'full':'2015-2024'}
INPUTS = set()


def validate_snapshot():
    path=ROOT/'config/continuation_report_snapshot.json'
    snapshot=json.loads(path.read_text())
    for name,digest in snapshot['input_sha256'].items():
        if sha256(ROOT/name) != digest:
            raise ValueError(f'Report evidence changed: {name}; review the narrative and establish a new report edition.')
    INPUTS.add(path)


def read(name):
    path = R / f'{name}.csv'
    INPUTS.add(path)
    return pd.read_csv(path)


def one(frame, **conditions):
    mask = pd.Series(True, index=frame.index)
    for key, value in conditions.items():
        mask &= frame[key].eq(value)
    result = frame.loc[mask]
    if len(result) != 1:
        raise ValueError(f'Expected one evidence row, got {len(result)}: {conditions}')
    return result.iloc[0]


def port(factor='PATH', window=5, holding=5, group='LS', cost=10):
    return f'{factor}_W{window}_H{holding}_{group}_c{cost}'


def point(x):
    return f'{100*x:+.2f}' if pd.notna(x) else 'NA'


def bp(x):
    return f'{10000*x:+.2f}' if pd.notna(x) else 'NA'


class CaseDoc(ReportDoc):
    def page_header(self, canvas, doc):
        canvas.setTitle('信号能否等到低成本交易：短期反转四项补充探索')
        canvas.setAuthor('Quant-Project 研究小组')
        canvas.setFont('CN', 8)
        canvas.setFillColor(colors.HexColor('#63716d'))
        if doc.page > 1:
            canvas.drawString(self.leftMargin, A4[1]-cm, 'QUANT-PROJECT / 四项补充探索与案例报告')
        canvas.drawString(self.leftMargin, .85*cm, '2026-11-29 / 公开A股历史样本 / 探索性证据')
        canvas.drawRightString(A4[0]-self.rightMargin, .85*cm, str(doc.page))


class CaseReport(Report):
    def figure(self, name, caption, width=17.2*cm):
        from PIL import Image as PILImage
        path = G / f'{name}.png'
        with PILImage.open(path) as img:
            height = width * img.height / img.width
        self.story.append(Image(str(path), width=width, height=height))
        self.p(caption, 'small')
        self.markdown.append(f'![{caption}](figures/{name}.png)\n')

    def equation(self, text):
        self.p(text, 'small')

    def finish_case(self):
        P.mkdir(parents=True, exist_ok=True)
        CaseDoc(P/'continuation_case_report.pdf').multiBuild(self.story)
        (P/'continuation_case_report.md').write_text('\n'.join(self.markdown), encoding='utf-8')


def save_figure(fig, name):
    fig.tight_layout(pad=1.0)
    fig.savefig(G/f'{name}.png', dpi=180, facecolor='white', bbox_inches='tight')
    plt.close(fig)


def build_figures(perf, alpha, sorts, coefficients, daily):
    G.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({'font.size':9, 'axes.spines.top':False,
                         'axes.spines.right':False, 'axes.grid':True, 'grid.alpha':.2})
    fig, axes = plt.subplots(2, 2, figsize=(7.3,5.1), constrained_layout=False)
    for ax, (factor, cost) in zip(axes.flat, [('PATH',0),('PATH',10),('REV',0),('REV',10)]):
        s = perf[(perf.period==PERIOD)&(perf.factor==factor)&(perf.group=='LS')&(perf.cost_bps==cost)]
        matrix = s.pivot(index='window', columns='rebalance', values='annual_mean').loc[[5,10,20],[5,10,20]]*100
        limit=max(1,float(np.abs(matrix.to_numpy()).max()))
        ax.imshow(matrix, cmap='RdYlGn', vmin=-limit, vmax=limit, aspect='auto')
        for i in range(3):
            for j in range(3):
                ax.text(j,i,f'{matrix.iloc[i,j]:+.2f}%',ha='center',va='center',fontsize=10)
        ax.set(xticks=range(3),xticklabels=[5,10,20],yticks=range(3),yticklabels=[5,10,20],
               xlabel='Rebalance H (trading days)',ylabel='Lookback W',title=f'{factor}, {cost} bp')
        ax.grid(False)
    fig.suptitle('2022-2024 reused sample: annual arithmetic L/S mean',fontsize=11)
    save_figure(fig,'window_holding_grid')

    x = daily.loc['2022-01-01':'2024-12-31']
    ref_path = ROOT/'results/market_reference_returns.csv'
    INPUTS.add(ref_path)
    market = pd.read_csv(ref_path,index_col=0,parse_dates=True).reindex(x.index).CSI300_price_index
    if market.isna().any():
        raise ValueError('Missing broad market comparison')
    fig, axes = plt.subplots(2,1,figsize=(7.3,5.4),sharex=True)
    palette=['#274c62','#328c79','#bf793d']
    for holding, color in zip([5,10,20],palette):
        axes[0].plot(x.index,(1+x[port(holding=holding,group='Q5')]).cumprod(),label=f'PATH W5 H{holding} Q5',color=color)
        axes[1].plot(x.index,(1+x[port(holding=holding)]).cumprod(),label=f'PATH W5 H{holding} L/S',color=color)
    axes[0].plot(x.index,(1+x['EW_W5_H5_c10']).cumprod(),label='Same-universe EW H5',color='#555555',ls='--')
    axes[0].plot(x.index,(1+market).cumprod(),label='CSI300 price index',color='#7a5b8a',ls=':')
    axes[1].plot(x.index,(1+x[port(factor='REV')]).cumprod(),label='REV W5 H5 L/S',color='#555555',ls='--')
    axes[1].plot(x.index,(1+market).cumprod(),label='CSI300 price (long-only reference)',color='#7a5b8a',ls=':')
    axes[0].set(title='Long-only cash accounts and market references',ylabel='NAV rebased to 1')
    axes[1].set(title='Synthetic two-leg spreads, both legs pay costs',ylabel='Synthetic NAV')
    for ax in axes:
        ax.legend(fontsize=7.5,ncol=2)
    save_figure(fig,'net_curves')

    fig, axes = plt.subplots(1,3,figsize=(7.3,2.6),sharey=True)
    for ax, factor in zip(axes,['PATH','REV','PATH_TIME']):
        for h,color in zip([5,10,20],palette):
            s=perf[(perf.period==PERIOD)&(perf.factor==factor)&(perf.window==5)&(perf.rebalance==h)&(perf.cost_bps==10)&perf.group.isin([f'Q{i}' for i in range(1,6)])].sort_values('group')
            ax.plot(range(1,6),s.annual_excess_RF*100,'o-',color=color,label=f'H{h}',markersize=3)
        ax.axhline(0,color='#777777',lw=.6)
        ax.set(title=factor,xticks=range(1,6),xlabel='Q1 to Q5')
        ax.legend(fontsize=7)
    axes[0].set_ylabel('Annual mean above RF (%)')
    save_figure(fig,'quintiles')

    fig, axes=plt.subplots(1,3,figsize=(7.3,2.65),sharey=True)
    for ax,feature in zip(axes,['C','RECENT','CW']):
        for method,color in [('naive','#ba8664'),('matched','#277c72')]:
            s=sorts[(sorts.period==PERIOD)&(sorts.feature==feature)&(sorts.method==method)].sort_values('quintile')
            ax.plot(s.quintile,s['mean']*100,'o-',label=method,color=color,markersize=3)
        ax.axhline(0,color='#888888',lw=.6)
        ax.set(title=feature,xticks=range(1,6),xlabel='Q1 to Q5')
        ax.legend(fontsize=7)
    axes[0].set_ylabel('Mean 5-day event return (%)')
    save_figure(fig,'matched_quintiles')

    fig, ax=plt.subplots(figsize=(7.3,2.7))
    for period,color in zip(['development','validation_reused',PERIOD],palette):
        b=one(coefficients,period=period,model='market_controls',term='zREV').beta
        d=one(coefficients,period=period,model='market_controls',term='zREV_x_B').beta
        level=np.linspace(.2,.8,61)
        slope=b+d*(level-.5)
        ax.plot(level,slope*100,label=PERIOD_NAMES[period],color=color)
    ax.axhline(0,color='#777777',lw=.8)
    ax.set(xlabel='Past five-day market breadth B',ylabel='5-day return slope per 1 SD REV (%)',
           title='Market-main-effect model: b + d(B - 0.5)')
    ax.legend(fontsize=8)
    save_figure(fig,'breadth_slopes')


def main():
    validate_snapshot()
    P.mkdir(parents=True,exist_ok=True)
    perf,alpha,diag,decomp = [read(n) for n in ['grid_performance','grid_alpha','grid_diagnostics','grid_cost_decomposition']]
    sorts,spreads,coeff = [read(n) for n in ['sort_summary','sort_spread_summary','breadth_coefficients']]
    common=read('common_date_sort_diagnostics')
    moderation=read('moderation_interactions')
    daily_path=R/'grid_daily_returns.csv'
    INPUTS.add(daily_path)
    daily=pd.read_csv(daily_path,index_col=0,parse_dates=True)
    build_figures(perf,alpha,sorts,coeff,daily)
    r=CaseReport()
    r.p('信号能否等到\n低成本交易', 'title')
    r.p('短期反转的路径、时点与市场环境', 'h1')
    r.p('四项补充探索 / 中文案例报告与汇报证据\nQuant-Project研究小组 / 2026年11月29日','small')
    r.h2('摘要')
    r.p('已有研究发现PATH零成本存在收益差，但五日调仓后费用吞噬收益；原BREADTH又把市场广度直接写成反转与动量的开关。本轮从这些具体问题出发，独立调整信号窗口与调仓周期，加入损失时间重心，在相近跌幅内比较下跌集中度，并估计广度与反转的交互作用。')
    r.p('固定比较21个配置、342个现金账户，完整报告五分组、0/10/30bp费用和三个本地风险模型。2022-2024已查看时期，保留五日PATH信号、将调仓延长到20日，合成多空年化算术收益从-2.91%升至2.84%；其中费用节省11.38个百分点，但实际持仓毛收益损失5.63个百分点。普通REV在相同20日调仓下为14.62%，因此改善不能归功于新的路径信息。')
    r.p('路径与时间乘积在部分配置有正收益，但PATH、PATH_TIME均没有通过21项校正后的正四因子Alpha检验。相近跌幅内，集中度、时间重心及二者乘积的五日差额均未显示稳定增量。广度交互随时期改变，不能支持固定50%阈值翻转策略。普通REV有三格在2022-2024通过代理Alpha校正，其他时期未重现这一显著性。')
    r.p('本轮的主要收获是定位交易频率与信号持续性的折衷，并区分普通反转、路径代理和市场状态。所有新比较均属历史复用样本上的探索，不能当作已确认的新Alpha或真实可融券策略。','small')
    r.p('阅读顺序：已有结果中的问题 → 固定方法 → 四项结果 → 行为解释与结论。附录保留21个配置和105个五分组的完整主情景表。','small')

    r.section('1 已有结果提出了什么问题')
    r.p('传统五日反转REV=-R5只保留过去收益的终点。一天暴跌和连续小跌可能有不同信息含量，早期冲击与临近形成日的冲击也可能有不同剩余修复时间。原PATH用负收益集中度刻画过程，却对五日日期排列不变；原BREADTH=(2B-1)REV在B>0.5时等同反转排序，在B<0.5时只反转排序。')
    r.table(pd.DataFrame([
        ['费用','原PATH合成多空零成本12.45%，10bp后-2.91%','不改变五日信号，减少调仓是否保留收益？'],
        ['时点','第一天与最后一天暴跌的集中度相同','时间重心是否增加信息？'],
        ['普通反转','高PATH也改变过去收益的构成','相近累计跌幅内还有集中度差异吗？'],
        ['市场环境','原BREADTH 10bp收益-24.51%','广度是否调节反转，而非强行切换方向？'],
    ],columns=['问题','已有证据','本轮可检验问题']))
    r.h2('经典理论与行为假说的分界')
    r.p('有效市场与风险补偿框架并不要求所有原始收益为零；它要求不能仅凭已公开信息稳定获得扣除风险和成本后的异常收益。行为解释允许暂时性卖压、有限注意或过度反应导致修复，也允许信息传播缓慢导致延续。两类解释都必须经过风险、普通反转和执行成本的对照。')
    r.p('本轮不把“集中下跌”直接翻译成恐慌，也不把过去五日亏损当成持有人相对买入价的浮亏。没有投资者持仓成本、公告时点或注意力观测，就无法识别处置效应或有限注意的因果机制。')

    r.section('2 数据、样本与证据等级')
    r.table(pd.DataFrame([
        ['数据版本','F.I.R.E. AStockData.tar.gz，1,396,296,954字节；归档与十字段摘要逐项匹配旧研究'],
        ['原文件','2015-01-05至2025-04-30；2509日期×5363代码列'],
        ['本轮研究','历史可观察沪深5362列；账户2015-04-01至2024-12-31，2374个估值日'],
        ['股票池','至少60次正收盘观察、完整W日收益、形成日正量、至少100股；未用未来结果筛选'],
        ['机制样本','另要求五日正量及控制有效；475形成网格，3个跨期标签和1个过小股票池排除，471个回归日期'],
        ['时期身份','2015-2020开发、2021已查看验证、2022-2024复用；2025已被旧二轮查看，本轮未使用'],
        ['Alpha区间','本地FF式代理从2016-07共同可用；全期102月，开发54月、2021为12月、2022-2024为36月'],
    ],columns=['项目','口径']),widths=[3.0*cm,14.4*cm])
    r.p('股票列数不等于每日可交易股票数。数据没有官方历史上市退市主表，财务PB缺少公告可得时点认证。账户缺价时沿用最近报价，正价停牌报价不一定被缺价权重捕捉。该公开样本不能认证无幸存者偏差或全市场历史完备性。','small')
    r.h2('完整公开比“挑最好一格”更重要')
    r.p('本轮计算前固定9格窗口/周期、3个时间代理配置、成本和符号。完整展示21配置，不按收益改窗口、阈值或符号。Holm校正控制有限检验族内的多重比较，却无法恢复已经失去的独立留出身份。开发、2021和复用期用于看稳定性，不用于事后决定只讲哪一期。')

    r.section('3 方法：把信号、执行和推断分开')
    r.equation('r_it=log(P_it/P_i,t-1)；R(W)=sum过去W日r；REV=-R(W)')
    r.equation('C_loss=max(loss)/sum(loss)，loss=max(-r,0)；PATH在跌时为C_loss，涨时为-C_gain。')
    r.equation('RECENT_loss=sum[loss_j*j/(W-1)]/sum(loss)，j从最早0到最近W-1。')
    r.equation('PATH_TIME：跌时C_loss*RECENT_loss；涨时-C_gain*RECENT_gain；累计持平时0。')
    r.table(pd.DataFrame([
        ['账户比较','PATH/REV：W=5/10/20×H=5/10/20；PATH_TIME：W5×H5/10/20'],
        ['五分组','全体形成日合格股票按平均百分位秩Q1至Q5，同分不按代码拆开；同池同W/H的EW基准'],
        ['现金执行','收盘形成、次日开盘调仓、先卖后买；零成交或缺价不成交；统一9.5%跳幅代理；未成交保留现金或旧仓'],
        ['费用','单边0/10/30bp，按实际成交额；LS=Q5净收益-Q1净收益-2×Q1费用率'],
        ['风险模型','CAPM、FF3、Carhart4结构，本地代理，RF年化1.5%；月复利收益、HAC3、Alpha=月截距×12'],
        ['多重比较','每期21个10bp LS四因子Alpha做Holm21；匹配三指标Holm3；广度两原规格Holm2'],
    ],columns=['层次','固定设计']),widths=[3.0*cm,14.4*cm])
    r.p('Q1-Q5是真实现金约束下的多头研究账户。Q5-Q1只是两腿归一化的合成差额，未模拟借券、保证金或容量；不能视为实盘多空。事件标签则是次日开盘到第六日开盘的五日简单收益，未扣成本，也不能把其均值直接当成策略年化收益。','small')

    r.section('4 周期分离：省下费用后还剩多少信号')
    rows=[]
    for factor in ['PATH','REV','PATH_TIME']:
        for h in [5,10,20]:
            s=one(perf,period=PERIOD,portfolio=port(factor,holding=h))
            z=one(perf,period=PERIOD,portfolio=port(factor,holding=h,cost=0))
            d=one(diag,period=PERIOD,portfolio=s.portfolio)
            rows.append([factor,h,pct(z.annual_mean),pct(s.annual_mean),pct(s.cagr),pct(d.fee_annual),num(d.turnover_annual)])
    r.table(pd.DataFrame(rows,columns=['五日信号','H','0bp均值','10bp均值','10bp CAGR','两腿费用','年换手倍数']),widths=[2.6*cm,1*cm,2.8*cm,2.8*cm,2.8*cm,2.7*cm,2.7*cm])
    r.p('表为2022-2024复用期，收益和费用均年化；0bp与10bp账户可能持仓不同。H变长不是把五日收益简单乘倍数，而是保持既定信号，在更长间隔才更新目标持仓。')
    r.h2('回答第一个问题')
    r.p('保留五日PATH信号，20日调仓使净均值转正，但普通REV同样受益且在相同周期有更高的合成差额。PATH延长周期后毛收益下降，费用下降得更多。这支持“执行频率需要和信号持续性一起设计”，不支持“路径信号已产生独立新Alpha”。')
    r.p('PATH_TIME在H10和H20的表现顺序不同，说明时点代理与更新频率可能交互。只有三个固定H的历史比较，没有足够证据宣布10日是普遍最优。', 'small')

    r.section('5 全网格与真实费用分解')
    r.figure('window_holding_grid','完整9格，无结果筛选。颜色仅帮助阅读各面板内数值，结论以标出的收益为准。')
    rows=[]
    for f in ['PATH','REV','PATH_TIME']:
        for h in [10,20]:
            d=one(decomp,period=PERIOD,factor=f,group='LS',rebalance=h)
            rows.append([f,f'5→{h}',point(d.gross_actual_change_annual),point(d.fee_saving_annual),point(d.net_change_annual)])
    r.table(pd.DataFrame(rows,columns=['信号','H变化','实际毛收益变化','费用节省','净改善']),widths=[3.0*cm,2.0*cm,4.5*cm,3.8*cm,4.1*cm])
    r.p('单位：年化百分点。毛收益来自各自10bp账户净收益加实际费用，两项之和等于净改善；不把独立0bp账户当同一持仓。PATH H20省费11.38个百分点，但损失毛收益5.63个百分点，净改善5.75个百分点。','small')

    r.section('6 时间重心：改善测量，尚未确认新Alpha')
    r.p('C只衡量损失是否集中；RECENT把时间位置纳入，早期一次下跌的重心为0，最后一天为1。CW=C×RECENT同时提高近期集中损失的分数。全市场PATH_TIME又加入了涨跌对称扩展，因此五分组收益仍可能包含普通反转。')
    r.figure('quintiles','2022-2024、W5、单边10bp。纵轴为多头组年化算术超RF收益，不是Alpha或合成多空。')
    r.p('PATH_TIME H10合成多空均值10.68%，H20为4.92%；对应同周期REV为12.92%和14.62%。在开发期和2022-2024，三个H的PATH_TIME合成差额都低于同周期REV；2021则高于REV，存在明显时期依赖。')
    r.p('多头方面，PATH_TIME H10在2022-2024的CAGR为5.88%，相对同池EW的年化算术均值高6.32个百分点，值得保留为待验证观察；但开发期和2021均落后EW。其Q5四因子单项p约0.046，尚未就全部多头组和参数格做新的确认性检验，不能挑这一格宣称新Alpha。')
    r.p('21项10bp合成多空主检验中，没有PATH_TIME通过校正。下一节直接检验RECENT与CW在相近跌幅内的差异，避免只靠全市场收益排序作机制推断。')

    r.section('7 相近跌幅：表面差异能留下来吗')
    r.p('先按过去五日累计收益把下跌股票分成十分位，再在每个十分位内分别按C、RECENT、CW分五组。形成时每层五组都至少5只才参与；未来标签只用于计算结果。Q5-Q1先在同一可观察层配对，再对层等权。')
    r.figure('matched_quintiles','2022-2024的五日事件收益。naive直接排序；matched为R5层内排序。两者仍非因果识别。')
    rows=[]
    for f in ['C','RECENT','CW']:
        for method in ['naive','matched']:
            s=one(spreads,period=PERIOD,feature=f,method=method)
            rows.append([f,method,bp(s['mean']),point(s.mean_R5_difference),int(s.n_dates),prob(s.p_holm_three_features)])
    r.table(pd.DataFrame(rows,columns=['指标','分组','Q5-Q1(bp)','R5差(pp)','日期数','Holm3 p']))
    r.p('C的未匹配差额为15.42bp，过去跌幅同时差3.12个百分点；匹配后差额仅0.20bp，R5差缩至0.21个百分点。匹配C、RECENT、CW的Holm p均为1。未显著不等于效应必为零；分层也不能保证所有收益与风险特征完全一致。')
    r.p('naive与matched日期数不同，追加共同日期比较另存common_date_sort_diagnostics.csv；报告保留原144/142个日期，避免把样本变化全部归为控制效果。所有三时期的匹配检验都未通过校正。','small')

    r.section('8 广度与反转：估计调节而非硬切换')
    r.equation('y=a+b*zREV+c*(B-0.5)+d*zREV*(B-0.5)+个股控制+市场控制+误差。')
    r.p('同日B对所有股票相同，单日回归无法同时识别B主效应和REV交互。因此跨日期合并观测，每日期总权重相同，用日期聚合score的HAC2，而不是把约百万股票日当独立样本。b+d(B-0.5)表示指定广度下1个标准差REV对应的五日收益斜率。')
    r.figure('breadth_slopes','原market_controls规格：包含市场收益/波动主效应。曲线是拟合条件斜率，不是交易规则。')
    rows=[]
    for period in ['development','validation_reused',PERIOD]:
        for model in ['weak','market_controls']:
            s=one(coeff,period=period,model=model,term='zREV_x_B')
            rows.append([PERIOD_NAMES[period],model,bp(.1*s.beta),prob(s.p_holm_interaction2),int(s.n_dates)])
    r.table(pd.DataFrame(rows,columns=['时期','原规格','B增加10pp的斜率变化(bp)','Holm2 p','日期']),widths=[2.4*cm,4.2*cm,5.6*cm,2.7*cm,2.5*cm])
    r.p('开发期交互为正但未显著，2021为正并通过原两项校正，2022-2024转为负且不显著。没有稳定证据支持普跌始终增强反转，更不能从中推出50%以下应切换动量。','small')

    r.section('9 广度增量的进一步诊断')
    r.p('读取初步结果后发现：由于个股变量按日期中心化，市场主效应与个股REV近似正交。原weak与market_controls交互系数接近，不能被夸大为排除了市场走势调节的稳健性证据。我们因此明确追加一个规格，而保留全部原结果。')
    r.equation('追加项：zREV×market_R5、zREV×market_vol20；其余样本、预处理、日期权重和HAC不变。')
    r.p('这一事后诊断在CONTINUATION_DIAGNOSTICS.md单独记录。三规格的广度交互统一做Holm3，原表Holm2不覆盖。它回答广度的调节是否超出市场收益和波动对反转本身的调节；即使显著，也不构成注意力的因果识别。')
    rows=[]
    for period in ['development','validation_reused',PERIOD]:
        for model in ['weak','market_controls','moderation_controlled']:
            s=one(moderation,period=period,model=model)
            rows.append([PERIOD_NAMES[period],model,bp(.1*s.beta),prob(s.p_holm_interaction3),int(s.n_dates)])
    r.table(pd.DataFrame(rows,columns=['时期','诊断规格','B增加10pp的斜率变化(bp)','Holm3 p','日期']),widths=[2.4*cm,4.2*cm,5.6*cm,2.7*cm,2.5*cm])
    r.p('加入市场收益与波动的调节项后，广度交互在三个时期均不显著。2021原两规格的Holm2约0.046仍保留，但三规格诊断族内其Holm3约0.069，新增控制规格自身p约0.668。原单期证据不足以支持稳定、独立的广度调节。')
    r.h2('共同日期控制')
    c=common[(common.period==PERIOD)&(common.feature=='C')]
    r.table(c[['method','mean','mean_R5_difference','n_dates']].assign(mean=lambda x:x['mean'].map(bp),mean_R5_difference=lambda x:x.mean_R5_difference.map(point)).rename(columns={'method':'方法','mean':'C差额(bp)','mean_R5_difference':'R5差(pp)','n_dates':'共同日期数'}))
    r.p('两个诊断都用于限制解释范围，没有搜索新的阈值、参数或符号。独立核验从原充分统计量重建新增回归设计，确保样本与形成日标准化没有随结果改变。','small')

    r.section('10 收益曲线：多头和合成差额分开看')
    r.figure('net_curves','2022-2024起点统一为1。策略单边10bp，沪深300为价格指数，未计分红和交易费用；EW为同池多头。上下面板的风险敞口不同，不能直接把水平差叫Alpha。')
    r.p('收益改善不代表净值路径平稳。PATH W5/H20多头仍有约35.16%最大回撤，合成多空约8.41%。真实投资者能否获得合成差额，还取决于融券、融资、容量、整手、冲击和被迫退出，这些未由本模型识别。')

    r.section('11 多头账户与跨期稳定性')
    rows=[]
    for f in ['PATH','REV','PATH_TIME']:
        for h in [5,10,20]:
            s=one(perf,period=PERIOD,portfolio=port(f,holding=h,group='Q5'))
            rows.append([f,h,pct(s.annual_mean),pct(s.cagr),point(s.annual_vs_EW),pct(s.max_drawdown)])
    r.table(pd.DataFrame(rows,columns=['五日信号','H','净年化均值','CAGR','超EW(pp)','最大回撤']))
    r.p('PATH H20多头净年化均值2.66%，但CAGR仍为-0.48%，相对EW仅高0.19个百分点。TIME H10的多头表现较好，但没有在所有时期保持超EW优势。合成多空转正和多头资金复利转正是不同问题。')
    rows=[]
    for period in ['development','validation_reused',PERIOD]:
        s=alpha[(alpha.period==period)&(alpha.group=='LS')&(alpha.cost_bps==10)&(alpha.model=='Carhart4')]
        passing=s[(s.alpha_annual>0)&(s.p_holm_21<.05)]
        for f in ['PATH','REV','PATH_TIME']:
            q=passing[passing.factor==f]
            names='、'.join(f'W{int(x.window)}/H{int(x.rebalance)}' for x in q.itertuples()) or '无'
            rows.append([PERIOD_NAMES[period],f,len(q),names])
    r.h2('每期21项Holm校正后的正四因子Alpha')
    r.table(pd.DataFrame(rows,columns=['时期','信号','通过数','配置']))
    r.p('只有2022-2024的三项普通REV配置通过主情景校正。它们支持本地代理模型下这段历史有正截距，尚不能证明新机制、排除全部风险或通过全新样本验证。不能因REV W20/H20均值最高就只报告它；它的Holm p未过5%。','small')

    r.section('12 行为金融解释与最终结论')
    r.table(pd.DataFrame([
        ['暂时卖压/流动性供给','冲击后修复，费用和交易频率影响收益','与普通反转和成本折衷一致；未识别卖压来源'],
        ['有限注意/凸显性','集中、近期冲击更引人注目，可能过度反应','时点改善了测量；匹配后没有稳定增量证据'],
        ['信息逐步到达','公司价值重估可产生延续，非所有下跌都反转','需要公告和行业信息区分；本轮价量不能判定'],
        ['共同去杠杆/融资约束','普跌与反转关系随市场压力变化','广度交互跨期不稳，不支持固定50%切换'],
    ],columns=['竞争解释','可观察含义','本轮证据与边界']),widths=[3.5*cm,6.0*cm,7.9*cm])
    r.h2('可以清楚回答的四件事')
    r.p('第一，信号窗口和调仓周期应分开。延长周期能显著降低费用，但PATH同时损失部分毛收益。第二，时间重心解决“早跌与晚跌同分”的测量缺陷，但尚未产生稳定的路径新Alpha。第三，相近跌幅内集中度差异接近零，现有全市场差额很大程度上应先与普通反转对照。第四，市场广度应作为条件变量估计，其作用随时期和控制变化，不能机械地切换反转与动量。')
    r.h2('后续可检验工作')
    r.p('在新的、未查看时间段固定检验有限规则；加入历史公告、行业、真实交易状态及融资约束资料，区分信息事件与非事件下跌。若走实盘方向，应先验证多头账户、实际费率、冲击和容量。当前结果适合支持课程案例的机制辨析与执行分析，不适合宣称发现可稳定交易的新因子。')
    r.p('已有2025四个月已在旧研究使用，不能重新命名为新样本外。本轮没有补造公告、注意力或持有人成本数据，也没有用参数搜索把失败假说改写为成功。','small')

    r.section('13 课程对应、复现与材料索引')
    r.p('按课程案例结构，本报告先交代现象和经典理论预测，再给经济假说、构造方法、完整结果及获利边界。大纲列12月3日23:59前提交助教，日期可能调整；案例报告占70%。大纲未限制篇幅，本文附表与源码可按最终提交要求另行取舍，不代发邮件。')
    r.table(pd.DataFrame([
        ['完整三模型Alpha','results/continuation/grid_alpha.csv，4860行'],
        ['所有五分组与成本','grid_performance.csv，1620行；grid_daily_returns.csv，405条2374日序列'],
        ['费用与交易诊断','grid_diagnostics.csv；grid_cost_decomposition.csv；grid_manifest.json'],
        ['相近跌幅与覆盖','sort_cells/events/summary；sort_spread_events/summary；breadth_date_audit.csv'],
        ['广度与追加诊断','breadth_coefficients/covariance.csv；moderation_*.csv；common_date_sort_diagnostics.csv'],
        ['独立核验','verification.json及诊断核验；旧研究27tests、新方法测试、旧27列对账'],
        ['完整运行','study/continuation/README.md；原始行情与逐账户明细本地保留，不再分发'],
    ],columns=['用途','本轮文件']),widths=[4.2*cm,13.2*cm])
    r.p('完整核验需要先运行研究生成本地账户parquet和日期充分统计量。仅下载聚合CSV，可以重算绩效、Alpha与条件排序，但无法恢复逐股成交；两者不是同一等级的复现。','small')
    r.h2('课程依据（用户提供，页码为PDF页）')
    for text in [
        'Syllabus_2026_QTS：第2页交付与评分，第5页案例结构。',
        'Quant_1：第15-25页风险与绩效，第29-30页回测和信息时点，第36-38页成本，第127页流动性供给。',
        'Quant_2：第72-88页凸显性和情境，第84-87页的DS是共同分析师覆盖同伴收益，不是Breadth；第126-137页视觉路径。',
        'Quant_3：第11-14页参考点和处置效应，第18-24页不同形成/持有期；LSY4与Carhart4不同。',
        'Quant_4：第33-38页情绪代理限制，第54页公告/非公告反转，第67、69页衰减与执行。',
        'Quant_5：第7-17页风险暴露，第34-44页强制平仓和共同去杠杆。',
        'Case_Example_Name_link：第2-6页假说与FF3控制后的失败结果，第7-11页进一步事件区分。',
    ]:
        r.p(text,'small')
    r.p('课程图表中的收益值未当作本项目结果。数据来源、最接近文献和旧研究详见原整合报告；附件摘要与课程要求映射见docs/COURSE_REQUIREMENTS.md及course_sources.json。','small')

    # Appendix: every fixed configuration, with all costs and all three models.
    r.section('附录A 完整21格合成多空比较')
    rows=[]
    configurations=perf[(perf.period==PERIOD)&(perf.cost_bps==10)&(perf.group=='LS')].sort_values(['factor','window','rebalance'])
    for s in configurations.itertuples():
        z=one(perf,period=PERIOD,portfolio=port(s.factor,s.window,s.rebalance,cost=0))
        high=one(perf,period=PERIOD,portfolio=port(s.factor,s.window,s.rebalance,cost=30))
        aa=[one(alpha,period=PERIOD,portfolio=s.portfolio,model=m) for m in ['CAPM','FF3','Carhart4']]
        rows.append([s.factor.replace('PATH_TIME','TIME'),f'{s.window}/{s.rebalance}',pct(z.annual_mean),pct(s.annual_mean),pct(high.annual_mean),*[pct(x.alpha_annual) for x in aa],prob(aa[-1].p_holm_21)])
    r.table(pd.DataFrame(rows,columns=['信号','W/H','0bp','10bp','30bp','CAPM α','FF3 α','四因子α','Holm p']),widths=[2*cm,1.4*cm,2*cm,2*cm,2*cm,2*cm,2*cm,2*cm,2*cm])
    r.p('2022-2024复用期；年化算术收益与年化Alpha。三模型全部为本地FF式代理；Alpha列为10bp。完整其他时期和各成本的三模型t、p、R²、系数、月份见grid_alpha.csv。','small')

    for block in range(7):
        selected=list(configurations.itertuples())[block*3:(block+1)*3]
        r.section(f'附录B{block+1} 全市场五分组与三模型Alpha')
        r.p('2022-2024复用期、单边10bp、本地FF式代理。超RF、超EW为年化算术差；Alpha=月截距×12，各模型共36个月。Q5-Q1不能由两多头净收益直接相减，主表另扣空头腿费用。','small')
        for cfg in selected:
            r.h2(f'{cfg.factor} / 信号窗口{cfg.window}日 / 每{cfg.rebalance}日调仓')
            rows=[]
            for q in range(1,6):
                name=port(cfg.factor,cfg.window,cfg.rebalance,f'Q{q}')
                s=one(perf,period=PERIOD,portfolio=name)
                aa=[one(alpha,period=PERIOD,portfolio=name,model=m) for m in ['CAPM','FF3','Carhart4']]
                rows.append([f'Q{q}',pct(s.annual_mean),pct(s.annual_excess_RF),point(s.annual_vs_EW),*[pct(x.alpha_annual) for x in aa],prob(aa[-1].p)])
            r.table(pd.DataFrame(rows,columns=['组','净均值','超RF','超EW(pp)','CAPM α','FF3 α','四因子α','四因子p']),widths=[1*cm,2.3*cm,2.3*cm,2.4*cm,2.4*cm,2.4*cm,2.4*cm,2.2*cm])
        r.p('此页多头组p值为未作多重校正的描述性统计；原定Holm21族只针对合成多空，不把单一多头组的p<.05当成确认发现。其他费用情景和时期的五组均保存在完整CSV。','small')
    r.finish_case()
    write_briefing(perf,alpha,spreads,moderation)
    manifest={'date':'2026-11-29','builder_sha256':sha256(Path(__file__)),
              'input_sha256':{str(p.relative_to(ROOT)):sha256(p) for p in sorted(INPUTS)},
              'figures_sha256':{str(p.relative_to(ROOT)):sha256(p) for p in sorted(G.glob('*.png'))},
              'output_sha256':{p.name:sha256(p) for p in sorted(P.glob('*')) if p.is_file()},
              'scope':'Exploratory reused sample; native cash-account and event outputs are distinct; local FF-style proxies',
              'new_diagnostics':'Explicitly post-initial-results; previous outputs preserved'}
    (R/'report_manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
    print('Built continuation case PDF, Markdown and briefing manuscript.')


def write_briefing(perf,alpha,spreads,moderation):
    text='''# 四项探索汇报稿

## 1. What problem：原结果真正留下了什么问题

原PATH零成本多空均值12.45%，10bp后-2.91%，BREADTH则零成本已失败。接下来不是继续换名称寻找正收益，而是拆开四个问题：交易更新太快了吗、时间位置被遗漏了吗、收益是否只是普通反转、市场广度到底如何调节反转。

## 2. Method：先固定比较，再读取结果

PATH/REV分别比较3×3的W/H组合，再加3个PATH_TIME配置。每个配置都做全市场Q1-Q5、0/10/30bp、同池基准及CAPM/FF3/Carhart4。所有模型为本地FF式代理，2022-2024已经看过，不能叫新样本外。21项主Alpha做Holm校正。

## 3. Result：减低频率确实省费，但普通反转也获益

保持W5，PATH的H5/H10/H20净多空均值是-2.91%/-0.89%/+2.84%；普通REV是-2.34%/+12.92%/+14.62%。PATH到H20省费11.38个百分点，同时损失毛收益5.63个百分点。结论是执行频率影响净收益，不能把改善都说成路径信息。

## 4. Method：加入损失时间重心

最早一天权重0、最近一天权重1，按损失加权得到RECENT。C×RECENT加上原涨跌对称结构形成PATH_TIME。它解决早跌晚跌同分，但同时改变了整个排序，所以还要分别检验C、RECENT和乘积。

## 5. Result：时间代理出现局部正收益，尚无稳定新Alpha

PATH_TIME H10合成多空10.68%，H20为4.92%。同周期REV更高。TIME H10多头CAGR5.88%，比同池EW算术均值高6.32个百分点，但开发期和2021均落后EW。21项校正后，PATH和TIME无显著正多空Alpha。

## 6. Method：相近累计跌幅内再分组

下跌股票先按R5十分位，再在层内按C、RECENT、CW分五组。未来价格只计算标签，不影响形成分组。Q5-Q1在相同层配对，日期序列用HAC2；三个指标做Holm3。

## 7. Result：集中度表面差异主要需要反转对照

未匹配C差额15.42bp，同时过去跌幅差3.12个百分点；匹配后差额0.20bp，R5差约0.21个百分点。RECENT和CW分别5.58bp、3.39bp，三项Holm p均为1。不能证明效应为零，但没有稳定增量证据。共同日期补充表避免把样本变化说成控制作用。

## 8. Method：广度与反转独立建模

跨日期估计REV、B以及REV×B，每日期等权。B同日相同，不能硬算每日横截面IC。用日期聚合HAC而非把百万条股票日当独立样本。原规格控制市场主效应，随后明确追加REV×市场收益/波动控制，完整保留前后结果。

## 9. Result：不能再用50%机械切换

原交互在开发期为正但不显著，2021为正，2022-2024变负且不显著。追加诊断的完整系数和Holm3见报告第9节，不能从单期系数宣称稳定状态规则，更不能证明有限注意。

## 10. Conclusion：研究贡献与边界

本轮完成了执行折衷、时点测量、普通反转对照和状态调节的完整验证链。普通REV有三格在2022-2024通过代理Alpha校正，但其他时期没有重现；路径新Alpha尚未获支持。下一步应固定有限规则到新的未查看时期，并补公告、行业、交易状态及真实成本，而不是继续挑本样本最好一格。

## 问答准备

- 为什么能探索多个参数又说防Data Mining？比较集合事前有限固定、全格公开、校正并标明复用样本；这降低选择性报告，不恢复新样本外。
- 为什么不能直接买Q5减Q1？Q组是多头现金账户，多空还涉及融券、两腿成本和融资；当前LS是合成研究指标。
- 为什么Alpha不是官方FF？使用本地风险代理，PB公告时点等无法认证，报告和每张Alpha表均标明。
- 不显著是否等于没用？不是。现有样本、误差和匹配精度下未见稳定证据，应保留效应区间并在新样本检验。
- 行为金融解释在哪里？集中/近期冲击对应注意力或暂时卖压的竞争假说，普跌可对应共同去杠杆；价量无法直接区分因果机制。
'''
    (P/'continuation_briefing.md').write_text(text,encoding='utf-8')


if __name__=='__main__':
    main()
