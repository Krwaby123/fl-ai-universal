# AGENTS.md · fl-ai-universal 自用

> 本文件只管维护本仓。分发给其他项目的模板在 `templates/AGENTS.md`，别把本文件复制出去。

1. **通用底线**：遵循 `templates/AGENTS.md` 第 1～5 条；本机已装全局 `fl-ai-universal` 规则时内容相同，无需再读。
2. **测试命令**：`python -X utf8 -m unittest discover -s scripts -p "test_*.py"`，零依赖，只需 Python 3。
3. **改模板要连带检查**：`templates/AGENTS.md` 会被复制进用户项目，也会派生全局规则；`GeneratedRulesBudgetTest` 卡字节预算与关键字，第 6 条标题和 `<fl-ai-universal>` 占位符被脚本按字面匹配，改动后必须跑测试。
4. **文档分工**：`README.md` 给人看，`AI_SETUP.md` 给执行配置的 AI，`scripts/README.md` 是脚本参数与 Hook 配置的唯一维护点，同一事实只写一处。
