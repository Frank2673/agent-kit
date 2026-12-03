# 模型矩阵：门槛与账号状态

## 1. 缓存写入门槛（最小输入 Token）

低于门槛时能力仍启用，但**本次不写入**，后续自然命中不了。`[已核实]`

| 门槛 | 模型 |
|---|---|
| 128 | `deepseek-v4-1-flash-261017`、`deepseek-v4-1-flash-economy-261017` |
| 256 | `deepseek-v4-1-flash-260910`、`kimi-k3-1-pro-261024` |
| 1024（默认） | 未单独列出的模型 |
| 2048 | `doubao-seed-2-1-turbo-260628`、`glm-5-2-260617`、`deepseek-v4-pro-ga-260813`、`deepseek-v4-flash-ga-260731`、`deepseek-v4-pro-260425`、`deepseek-v4-flash-260425` |
| 8960 | `glm-5-3-flash-260828` |

注意：

- 检索到的两份官方材料在 `glm-5-2-260617` / `glm-5-3-flash-260828` 的归属上不完全一致；给具体模型下结论前，用模型列表页或 `arkcli models get <id>` 复核一次，标注 `[待核]` 而不是照抄。
- 前缀缓存另有独立要求：固定前缀 ≥256 tokens。`[已核实]`
- Session 缓存没有独立的最少 token 门槛，但仍受模型自身写入门槛约束。`[已核实]`

## 2. 账号内 20 款模型的开通状态

`[账号实测]` 以下为 2026-11-25 在用户方舟账号逐项核对的结果，不是通用结论。

| 模型 | 显式缓存支持 | 缓存服务项 |
|---|---|---|
| `deepseek-v4-1-flash-261017` | 支持 | 已开通 |
| `deepseek-v4-1-flash-260910` | 支持 | 已开通 |
| `deepseek-v4-1-flash-economy-261017` | 支持 | 已开通 |
| `deepseek-v4-flash-ga-260731` | 支持 | 已开通 |
| `deepseek-v4-pro-ga-260813` | 支持 | 已开通 |
| `deepseek-v4-pro-260425` | 支持 | 已开通（**即将下线**） |
| `doubao-seed-2-1-pro-260915` | 支持 | 已开通 |
| `doubao-seed-2-1-pro-260628` | 支持 | 已开通 |
| `doubao-seed-2-1-lite-260915` | 支持 | 已开通 |
| `doubao-seed-2-1-turbo-260628` | 支持 | 已开通 |
| `doubao-seed-evolving` | 支持 | 已开通 |
| `doubao-seed-2-0-lite-260428` | 支持 | 本次新开通 |
| `doubao-seed-2-0-mini-260428` | 支持 | 本次新开通 |
| `doubao-seed-2-0-code-preview-260215` | 支持 | 本次新开通（**即将下线**） |
| `doubao-seed-2-0-pro-260215` | 支持 | 本次新开通（**即将下线**） |
| `glm-5-3-flash-260828` | 目录标注支持 | 暂不能单独开通缓存项（基础服务已开通） |
| `kimi-k3-1-pro-261024` | **不支持** | — |
| `doubao-seedance-2-5-flash` | 视频模型 | 与上下文缓存无关 |
| `doubao-seedance-2-5` | 视频模型 | 与上下文缓存无关 |
| 清单第 20 项 | 视频模型 | 原清单记作 `doubao-seed-2-0-mini`，与文本模型同名，疑似应为 `doubao-seedance-2-0-mini`，`[待核]` |

计数：支持 15 + 特殊 1 + 不支持 1 + 视频 3 = 20，与原始清单一致。

## 3. 选型建议

| 需求 | 首选 | 理由 |
|---|---|---|
| 长对话 / 客服 / 连续工具调用 | `deepseek-v4-1-flash-261017` | 门槛 128，最容易写入；成本低 |
| 长对话但要更强推理 | `deepseek-v4-pro-ga-260813` | 门槛 2048，前缀要够长才划算 |
| 固定知识库前缀、多租户共享 | `deepseek-v4-1-flash-260910` 或 `pro-ga` | 门槛 256 / 2048，Prefix 复用摊薄存储费 |
| 不建议新开 | `deepseek-v4-pro-260425`、`doubao-seed-2-0-code-preview-260215`、`doubao-seed-2-0-pro-260215` | 已进入下线倒计时，迁同族新版 |
| 不要投入 | `kimi-k3-1-pro-261024` | 本身不支持显式缓存，维持隐式即可 |
| 暂缓 | `glm-5-3-flash-260828` | 缓存项开不通，且门槛 8960，短前缀无意义 |

## 4. 版本核对方法

```bash
arkcli models get <full-model-id> --format json          # 看 api_support 中 Responses 项
arkcli resources list --modality text                    # 看 default / invocable / required_overrides
arkcli docs search "上下文缓存 缓存长度门槛"              # 查最新门槛
```

- 完整版本 ID 原样使用，不把旧版本自动改写成当前主版本。
- 模型名可见 ≠ 可调用；能力声明 ≠ 账号已开通。三层事实分开记录。
- 迁移窗口内缓存不跨版本，切换时接受一次全量重算，并停止引用旧链 id。
