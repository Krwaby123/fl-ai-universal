# AGENTS.md · fl-ai-universal 自用

**先判断用户意图。** 用户要把本工具拉取、下载、安装、配置或用起来时，先读并遵循 [AI_SETUP.md](AI_SETUP.md) 开头的分流。获取代码后重读新版手册，首次接入继续到预览和验证。仅取源码、咨询、评审或维护本仓时不自行安装。

> 本文件只管维护本仓。分发给其他项目的模板在 `templates/AGENTS.md`，别把本文件复制出去。

1. **通用底线**：遵循 [分发模板](templates/AGENTS.md) 的「能力与成本权衡」和第 1～5 条。维护本仓时以工作区模板为准，已安装的全局规则可能是旧版。未验收的改动不得放宽 Git 边界和先确认要求。
2. **测试命令**：`python -B -X utf8 -m unittest discover -s scripts -p "test_*.py"`，零依赖，只需 Python 3。
3. **改模板要连带检查**：模板中的 `**能力与成本权衡**` 单独成段，项目追加块也从这里取用。保留第 6 条标题与 `<fl-ai-universal>` 占位符，脚本按字面匹配。改版前核对上一发行版模板是否已纳入 `HISTORICAL_TEMPLATES`，保留无标记旧版的识别依据。改后跑全套测试。若 `GeneratedRulesBudgetTest` 超限，先查重复注入或无关增长。确需扩容时，说明保留内容的用途、实测增量和场景核对结果，再调整对应预算。
4. **文档分工**：`README.md` 给人看，`AI_SETUP.md` 给执行配置的 AI，`scripts/README.md` 是脚本参数与 Hook 配置的唯一维护点，同一事实只写一处。
