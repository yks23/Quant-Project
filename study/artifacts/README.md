# 补充研究的完整账户证据

`continuation_account_evidence.zip` 保存本窗口四方向研究产生的 342 个日频账户 Parquet 和两个回归充分统计量 NPZ，共 344 文件。它们原本位于被 Git 忽略的 `study/data/processed/continuation/`，现按用户“全部结果上传”要求另外归档。账户字段为收益、净值、换手、费用、现金权重、持仓数量、陈旧价格权重及交易阻塞统计，不含原始个股行情面板。

压缩包及各文件的字节数、SHA-256 见 `continuation_account_evidence.json`。解包恢复目录仍受原 Git 忽略规则管理。在仓库根目录先验证：

```bash
python3 - <<'PY'
from pathlib import Path
import hashlib, json, zipfile
p = Path('study/artifacts')
m = json.loads((p / 'continuation_account_evidence.json').read_text())
archive = p / m['archive']
assert hashlib.sha256(archive.read_bytes()).hexdigest() == m['archive_sha256']
with zipfile.ZipFile(archive) as z:
    assert set(z.namelist()) == {r['path'] for r in m['files']}
    for r in m['files']:
        assert hashlib.sha256(z.read(r['path'])).hexdigest() == r['sha256']
print('344 files verified')
PY
unzip -n study/artifacts/continuation_account_evidence.zip -d .
```

`-n` 不覆盖已有文件；已有文件如与归档不同，应先保存自己的改动，再自行决定恢复。证据包保留原路径，因此研究核验器可直接读取。完整 `continuation.verify` 仍会检查原始行情包等外部输入，不能把“解包成功”称作完成全链条独立核验。全量复现依赖和下载步骤见 [研究入口](../continuation/README.md) 与 [RUN.md](../../docs/RUN.md)。
