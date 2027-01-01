# HOLDLE 数据助手（holdle-data-skill）

HOLDLE AI 投研助手的**客户端数据组件**：让 AI 助手自动拉取 A股/港股/美股行情数据（月K/周K/日K/财报/实时行情），配合 HOLDLE 方法论做投研分析。

> ⚠️ 本工具仅提供**公开行情数据**，不包含任何投资判断，**不构成投资建议**。

## 这是什么

HOLDLE AI 投研助手由两部分组成：

| 组件 | 位置 | 作用 |
|:--|:--|:--|
| **holdle-ai MCP** | 云端服务（ai.holdle.com） | 知识库检索（HOLDLE 方法论） |
| **本仓库（数据助手）** | 你的电脑 | 拉取真实行情数据 |

两者配合：AI 先拉数据，再检索方法论，然后结合分析回答你。

## 怎么用

1. 让 AI 助手配置 MCP（见安装说明，或直接告诉 AI「安装 HOLDLE AI 投研助手」）
2. 把这个仓库的 `holdle-data-skill` 文件夹放到你的工作目录
3. 安装依赖：
   ```bash
   python3 -m pip install baostock tickflow akshare pandas
   ```
4. 然后就可以问 AI：「帮我分析 600519」「复盘一下 NVDA 这十年」

## 复权口径（2026-10-26 起：统一前复权）

- **一律前复权**（`--adjust forward`，也是脚本默认值）。不管是问「现在」还是「复盘/回测/上市以来」，都用前复权，不再按问题类型切换。
- **后复权已退出判定与报价链路**：`--adjust backward` 仅作历史数据对照用，不参与 HOLDLE 判定，也不向用户报后复权价格。
- 回答涉及价格时，会自动注明「（前复权）」；如和你软件上的数字对不上，先确认软件的复权设置。

## 手动运行（可选）

```bash
python3 holdle_data.py 600519 ./data     # 默认前复权（判定统一口径）
python3 holdle_data.py NVDA ./data       # 美股同样默认前复权
```

输出：月K/周K/日K CSV（含 MACD 指标）+ 财务（A股/港股/美股，含**归母净利率**列）+ 实时行情。

## 免责声明

- 本工具数据来自公开免费接口（Baostock/TickFlow/AkShare/腾讯/新浪），仅供学习研究
- 不提供投资建议，投资有风险，决策请独立判断
- HOLDLE 方法论相关解释请通过 holdle-ai MCP 获取（需要 HOLDLE 会员 key）

## 仓库

- 数据助手（本仓库）：https://github.com/emilesu/holdle-data-skill
- MCP 服务（私有）：HOLDLE 运营方维护

© 2026 HOLDLE · 本网站/工具不提供投资建议

---

## 🆕 v1.0.8：内置方法论判定（2026-10-26）

前复权模式下，脚本在拉完数据后会**自动算一遍 HOLDLE 方法论判定**，并把结果写成 `{code}_判定.json`：

```bash
python3 holdle_data.py 600519 ./holdle_data --adjust forward
# 输出：holdle_data/600519_判定.json
```

**判定内容**：状态A（是否成立 / 判定月 / 本月收没收到完）、开窗事件（绿转红 / 矮转高 / 是否存活）、
入场参考价与突破结论。

**为什么要有它**：以前是 AI 看着 CSV 自己算，换模型就可能换结论。现在**脚本算、AI 只转述**。

**AI 使用纪律**（写进 SKILL.md）：
- 只能转述 `judgment.json` 里的 `required_statement.final_text`
- 不得自己拿 CSV 里的 DIF/DEA/MACD柱 重算（CSV 是 `round(2)`，判定用的是未取整原始值，会算出不同答案）
- `status != "judged"` 时只能原样说明原因，不得"按一般理解"补结论

**判定口径**（与 HOLDLE 回测引擎同源，已做 24 组锚点一致性校验）：
- 固定前复权；后复权不参与判定
- 贴0轴 `|柱|/|DEA| < 0.03`、不追 5%、MACD 12/26/9
- 本月未收完 / 次新股（<30 个月）/ 金融类 / 双线贴轴 → **明确报「不可判」，不猜**

**注意**：`judge.py` 是随主脚本一起分发的附属模块（自更新会自动下载）。
若你的目录里没有 `judge.py`，脚本仍能正常拉数据，只是不出判定结果——跑一次 `--auto-update` 即可补齐。

## 可选历史实验客户端（v1.3.0）
安装官方 MCP 后，可更新现有数据助手并添加 history_replay.py 与 requirements-replay.txt。
该客户端仅准备公开数据、提交官方服务和保存结果，**不包含私有模拟引擎**。
安装后不主动消耗额度；仅用户明确提出历史模拟时调用。正式服务须已启用。
