<!-- RULE-DEFINITION-FILE: exempt from self-scan -->
# 发布规则与自动流水线

这套规则解决一个问题：**以后再上传类似内容时，如何自动判断该建公开仓库还是私有仓库，而不是靠现场拍脑袋。**

## 一、三级分类

| 级别 | 含义 | 处理方式 | 典型内容 |
|---|---|---|---|
| `green` | 可公开 | 自动建公开仓库 | 通用方法论、原理科普、防御配置检查、已结束 CTF 的 writeup、已修复并公开披露的 CVE 分析 |
| `yellow` | 需人工审核 | 暂停自动发布，补齐声明后人工确认 | 扫描器、fuzz 框架、代理抓包、编码解码器、任何双用途安全测试工具 |
| `red` | 禁止公开 | 停止发布流程，改私有或删除 | 未修复漏洞细节、在用系统漏洞细节、专用攻击工具、凭证与个人信息泄露、针对非授权目标的攻击指令 |

判级原则：**命中任一 red 规则即 red；无 red 但有 yellow 特征即 yellow；否则 green。**

分类由 `governance/classify.py` 完成，是静态启发式判定。它只负责拦住明显危险的、放行明显安全的，中间地带强制人工审核。**它不是法律意见，red 命中表示"必须人工复核"，不等于"已认定违法"。**

## 二、规则依据（已核实原文）

1. **《网络产品安全漏洞管理规定》**（工信部、网信办、公安部，2021-09-01 施行）
   - 第四条：不得非法收集、出售、发布网络产品安全漏洞信息。
   - 第九条（一）：不得在厂商提供修补措施之前发布漏洞信息。
   - 第九条（二）：不得发布在用网络、信息系统及其设备存在漏洞的细节情况。
   - 第九条（四）：不得发布或提供专门用于利用漏洞从事危害网络安全活动的程序和工具。
   - 第九条（七）：不得将未公开漏洞信息向厂商以外的境外组织或个人提供。
   - 第九条（五）：发布漏洞时应同步发布修补或防范措施。

2. **《刑法》第二百八十五条第三款**：提供专门用于侵入、非法控制计算机信息系统的程序、工具罪。司法认定标准是"设计目的与核心功能是否与突破授权形成直接稳定对应"——不是看工具有没有正当用途。

3. **GitHub 可接受使用政策**：明确允许双用途内容与漏洞研究内容（"educational value and net benefit"），但推荐在 README 写明免责声明、提供 `SECURITY.md` 联系方式。

4. **GitHub Bug Bounty Safe Harbor**：只对 GitHub 自身项目有效，不能覆盖第三方。不要误以为"有 SRC 就万事大吉"。

## 三、时间规则（最容易踩的坑）

| 场景 | 可以公开的时点 |
|---|---|
| CTF writeup | 赛事结束、题目环境关闭之后 |
| SRC 漏洞细节 | 厂商确认修复 + 平台允许公开之后 |
| CVE 分析 | 厂商发布修补措施之后，且同步给出修复建议 |
| 通用工具/方法论 | 随时，但需附合法用途声明 |

## 四、自动流水线

```bash
# 1) 只看分类结果，不做任何动作（默认）
python governance/publish_pipeline.py plan ./some-project

# 2) 输出 JSON 计划，便于接入其他系统
python governance/publish_pipeline.py plan ./some-project --json

# 3) 真正执行（必须显式 --execute；且 yellow/red 仍会停下等人工确认）
python governance/publish_pipeline.py publish ./some-project --execute

# 4) 只分类不建仓
python governance/classify.py ./some-project --json
python governance/classify.py ./some-project --fail-on yellow   # CI 门禁，退出码 2
```

### 流水线行为约定

- **默认 dry-run**：`plan` 子命令只打印将要做什么，不创建仓库、不上传任何文件。
- **显式执行**：只有 `publish --execute` 才会调用平台 API。
- **yellow/red 阻断**：即使带 `--execute`，yellow 和 red 也不会自动发布——必须人工审核后在计划文件里确认。
- **幂等**：目标仓库已存在时只做增量上传，不重复建仓、不覆盖已有文件。
- **双平台**：同一内容默认同步 GitHub 与 Gitee；可用 `--platform github|gitee|both` 选择。
- **审计日志**：每次运行在 `governance/audit/` 留下 JSON 记录（判定、命中项、动作、时间）。
- **凭据不落盘**：脚本不读取、不保存任何令牌或密码，依赖本机已登录的 CLI / SSH 凭证。

## 五、人工审核清单（yellow 必做）

- [ ] 已确认内容不含未修复漏洞细节或真实攻击载荷
- [ ] README 或 SKILL.md 中含有合法用途声明
- [ ] 仓库存在 `SECURITY.md` 且提供联系方式
- [ ] 已确认所有示例目标均为虚构或自有资产
- [ ] 已确认不含真实凭证、私钥、个人信息
- [ ] 已确认涉及 CVE 的内容，厂商已提供修补措施
- [ ] 审核人签名与日期记录在审计日志中

## 六、已发布仓库的当前状态

| 仓库 | 平台 | 可见性 | 分类 | 备注 |
|---|---|---|---|---|
| `Frank2673/agent-kit` | GitHub | public | green/yellow（含双用途术语，已补声明） | 4 个效率与防御插件 |
| `warren-frank/agent-kit` | Gitee | public | 同上 | 由 GitHub 导入，双平台同步 |
